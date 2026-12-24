"""Pipeline entry points: one brief's run, in order.

1. **Angle.** Plan, then the question the brief answers: the owner's, or Simone's from a quick scan
   (ADR 0040). It is saved on the brief as soon as it is known.
2. **First research** (``find_facts``): targeted searches, pages saved, facts extracted.
3. **Second research**: Simone picks a leading answer from those facts (``pick_leading_answer``),
   only to guide the searches for more (``find_facts``): facts that explain, prove, enrich or
   challenge it, or that answer the question better. They are added to the first research's.
4. **Main answer** (``settle_main_answer``): Simone chooses the one answer the brief is built
   around from the facts of both researches, and the judges check it. If it fails, she chooses
   once more, told why; a second failure ends the run ``insufficient``. Once one passes, the
   question sharpened to fit it is saved (Simone's only) and the answer is locked.
5. **Brief.** One cross-check over both researches' facts, then writing and reviewing
   (``write_and_review``) and the format check (M1).
6. **Judges gate** (API briefs), save, and one ``fact Cn`` step per fact (on a gated brief: per
   judged fact, removed ones included, with the gate's verdicts as scores on the step).

An angle that comes up short (no usable sources, too few facts) ends the run as ``insufficient``,
except on Simone's first angle: then Simone chooses a second angle from the same quick scan and
runs steps 2 to 5 once more (ADR 0042). The owner's own question is never swapped, and there is
never a third angle.

Simone's own stages do not check whether quotes back their facts or whether facts are true. On an
API brief the judges do (M2 and M3), first on the main answer and then in the gate on every other
fact (``agents.research.pipeline.gate``). Experiment briefs skip both (ADR 0011): their answer is
chosen but left unchecked. Each run records its duration and cost.
"""

import logging
import time
from collections.abc import Callable, Mapping, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass
from typing import Literal

from sqlalchemy.exc import InterfaceError, OperationalError

from agents.research.pipeline.angle import (
    AngleQuestion,
    FirstAngle,
    choose_angle,
    first_angle_failure_words,
    is_owner_question_by_mark,
)
from agents.research.pipeline.check_main_answer import (
    MAIN_ANSWER_FAILED,
    MainAnswerCheck,
    MainAnswerCheckError,
)
from agents.research.pipeline.cross_check import CrossCheckResult, cross_check
from agents.research.pipeline.extract import AllSourcesFailedError
from agents.research.pipeline.find_facts import (
    MIN_CLAIMS,
    SECOND_ANGLE_TARGET_QUERIES_STAGE,
    TARGET_QUERIES_STAGE,
    FoundFacts,
    ResearchShortfall,
    add_facts_for_leading_answer,
    dropped_sources_note,
    find_facts_for_question,
    leave_out_facts,
    sources_output,
)
from agents.research.pipeline.gate import NOT_ENOUGH, FactResult, GateResult, judged_with, run_gate
from agents.research.pipeline.pick_leading_answer import pick_leading_answer
from agents.research.pipeline.plan import PlanAngleOutput, plan_angle
from agents.research.pipeline.run_context import (
    PipelineDeps,
    RunContext,
    fetch_run_prompts,
    prompt_metadata,
)
from agents.research.pipeline.schemas import Brief, Claim, GatedBrief
from agents.research.pipeline.search_stage import (
    SourceDoc,
    run_search,
)
from agents.research.pipeline.settle_main_answer import SettledMainAnswer, settle_main_answer
from agents.research.pipeline.steps import step_for_stage
from agents.research.pipeline.synthesize import SynthesisError
from agents.research.pipeline.validate import ValidationResult, validate_brief
from agents.research.pipeline.verdict_rows import (
    format_verdict_row,
    judgement_to_save_for_failed_main_answer,
    judgement_to_save_from_gate,
)
from agents.research.pipeline.write_and_review import reflection_scores, write_and_review_brief
from agents.research.rulebook import RULEBOOK_VERSION, check_name
from agents.research.search.exa_search import SearchError
from core.config import PINS
from core.costs import add_cost, metered
from core.db.briefs_repo import (
    Judged,
    Origin,
    TopicType,
    VerdictRow,
    complete_brief,
    finish_brief,
    get_brief,
    set_angle,
    set_current_step,
    set_langfuse_trace_id,
    set_second_angle,
    set_topic_type,
)
from core.db.connection import SessionFactory
from core.llm.errors import LLMCallError
from core.prompt_store import (
    PromptUnavailableError,
)
from core.tracing import (
    GuardedTracer,
    JsonValue,
    RunSpan,
    Score,
    Span,
    StageKind,
    StepScore,
    Tracer,
)

