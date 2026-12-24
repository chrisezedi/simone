"""The brief document (``briefs.brief`` jsonb), as validated Pydantic models.

Schema v1 (``Brief``) is the writer's output and what the format check (M1) reads. Schema v2
(``GatedBrief``) is what the judges gate stores for an API brief: code may have deleted the
summary, the angle or key points that cited a removed fact. Every v1 document is also a valid v2
document, so readers parse both as ``GatedBrief``.

Schemas v3 (ungated) and v4 (gated) are the same two models for a brief researched to answer one
question (ADR 0040): it carries the question, who asked it and Simone's one-sentence answer, and
no angle. The new fields are optional, so every v1 and v2 document still reads; the stored
version keeps saying whether the brief was gated.
"""

from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

SCHEMA_VERSION = 1
GATED_SCHEMA_VERSION = 2
QUESTION_SCHEMA_VERSION = 3  # an ungated brief that answers a question
GATED_QUESTION_SCHEMA_VERSION = 4  # a gated brief that answers a question

# Who asked the brief's question: the owner (the topic itself was a question) or Simone (she
# picked an angle from a quick scan).
AngleSource = Literal["owner", "simone"]


# What a fact does for the brief's main answer: says how or why it is true, is evidence for it,
# makes it vivid, or shows where it is wrong or limited.
FactJob = Literal["explains", "proves", "enriches", "challenges"]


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
    job: FactJob | None = None  # only a brief built around a main answer gives its facts jobs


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
    angle: Cited | None  # old briefs have one; a brief that answers a question has none
    claims: list[Claim] = Field(min_length=8, max_length=15)
    key_points: list[KeyPoint] = Field(min_length=5, max_length=8)
    caveats: list[Cited]
    sources: list[Source] = Field(min_length=1)
    # Schema v3: the question the brief was researched to answer, and its answer.
    angle_question: str | None = None
    angle_source: AngleSource | None = None
    answer: Cited | None = None  # one plain sentence citing its facts
    # True when ``answer`` is the main answer the judges checked. An old brief, and one made for
    # an experiment (which skips the judges), keeps False: its answer is never sent on.
    answer_is_checked: bool = False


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
    # Schema v4: as in ``Brief``; the gate deletes an answer that cited a removed fact.
    angle_question: str | None = None
    angle_source: AngleSource | None = None
    answer: Cited | None = None
    answer_is_checked: bool = False
