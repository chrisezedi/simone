"""Stage 3, Extract: one LLM call per source, turning page text into candidate claims.

The model is given the topic, the question the brief answers and the page, and keeps the claims
that help answer the question, including ones that complicate or limit the answer
(``simone/extract_for_question``).
"""

import logging
from collections.abc import Callable
from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass

from pydantic import BaseModel, ConfigDict, Field, field_validator

from agents.research.pipeline.llm_protocol import StructuredLLM
from agents.research.pipeline.search_stage import SourceDoc
from agents.research.pipeline.untrusted import main_answer_block, question_block, source_block
from core.llm.errors import ErrorKind, LLMCallError
from core.prompt_store import FetchedPrompt
from core.tracing import NoopSpan, Span

logger = logging.getLogger(__name__)

MAX_CLAIM_CHARS = 400
MAX_QUOTE_CHARS = 1000
MAX_CLAIMS_PER_SOURCE = 12
# Account-wide failures: every later source would fail the same way, so the stage aborts.
ABORTING_KINDS: frozenset[ErrorKind] = frozenset({"credits", "auth"})


class ExtractedClaim(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: str
    quote: str
    hedged: bool

    # String length is not expressible in strict mode, so validators enforce it.
    @field_validator("text")
    @classmethod
    def _check_text(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("claim text must not be empty")
        if len(value) > MAX_CLAIM_CHARS:
            raise ValueError(f"claim text longer than {MAX_CLAIM_CHARS} characters")
        return value

    @field_validator("quote")
    @classmethod
    def _check_quote(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("quote must not be empty")
        if len(value) > MAX_QUOTE_CHARS:
            raise ValueError(f"quote longer than {MAX_QUOTE_CHARS} characters")
        return value


class ExtractOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # An empty list is fine: a page may have nothing relevant.
    claims: list[ExtractedClaim] = Field(max_length=MAX_CLAIMS_PER_SOURCE)


@dataclass(frozen=True)
class ClaimCandidate:
    """An unverified claim from one source (the quote is not yet checked against the page)."""

    source_id: str
    text: str
    quote: str
    hedged: bool


@dataclass(frozen=True)
class IdentifiedCandidate:
    """A candidate with its run-wide id ``C1…Cn`` (source order, then claim order)."""

    id: str
    source_id: str
    text: str
    quote: str
    hedged: bool


@dataclass(frozen=True)
class DroppedSource:
    source_id: str
    error_detail: str


@dataclass(frozen=True)
class ExtractStageResult:
    claims: list[IdentifiedCandidate]
    dropped: list[DroppedSource]


class AllSourcesFailedError(Exception):
    """Every source's extract call failed; carries the first failure's detail."""

    def __init__(self, first: LLMCallError, dropped: list[DroppedSource]) -> None:
        self.first = first
        self.dropped = dropped
        super().__init__(first.error_detail())

    def error_detail(self) -> str:
        return self.first.error_detail()


def extract(
    source: SourceDoc,
    topic: str,
    llm: StructuredLLM,
    *,
    prompt: FetchedPrompt,
    question: str,
    leading_answer_sentence: str | None = None,
) -> list[ClaimCandidate]:
    """``prompt`` is the fetched ``simone/extract_for_question`` text; for the second research it
    is ``simone/extract_for_main_answer`` and ``leading_answer_sentence`` is given too, so the model
    also keeps what explains, proves, enriches or challenges that answer. Without it the message is
    exactly the first research's."""
    answer_part = (
        "" if leading_answer_sentence is None else f"{main_answer_block(leading_answer_sentence)}\n"
    )
    output = llm.structured(
        "extract",
        system=prompt.text,
        user=(
            f"<topic>{topic}</topic>\n{question_block(question)}\n{answer_part}"
            f"{source_block(source)}"
        ),
        schema=ExtractOutput,
    )
    return [ClaimCandidate(source.id, c.text, c.quote, c.hedged) for c in output.claims]


def extract_all(
    sources: list[SourceDoc],
    topic: str,
    llm: StructuredLLM,
    *,
    prompt: FetchedPrompt,
    question: str,
    leading_answer_sentence: str | None = None,
    first_claim_number: int = 1,
    observe: Callable[[SourceDoc], AbstractContextManager[Span]] | None = None,
) -> ExtractStageResult:
    """``observe`` opens a tracing observation around each source's extract call.

    The second research passes ``leading_answer_sentence`` (see ``extract``) and
    ``first_claim_number`` (24 when the first research found 23), so its claims carry on from the
    first research's ids.

    A failed source is dropped and the stage goes on, except for a ``credits`` or ``auth`` error,
    which is re-raised at once.
    """
    claims: list[IdentifiedCandidate] = []
    dropped: list[DroppedSource] = []
    first_error: LLMCallError | None = None
    for source in sources:
        with observe(source) if observe is not None else nullcontext(NoopSpan()) as span:
            try:
                candidates = extract(
                    source,
                    topic,
                    llm,
                    prompt=prompt,
                    question=question,
                    leading_answer_sentence=leading_answer_sentence,
                )
            except LLMCallError as error:
                logger.warning("extract failed for %s: %s", source.id, error.error_detail())
                if error.kind in ABORTING_KINDS:
                    span.set_output({"claims": 0, "error": error.error_detail()})
                    span.mark_error(error.error_detail())
                    raise
                dropped.append(DroppedSource(source.id, error.error_detail()))
                span.set_output({"claims": 0, "error": error.error_detail()})
                span.mark_error(error.error_detail())
                if first_error is None:
                    first_error = error
                continue
            span.set_output({"claims": len(candidates)})
        for candidate in candidates:
            claims.append(
                IdentifiedCandidate(
                    f"C{first_claim_number + len(claims)}",
                    candidate.source_id,
                    candidate.text,
                    candidate.quote,
                    candidate.hedged,
                )
            )
    if first_error is not None and len(dropped) == len(sources):
        raise AllSourcesFailedError(first_error, dropped)
    return ExtractStageResult(claims, dropped)
