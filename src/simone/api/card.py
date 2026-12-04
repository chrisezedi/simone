"""The board card of a brief: its column, state, current step, reason and fact count.

The backend decides every state; the board only displays it (docs/specs frontend requirements,
"Card values decided by the backend"). ``error_detail`` is developer text, so the reason is
translated into plain words and never shown raw.
"""

import re
from typing import Literal

from pydantic import BaseModel

from simone.db.briefs_repo import INTERRUPTED, BriefSummary
from simone.pipeline.gate import NOT_ENOUGH
from simone.pipeline.run import GATE_ERROR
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

RETIRED_PREFIX = "Retired: "  # written for the owner to read, so shown as it is
NO_USABLE_SOURCES = "no usable sources"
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


def card_reason(error_detail: str | None) -> str:
    """The plain-words reason for an ``error_detail`` (never the raw text)."""
    if error_detail is None:
        return WENT_WRONG
    if error_detail.startswith(RETIRED_PREFIX):
        return error_detail
    if error_detail == NO_USABLE_SOURCES:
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


def _reason(summary: BriefSummary, state: CardState) -> str | None:
    if state in ("running", "ready", "writing_script", "script_ready"):
        return None
    if state == "script_failed":
        return summary.script_failure_reason or WENT_WRONG  # already plain words
    if summary.status == "complete" and summary.error_detail is None:
        return FAILED_FORMAT  # complete and not passed, with no other reason written
    return card_reason(summary.error_detail)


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
    )
