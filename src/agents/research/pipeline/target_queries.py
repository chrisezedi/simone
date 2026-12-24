"""Target queries: 4 to 6 web searches aimed at the angle question (``simone/target_queries``).

They look for the answer, the evidence behind it, and the facts that complicate or limit it,
using today's date for any time cue. They follow the same query rules as the plan's searches.
"""

from datetime import date

from pydantic import BaseModel, ConfigDict, Field, field_validator

from agents.research.pipeline.llm_protocol import StructuredLLM
from agents.research.pipeline.plan import check_search_queries
from agents.research.pipeline.untrusted import main_answer_block, question_block
from core.prompt_store import FetchedPrompt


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


def write_enriching_queries(
    question: str,
    leading_answer_sentence: str,
    *,
    topic: str,
    today: date,
    llm: StructuredLLM,
    prompt: FetchedPrompt,
) -> list[str]:
    """The second research's searches (``simone/enriching_queries``): for a better answer to the
    question if there is one, and for what makes the leading answer rich (how it works, real
    examples of it, striking details and numbers, and anything that seriously challenges it). They
    follow the same query rules as the first ones."""
    output = llm.structured(
        "enriching_queries",
        system=prompt.text,
        user=(
            f"{question_block(question)}\n{main_answer_block(leading_answer_sentence)}\n"
            f"<topic>{topic}</topic>\n<today>{today.isoformat()}</today>"
        ),
        schema=TargetQueriesOutput,
    )
    return output.queries
