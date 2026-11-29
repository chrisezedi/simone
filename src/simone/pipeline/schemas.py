"""The brief document (``briefs.brief`` jsonb), as validated Pydantic models.

Schema v1 (``Brief``) is the writer's output and what the format check (M1) reads. Schema v2
(``GatedBrief``) is what the judges gate stores for an API brief: code may have deleted the
summary, the angle or key points that cited a removed fact. Every v1 document is also a valid v2
document, so readers parse both as ``GatedBrief``.
"""

from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

SCHEMA_VERSION = 1
GATED_SCHEMA_VERSION = 2


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Cited(_Model):
    text: str
    claim_ids: list[str] = Field(min_length=1)


class Quote(_Model):
    source_id: str
    text: str


class Claim(_Model):
    id: str
    text: str
    quotes: list[Quote] = Field(min_length=1)
    source_ids: list[str] = Field(min_length=1)
    support: Literal["corroborated", "single_source"]
    disputed: bool
    hook_potential: bool


class KeyPoint(_Model):
    id: str
    text: str
    claim_ids: list[str] = Field(min_length=1)


class Source(_Model):
    id: str
    title: str
    url: str
    publisher: str
    author: str | None = None
    published_date: date | None = None


class Brief(_Model):
    topic: str
    topic_type: Literal["evergreen", "current"]
    researched_at: datetime
    summary: Cited
    angle: Cited
    claims: list[Claim] = Field(min_length=8, max_length=15)
    key_points: list[KeyPoint] = Field(min_length=5, max_length=8)
    caveats: list[Cited]
    sources: list[Source] = Field(min_length=1)


class GatedBrief(_Model):
    """Schema v2: ``Brief`` after the gate removed failed facts and what cited them."""

    topic: str
    topic_type: Literal["evergreen", "current"]
    researched_at: datetime
    summary: Cited | None
    angle: Cited | None
    claims: list[Claim] = Field(min_length=8, max_length=15)
    key_points: list[KeyPoint] = Field(max_length=8)
    caveats: list[Cited]
    sources: list[Source] = Field(min_length=1)
