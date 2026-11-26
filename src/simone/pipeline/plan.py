"""Stage 1, Plan: classify the topic and write 4-6 diverse search queries."""

from datetime import date
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from simone.pipeline.llm_protocol import StructuredLLM
from simone.pipeline.prompt_store import FetchedPrompt

MAX_QUERY_CHARS = 200


class PlanOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    topic_type: Literal["evergreen", "current"]
    topic_type_confidence: Literal["high", "low"]
    # minItems/maxItems are strict-mode compatible; string length and uniqueness are not,
    # so the validator below enforces them (the LLM client's validation applies it).
    queries: list[str] = Field(min_length=4, max_length=6)

    @field_validator("queries")
    @classmethod
    def _check_queries(cls, queries: list[str]) -> list[str]:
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


def plan(topic: str, llm: StructuredLLM, *, today: date, prompt: FetchedPrompt) -> PlanOutput:
    """Classify the topic and write the queries, with ``prompt`` (``simone/plan`` in Langfuse)."""
    return llm.structured(
        "plan",
        system=prompt.text,
        user=f"<topic>{topic}</topic>\n<today>{today.isoformat()}</today>",
        schema=PlanOutput,
    )
