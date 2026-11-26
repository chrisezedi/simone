"""Pipeline entry points: Plan, Search, Extract, Verify, Cross-check, Check merged quotes,
Synthesize, Reflect, Validate, Save."""

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Literal

from sqlalchemy.exc import InterfaceError, OperationalError

from simone.config import PINS
from simone.db.briefs_repo import (
    Origin,
    Pins,
    VerdictRow,
    complete_brief,
    finish_brief,
    get_brief,
    set_langfuse_trace_id,
    set_topic_type,
)
from simone.db.connection import SessionFactory
from simone.llm.errors import LLMCallError
from simone.pipeline.cross_check import CrossCheckResult, cross_check
from simone.pipeline.extract import (
    AllSourcesFailedError,
    DroppedSource,
    IdentifiedCandidate,
    extract_all,
)
from simone.pipeline.jev import JevError, PassageSupport
from simone.pipeline.llm_protocol import StructuredLLM
from simone.pipeline.merged_quotes import QuoteJudgement, check_merged_quotes
from simone.pipeline.plan import plan
from simone.pipeline.prompt_store import (
    CROSS_CHECK_PROMPT,
    EXTRACT_PROMPT,
    REFLECT_PROMPT,
    REVISE_PROMPT,
    FetchedPrompt,
    PromptSource,
    PromptUnavailableError,
)
from simone.pipeline.quotes import DroppedClaim, QuoteStageResult, verify_all
from simone.pipeline.reflect import ReflectorProblem, reflect
from simone.pipeline.schemas import Brief
from simone.pipeline.search_stage import SearchProvider, SearchStageResult, run_search
from simone.pipeline.synthesize import Revision, SynthesisError, synthesize
from simone.pipeline.validate import ValidationResult, validate_brief
from simone.rulebook import RULEBOOK_VERSION, check_name
from simone.search.exa_search import SearchError
from simone.tracing import (
    GuardedTracer,
    JsonValue,
    NoopTracer,
    RunSpan,
    Score,
    Tracer,
    excerpt,
)

logger = logging.getLogger(__name__)

MIN_VERIFIED_CLAIMS = 8
DROP_RATE_SCORE = "Quote drop rate"
CORROBORATED_SCORE = "Corroborated claims"
CONTRADICTIONS_SCORE = "Contradictions"
REFLECTION_ROUNDS_SCORE = "Reflection rounds"
SELECTED_DRAFT_SCORE = "Selected draft"
REFLECTOR_PROBLEMS_SCORE = "Reflector problems"
MAX_REVISIONS = 2
REFLECTOR_CRITERIA = ("M2", "M3", "M4", "M5")
REJECTING_CRITERIA = frozenset({"M2", "M3"})  # claim-level problems that remove the claim

# (brief_id, topic) -> None. Implementations never raise.
PipelineRunner = Callable[[str, str], None]


def run_stub_pipeline(session_factory: SessionFactory) -> PipelineRunner:
    """Build a runner that finishes the brief as ``error: pipeline not implemented``."""

    def run(brief_id: str, topic: str) -> None:
        del topic
        try:
            with session_factory() as session:
                finish_brief(
                    session,
                    brief_id,
                    status="error",
                    passed=None,
                    brief=None,
                    error_detail="pipeline not implemented",
                    rulebook_version=None,
                    pins=PINS,
                )
        except Exception:
            logger.exception("stub pipeline failed for %s", brief_id)

    return run


@dataclass(frozen=True)
class PipelineDeps:
    llm: StructuredLLM
    search: SearchProvider
    sessions: SessionFactory
    clock: Callable[[], datetime]
    pins: Pins
    prompts: PromptSource  # Langfuse prompt management; no local fallback
    passage_support: PassageSupport  # Jev: does each merged quote back its claim?
    tracer: Tracer = field(default_factory=NoopTracer)
    # The final save is retried once after a database blip, this long after the failure.
    retry_delay: float = 1.0
    sleep: Callable[[float], None] = time.sleep


def _save_with_one_retry[T](deps: PipelineDeps, brief_id: str, save: Callable[[], T]) -> T:
    """Run a final save; after a connection-level failure wait briefly and try once more."""
    try:
        return save()
    except (OperationalError, InterfaceError) as error:
        logger.warning("saving run %s failed (%s); retrying once", brief_id, type(error).__name__)
        deps.sleep(deps.retry_delay)
        return save()