logger = logging.getLogger(__name__)

# The run's ``insufficient`` detail when there was nothing to choose an angle from.
# ``core.api.card`` turns it into the card's words.
SCAN_NO_USABLE_SOURCES = "quick scan: no usable sources"
FACT_STEP_PREFIX = "fact "  # scripts/grades and the evals find fact steps by this name
CORROBORATED_SCORE = "Corroborated claims"
CONTRADICTIONS_SCORE = "Contradictions"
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
    verdicts: Sequence[VerdictRow] = (),
) -> bool:
    """End the run without a brief. ``judged`` is what the judges decided, when they decided the
    run's ending; ``verdicts`` are rows to keep when they did not."""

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
                verdicts=verdicts,
            )

    return _save_with_one_retry(deps, brief_id, save)


@dataclass(frozen=True)
class _Outcome:
    """What the run reports as the trace's output; ``error`` marks the root observation."""

    output: JsonValue
    error: str | None = None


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


def _report_scores(tracer: Tracer, trace_id: str | None, scores: list[Score]) -> None:
    """Best effort, after the commit: whatever goes wrong here never touches the brief."""
    if trace_id is None or not scores:
        return
    try:
        tracer.send_scores(trace_id, scores)
    except Exception:
        logger.warning("could not send scores for trace %s", trace_id, exc_info=True)


def _save_angle(
    deps: PipelineDeps, brief_id: str, question: AngleQuestion, *, attempt: int = 1
) -> bool:
    """Save the question on the brief as soon as it is known, so the board shows it; ``False``
    when the brief is no longer running. A second angle is first saved by ``_try_second_angle``,
    with the first one; ``attempt`` is 2 only when that second question is then sharpened."""
    with deps.sessions() as session:
        return set_angle(session, brief_id, question.text, question.source, attempt=attempt)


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
    ctx: RunContext, planned: PlanAngleOutput, *, question_mark_shortcut: bool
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
        s.set_output(sources_output(scan))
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
        metadata=prompt_metadata(ctx.prompts.choose_angle),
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
class _ResearchedBrief:
    """An angle whose research produced a brief, checked for format (M1) but not yet judged."""

    brief: Brief
    validation: ValidationResult
    sources: list[SourceDoc]  # the pages both researches read, for the judges
    settled_answer: SettledMainAnswer  # with its verdicts, for the gate and the save
    scores: list[Score]  # cross-check and reflection scores, reported after the save


def _research_one_angle(
    question: AngleQuestion, ctx: RunContext, *, attempt: int
) -> _ResearchedBrief | ResearchShortfall | _Outcome:
    """Everything from a question to a brief ready for the gate: the first research, the second
    one guided by a leading answer, the main answer from the facts of both, then cross-checking,
    writing and the format check. ``attempt`` is 2 for Simone's second angle.

    Returns the run's outcome when it ends here: the main answer failed its check, or the brief
    is no longer running.
    """
    first_research = find_facts_for_question(
        question,
        ctx,
        target_queries_stage=(
            TARGET_QUERIES_STAGE if attempt == 1 else SECOND_ANGLE_TARGET_QUERIES_STAGE
        ),
    )
    if isinstance(first_research, ResearchShortfall):
        return first_research
    leading_answer_sentence = pick_leading_answer(question, first_research, ctx)
    found = add_facts_for_leading_answer(question, leading_answer_sentence, first_research, ctx)
    settled_answer = settle_main_answer(question, found, ctx)
    if settled_answer.check is not None and not settled_answer.check.passed:
        return _end_with_failed_main_answer(ctx, settled_answer, settled_answer.check)
    if not _save_sharpened_question(ctx, question, settled_answer, attempt):
        return STOPPED
    # The check may have shown facts to be false, or dropped some from the answer: the writer must
    # not get them.
    offered = leave_out_facts(found, settled_answer.fact_ids_to_leave_out)
    return _write_brief(ctx, settled_answer, offered)


