"""Pipeline entry points: Plan, the angle question (the owner's, or Simone's from a quick scan),
then one research round for it (Target queries, Search (pages saved), Extract, Widen quotes,
Cross-check, Synthesize, Reflect, Validate (M1)), the judges gate (API briefs), Save, one
``fact Cn`` step per fact (on a gated brief: per judged fact, removed ones included, with the
gate's verdicts as scores on the step).

Angle first (ADR 0040): every brief answers one question, saved on the brief as soon as it is
known. A research round that comes up short (no usable sources, too few facts) ends the run as
``insufficient``, except on Simone's first angle: then Simone chooses a second angle from the same
quick scan and runs one more research round (ADR 0042). The owner's own question is never
swapped, and there is never a third round.

Simone's own stages do not check whether quotes back their facts or whether facts are true. On an
API brief that passed the format check, the judges gate does (M2 and M3 judges,
``agents.research.pipeline.gate``); experiment briefs skip it (ADR 0011). Each run records its
duration and cost.
"""

import logging
import time
from collections.abc import Callable, Mapping
from contextlib import AbstractContextManager
from dataclasses import dataclass, field, replace
from datetime import date, datetime
from typing import Literal

from sqlalchemy.exc import InterfaceError, OperationalError

from agents.research.evals.judges.factual_accuracy import JUDGE_TRUE_PROMPT
from agents.research.pipeline.angle import (
    AngleQuestion,
    FirstAngle,
    ShortfallKind,
    choose_angle,
    first_angle_failure_words,
    is_owner_question_by_mark,
)
from agents.research.pipeline.cross_check import CrossCheckResult, cross_check
from agents.research.pipeline.extract import AllSourcesFailedError, DroppedSource, extract_all
from agents.research.pipeline.gate import NOT_ENOUGH, FactResult, GateFactory, GateResult, run_gate
from agents.research.pipeline.llm_protocol import StructuredLLM
from agents.research.pipeline.plan import PlanAngleOutput, plan_angle
from agents.research.pipeline.quotes import widen_all
from agents.research.pipeline.reflect import ReflectorProblem, reflect
from agents.research.pipeline.schemas import Brief, Claim, GatedBrief
from agents.research.pipeline.search_stage import (
    SearchProvider,
    SearchStageResult,
    SourceDoc,
    run_search,
)
from agents.research.pipeline.steps import step_for_stage
from agents.research.pipeline.synthesize import Revision, SynthesisError, synthesize
from agents.research.pipeline.target_queries import write_target_queries
from agents.research.pipeline.validate import ValidationResult, validate_brief
from agents.research.rulebook import RULEBOOK_VERSION, check_name
from agents.research.search.exa_search import SearchError
from core.config import JUDGE_TRUE_PROMPT_VERSION, PINS
from core.costs import add_cost, metered
from core.db.briefs_repo import (
    Judged,
    Origin,
    Pins,
    SourcePage,
    TopicType,
    VerdictRow,
    complete_brief,
    finish_brief,
    get_brief,
    save_source_pages,
    set_angle,
    set_current_step,
    set_langfuse_trace_id,
    set_second_angle,
    set_topic_type,
)
from core.db.connection import SessionFactory
from core.llm.errors import LLMCallError
from core.prompt_store import (
    CHOOSE_ANGLE_PROMPT,
    CROSS_CHECK_PROMPT,
    EXTRACT_FOR_QUESTION_PROMPT,
    PLAN_ANGLE_PROMPT,
    REFLECT_PROMPT,
    REVISE_PROMPT,
    TARGET_QUERIES_PROMPT,
    FetchedPrompt,
    PromptSource,
    PromptUnavailableError,
)
from core.tracing import (
    GuardedTracer,
    JsonValue,
    NoopTracer,
    RunSpan,
    Score,
    Span,
    StageKind,
    StepScore,
    Tracer,
    excerpt,
)

logger = logging.getLogger(__name__)

MIN_CLAIMS = 8
# The run's ``insufficient`` details. ``core.api.card`` turns them into the card's words.
# The targeted searches found no usable page, or every page's extract call failed (then followed
# by "; N sources failed: <reasons>").
NO_USABLE_SOURCES = "no usable sources"
SCAN_NO_USABLE_SOURCES = "quick scan: no usable sources"  # nothing to choose an angle from
# The research round's first stage: its name on the first round, and on Simone's second-angle
# round (board step 2, so the card goes back to "Searching sources").
TARGET_QUERIES_STAGE = "target-queries"
SECOND_TARGET_QUERIES_STAGE = "second-target-queries"
FACT_STEP_PREFIX = "fact "  # scripts/grades and the evals find fact steps by this name
CORROBORATED_SCORE = "Corroborated claims"
CONTRADICTIONS_SCORE = "Contradictions"
REFLECTION_ROUNDS_SCORE = "Reflection rounds"
SELECTED_DRAFT_SCORE = "Selected draft"
REFLECTOR_PROBLEMS_SCORE = "Reflector problems"
MAX_REVISIONS = 2
REFLECTOR_CRITERIA = ("M2", "M3", "M4", "M5")
REJECTING_CRITERIA = frozenset({"M2", "M3"})  # claim-level problems that remove the claim
# The gate's verdicts on each fact step, under the eval scores' names (categorical
# pass / unsure / fail), so the grades page shows them next to the owner's grades.
GROUNDED_SCORE = "judge-matches-quote"  # M2
FACTUAL_SCORE = "judge-true"  # M3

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
    gate: GateFactory  # the judges an API brief's gate runs, given the fetched judge prompt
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
    judged: Judged | None = None,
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
                judged=judged,
            )

    return _save_with_one_retry(deps, brief_id, save)


