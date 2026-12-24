"""The judges gate: every fact of a finished API brief is checked by both judges before the brief
can count as passed (docs/specs/2026-11-29-judges-gate-live-briefs-design.md, ADR 0010).

- **Grounded (M2):** code finds each quote on the page text Simone read; Jev judges whether its
  passage backs the fact (``ground_claim``).
- **Factual accuracy (M3):** code searches Exa for the brief's topic and the fact together
  (``fact_search_query``); the locked ``simone/judge-true`` version answers pass, fail or unsure
  (``judge_fact``).

A fact the main answer rests on was already judged before the brief was written; its verdicts are
reused (``already_judged``), so no fact is paid for twice.

The judges are used exactly as calibration uses them; this module adds only the outcome rules,
code-only removal (no model rewrites anything) and the "8 verified facts" rule. Facts are judged
in parallel, each in a copy of the caller's context so the run's cost meter and trace carry over.
A judge call that still fails after the services' own retries ends the gate as ``error`` with the
facts reached so far; checks already running finish, checks not yet started never start.
"""

import threading
from collections.abc import Callable, Mapping
from concurrent.futures import Future, ThreadPoolExecutor, as_completed
from contextvars import copy_context
from dataclasses import dataclass, replace
from typing import Literal

from pydantic import JsonValue, ValidationError

from agents.research.evals.judges.factual_accuracy import FactSearch, JudgeLLM, judge_fact
from agents.research.evals.judges.grounding import GroundingResult, ground_claim
from agents.research.pipeline.jev import (
    JevError,
    PassageAndSentenceSupport,
    sentence_wording_id,
    support_wording_id,
)
from agents.research.pipeline.schemas import Brief, Cited, Claim, GatedBrief
from agents.research.pipeline.validate import cited_elements, reference_problems
from agents.research.search.exa_search import SearchError
from core.config import JEV_MODEL
from core.db.briefs_repo import StepPin
from core.llm.errors import LLMCallError
from core.prompt_store import FetchedPrompt

MIN_VERIFIED = 8  # facts that passed both judges; unsure facts don't count
MAX_PARALLEL = 6
# A refused or cut-off factual check repeats on every try: it removes the fact, it is no outage.
UNCHECKABLE_KINDS = frozenset({"refusal", "truncated"})

Outcome = Literal["kept", "unsure", "removed"]
JudgeVerdictValue = Literal["pass", "fail", "unsure"] | None  # None = refused/cut off
Ending = Literal["passed", "insufficient", "error"]

INVALID_BRIEF = "gate produced an invalid brief"
NOT_ENOUGH = "not enough verified facts"


@dataclass(frozen=True)
class JudgeVerdict:
    criterion: Literal["M2", "M3"]
    verdict: JudgeVerdictValue
    reason: str
    sources: JsonValue  # M3: [{url,title,line}]; M2: [{source_id,status,noul}]
    judge_model: str
    judge_provider: str | None  # None for Jev
    prompt_version: str | None  # e.g. "simone/judge-true@1"; None for Jev


@dataclass(frozen=True)
class FactResult:
    claim: Claim  # snapshot of the fact as judged
    m2: JudgeVerdict | None  # None only when the gate errored before this judge finished
    m3: JudgeVerdict | None
    outcome: Outcome | None  # None only on an error ending
    removal_reason: str | None  # plain words when removed (e.g. "quote could not be checked")


@dataclass(frozen=True)
class GateResult:
    ending: Ending
    facts: list[FactResult]  # every fact judged (or partly judged, on error), in brief order
    brief: GatedBrief | None  # only when ending == "passed"
    deleted_elements: list[str]  # e.g. ["summary", "K2", "caveat 1"]
    error_detail: str | None  # only when ending == "error"; the brief's error_detail
    judged_with: dict[str, JsonValue]  # {"M2": {...}, "M3": {..., "prompt_version": ...}}


@dataclass(frozen=True)
class GateJudges:
    """Everything the gate calls, so tests inject fakes."""

    search: FactSearch  # Exa with the judge's own settings (JUDGE_PINS.exa)
    llm: JudgeLLM  # the pipeline's one LLM client; its pins include ``judge_true``
    prompt: FetchedPrompt  # ``simone/judge-true`` at the locked version
    jev: PassageAndSentenceSupport
    m3_pin: StepPin  # the factual judge's model and provider, recorded on every M3 row
    jev_model: str = JEV_MODEL


# Builds the judges once the run has fetched the judge prompt (before any paid call).
GateFactory = Callable[[FetchedPrompt], GateJudges]


def prompt_version(prompt: FetchedPrompt) -> str:
    """``simone/judge-true@1``: the prompt and the exact version a verdict ran with."""
    return f"{prompt.name}@{prompt.version}"


