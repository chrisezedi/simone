"""The rulebook: its version, the criteria the code checks and the reviewer-facing criteria text.

Version 2 adds only the reviewer criteria text (M2 judge side, M3, M4, M5) that the reflector is
given. Simone writes verdicts only for M1 (format). Quote grounding (M2) and truth (M3) are
independent evals run outside Simone (feature 7, owner 2026-11-26); old briefs may still carry
M2 code verdicts.

Version 3 names the answer in M4: a brief that answers a question (ADR 0040) must not overstate
its one-sentence answer either.
"""

from dataclasses import dataclass
from typing import Literal

RULEBOOK_VERSION = 3

CriterionId = Literal["M1", "M2", "M3", "M4", "M5"]


@dataclass(frozen=True)
class Criterion:
    id: CriterionId
    name: str
    fails_when: str
    checked_by: Literal["code", "judge"]


CRITERIA: tuple[Criterion, ...] = (
    Criterion(
        id="M1",
        name="Format",
        fails_when=(
            "the brief breaks a structural invariant: ids are not unique or do not resolve, a "
            "source is uncited, quotes do not match source ids, a claim differs from its "
            "verified claim, a hook claim is not corroborated, or counts are out of range"
        ),
        checked_by="code",
    ),
    Criterion(
        id="M2",
        name="Grounding",
        fails_when="a claim's quote is not found in its source's original page text",
        checked_by="code",
    ),
)


_REVIEWER_CRITERIA: tuple[Criterion, ...] = (
    Criterion(
        id="M2",
        name="Quote supports fact",
        fails_when=(
            "a quote does not support its claim at the same strength: a hedge is added or "
            "dropped, the wording is stronger or weaker, or the claim has a new fact"
        ),
        checked_by="judge",
    ),
    Criterion(
        id="M3",
        name="Accuracy",
        fails_when="a claim is false or a known myth, even if a source said it",
        checked_by="judge",
    ),
    Criterion(
        id="M4",
        name="No overstating",
        fails_when=(
            "a key point, the summary, the angle, the answer or a caveat adds to or overstates "
            "what its cited claims say, including added mechanisms or reasons"
        ),
        checked_by="judge",
    ),
    Criterion(
        id="M5",
        name="Attribution",
        fails_when=(
            "a disputed claim isn't tied to a specific named source that is one of its cited "
            "sources (title, publisher or author) or named in its quote; 'studies show' or "
            "'experts say' fail"
        ),
        checked_by="judge",
    ),
)


def reviewer_criteria() -> tuple[Criterion, ...]:
    """The judged criteria (M2, M3, M4, M5) as shown to the reflector and, later, the judges."""
    return _REVIEWER_CRITERIA


def criterion(criterion_id: CriterionId) -> Criterion:
    for item in CRITERIA:
        if item.id == criterion_id:
            return item
    raise KeyError(criterion_id)


CheckSource = Literal["code", "judge"]

# Plain-words names shown to people (API responses). The short ids stay the stable keys.
_CHECK_NAMES: dict[tuple[CriterionId, CheckSource], str] = {
    ("M1", "code"): "Format check",
    ("M2", "code"): "Quote check",
    ("M2", "judge"): "Quote supports fact",
    ("M3", "judge"): "Accuracy check",
    ("M4", "judge"): "Overstatement check",
    ("M5", "judge"): "Attribution check",
}


def check_name(criterion_id: CriterionId, source: CheckSource) -> str:
    """Readable name of one check, e.g. ``check_name("M2", "code") == "Quote check"``."""
    return _CHECK_NAMES[(criterion_id, source)]