def _dropped_sources_note(dropped: list[DroppedSource]) -> str:
    """``; N sources failed: <reasons>`` for the insufficient detail; empty when none failed."""
    if not dropped:
        return ""
    reasons = ", ".join(dict.fromkeys(d.error_detail for d in dropped))
    return f"; {len(dropped)} sources failed: {reasons}"


def _verdict_rows(result: ValidationResult) -> list[VerdictRow]:
    """The M1 format verdict: the only check Simone records itself."""
    return [
        VerdictRow(
            criterion="M1",
            source="code",
            claim_id=None,
            verdict="pass" if result.m1_passed else "fail",
            reason="; ".join(result.problems) or None,
            rulebook_version=RULEBOOK_VERSION,
        )
    ]


@dataclass(frozen=True)
class _Outcome:
    """What the run reports as the trace's output; ``error`` marks the root observation."""

    output: JsonValue
    error: str | None = None


def _judge_rows(gate: GateResult) -> list[VerdictRow]:
    """One row per fact per judge that finished, with the fact's outcome and a snapshot of it."""
    return [
        VerdictRow(
            criterion=verdict.criterion,
            source="judge",
            claim_id=fact.claim.id,
            verdict=verdict.verdict,
            reason=verdict.reason,
            rulebook_version=RULEBOOK_VERSION,
            judge_model=verdict.judge_model,
            judge_provider=verdict.judge_provider,
            prompt_version=verdict.prompt_version,
            judge_sources=verdict.sources,
            outcome=fact.outcome,
            fact=_fact_snapshot(fact),
        )
        for fact in gate.facts
        for verdict in (fact.m2, fact.m3)
        if verdict is not None
    ]


def _fact_snapshot(fact: FactResult) -> JsonValue:
    """The fact as judged, so it stays readable after it has left the brief."""
    return {
        "text": fact.claim.text,
        "quotes": [{"source_id": q.source_id, "text": q.text} for q in fact.claim.quotes],
        "source_ids": list(fact.claim.source_ids),
    }


def _judged(gate: GateResult) -> Judged:
    removed = [f.claim.id for f in gate.facts if f.outcome == "removed"]
    unsure = [f.claim.id for f in gate.facts if f.outcome == "unsure"]
    return Judged(
        verdicts=_judge_rows(gate),
        event={
            "judged": len(gate.facts),
            "removed": list(removed),
            "unsure": list(unsure),
            "deleted_elements": list(gate.deleted_elements),
        },
        judged_with=gate.judged_with,
    )


def _gate_output(gate: GateResult) -> JsonValue:
    return {
        "ending": gate.ending,
        "kept": [f.claim.id for f in gate.facts if f.outcome == "kept"],
        "unsure": [f.claim.id for f in gate.facts if f.outcome == "unsure"],
        "removed": [f.claim.id for f in gate.facts if f.outcome == "removed"],
        "deleted_elements": list(gate.deleted_elements),
        "error_detail": gate.error_detail,
    }


def _status_output(status: str, error_detail: str) -> _Outcome:
    return _Outcome({"status": status, "error_detail": error_detail})


STOPPED = _status_output("stopped", "no longer running")
GATE_ERROR = "fact check could not run"


ORIGIN_UNREADABLE = "could not read where the brief came from"


@dataclass(frozen=True)
class _OriginRead:
    """The brief's origin as read at the start of the run."""

    origin: Origin | None  # None: no such brief (a later guarded write stops the run)
    unreadable: bool = False  # the read failed: the run ends as error before any paid call


def _origin_of(deps: PipelineDeps, brief_id: str) -> _OriginRead:
    try:
        with deps.sessions() as session:
            record = get_brief(session, brief_id)
    except Exception as error:
        logger.error(
            "could not read where brief %s came from (database: %s)",
            brief_id,
            type(error).__name__,
        )
        return _OriginRead(None, unreadable=True)
    return _OriginRead(record.origin if record is not None else None)