def judged_with(judges: GateJudges) -> dict[str, JsonValue]:
    """The judge versions the gate ran with, stored on the brief (``briefs.judged_with``)."""
    pin = judges.m3_pin
    return {
        "M2": {
            "model": judges.jev_model,
            "wording": support_wording_id(),
            "sentence_wording": sentence_wording_id(),  # the main answer's own question
        },
        "M3": {
            "model": pin.model,
            "provider": pin.provider,
            "reasoning_effort": pin.reasoning_effort,
            "prompt_version": prompt_version(judges.prompt),
        },
    }


def _grounded_verdict(
    result: GroundingResult, judges: GateJudges, publishers: Mapping[str, str]
) -> JudgeVerdict:
    return JudgeVerdict(
        criterion="M2",
        verdict=result.verdict,
        reason=result.comment(publishers),
        sources=[
            {"source_id": q.source_id, "status": q.status, "noul": q.noul} for q in result.quotes
        ],
        judge_model=judges.jev_model,
        judge_provider=None,
        prompt_version=None,
    )


def _uncheckable_reason(error: LLMCallError) -> str:
    what = "the judge refused it" if error.kind == "refusal" else "the judge's answer was cut off"
    return f"could not be checked: {what}"


def factual_verdict_for_text(
    claim_id: str, text: str, topic: str, judges: GateJudges
) -> JudgeVerdict:
    """The factual judge's verdict on any statement: a fact, or the main answer's sentence.

    Raises ``SearchError`` or ``LLMCallError`` (other than a refusal or a cut-off answer, which
    give a verdict of ``None``)."""
    pin = judges.m3_pin
    try:
        result = judge_fact(
            claim_id, topic, text, search=judges.search, llm=judges.llm, prompt=judges.prompt
        )
    except LLMCallError as error:
        if error.kind not in UNCHECKABLE_KINDS:
            raise
        verdict: JudgeVerdictValue = None
        reason = _uncheckable_reason(error)
        sources: JsonValue = []
    else:
        verdict = result.verdict
        reason = result.reason
        sources = [s.model_dump() for s in result.sources]
    return JudgeVerdict(
        criterion="M3",
        verdict=verdict,
        reason=reason,
        sources=sources,
        judge_model=pin.model,
        judge_provider=pin.provider,
        prompt_version=prompt_version(judges.prompt),
    )


def outcome_for(
    m2: JudgeVerdict, m3: JudgeVerdict, *, no_quote_checkable: bool
) -> tuple[Outcome, str | None]:
    """The spec's "Outcomes per fact": the outcome, and the plain reason when removed."""
    reasons: list[str] = []
    if no_quote_checkable:
        reasons.append("quote could not be checked")
    elif m2.verdict == "fail":
        reasons.append("its quotes don't back it")
    if m3.verdict is None:
        reasons.append("could not be checked")
    elif m3.verdict == "fail":
        reasons.append("the accuracy check failed it")
    if reasons:
        return "removed", "; ".join(reasons)
    if "unsure" in (m2.verdict, m3.verdict):
        return "unsure", None
    return "kept", None


@dataclass(frozen=True)
class FactRun:
    result: FactResult
    error_detail: str | None  # a judge call failed after its retries


def judge_fact_with_both_judges(
    claim: Claim,
    *,
    publishers: Mapping[str, str],
    topic: str,
    pages: Mapping[str, str],
    judges: GateJudges,
) -> FactRun:
    """Both judges on one fact, and its outcome. A judge call that fails after its retries does not
    raise: the run carries the checks that finished and the failure's ``error_detail``.

    ``publishers`` and ``pages`` are by source id (the grounding comment names each publisher; the
    quotes are looked up on the page text Simone read)."""
    m2: JudgeVerdict | None = None
    try:
        grounded = ground_claim(claim, pages, judges.jev)
        m2 = _grounded_verdict(grounded, judges, publishers)
        m3 = factual_verdict_for_text(claim.id, claim.text, topic, judges)
    except (JevError, SearchError, LLMCallError) as error:
        return FactRun(FactResult(claim, m2, None, None, None), error.error_detail())
    no_quote = all(q.status == "no_page" for q in grounded.quotes)
    outcome, reason = outcome_for(m2, m3, no_quote_checkable=no_quote)
    return FactRun(FactResult(claim, m2, m3, outcome, reason), None)


def _judge_one(
    claim: Claim,
    *,
    brief: Brief,
    topic: str,
    pages: Mapping[str, str],
    judges: GateJudges,
    stop: threading.Event,
) -> FactRun | None:
    """Both judges on one fact; ``None`` when another fact's check already failed."""
    if stop.is_set():
        return None
    run = judge_fact_with_both_judges(
        claim,
        publishers={s.id: s.publisher for s in brief.sources},
        topic=topic,
        pages=pages,
        judges=judges,
    )
    if run.error_detail is not None:
        stop.set()  # checks not yet started never start
    return run


def deleted_elements(brief: Brief, removed: set[str]) -> list[str]:
    """Every summary, angle, answer, key point and caveat that cited a removed fact, by the original
    citations (never "fixed" by taking the id out: its wording may carry the fact)."""
    return [name for name, ids in cited_elements(brief) if removed.intersection(ids)]


