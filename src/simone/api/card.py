"""The board card of a brief: its column, state, current step, reason, fact count and the
question the brief answers.

The backend decides every state; the board only displays it (docs/specs frontend requirements,
"Card values decided by the backend"). ``error_detail`` is developer text, so the reason is
translated into plain words and never shown raw. A brief that came up short names its question
(angle first): the wording is built here from the ``angle_question`` column, never stored.
"""

import re
from typing import Literal

from pydantic import BaseModel

from simone.db.briefs_repo import INTERRUPTED, BriefSummary
from simone.pipeline.gate import NOT_ENOUGH
from simone.pipeline.run import GATE_ERROR, NO_USABLE_SOURCES, SCAN_NO_USABLE_SOURCES
from simone.pipeline.schemas import AngleSource
from simone.pipeline.steps import TOTAL_STEPS, step_for_key

CardColumn = Literal["researching", "brief_ready", "script_ready"]
CardState = Literal[
    "running",
    "failed_checks",
    "couldnt_finish",
    "ready",  # a passed brief with no script yet
    "writing_script",
    "script_failed",
    "script_ready",
]
# The states of a card whose brief passed: the brief stays readable in all of them.
PASSED_BRIEF_STATES: frozenset[CardState] = frozenset(
    {"ready", "writing_script", "script_failed", "script_ready"}
)

NOT_ENOUGH_SOURCES = "Not enough usable sources found"
NOT_ENOUGH_FACTS = "Not enough facts found"
FACTS_FAILED = "Too many facts failed fact-checking"
FACT_CHECK_UNAVAILABLE = "Fact-checking was unavailable"
SHOWN_INTERRUPTED = "Interrupted"
FAILED_FORMAT = "Failed the format check"
WENT_WRONG = "Something went wrong"

# A shortfall on a brief that answers a question names the question (or, when the quick scan
# found nothing to choose a question from, the topic).
NOT_ENOUGH_SOURCES_FOR = "Not enough usable sources for: "
NOT_ENOUGH_FACTS_TO_ANSWER = "Not enough facts to answer: "

RETIRED_PREFIX = "Retired: "  # written for the owner to read, so shown as it is
# "<n> claims extracted (needs 8)" / "<n> claims after cross-check (needs 8)", maybe followed by
# "; N sources failed: ...".
_TOO_FEW_CLAIMS = re.compile(r"\d+ claims (extracted|after cross-check) \(needs \d+\)")


class CardStep(BaseModel):
    number: int
    total: int
    label: str


class CardOut(BaseModel):
    column: CardColumn
    state: CardState
    step: CardStep | None  # only while running, once the first step has started
    reason: str | None  # plain words; None on a running or ready card
    fact_count: int | None  # facts in the stored brief; None when there is none
    # The question the brief answers, once known; None on old briefs.
    angle_question: str | None
    angle_source: AngleSource | None  # "owner": "Your question"; "simone": "Simone's angle"
    angle_attempt: int | None  # 2: Simone's second angle, "Simone's angle (2nd try)"
    # After a second angle: the first question and why it didn't work, in plain words (stored
    # by the run, never worked out here). None otherwise.
    first_angle_question: str | None
    first_angle_failure: str | None


def card_state(summary: BriefSummary) -> CardState:
    if summary.status == "running":
        return "running"
    if summary.status == "complete":
        return _passed_brief_state(summary) if summary.passed else "failed_checks"
    if summary.status == "insufficient":
        # Judged: the judges removed too many facts. Not judged: not enough material found.
        return "failed_checks" if summary.judged_with is not None else "couldnt_finish"
    return "couldnt_finish"  # error, even when judged: a judge outage is not a failed check


def _passed_brief_state(summary: BriefSummary) -> CardState:
    """A passed brief's card follows its script (ADR 0033)."""
    if summary.script_status == "writing":
        return "writing_script"
    if summary.script_status == "failed":
        return "script_failed"
    if summary.script_status == "ready":
        return "script_ready"
    return "ready"


def _column(state: CardState) -> CardColumn:
    if state == "script_ready":
        return "script_ready"
    if state in PASSED_BRIEF_STATES:
        return "brief_ready"
    return "researching"


def card_reason(
    error_detail: str | None, *, angle_question: str | None = None, topic: str | None = None
) -> str:
    """The plain-words reason for an ``error_detail`` (never the raw text). A brief short of
    sources or facts names its ``angle_question``; a quick scan that found no usable pages
    names the ``topic``. Every other reason is the same with or without a question."""
    if error_detail == SCAN_NO_USABLE_SOURCES and topic is not None:
        return f"{NOT_ENOUGH_SOURCES_FOR}{topic}"
    reason = _plain_reason(error_detail)
    if angle_question is not None and reason == NOT_ENOUGH_SOURCES:
        return f"{NOT_ENOUGH_SOURCES_FOR}{angle_question}"
    if angle_question is not None and reason == NOT_ENOUGH_FACTS:
        return f"{NOT_ENOUGH_FACTS_TO_ANSWER}{angle_question}"
    return reason


def _plain_reason(error_detail: str | None) -> str:
    if error_detail is None:
        return WENT_WRONG
    if error_detail.startswith(RETIRED_PREFIX):
        return error_detail
    if error_detail == SCAN_NO_USABLE_SOURCES or _is_no_usable_sources(error_detail):
        return NOT_ENOUGH_SOURCES
    if _TOO_FEW_CLAIMS.match(error_detail):
        return NOT_ENOUGH_FACTS
    if error_detail == NOT_ENOUGH:
        return FACTS_FAILED
    if error_detail.startswith(GATE_ERROR):  # bare, or "fact check could not run: ..."
        return FACT_CHECK_UNAVAILABLE
    if error_detail == INTERRUPTED:
        return SHOWN_INTERRUPTED
    # ORIGIN_UNREADABLE, INVALID_BRIEF, service errors (openrouter:, exa:, internal:) and
    # anything else.
    return WENT_WRONG


def _is_no_usable_sources(error_detail: str) -> bool:
    """``no usable sources``, bare or followed by why every page failed (``; N sources failed:
    ...``)."""
    return error_detail == NO_USABLE_SOURCES or error_detail.startswith(f"{NO_USABLE_SOURCES};")


def _reason(summary: BriefSummary, state: CardState) -> str | None:
    if state in ("running", "ready", "writing_script", "script_ready"):
        return None
    if state == "script_failed":
        return summary.script_failure_reason or WENT_WRONG  # already plain words
    if summary.status == "complete" and summary.error_detail is None:
        return FAILED_FORMAT  # complete and not passed, with no other reason written
    return card_reason(
        summary.error_detail, angle_question=summary.angle_question, topic=summary.topic
    )


def _step(summary: BriefSummary, state: CardState) -> CardStep | None:
    step = step_for_key(summary.current_step) if state == "running" else None
    if step is None:
        return None
    return CardStep(number=step.number, total=TOTAL_STEPS, label=step.label)


def card_for(summary: BriefSummary) -> CardOut:
    state = card_state(summary)
    return CardOut(
        column=_column(state),
        state=state,
        step=_step(summary, state),
        reason=_reason(summary, state),
        fact_count=summary.fact_count,
        angle_question=summary.angle_question,
        angle_source=summary.angle_source,
        angle_attempt=summary.angle_attempt,
        first_angle_question=summary.first_angle_question,
        first_angle_failure=summary.first_angle_failure,
    )