def _finish(
    deps: PipelineDeps,
    brief_id: str,
    status: Literal["insufficient", "error"],
    error_detail: str,
) -> bool:
    def save() -> bool:
        with deps.sessions() as session:
            return finish_brief(
                session,
                brief_id,
                status=status,
                passed=None,
                brief=None,
                error_detail=error_detail,
                rulebook_version=None,
                pins=deps.pins,
            )

    return _save_with_one_retry(deps, brief_id, save)


def _dropped_sources_note(dropped: list[DroppedSource]) -> str:
    """``; N sources failed: <reasons>`` for the insufficient detail; empty when none failed."""
    if not dropped:
        return ""
    reasons = ", ".join(dict.fromkeys(d.error_detail for d in dropped))
    return f"; {len(dropped)} sources failed: {reasons}"


def _verdict_rows(result: ValidationResult) -> list[VerdictRow]:
    m1 = VerdictRow(
        criterion="M1",
        source="code",
        claim_id=None,
        verdict="pass" if result.m1_passed else "fail",
        reason="; ".join(result.problems) or None,
        rulebook_version=RULEBOOK_VERSION,
    )
    m3 = [
        VerdictRow(
            criterion="M2",
            source="code",
            claim_id=v.claim_id,
            verdict="pass" if v.passed else "fail",
            reason=v.reason,
            rulebook_version=RULEBOOK_VERSION,
        )
        for v in result.m3
    ]
    return [m1, *m3]


@dataclass(frozen=True)
class _Outcome:
    """What the run reports as the trace's output; ``error`` marks the root observation."""

    output: JsonValue
    error: str | None = None


def _status_output(status: str, error_detail: str) -> _Outcome:
    return _Outcome({"status": status, "error_detail": error_detail})


STOPPED = _status_output("stopped", "no longer running")


def _origin_of(deps: PipelineDeps, brief_id: str) -> Origin | None:
    try:
        with deps.sessions() as session:
            record = get_brief(session, brief_id)
    except Exception:
        logger.warning("could not read the origin of run %s for its trace", brief_id, exc_info=True)
        return None
    return record.origin if record is not None else None


def _record_trace_id(deps: PipelineDeps, brief_id: str, trace_id: str) -> bool:
    """Store the trace id; ``False`` only when the brief is no longer running."""
    try:
        with deps.sessions() as session:
            return set_langfuse_trace_id(session, brief_id, trace_id)
    except Exception:
        logger.warning("could not store the trace id of run %s", brief_id, exc_info=True)
        return True


def _check_scores(trace_id: str, rows: list[VerdictRow]) -> list[Score]:
    """One score per verdict row, named like the check (a claim's id is in its comment)."""
    scores: list[Score] = []
    for row in rows:
        name = check_name(row.criterion, row.source)
        value = 1.0 if row.verdict == "pass" else 0.0
        if row.claim_id is None:
            scores.append(
                Score(name, value, "BOOLEAN", row.reason, {}, f"{trace_id}-{row.criterion.lower()}")
            )
        else:
            scores.append(
                Score(
                    name,
                    value,
                    "BOOLEAN",
                    f"{row.claim_id}: {row.reason or 'ok'}",
                    {"claim_id": row.claim_id},
                    f"{trace_id}-{row.criterion.lower()}-{row.claim_id}",
                )
            )
    return scores


def _drop_rate_scores(
    trace_id: str, extracted: list[IdentifiedCandidate], result: QuoteStageResult
) -> list[Score]:
    scores: list[Score] = []
    for source_id, rate in result.drop_rates.items():
        if rate is None:
            continue
        total = sum(1 for c in extracted if c.source_id == source_id)
        lost = sum(1 for d in result.dropped if d.source_id == source_id)
        scores.append(
            Score(
                DROP_RATE_SCORE,
                rate,
                "NUMERIC",
                f"{source_id}: {lost} of {total} claims dropped",
                {"source_id": source_id},
                f"{trace_id}-drop-{source_id}",
            )
        )
    return scores