def _record_trace_id(deps: PipelineDeps, brief_id: str, trace_id: str) -> bool:
    """Store the trace id; ``False`` only when the brief is no longer running."""
    try:
        with deps.sessions() as session:
            return set_langfuse_trace_id(session, brief_id, trace_id)
    except Exception:
        logger.warning("could not store the trace id of run %s", brief_id, exc_info=True)
        return True


class _StepRecorder:
    """The run's span, saving the board step on the brief as each step's first stage opens.

    Only a change of board step is written (``extract-claims`` opens once per source, and the
    review loop repeats), and a failed write never stops the run: the step is for display.
    """

    def __init__(self, run: RunSpan, deps: PipelineDeps, brief_id: str) -> None:
        self._run = run
        self._deps = deps
        self._brief_id = brief_id
        self._current: str | None = None

    @property
    def step_id(self) -> str | None:
        return self._run.step_id

    @property
    def trace_id(self) -> str | None:
        return self._run.trace_id

    def set_output(self, output: JsonValue) -> None:
        self._run.set_output(output)

    def set_metadata(self, metadata: Mapping[str, JsonValue]) -> None:
        self._run.set_metadata(metadata)

    def mark_error(self, message: str) -> None:
        self._run.mark_error(message)

    def set_topic_type(self, topic_type: TopicType) -> None:
        self._run.set_topic_type(topic_type)

    def stage(
        self,
        name: str,
        kind: StageKind,
        *,
        input: JsonValue,
        metadata: Mapping[str, JsonValue] | None = None,
    ) -> AbstractContextManager[Span]:
        step = step_for_stage(name)
        if step is not None and step.key != self._current:
            self._current = step.key
            self._save(step.key)
        return self._run.stage(name, kind, input=input, metadata=metadata)

    def _save(self, key: str) -> None:
        try:
            with self._deps.sessions() as session:
                set_current_step(session, self._brief_id, key)
        except Exception:
            logger.warning("could not save step %s of run %s", key, self._brief_id, exc_info=True)


def _check_scores(trace_id: str, rows: list[VerdictRow]) -> list[Score]:
    """One score per verdict row (only M1 now), named like the check."""
    return [
        Score(
            check_name(row.criterion, row.source),
            1.0 if row.verdict == "pass" else 0.0,
            "BOOLEAN",
            row.reason,
            {},
            f"{trace_id}-{row.criterion.lower()}",
        )
        for row in rows
    ]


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


def _prompt_metadata(prompt: FetchedPrompt) -> dict[str, JsonValue]:
    return {"prompt": prompt.name, "prompt_version": prompt.version}


@dataclass(frozen=True)
class _RunPrompts:
    """Every prompt a run uses, fetched before any paid call (a prompt that can't be fetched
    ends the run with ``PromptUnavailableError``)."""

    plan_angle: FetchedPrompt
    choose_angle: FetchedPrompt
    target_queries: FetchedPrompt
    extract: FetchedPrompt
    cross_check: FetchedPrompt
    reflect: FetchedPrompt
    revise: FetchedPrompt
    judge: FetchedPrompt | None  # only API briefs are judged


def _fetch_prompts(deps: PipelineDeps, origin: Origin | None) -> _RunPrompts:
    return _RunPrompts(
        plan_angle=deps.prompts.get(PLAN_ANGLE_PROMPT),
        choose_angle=deps.prompts.get(CHOOSE_ANGLE_PROMPT),
        target_queries=deps.prompts.get(TARGET_QUERIES_PROMPT),
        extract=deps.prompts.get(EXTRACT_FOR_QUESTION_PROMPT),
        cross_check=deps.prompts.get(CROSS_CHECK_PROMPT),
        reflect=deps.prompts.get(REFLECT_PROMPT),
        revise=deps.prompts.get(REVISE_PROMPT),
        # The gate's judge prompt, by the version locked in code (ADR 0012), never by label.
        judge=(
            deps.prompts.get_version(JUDGE_TRUE_PROMPT, JUDGE_TRUE_PROMPT_VERSION)
            if origin == "api"
            else None
        ),
    )


@dataclass(frozen=True)
class _RunContext:
    """What every stage after planning needs."""

    brief_id: str
    topic: str
    deps: PipelineDeps
    run: RunSpan
    trace_id: str | None
    prompts: _RunPrompts
    started_at: datetime  # the one clock read: "today" for every stage and researched_at
    topic_type: TopicType

    @property
    def today(self) -> date:
        return self.started_at.date()


def _save_angle(deps: PipelineDeps, brief_id: str, question: AngleQuestion) -> bool:
    """Save the question on the brief as soon as it is known, so the board shows it; ``False``
    when the brief is no longer running. This is the first attempt; a second angle is saved by
    ``_try_second_angle``."""
    with deps.sessions() as session:
        return set_angle(session, brief_id, question.text, question.source, attempt=1)


