"""The brief document (``briefs.brief`` jsonb, schema v1), as validated Pydantic models."""

from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

SCHEMA_VERSION = 1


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