def _end_with_failed_main_answer(
    ctx: RunContext, settled_answer: SettledMainAnswer, check: MainAnswerCheck
) -> _Outcome:
    """Neither of the two tries passed: nothing more is spent. The failed answer's rows are saved so
    the owner can see why, and the question stays as it was before sharpening."""
    judge_versions = judged_with(ctx.judges) if ctx.judges is not None else {}
    judged = judgement_to_save_for_failed_main_answer(
        settled_answer.main_answer, check, judge_versions
    )
    logger.info("run %s: the main answer failed its check: %s", ctx.brief_id, check.problems)
    _finish(ctx.deps, ctx.brief_id, "insufficient", MAIN_ANSWER_FAILED, judged)
    return _status_output("insufficient", MAIN_ANSWER_FAILED)


def _save_sharpened_question(
    ctx: RunContext, asked: AngleQuestion, settled_answer: SettledMainAnswer, attempt: int
) -> bool:
    """Save Simone's question as sharpened to fit the checked answer; ``False`` when the brief is
    no longer running. Nothing is saved when the question did not change: the owner's never does,
    nor does an experiment's, whose answer is unchecked."""
    sharpened = settled_answer.main_answer.question
    if sharpened == asked:
        return True
    return _save_angle(ctx.deps, ctx.brief_id, sharpened, attempt=attempt)


def _write_brief(
    ctx: RunContext, settled_answer: SettledMainAnswer, found: FoundFacts
) -> _ResearchedBrief | ResearchShortfall:
    """Cross-check the facts of both researches together, then write, review and format-check the
    brief."""
    question = settled_answer.main_answer.question
    cross = _cross_check_facts(found, ctx, protected_ids=settled_answer.main_answer.claim_ids)
    cross_scores = [] if ctx.trace_id is None else _cross_check_scores(ctx.trace_id, cross)
    if len(cross.claims) < MIN_CLAIMS:
        detail = f"{len(cross.claims)} claims after cross-check (needs {MIN_CLAIMS})"
        detail += dropped_sources_note(found.dropped)
        return ResearchShortfall(
            question, "too_few_facts", detail, cross_scores, settled_answer.verdict_rows
        )
    locked_answer = settled_answer.locked(cross.merged_into)
    reviewed = write_and_review_brief(question, locked_answer, ctx, cross, found.sources)
    reviewed_scores = (
        []
        if ctx.trace_id is None
        else reflection_scores(
            ctx.trace_id, reviewed.review_count, reviewed.best_draft, reviewed.draft_count
        )
    )
    return _ResearchedBrief(
        brief=reviewed.best_draft.brief,
        validation=_check_format(reviewed.best_draft.brief, cross, ctx),
        sources=found.sources,
        settled_answer=settled_answer,
        scores=[*cross_scores, *reviewed_scores],
    )