def _angle_metadata(
    question: AngleQuestion | None,
    *,
    is_question: bool,
    question_mark_shortcut: bool,
    scan_sources: list[SourceDoc],
) -> dict[str, JsonValue]:
    """How the run settled its question, on the trace: whether the topic was a question (the
    plan model's reading and the "?" shortcut) and the scan pages Simone chose from."""
    return {
        "angle": {
            "question": question.text if question is not None else None,
            "source": question.source if question is not None else None,
            "is_question": is_question,
            "question_mark_shortcut": question_mark_shortcut,
            "scan_sources": [source.url for source in scan_sources],
        }
    }


@dataclass(frozen=True)
class _SettledAngle:
    """The question the brief answers first, and the quick scan's pages it was chosen from
    (empty for the owner's question). The pages are kept so a second angle can be chosen from
    the same scan, with no new searches."""

    question: AngleQuestion
    scan_pages: list[SourceDoc]


def _settle_angle_question(
    ctx: _RunContext, planned: PlanAngleOutput, *, question_mark_shortcut: bool
) -> _SettledAngle | _Outcome:
    """The question the brief will answer, saved on the brief, with the scan it came from; or
    the run's outcome when it ends here (the brief stopped running, or the quick scan found no
    usable pages).

    An owner's question is the topic itself, word for word. The "?" shortcut already saved it
    before planning; a topic the plan model reads as a question is saved now. Any other topic
    gets Simone's angle, chosen from a quick scan.
    """
    if question_mark_shortcut or planned.is_question:
        owners = AngleQuestion(text=ctx.topic, source="owner")
        if not question_mark_shortcut and not _save_angle(ctx.deps, ctx.brief_id, owners):
            return STOPPED
        ctx.run.set_metadata(
            _angle_metadata(
                owners,
                is_question=planned.is_question,
                question_mark_shortcut=question_mark_shortcut,
                scan_sources=[],
            )
        )
        return _SettledAngle(question=owners, scan_pages=[])
    with ctx.run.stage("quick-scan", "retriever", input={"queries": planned.scan_queries}) as s:
        scan = run_search(planned.scan_queries, ctx.deps.search)
        s.set_output(_sources_output(scan))
        s.set_metadata({"provider": "exa", "query_count": len(planned.scan_queries)})
    add_cost("exa", scan.cost_dollars)
    if not scan.sources:
        ctx.run.set_metadata(
            _angle_metadata(None, is_question=False, question_mark_shortcut=False, scan_sources=[])
        )
        _finish(ctx.deps, ctx.brief_id, "insufficient", SCAN_NO_USABLE_SOURCES)
        return _status_output("insufficient", SCAN_NO_USABLE_SOURCES)
    with ctx.run.stage(
        "choose-angle",
        "chain",
        input={"topic": ctx.topic, "today": ctx.today.isoformat()},
        metadata=_prompt_metadata(ctx.prompts.choose_angle),
    ) as s:
        chosen = choose_angle(
            ctx.topic,
            today=ctx.today,
            scan_pages=scan.sources,
            llm=ctx.deps.llm,
            prompt=ctx.prompts.choose_angle,
        )
        s.set_output({"question": chosen})
    simones = AngleQuestion(text=chosen, source="simone")
    if not _save_angle(ctx.deps, ctx.brief_id, simones):
        return STOPPED
    ctx.run.set_metadata(
        _angle_metadata(
            simones, is_question=False, question_mark_shortcut=False, scan_sources=scan.sources
        )
    )
    return _SettledAngle(question=simones, scan_pages=scan.sources)


@dataclass(frozen=True)
class _ResearchShortfall:
    """A research round that came up short: no usable sources (none found, or every page's
    extract call failed), or too few facts after extraction or cross-checking. On Simone's first
    angle it leads to a second angle; otherwise the run ends ``insufficient`` with
    ``error_detail``, and the ``scores`` are reported once that is saved."""

    kind: ShortfallKind
    error_detail: str
    scores: list[Score]


@dataclass(frozen=True)
class _ResearchedBrief:
    """A research round that produced a brief, checked for format (M1) but not yet judged."""

    brief: Brief
    validation: ValidationResult
    sources: list[SourceDoc]  # the pages read this round, for the judges
    scores: list[Score]  # cross-check and reflection scores, reported after the save


