"""Target queries: 4 to 6 web searches aimed at the angle question (``simone/target_queries``).

They look for the answer, the evidence behind it, and the facts that complicate or limit it,
using today's date for any time cue. They follow the same query rules as the plan's searches.
"""

from datetime import date

from pydantic import BaseModel, ConfigDict, Field, field_validator

from simone.pipeline.llm_protocol import StructuredLLM
from simone.pipeline.plan import check_search_queries
from simone.pipeline.prompt_store import FetchedPrompt
from simone.pipeline.untrusted import question_block


class TargetQueriesOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # minItems/maxItems are strict-mode compatible; the validator enforces the rest.
    queries: list[str] = Field(min_length=4, max_length=6)

    _check_queries = field_validator("queries")(check_search_queries)


def write_target_queries(
    question: str, *, topic: str, today: date, llm: StructuredLLM, prompt: FetchedPrompt
) -> list[str]:
    """The searches for answering ``question``; ``topic`` is given for context."""
    output = llm.structured(
        "target_queries",
        system=prompt.text,
        user=(
            f"{question_block(question)}\n<topic>{topic}</topic>\n"
            f"<today>{today.isoformat()}</today>"
        ),
        schema=TargetQueriesOutput,
    )
    return output.queries
