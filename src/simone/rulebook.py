"""The rulebook: its version and the criteria the code checks.

Feature 1 defines only the two code-checked criteria; later features add the judge-facing text.
"""

from dataclasses import dataclass
from typing import Literal

RULEBOOK_VERSION = 1

CriterionId = Literal["M1", "M3"]


@dataclass(frozen=True)
class Criterion:
    id: CriterionId
    name: str
    fails_when: str
    checked_by: Literal["code"]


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
        id="M3",
        name="Grounding",
        fails_when="a claim's quote is not found in its source's original page text",
        checked_by="code",
    ),
)


def criterion(criterion_id: CriterionId) -> Criterion:
    for item in CRITERIA:
        if item.id == criterion_id:
            return item
    raise KeyError(criterion_id)


CheckSource = Literal["code"]

# Plain-words names shown to people (API responses). The short ids stay the stable keys.
_CHECK_NAMES: dict[tuple[CriterionId, CheckSource], str] = {
    ("M1", "code"): "Format check",
    ("M3", "code"): "Quote check",
}


def check_name(criterion_id: CriterionId, source: CheckSource) -> str:
    """Readable name of one check, e.g. ``check_name("M3", "code") == "Quote check"``."""
    return _CHECK_NAMES[(criterion_id, source)]
