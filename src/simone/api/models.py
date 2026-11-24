"""Request and response bodies for the API; they match the contracts exactly."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, field_validator

from simone.db.briefs_repo import Status, TopicType, VerdictRow
from simone.pipeline.schemas import Brief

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
    criterion: Literal["M1", "M3"]
    source: Literal["code"]
    claim_id: str | None
    verdict: Literal["pass", "fail"]
    reason: str | None

    @classmethod
    def from_row(cls, row: VerdictRow) -> "VerdictOut":
        return cls(
            criterion=row.criterion,
            source=row.source,
            claim_id=row.claim_id,
            verdict=row.verdict,
            reason=row.reason,
        )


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
    brief: Brief | None
    verdicts: list[VerdictOut]


class BriefListOut(BaseModel):
    items: list[BriefSummaryOut]
    next_cursor: str | None


class ErrorOut(BaseModel):
    error: str