def _cross_check_facts(
    found: FoundFacts, ctx: RunContext, *, protected_ids: Sequence[str]
) -> CrossCheckResult:
    """``protected_ids`` are the main answer's facts: a merge keeps their id and their words."""
    with ctx.run.stage(
        "cross-check-claims",
        "chain",
        input={
            "claim_ids": [fact.id for fact in found.facts],
            "source_ids": [source.id for source in found.sources],
        },
        metadata=prompt_metadata(ctx.prompts.cross_check),
    ) as s:
        cross = cross_check(
            found.facts,
            found.sources,
            ctx.topic,
            ctx.deps.llm,
            prompt=ctx.prompts.cross_check,
            protected_ids=protected_ids,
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
    return cross


def _check_format(brief: Brief, cross: CrossCheckResult, ctx: RunContext) -> ValidationResult:
    """The format check (M1) on the draft the brief is made from."""
    with ctx.run.stage(
        "validate-brief", "guardrail", input={"claim_ids": [c.id for c in brief.claims]}
    ) as s:
        validation = validate_brief(brief, merged=cross.claims, origin_of=cross.origin_of)
        s.set_output({"m1_passed": validation.m1_passed, "problems": validation.problems})
    return validation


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
    prompts = fetch_run_prompts(deps, origin)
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
        metadata=prompt_metadata(prompts.plan_angle),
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
    ctx = RunContext(
        brief_id=brief_id,
        topic=topic,
        deps=deps,
        run=run,
        trace_id=trace_id,
        prompts=prompts,
        started_at=started_at,
        topic_type=planned.topic_type,
        judges=None if prompts.judge is None else deps.gate(prompts.judge),
    )
    settled = _settle_angle_question(ctx, planned, question_mark_shortcut=question_mark_shortcut)
    if isinstance(settled, _Outcome):
        return settled
    researched = _research_one_angle(settled.question, ctx, attempt=1)
    # Only Simone's own first angle gets a second try; the owner's question is never swapped.
    # Whatever the second angle returns ends the loop: at most one retry.
    if isinstance(researched, ResearchShortfall) and settled.question.source == "simone":
        researched = _try_second_angle(ctx, settled, researched)
    if isinstance(researched, _Outcome):
        return researched
    if isinstance(researched, ResearchShortfall):
        if _finish(
            deps,
            brief_id,
            "insufficient",
            researched.error_detail,
            verdicts=researched.verdicts,
        ):
            _report_scores(tracer, trace_id, researched.scores)
        return _status_output("insufficient", researched.error_detail)
    return _judge_and_save(ctx, tracer, researched)


def _try_second_angle(
    ctx: RunContext, first: _SettledAngle, shortfall: ResearchShortfall
) -> _ResearchedBrief | ResearchShortfall | _Outcome:
    """Simone's first angle came up short: choose a second question from the same quick scan,
    told the first question and why it didn't work, save it (the card goes back to step 2), and
    research it. Returns the second angle's result, or ``STOPPED`` when the brief is
    no longer running. Errors are not shortfalls and never get here: a retry would not fix them.
    """
    first_angle = FirstAngle(
        question=shortfall.question.text, failure=first_angle_failure_words(shortfall.kind)
    )
    with ctx.run.stage(
        "choose-second-angle",
        "chain",
        input={
            "topic": ctx.topic,
            "today": ctx.today.isoformat(),
            "first_angle": {"question": first_angle.question, "failure": first_angle.failure},
        },
        metadata=prompt_metadata(ctx.prompts.choose_angle),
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
    return _research_one_angle(
        AngleQuestion(text=chosen, source="simone"),
        ctx,
        attempt=2,
    )


def _judge_and_save(ctx: RunContext, tracer: Tracer, researched: _ResearchedBrief) -> _Outcome:
    """Run the judges gate on an API brief that passed the format check, then save the brief.
    An experiment brief, or one that failed M1, is saved as it is (passed = M1 only, facts not
    judged)."""
    run, deps, brief_id, topic, trace_id = ctx.run, ctx.deps, ctx.brief_id, ctx.topic, ctx.trace_id
    brief = researched.brief
    passed = researched.validation.m1_passed
    rows = [format_verdict_row(researched.validation)]
    main_answer_rows = researched.settled_answer.verdict_rows
    end_scores: list[Score] = (
        [] if trace_id is None else [*_check_scores(trace_id, rows), *researched.scores]
    )
    already_judged = researched.settled_answer.judged_facts
    final: Brief | GatedBrief = brief
    judged: Judged | None = None
    gated: GateResult | None = None
    if ctx.judges is None or not passed:
        rows = [*rows, *main_answer_rows]  # no gate, so nothing else saves them
    else:
        with run.stage(
            "judge-facts",
            "guardrail",
            input={"claim_ids": [c.id for c in brief.claims]},
            metadata=prompt_metadata(ctx.judges.prompt),
        ) as s:
            gate = run_gate(
                brief,
                topic=topic,
                pages={src.id: src.text for src in researched.sources},
                judges=ctx.judges,
                already_judged=already_judged,
            )
            s.set_output(_gate_output(gate))
            s.set_metadata({"judged_with_main_answer": list(already_judged)})
            if gate.ending == "error":
                s.mark_error(gate.error_detail or GATE_ERROR)
        judged = judgement_to_save_from_gate(gate, main_answer_rows)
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
    except MainAnswerCheckError as error:
        # A judge was down, which says nothing about the answer: an error, like a gate outage.
        detail = error.error_detail()
        logger.error("main answer check failed for run %s: %s", brief_id, detail)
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
