"""Stage 1, Plan: classify the topic and decide how to research it.

``plan_angle`` (``simone/plan_angle``) is what the run uses (angle first, ADR 0040): it
classifies the topic, says whether the topic is already a question, and, when it isn't, writes
2 broad searches for the quick scan Simone picks her angle from. It never writes the question:
an owner's question is the topic itself, copied by code.

``plan`` (``simone/plan``, 4-6 diverse searches) is the plan before angle first. Its prompt stays
in Langfuse for old code; only the live tests still call it.
"""

from datetime import date
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from simone.pipeline.llm_protocol import StructuredLLM
from simone.pipeline.prompt_store import FetchedPrompt

MAX_QUERY_CHARS = 200
SCAN_QUERY_COUNT = 2


def check_search_queries(queries: list[str]) -> list[str]:
    """The rules every list of search queries a model writes follows: none empty, none longer
    than ``MAX_QUERY_CHARS``, no two the same (ignoring case and spacing).

    Strict mode can't express string length or uniqueness, so the models below run this as a
    validator (the LLM client's validation applies it)."""
    seen: set[str] = set()
    for query in queries:
        normalized = " ".join(query.split()).casefold()
        if not normalized:
            raise ValueError("query must not be empty")
        if len(query) > MAX_QUERY_CHARS:
            raise ValueError(f"query longer than {MAX_QUERY_CHARS} characters")
        if normalized in seen:
            raise ValueError("duplicate query")
        seen.add(normalized)
    return queries


class PlanOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    topic_type: Literal["evergreen", "current"]
    topic_type_confidence: Literal["high", "low"]
    # minItems/maxItems are strict-mode compatible; string length and uniqueness are not,
    # so the validator below enforces them (the LLM client's validation applies it).
    queries: list[str] = Field(min_length=4, max_length=6)

    _check_queries = field_validator("queries")(check_search_queries)


class PlanAngleOutput(BaseModel):
    """The angle-first plan. ``scan_queries`` has exactly 2 searches when the topic is not a
    question and none when it is."""

    model_config = ConfigDict(extra="forbid")

    topic_type: Literal["evergreen", "current"]
    topic_type_confidence: Literal["high", "low"]
    is_question: bool
    scan_queries: list[str] = Field(max_length=SCAN_QUERY_COUNT)

    _check_scan_queries = field_validator("scan_queries")(check_search_queries)

    @model_validator(mode="after")
    def _scan_only_when_not_a_question(self) -> Self:
        expected = 0 if self.is_question else SCAN_QUERY_COUNT
        if len(self.scan_queries) != expected:
            raise ValueError(
                f"scan_queries must have {expected} queries when is_question is "
                f"{str(self.is_question).lower()}"
            )
        return self


def _plan_user_message(topic: str, today: date) -> str:
    return f"<topic>{topic}</topic>\n<today>{today.isoformat()}</today>"


def plan(topic: str, llm: StructuredLLM, *, today: date, prompt: FetchedPrompt) -> PlanOutput:
    """Classify the topic and write the queries, with ``prompt`` (``simone/plan`` in Langfuse)."""
    return llm.structured(
        "plan", system=prompt.text, user=_plan_user_message(topic, today), schema=PlanOutput
    )


def plan_angle(
    topic: str, llm: StructuredLLM, *, today: date, prompt: FetchedPrompt
) -> PlanAngleOutput:
    """Classify the topic, say whether it is a question, and write the quick scan's searches
    when it isn't, with ``prompt`` (``simone/plan_angle``). It runs on the plan step's model."""
    return llm.structured(
        "plan", system=prompt.text, user=_plan_user_message(topic, today), schema=PlanAngleOutput
    )