def _cross_check_scores(trace_id: str, cross: CrossCheckResult) -> list[Score]:
    corroborated = sum(1 for c in cross.claims if c.support == "corroborated")
    return [
        Score(
            CORROBORATED_SCORE,
            float(corroborated),
            "NUMERIC",
            f"{corroborated} of {len(cross.claims)} merged claims",
            {},
            f"{trace_id}-corroborated",
        ),
        Score(
            CONTRADICTIONS_SCORE,
            float(len(cross.contradictions)),
            "NUMERIC",
            None,
            {},
            f"{trace_id}-contradictions",
        ),
    ]


@dataclass(frozen=True)
class _Draft:
    number: int  # 1-based
    brief: Brief
    m1_problems: list[str]
    reflector_problems: list[ReflectorProblem] | None  # None: its review failed or has not run

    @property
    def problem_count(self) -> int:
        return len(self.reflector_problems or []) + len(self.m1_problems)

    @property
    def reviewed(self) -> bool:
        return self.reflector_problems is not None


def _select_draft(drafts: list[_Draft]) -> _Draft:
    """Rank drafts; the first of these that differs decides.

    1. A draft without a claim the reviewer rejected (M2 or M3, in any round) comes first, so
       the pick never restores a drifted or false claim.
    2. M1-clean drafts come before M1-broken ones, reviewed or not.
    3. A reviewed draft comes before one whose review failed.
    4. Fewest problems (an unreviewed draft counts its M1 problems), then the later draft.
    """
    rejected = {
        problem.target
        for draft in drafts
        for problem in draft.reflector_problems or []
        if problem.criterion in REJECTING_CRITERIA
    }

    def rank(draft: _Draft) -> tuple[bool, bool, bool, int, int]:
        has_rejected = any(claim.id in rejected for claim in draft.brief.claims)
        return (
            has_rejected,
            bool(draft.m1_problems),
            not draft.reviewed,
            draft.problem_count,
            -draft.number,
        )

    return min(drafts, key=rank)


def _problem_text(problem: ReflectorProblem) -> str:
    return f"{problem.criterion} {problem.target}: {problem.problem} Fix: {problem.fix}"


def _reflection_scores(
    trace_id: str, rounds: int, selected: _Draft, draft_count: int
) -> list[Score]:
    scores = [
        Score(
            REFLECTION_ROUNDS_SCORE,
            float(rounds),
            "NUMERIC",
            None,
            {},
            f"{trace_id}-reflection-rounds",
        ),
        Score(
            SELECTED_DRAFT_SCORE,
            float(selected.number),
            "NUMERIC",
            f"draft {selected.number} of {draft_count}",
            {},
            f"{trace_id}-selected-draft",
        ),
    ]
    if selected.reviewed:  # no count for a draft the reflector never reviewed
        scores.append(
            Score(
                REFLECTOR_PROBLEMS_SCORE,
                float(len(selected.reflector_problems or [])),
                "NUMERIC",
                None,
                {},
                f"{trace_id}-reflector-problems",
            )
        )
    return scores


def _report_scores(tracer: Tracer, trace_id: str | None, scores: list[Score]) -> None:
    """Best effort, after the commit: whatever goes wrong here never touches the brief."""
    if trace_id is None or not scores:
        return
    try:
        tracer.send_scores(trace_id, scores)
    except Exception:
        logger.warning("could not send scores for trace %s", trace_id, exc_info=True)


def _sources_output(found: SearchStageResult) -> JsonValue:
    return {
        "sources": [
            {"id": s.id, "url": s.url, "title": s.title, "publisher": s.publisher}
            for s in found.sources
        ],
        "cost_dollars": found.cost_dollars,
    }


def _dropped_output(drop: DroppedClaim) -> JsonValue:
    return {
        "id": drop.id,
        "source_id": drop.source_id,
        "reason": drop.reason,
        "quote": excerpt(drop.quote),
    }


def _judgement_output(judgement: QuoteJudgement) -> JsonValue:
    return {
        "claim_id": judgement.claim_id,
        "source_id": judgement.source_id,
        "noul": judgement.noul,
    }


def _prompt_metadata(prompt: FetchedPrompt) -> dict[str, JsonValue]:
    return {"prompt": prompt.name, "prompt_version": prompt.version}