def _research_round(
    question: AngleQuestion, ctx: _RunContext, *, target_queries_stage: str = TARGET_QUERIES_STAGE
) -> _ResearchedBrief | _ResearchShortfall:
    """One research round for ``question``: searches aimed at it, the pages, their facts,
    cross-checking, writing and reviewing the brief, and the format check.

    ``target_queries_stage`` names the round's first stage: a second round's has its own name,
    so the board shows it as step 2. The later stages keep their names. A second round's pages
    replace the first round's, with fresh source and claim ids.
    """
    run, deps = ctx.run, ctx.deps
    with run.stage(
        target_queries_stage,
        "chain",
        input={"question": question.text, "today": ctx.today.isoformat()},
        metadata=_prompt_metadata(ctx.prompts.target_queries),
    ) as s:
        queries = write_target_queries(
            question.text,
            topic=ctx.topic,
            today=ctx.today,
            llm=deps.llm,
            prompt=ctx.prompts.target_queries,
        )
        s.set_output({"queries": queries})
    with run.stage("search-sources", "retriever", input={"queries": queries}) as s:
        found = run_search(queries, deps.search)
        s.set_output(_sources_output(found))
        s.set_metadata(
            {
                "provider": "exa",
                "query_count": len(queries),
                "source_count": len(found.sources),
                "excerpts": {src.id: excerpt(src.text) for src in found.sources},
            }
        )
    add_cost("exa", found.cost_dollars)
    # The page text exactly as read, for the M2 eval to check quotes against (never re-fetched).
    with deps.sessions() as session:
        save_source_pages(
            session,
            ctx.brief_id,
            [SourcePage(src.id, src.url, src.text) for src in found.sources],
        )
    if not found.sources:
        return _ResearchShortfall("no_usable_sources", NO_USABLE_SOURCES, [])
    try:
        extracted = extract_all(
            found.sources,
            ctx.topic,
            deps.llm,
            prompt=ctx.prompts.extract,
            question=question.text,
            observe=lambda source: run.stage(
                "extract-claims",
                "chain",
                input={"source_id": source.id, "excerpt": excerpt(source.text)},
                metadata=_prompt_metadata(ctx.prompts.extract),
            ),
        )
    except AllSourcesFailedError as every_page_failed:
        # Every page's extract call failed: the round found no usable sources (spec), which a
        # second angle may fix. A credits or auth error is re-raised as itself and stays an error.
        detail = NO_USABLE_SOURCES + _dropped_sources_note(every_page_failed.dropped)
        return _ResearchShortfall("no_usable_sources", detail, [])
    with run.stage(
        "widen-quotes",
        "chain",
        input={
            "claim_ids": [c.id for c in extracted.claims],
            "source_ids": [src.id for src in found.sources],
        },
    ) as s:
        widened = widen_all(extracted.claims, found.sources)
        s.set_output({"claims": len(widened.claims), "widened": widened.widened})
    logger.info(
        "run %s widened %d quotes to whole sentences: %s",
        ctx.brief_id,
        len(widened.widened),
        widened.widened,
    )
    if len(widened.claims) < MIN_CLAIMS:
        detail = f"{len(widened.claims)} claims extracted (needs {MIN_CLAIMS})"
        detail += _dropped_sources_note(extracted.dropped)
        return _ResearchShortfall("too_few_facts", detail, [])
    with run.stage(
        "cross-check-claims",
        "chain",
        input={
            "claim_ids": [c.id for c in widened.claims],
            "source_ids": [src.id for src in found.sources],
        },
        metadata=_prompt_metadata(ctx.prompts.cross_check),
    ) as s:
        cross = cross_check(
            widened.claims, found.sources, ctx.topic, deps.llm, prompt=ctx.prompts.cross_check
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
    cross_scores = [] if ctx.trace_id is None else _cross_check_scores(ctx.trace_id, cross)
    if len(cross.claims) < MIN_CLAIMS:
        detail = f"{len(cross.claims)} claims after cross-check (needs {MIN_CLAIMS})"
        detail += _dropped_sources_note(extracted.dropped)
        return _ResearchShortfall("too_few_facts", detail, cross_scores)
    reviewed = _write_and_review_brief(question, ctx, cross, found.sources)
    brief = reviewed.selected.brief
    with run.stage(
        "validate-brief", "guardrail", input={"claim_ids": [c.id for c in brief.claims]}
    ) as s:
        validation = validate_brief(brief, merged=cross.claims, origin_of=cross.origin_of)
        s.set_output({"m1_passed": validation.m1_passed, "problems": validation.problems})
    reflection_scores = (
        []
        if ctx.trace_id is None
        else _reflection_scores(
            ctx.trace_id, reviewed.rounds, reviewed.selected, reviewed.draft_count
        )
    )
    return _ResearchedBrief(
        brief=brief,
        validation=validation,
        sources=found.sources,
        scores=[*cross_scores, *reflection_scores],
    )


@dataclass(frozen=True)
class _ReviewedBrief:
    selected: _Draft  # the draft the brief is made from
    rounds: int  # reflect calls made
    draft_count: int


def _write_and_review_brief(
    question: AngleQuestion, ctx: _RunContext, cross: CrossCheckResult, sources: list[SourceDoc]
) -> _ReviewedBrief:
    """Synthesize a first draft, then reflect and revise (at most ``MAX_REVISIONS`` times) and
    keep the best draft (``_select_draft``)."""
    run, deps, brief_id = ctx.run, ctx.deps, ctx.brief_id
    with run.stage(
        "synthesize-brief",
        "chain",
        input={
            "topic": ctx.topic,
            "topic_type": ctx.topic_type,
            "merged_claim_ids": [c.id for c in cross.claims],
        },
    ) as s:
        first = synthesize(
            ctx.topic,
            ctx.topic_type,
            ctx.started_at,
            cross,
            sources,
            deps.llm,
            question=question,
        )
        s.set_output(
            {
                "claims": len(first.claims),
                "key_points": len(first.key_points),
                "sources": len(first.sources),
            }
        )

    def check(draft: Brief) -> list[str]:
        return validate_brief(draft, merged=cross.claims, origin_of=cross.origin_of).problems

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
            metadata=_prompt_metadata(ctx.prompts.reflect),
        ) as s:
            try:
                found_problems = reflect(
                    latest.brief, sources=sources, llm=deps.llm, prompt=ctx.prompts.reflect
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
        if len(offered.claims) < MIN_CLAIMS:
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
            metadata=_prompt_metadata(ctx.prompts.revise),
        ) as s:
            try:
                revised = synthesize(
                    ctx.topic,
                    ctx.topic_type,
                    ctx.started_at,
                    offered,
                    sources,
                    deps.llm,
                    feedback=feedback,
                    revise_prompt=ctx.prompts.revise,
                    question=question,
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
    run.set_metadata(
        {
            "draft_problem_counts": [d.problem_count if d.reviewed else None for d in drafts],
            "selected_draft": selected.number,
        }
    )
    return _ReviewedBrief(selected=selected, rounds=rounds, draft_count=len(drafts))


def _run_stages(
    brief_id: str,
    topic: str,
    deps: PipelineDeps,
    tracer: Tracer,
    run: RunSpan,
    origin: Origin | None,
) -> _Outcome:
    trace_id = run.trace_id
    if trace_id is not None and not _record_trace_id(deps, brief_id, trace_id):
        return STOPPED  # the brief is no longer running: stop quietly
    # Before any paid call: a prompt that cannot be fetched ends the run (PromptUnavailableError).
    prompts = _fetch_prompts(deps, origin)
    started_at = deps.clock()  # the one clock read: "today" for planning and researched_at
    today = started_at.date()
    # A topic ending in "?" is the owner's question, decided in code and shown at once.
    question_mark_shortcut = is_owner_question_by_mark(topic)
    if question_mark_shortcut and not _save_angle(
        deps, brief_id, AngleQuestion(text=topic, source="owner")
    ):
        return STOPPED
    with run.stage(
        "plan-topic",
        "chain",
        input={"topic": topic, "today": today.isoformat()},
        metadata=_prompt_metadata(prompts.plan_angle),
    ) as s:
        planned = plan_angle(topic, deps.llm, today=today, prompt=prompts.plan_angle)
        s.set_output(
            {
                "topic_type": planned.topic_type,
                "confidence": planned.topic_type_confidence,
                "is_question": planned.is_question,
                "scan_queries": planned.scan_queries,
            }
        )
    with deps.sessions() as session:
        if not set_topic_type(session, brief_id, planned.topic_type):
            return STOPPED
    run.set_topic_type(planned.topic_type)
    ctx = _RunContext(
        brief_id=brief_id,
        topic=topic,
        deps=deps,
        run=run,
        trace_id=trace_id,
        prompts=prompts,
        started_at=started_at,
        topic_type=planned.topic_type,
    )
    settled = _settle_angle_question(ctx, planned, question_mark_shortcut=question_mark_shortcut)
    if isinstance(settled, _Outcome):
        return settled
    researched: _ResearchedBrief | _ResearchShortfall | _Outcome = _research_round(
        settled.question, ctx
    )
    # Only Simone's own first angle gets a second try; the owner's question is never swapped.
    # Whatever the second round returns ends the loop: at most one retry.
    if isinstance(researched, _ResearchShortfall) and settled.question.source == "simone":
        researched = _try_second_angle(ctx, settled, researched)
    if isinstance(researched, _Outcome):
        return researched
    if isinstance(researched, _ResearchShortfall):
        if _finish(deps, brief_id, "insufficient", researched.error_detail):
            _report_scores(tracer, trace_id, researched.scores)
        return _status_output("insufficient", researched.error_detail)
    return _judge_and_save(ctx, tracer, researched)


def _try_second_angle(
    ctx: _RunContext, first: _SettledAngle, shortfall: _ResearchShortfall
) -> _ResearchedBrief | _ResearchShortfall | _Outcome:
    """Simone's first angle came up short: choose a second question from the same quick scan,
    told the first question and why it didn't work, save it (the card goes back to step 2), and
    research it in one more round. Returns that round's result, or ``STOPPED`` when the brief is
    no longer running. Errors are not shortfalls and never get here: a retry would not fix them.
    """
    first_angle = FirstAngle(
        question=first.question.text, failure=first_angle_failure_words(shortfall.kind)
    )
    with ctx.run.stage(
        "choose-second-angle",
        "chain",
        input={
            "topic": ctx.topic,
            "today": ctx.today.isoformat(),
            "first_angle": {"question": first_angle.question, "failure": first_angle.failure},
        },
        metadata=_prompt_metadata(ctx.prompts.choose_angle),
    ) as s:
        chosen = choose_angle(
            ctx.topic,
            today=ctx.today,
            scan_pages=first.scan_pages,
            llm=ctx.deps.llm,
            prompt=ctx.prompts.choose_angle,
            first_angle=first_angle,
        )
        s.set_output({"question": chosen})
    with ctx.deps.sessions() as session:
        if not set_second_angle(
            session, ctx.brief_id, chosen, first_angle.question, first_angle.failure
        ):
            return STOPPED
    ctx.run.set_metadata(
        {
            "second_angle": {
                "first_question": first_angle.question,
                "first_failure": first_angle.failure,
                "first_error_detail": shortfall.error_detail,
                "question": chosen,
            }
        }
    )
    return _research_round(
        AngleQuestion(text=chosen, source="simone"),
        ctx,
        target_queries_stage=SECOND_TARGET_QUERIES_STAGE,
    )


def _judge_and_save(ctx: _RunContext, tracer: Tracer, researched: _ResearchedBrief) -> _Outcome:
    """Run the judges gate on an API brief that passed the format check, then save the brief.
    An experiment brief, or one that failed M1, is saved as it is (passed = M1 only, facts not
    judged)."""
    run, deps, brief_id, topic, trace_id = ctx.run, ctx.deps, ctx.brief_id, ctx.topic, ctx.trace_id
    brief = researched.brief
    passed = researched.validation.m1_passed
    rows = _verdict_rows(researched.validation)
    end_scores: list[Score] = (
        [] if trace_id is None else [*_check_scores(trace_id, rows), *researched.scores]
    )
    final: Brief | GatedBrief = brief
    judged: Judged | None = None
    gated: GateResult | None = None
    judge_prompt = ctx.prompts.judge
    if judge_prompt is not None and passed:
        with run.stage(
            "judge-facts",
            "guardrail",
            input={"claim_ids": [c.id for c in brief.claims]},
            metadata=_prompt_metadata(judge_prompt),
        ) as s:
            gate = run_gate(
                brief,
                topic=topic,
                pages={src.id: src.text for src in researched.sources},
                judges=deps.gate(judge_prompt),
            )
            s.set_output(_gate_output(gate))
            if gate.ending == "error":
                s.mark_error(gate.error_detail or GATE_ERROR)
        judged = _judged(gate)
        if gate.ending == "error":
            # No gate-level retry: the services already retried. The rows reached so far are
            # saved with the error, in the same transaction.
            detail = gate.error_detail or GATE_ERROR
            logger.error("judges gate failed for run %s: %s", brief_id, detail)
            _finish(deps, brief_id, "error", detail, judged)
            return _Outcome({"status": "error", "error_detail": detail}, error=detail)
        if gate.ending == "insufficient" or gate.brief is None:
            if _finish(deps, brief_id, "insufficient", NOT_ENOUGH, judged):
                _report_scores(tracer, trace_id, end_scores)
                _record_judged_facts(run, tracer, trace_id, topic, brief, gate)
            return _status_output("insufficient", NOT_ENOUGH)
        final = gate.brief
        gated = gate

    def save_complete() -> bool:
        with deps.sessions() as session:
            return complete_brief(
                session,
                brief_id,
                brief=final,
                passed=passed,
                verdicts=rows,
                rulebook_version=RULEBOOK_VERSION,
                pins=deps.pins,
                judged=judged,
            )

    completed = _save_with_one_retry(deps, brief_id, save_complete)
    if not completed:
        return STOPPED  # the brief is no longer running
    _report_scores(tracer, trace_id, end_scores)
    if gated is None:
        _record_facts(run, topic, final)
    else:
        _record_judged_facts(run, tracer, trace_id, topic, brief, gated)
    return _Outcome(final.model_dump(mode="json"))


def _fact_output(claim: Claim, brief: Brief | GatedBrief) -> dict[str, JsonValue]:
    sources = {s.id: s for s in brief.sources}
    return {
        "fact": claim.text,
        "support": claim.support,
        "disputed": claim.disputed,
        "hook_potential": claim.hook_potential,
        "quotes": [
            {
                "source": f"{q.source_id}: {sources[q.source_id].publisher}, "
                f"{sources[q.source_id].title}"
                if q.source_id in sources
                else q.source_id,
                "url": sources[q.source_id].url if q.source_id in sources else None,
                "quote": q.text,
            }
            for q in claim.quotes
        ],
    }


def _record_facts(run: RunSpan, topic: str, brief: Brief | GatedBrief) -> None:
    """One ``fact Cn`` step per fact, for per-fact eval scores and human grades to attach to."""
    for claim in brief.claims:
        with run.stage(
            f"{FACT_STEP_PREFIX}{claim.id}", "span", input={"topic": topic, "claim_id": claim.id}
        ) as s:
            s.set_output(_fact_output(claim, brief))


def _judged_fact_output(fact: FactResult, judged: Brief) -> JsonValue:
    """A judged fact's step output: as an unjudged one, plus what the gate decided."""
    output: dict[str, JsonValue] = {
        **_fact_output(fact.claim, judged),
        "outcome": fact.outcome,
        "removed": fact.outcome == "removed",
    }
    if fact.outcome == "removed":
        output["removal_reason"] = fact.removal_reason
    return output


def _gate_step_scores(trace_id: str, fact: FactResult, step_id: str) -> list[StepScore]:
    """The gate's verdicts on one fact as the eval scores (refused or cut off: no score)."""
    return [
        StepScore(
            name,
            verdict.verdict,
            verdict.reason,
            {
                "source": "gate",
                "outcome": fact.outcome,
                "judge_model": verdict.judge_model,
                "prompt_version": verdict.prompt_version,
            },
            f"{trace_id}-{fact.claim.id}-{name}",
            step_id,
        )
        for name, verdict in ((GROUNDED_SCORE, fact.m2), (FACTUAL_SCORE, fact.m3))
        if verdict is not None and verdict.verdict is not None
    ]


def _record_judged_facts(
    run: RunSpan,
    tracer: Tracer,
    trace_id: str | None,
    topic: str,
    judged: Brief,
    gate: GateResult,
) -> None:
    """One ``fact Cn`` step per judged fact, removed ones included, then the gate's verdicts as
    scores on those steps. Best effort, after the commit: nothing here touches the brief.

    ``judged`` is the brief as the gate received it, so a removed fact's quotes still name their
    source after the gated brief dropped it.
    """
    scores: list[StepScore] = []
    for fact in gate.facts:
        claim_id = fact.claim.id
        with run.stage(
            f"{FACT_STEP_PREFIX}{claim_id}", "span", input={"topic": topic, "claim_id": claim_id}
        ) as s:
            s.set_output(_judged_fact_output(fact, judged))
            step_id = s.step_id
        if trace_id is not None and step_id is not None:
            scores.extend(_gate_step_scores(trace_id, fact, step_id))
    if trace_id is None or not scores:
        return
    try:
        tracer.send_step_scores(trace_id, scores)
    except Exception:
        logger.warning("could not send fact scores for trace %s", trace_id, exc_info=True)


def _execute(
    brief_id: str,
    topic: str,
    deps: PipelineDeps,
    tracer: Tracer,
    run: RunSpan,
    origin: _OriginRead,
) -> _Outcome:
    """Run the stages and record any failure on the brief. Never raises."""
    if origin.unreadable:
        # Whether to gate is unknown, so nothing is spent (spec: "Which briefs are gated").
        _finish_safely(deps, brief_id, ORIGIN_UNREADABLE)
        return _Outcome(
            {"status": "error", "error_detail": ORIGIN_UNREADABLE}, error=ORIGIN_UNREADABLE
        )
    try:
        return _run_stages(brief_id, topic, deps, tracer, run, origin.origin)
    except (
        LLMCallError,
        SearchError,
        AllSourcesFailedError,
        SynthesisError,
        PromptUnavailableError,
    ) as error:
        detail = error.error_detail()
    except Exception as error:
        logger.exception("pipeline run %s crashed", brief_id)
        detail = f"internal: {type(error).__name__}"
    _finish_safely(deps, brief_id, detail)
    return _Outcome({"status": "error", "error_detail": detail}, error=detail)


def run_pipeline(brief_id: str, topic: str, deps: PipelineDeps) -> None:
    """Run one brief to a final status, as one trace, recording its duration and cost (tracked,
    never graded). Never raises."""
    tracer = GuardedTracer(deps.tracer)
    origin = _origin_of(deps, brief_id)  # read once: the trace's tag and whether to gate
    with tracer.run(topic=topic, origin=origin.origin, brief_id=brief_id) as traced:
        run = _StepRecorder(traced, deps, brief_id)
        started = time.monotonic()
        with metered() as meter:
            outcome = _execute(brief_id, topic, deps, tracer, run, origin)
        run.set_metadata(
            {
                "duration_seconds": round(time.monotonic() - started, 3),
                "cost_usd": meter.summary(),
            }
        )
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
