"""Request and response bodies for the API; they match the contracts exactly."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, JsonValue, field_validator

from simone.db.briefs_repo import Status, TopicType, VerdictRow
from simone.pipeline.schemas import GatedBrief
from simone.rulebook import check_name

TOPIC_MIN = 1
TOPIC_MAX = 200
TOPIC_ERROR = "topic must be 1\u2013200 characters"


class CreateBriefRequest(BaseModel):
    topic: str
    force: bool = False  # accepted, no effect until feature 8

    @field_validator("topic")
    @classmethod
    def _trim_and_check(cls, value: str) -> str:
        trimmed = value.strip()
        if not TOPIC_MIN <= len(trimmed) <= TOPIC_MAX:
            raise ValueError(TOPIC_ERROR)
        return trimmed


class CreateBriefResponse(BaseModel):
    id: str
    status: Literal["running"]


class VerdictOut(BaseModel):
    criterion: Literal["M1", "M2", "M3"]
    check_name: str  # plain words, e.g. "Quote check"
    source: Literal["code", "judge"]
    claim_id: str | None
    fact: str | None  # the claim's text, so a person needn't look up the id
    verdict: Literal["pass", "fail", "unsure"] | None  # None on a judge row: refused or cut off
    reason: str | None

    @classmethod
    def from_row(cls, row: VerdictRow, brief: GatedBrief | None) -> "VerdictOut":
        return cls(
            criterion=row.criterion,
            check_name=check_name(row.criterion, row.source),
            source=row.source,
            claim_id=row.claim_id,
            fact=_snapshot_text(row.fact) or _fact_text(brief, row.claim_id),
            verdict=row.verdict,
            reason=row.reason,
        )


def _snapshot_text(snapshot: JsonValue | None) -> str | None:
    """A judge row's fact text, from the snapshot taken when it was judged (so a removed fact
    keeps its text)."""
    if not isinstance(snapshot, dict):
        return None
    text = snapshot.get("text")
    return text if isinstance(text, str) else None


def _fact_text(brief: GatedBrief | None, claim_id: str | None) -> str | None:
    if brief is None or claim_id is None:
        return None
    return next((claim.text for claim in brief.claims if claim.id == claim_id), None)


class BriefSummaryOut(BaseModel):
    id: str
    topic: str
    topic_type: TopicType | None
    status: Status
    passed: bool | None
    error_detail: str | None
    schema_version: int
    rulebook_version: int | None
    created_at: datetime
    updated_at: datetime


class BriefOut(BriefSummaryOut):
    brief: GatedBrief | None  # schema v2; every v1 document is a valid v2 one
    verdicts: list[VerdictOut]


class BriefListOut(BaseModel):
    items: list[BriefSummaryOut]
    next_cursor: str | None


class ErrorOut(BaseModel):
    error: str