def remove_facts(brief: Brief, removed: set[str]) -> GatedBrief:
    """Code-only removal: drop the removed facts, every element that cited one, and the sources
    no remaining fact cites. Raises ``ValidationError`` if what is left is not a v2 brief.

    An answer that cited a removed fact is deleted like the summary; it never fails the brief.
    The question it answered stays."""

    def keeps(ids: list[str]) -> bool:
        return not removed.intersection(ids)

    def kept_or_none(cited: Cited | None) -> Cited | None:
        return cited if cited is not None and keeps(cited.claim_ids) else None

    claims = [c for c in brief.claims if c.id not in removed]
    answer = kept_or_none(brief.answer)
    cited_sources = {sid for c in claims for sid in c.source_ids}
    return GatedBrief(
        topic=brief.topic,
        topic_type=brief.topic_type,
        researched_at=brief.researched_at,
        summary=kept_or_none(brief.summary),
        angle=kept_or_none(brief.angle),
        claims=claims,
        key_points=[k for k in brief.key_points if keeps(k.claim_ids)],
        caveats=[c for c in brief.caveats if keeps(c.claim_ids)],
        sources=[s for s in brief.sources if s.id in cited_sources],
        angle_question=brief.angle_question,
        angle_source=brief.angle_source,
        answer=answer,
        # A deleted answer is no longer a checked one.
        answer_is_checked=brief.answer_is_checked and answer is not None,
    )


def _reused_results(
    brief: Brief, already_judged: Mapping[str, FactResult]
) -> dict[str, FactResult]:
    """The earlier results that still apply, by fact id, each with the fact as the brief has it now.

    Matched by id, never by text: since it was judged a fact may have gained quotes in a merge, or
    "According to X," in front, and its verdicts stand."""
    return {
        claim.id: replace(already_judged[claim.id], claim=claim)
        for claim in brief.claims
        if claim.id in already_judged
    }


def _judge_all(
    brief: Brief,
    *,
    topic: str,
    pages: Mapping[str, str],
    judges: GateJudges,
    max_parallel: int,
    already_judged: Mapping[str, FactResult],
) -> tuple[list[FactResult], str | None]:
    """Every fact's result in brief order (those reached, on an outage), and the outage if any."""
    stop = threading.Event()
    results = _reused_results(brief, already_judged)
    first_error: str | None = None
    with ThreadPoolExecutor(max_workers=max_parallel, thread_name_prefix="simone-gate") as pool:
        futures: list[Future[FactRun | None]] = [
            # One context copy per task: the cost meter and the trace carry into the thread.
            pool.submit(
                copy_context().run,
                _judge_one,
                claim,
                brief=brief,
                topic=topic,
                pages=pages,
                judges=judges,
                stop=stop,
            )
            for claim in brief.claims
            if claim.id not in results
        ]
        try:
            for future in as_completed(futures):
                if future.cancelled():
                    continue
                run = future.result()
                if run is None:
                    continue
                results[run.result.claim.id] = run.result
                if run.error_detail is not None and first_error is None:
                    first_error = run.error_detail
                    for queued in futures:
                        queued.cancel()  # running checks finish; queued ones are dropped
        except BaseException:
            stop.set()
            for queued in futures:
                queued.cancel()
            raise
    facts = [results[c.id] for c in brief.claims if c.id in results]
    return facts, first_error


def run_gate(
    brief: Brief,
    *,
    topic: str,
    pages: Mapping[str, str],
    judges: GateJudges,
    max_parallel: int = MAX_PARALLEL,
    already_judged: Mapping[str, FactResult] | None = None,
) -> GateResult:
    """Judge every fact of ``brief`` and apply the outcome rules. Never raises for a judge
    failure: that returns ``ending="error"`` with the facts reached so far.

    ``pages`` is the page text Simone read this run, by source id. ``already_judged`` holds the
    results, by fact id, of the facts judged with the main answer; those are not judged again.
    """
    versions = judged_with(judges)
    facts, error = _judge_all(
        brief,
        topic=topic,
        pages=pages,
        judges=judges,
        max_parallel=max_parallel,
        already_judged=already_judged or {},
    )
    removed = {f.claim.id for f in facts if f.outcome == "removed"}
    deleted = deleted_elements(brief, removed)
    if error is not None:
        return GateResult(
            "error", facts, None, deleted, f"fact check could not run: {error}", versions
        )
    kept = sum(1 for f in facts if f.outcome == "kept")
    if kept < MIN_VERIFIED:
        return GateResult("insufficient", facts, None, deleted, None, versions)
    try:
        gated = remove_facts(brief, removed)
    except ValidationError:
        return GateResult("error", facts, None, deleted, INVALID_BRIEF, versions)
    if reference_problems(gated):
        return GateResult("error", facts, None, deleted, INVALID_BRIEF, versions)
    return GateResult("passed", facts, gated, deleted, None, versions)