def _run_stages(
    brief_id: str, topic: str, deps: PipelineDeps, tracer: Tracer, run: RunSpan
) -> _Outcome:
    trace_id = run.trace_id
    if trace_id is not None and not _record_trace_id(deps, brief_id, trace_id):
        return STOPPED  # the brief is no longer running: stop quietly
    # Before any paid call: a prompt that cannot be fetched ends the run (PromptUnavailableError).
    extract_prompt = deps.prompts.get(EXTRACT_PROMPT)
    cross_check_prompt = deps.prompts.get(CROSS_CHECK_PROMPT)
    reflect_prompt = deps.prompts.get(REFLECT_PROMPT)
    revise_prompt = deps.prompts.get(REVISE_PROMPT)
    started_at = deps.clock()  # the one clock read: "today" for planning and researched_at
    today = started_at.date()
    with run.stage("plan-topic", "chain", input={"topic": topic, "today": today.isoformat()}) as s:
        planned = plan(topic, deps.llm, today=today)
        s.set_output(
            {
                "topic_type": planned.topic_type,
                "confidence": planned.topic_type_confidence,
                "queries": planned.queries,
            }
        )
    with deps.sessions() as session:
        if not set_topic_type(session, brief_id, planned.topic_type):
            return STOPPED
    run.set_topic_type(planned.topic_type)
    with run.stage("search-sources", "retriever", input={"queries": planned.queries}) as s:
        found = run_search(planned.queries, deps.search)
        s.set_output(_sources_output(found))
        s.set_metadata(
            {
                "provider": "exa",
                "query_count": len(planned.queries),
                "source_count": len(found.sources),
                "excerpts": {src.id: excerpt(src.text) for src in found.sources},
            }
        )
    if not found.sources:
        _finish(deps, brief_id, "insufficient", "no usable sources")
        return _status_output("insufficient", "no usable sources")
    extracted = extract_all(
        found.sources,
        topic,
        deps.llm,
        prompt=extract_prompt,
        observe=lambda source: run.stage(
            "extract-claims",
            "chain",
            input={"source_id": source.id, "excerpt": excerpt(source.text)},
            metadata=_prompt_metadata(extract_prompt),
        ),
    )
    with run.stage(
        "verify-quotes",
        "guardrail",
        input={
            "claim_ids": [c.id for c in extracted.claims],
            "source_ids": [src.id for src in found.sources],
        },
    ) as s:
        verified = verify_all(extracted.claims, found.sources)
        s.set_output(
            {
                "verified": len(verified.claims),
                "dropped": [_dropped_output(d) for d in verified.dropped],
                "widened": len(verified.widened),
            }
        )
    logger.info(
        "run %s widened %d quotes to whole sentences: %s",
        brief_id,
        len(verified.widened),
        verified.widened,
    )
    for drop in verified.dropped:
        logger.info(
            "run %s dropped %s (%s, %s): %r",
            brief_id,
            drop.id,
            drop.source_id,
            drop.reason,
            drop.quote,
        )
    drop_scores = (
        [] if trace_id is None else _drop_rate_scores(trace_id, extracted.claims, verified)
    )
    if len(verified.claims) < MIN_VERIFIED_CLAIMS:
        detail = f"{len(verified.claims)} verified claims (needs {MIN_VERIFIED_CLAIMS})"
        detail += _dropped_sources_note(extracted.dropped)
        if _finish(deps, brief_id, "insufficient", detail):
            _report_scores(tracer, trace_id, drop_scores)
        return _status_output("insufficient", detail)
    with run.stage(
        "cross-check-claims",
        "chain",
        input={
            "claim_ids": [c.id for c in verified.claims],
            "source_ids": [src.id for src in found.sources],
        },
        metadata=_prompt_metadata(cross_check_prompt),
    ) as s:
        cross = cross_check(
            verified.claims, found.sources, topic, deps.llm, prompt=cross_check_prompt
        )
        s.set_output(
            {
                "source_groups": cross.source_group_count,
                "claim_groups": cross.claim_group_count,
                "merged_claims": len(cross.claims),
                "corroborated": sum(1 for c in cross.claims if c.support == "corroborated"),
                "contradictions": len(cross.contradictions),
            }
        )
    with run.stage(
        "check-merged-quotes",
        "guardrail",
        input={"claim_ids": [c.id for c in cross.claims if len(c.quotes) >= 2]},
    ) as s:
        quote_check = check_merged_quotes(cross, deps.passage_support)
        s.set_output(
            {
                "claims_checked": len(quote_check.checked),
                "quotes_removed": [_judgement_output(j) for j in quote_check.removed],
                "not_sure": len(quote_check.not_sure),
            }
        )
        s.set_metadata({"not_sure": [_judgement_output(j) for j in quote_check.not_sure]})
    logger.info(
        "run %s: Jev checked %d merged claims, removed %d quotes %s, %d not sure",
        brief_id,
        len(quote_check.checked),
        len(quote_check.removed),
        [(j.claim_id, j.source_id, round(j.noul, 3)) for j in quote_check.removed],
        len(quote_check.not_sure),
    )
    cross = quote_check.cross  # every later step sees only quotes that back their claim
    cross_scores = [] if trace_id is None else _cross_check_scores(trace_id, cross)
    if len(cross.claims) < MIN_VERIFIED_CLAIMS:
        detail = f"{len(cross.claims)} claims after cross-check (needs {MIN_VERIFIED_CLAIMS})"
        detail += _dropped_sources_note(extracted.dropped)
        if _finish(deps, brief_id, "insufficient", detail):
            _report_scores(tracer, trace_id, [*drop_scores, *cross_scores])
        return _status_output("insufficient", detail)
    with run.stage(
        "synthesize-brief",
        "chain",
        input={
            "topic": topic,
            "topic_type": planned.topic_type,
            "merged_claim_ids": [c.id for c in cross.claims],
        },
    ) as s:
        first = synthesize(topic, planned.topic_type, started_at, cross, found.sources, deps.llm)
        s.set_output(
            {
                "claims": len(first.claims),
                "key_points": len(first.key_points),
                "sources": len(first.sources),
            }
        )

    def check(draft: Brief) -> list[str]:
        return validate_brief(
            draft, merged=cross.claims, origin_of=cross.origin_of, sources=found.sources
        ).problems

    drafts = [_Draft(1, first, check(first), None)]
    rounds = 0
    # Claims the reviewer rejected (wording drifts from the quote, or false) are never offered
    # to a later revision, so a revision cannot put them back (live finding, 2026-11-24).
    rejected: set[str] = set()
    while True:
        latest = drafts[-1]
        rounds += 1
        with run.stage(
            "reflect-draft",
            "chain",
            input={"draft": latest.number},
            metadata=_prompt_metadata(reflect_prompt),
        ) as s:
            try:
                found_problems = reflect(
                    latest.brief, sources=found.sources, llm=deps.llm, prompt=reflect_prompt
                )
            except LLMCallError as error:
                # Reflection improves a brief but is not a gate: keep the best draft so far.
                logger.warning("reflect failed for run %s: %s", brief_id, error.error_detail())
                s.mark_error(error.error_detail())
                break
            latest = replace(latest, reflector_problems=found_problems)
            drafts[-1] = latest
            by_criterion = {
                c: sum(1 for p in found_problems if p.criterion == c) for c in REFLECTOR_CRITERIA
            }
            s.set_output(
                {**by_criterion, "M1": len(latest.m1_problems), "total": latest.problem_count}
            )
            s.set_metadata(
                {
                    "problems": [
                        {
                            "criterion": p.criterion,
                            "target": p.target,
                            "problem": p.problem,
                            "fix": p.fix,
                        }
                        for p in found_problems
                    ],
                    "m1_problems": latest.m1_problems,
                }
            )
        if latest.problem_count == 0 or len(drafts) > MAX_REVISIONS:
            break
        rejected |= {p.target for p in found_problems if p.criterion in REJECTING_CRITERIA} & {
            c.id for c in cross.claims
        }
        offered = replace(cross, claims=[c for c in cross.claims if c.id not in rejected])
        if len(offered.claims) < MIN_VERIFIED_CLAIMS:
            logger.info("run %s: too few claims left to revise; keeping best draft", brief_id)
            break
        feedback = Revision(
            draft=latest.brief,
            problems=[
                *(_problem_text(p) for p in found_problems),
                *(f"M1 format check: {text}" for text in latest.m1_problems),
            ],
        )
        with run.stage(
            "revise-draft",
            "chain",
            input={"draft": latest.number + 1},
            metadata=_prompt_metadata(revise_prompt),
        ) as s:
            try:
                revised = synthesize(
                    topic,
                    planned.topic_type,
                    started_at,
                    offered,
                    found.sources,
                    deps.llm,
                    feedback=feedback,
                    revise_prompt=revise_prompt,
                )
            except (LLMCallError, SynthesisError) as error:
                logger.warning("revise failed for run %s: %s", brief_id, error.error_detail())
                s.mark_error(error.error_detail())
                break
            before = [c.id for c in latest.brief.claims]
            after = [c.id for c in revised.claims]
            s.set_output(
                {
                    "added_claim_ids": [i for i in after if i not in before],
                    "removed_claim_ids": [i for i in before if i not in after],
                }
            )
        drafts.append(_Draft(latest.number + 1, revised, check(revised), None))
    selected = _select_draft(drafts)
    brief = selected.brief
    run.set_metadata(
        {
            "draft_problem_counts": [d.problem_count if d.reviewed else None for d in drafts],
            "selected_draft": selected.number,
        }
    )
    with run.stage(
        "validate-brief", "guardrail", input={"claim_ids": [c.id for c in brief.claims]}
    ) as s:
        result = validate_brief(
            brief, merged=cross.claims, origin_of=cross.origin_of, sources=found.sources
        )
        s.set_output(
            {
                "m1_passed": result.m1_passed,
                "problems": result.problems,
                "m3_failed": [
                    {"claim_id": v.claim_id, "reason": v.reason} for v in result.m3 if not v.passed
                ],
            }
        )
    # Temporary scope: passed is the code verdicts only (judges: eval track, feature 7).
    passed = result.m1_passed and all(v.passed for v in result.m3)
    rows = _verdict_rows(result)

    def save_complete() -> bool:
        with deps.sessions() as session:
            return complete_brief(
                session,
                brief_id,
                brief=brief,
                passed=passed,
                verdicts=rows,
                rulebook_version=RULEBOOK_VERSION,
                pins=deps.pins,
            )

    completed = _save_with_one_retry(deps, brief_id, save_complete)
    if not completed:
        return STOPPED  # the brief is no longer running
    if trace_id is not None:
        _report_scores(
            tracer,
            trace_id,
            [
                *_check_scores(trace_id, rows),
                *drop_scores,
                *cross_scores,
                *_reflection_scores(trace_id, rounds, selected, len(drafts)),
            ],
        )
    return _Outcome(brief.model_dump(mode="json"))


def _execute(
    brief_id: str, topic: str, deps: PipelineDeps, tracer: Tracer, run: RunSpan
) -> _Outcome:
    """Run the stages and record any failure on the brief. Never raises."""
    try:
        return _run_stages(brief_id, topic, deps, tracer, run)
    except (
        LLMCallError,
        SearchError,
        AllSourcesFailedError,
        SynthesisError,
        PromptUnavailableError,
        JevError,
    ) as error:
        detail = error.error_detail()
    except Exception as error:
        logger.exception("pipeline run %s crashed", brief_id)
        detail = f"internal: {type(error).__name__}"
    _finish_safely(deps, brief_id, detail)
    return _Outcome({"status": "error", "error_detail": detail}, error=detail)


def run_pipeline(brief_id: str, topic: str, deps: PipelineDeps) -> None:
    """Run one brief to a final status, as one trace. Never raises."""
    tracer = GuardedTracer(deps.tracer)
    with tracer.run(topic=topic, origin=_origin_of(deps, brief_id), brief_id=brief_id) as run:
        outcome = _execute(brief_id, topic, deps, tracer, run)
        run.set_output(outcome.output)
        if outcome.error is not None:
            run.mark_error(outcome.error)


def _finish_safely(deps: PipelineDeps, brief_id: str, error_detail: str) -> None:
    try:
        _finish(deps, brief_id, "error", error_detail)
    except Exception:
        logger.exception("could not record the failure of pipeline run %s", brief_id)


def make_runner(deps: PipelineDeps) -> PipelineRunner:
    def run(brief_id: str, topic: str) -> None:
        run_pipeline(brief_id, topic, deps)

    return run
