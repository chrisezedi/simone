"""Choosing an answer (``simone/choose_main_answer``) from the facts found so far.

It is used twice: for the leading answer, from the first research's facts
(``pick_leading_answer.py``), and for the main answer, from the facts of both researches
(``settle_main_answer.py``).

The model writes 3 candidate answers, each with the question it answers and the 1 to 3 facts it
rests on, says why, and picks one. The owner's own question is never reworded: code keeps it
whatever the model returns. Simone's question may be sharpened to fit the answer.

When an answer chosen earlier in the run did not hold up, the next choice is told about it and why
(``RefusedAnswer``).
"""

from collections.abc import Sequence
from dataclasses import dataclass

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from agents.research.pipeline.angle import AngleQuestion, check_question_text
from agents.research.pipeline.extract import IdentifiedCandidate
from agents.research.pipeline.llm_protocol import StructuredLLM
from agents.research.pipeline.main_answer import MainAnswer
from agents.research.pipeline.search_stage import SourceDoc
from agents.research.pipeline.untrusted import (
    fact_element,
    facts_block,
    question_block,
    refused_answer_element,
    refused_answers_block,
)
from core.llm.errors import LLMCallError
from core.prompt_store import FetchedPrompt

CANDIDATE_COUNT = 3
MOST_FACTS_PER_ANSWER = 3
UNKNOWN_PUBLISHER = "unknown"


class MainAnswerCandidate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    question: str
    main_answer: str
    # The count is strict-mode compatible; uniqueness is enforced by the validator.
    fact_ids: list[str] = Field(min_length=1, max_length=MOST_FACTS_PER_ANSWER)

    @field_validator("question", "main_answer")
    @classmethod
    def _check_not_blank(cls, value: str) -> str:
        text = value.strip()
        if not text:
            raise ValueError("must not be empty")
        return text

    @field_validator("fact_ids")
    @classmethod
    def _check_fact_ids_unique(cls, ids: list[str]) -> list[str]:
        if len(set(ids)) != len(ids):
            raise ValueError("fact_ids must be different facts")
        return ids


class ChooseMainAnswerOutput(BaseModel):
    """What the model returns, in the order it should think: the candidates, why, then the pick."""

    model_config = ConfigDict(extra="forbid")

    candidates: list[MainAnswerCandidate] = Field(
        min_length=CANDIDATE_COUNT, max_length=CANDIDATE_COUNT
    )
    why: str
    chosen: int  # 1 to 3: the candidate's place in the list

    @model_validator(mode="after")
    def _check_chosen_is_a_candidate(self) -> "ChooseMainAnswerOutput":
        # A number's range is not expressible in strict mode, so code enforces it.
        if not 1 <= self.chosen <= len(self.candidates):
            raise ValueError(f"chosen must be from 1 to {len(self.candidates)}")
        return self


@dataclass(frozen=True)
class MainAnswerChoice:
    """The chosen answer, with every candidate and why this one was chosen (for the trace)."""

    main_answer: MainAnswer
    candidates: list[MainAnswerCandidate]
    why: str
    chosen_number: int  # 1 to 3


@dataclass(frozen=True)
class RefusedAnswer:
    """An answer chosen earlier in this run that did not hold up, and every reason why, in plain
    words. The next choice is told about it, so it does not repeat the mistake."""

    text: str
    claim_ids: tuple[str, ...]
    reasons: tuple[str, ...]


def _schema_failure(detail: str) -> LLMCallError:
    """A reply that parsed but that code refuses, reported like any other schema failure."""
    return LLMCallError("choose_main_answer", "schema", detail, 200)


def _refuse_unknown_fact_ids(fact_ids: Sequence[str], facts: Sequence[IdentifiedCandidate]) -> None:
    known = {fact.id for fact in facts}
    if not known.issuperset(fact_ids):
        raise _schema_failure("the chosen answer cites a fact that was not given")


def _question_of_answer(asked: AngleQuestion, chosen: MainAnswerCandidate) -> AngleQuestion:
    """The owner's question exactly as typed; for Simone's, the chosen candidate's sharpened one."""
    if asked.source == "owner":
        return asked
    try:
        return AngleQuestion(check_question_text(chosen.question), "simone")
    except ValueError as problem:
        raise _schema_failure(str(problem)) from None


def _facts_message(facts: Sequence[IdentifiedCandidate], sources: Sequence[SourceDoc]) -> str:
    """Every fact with the publisher of its source, so the model can tell when independent
    publishers agree."""
    publishers = {source.id: source.publisher for source in sources}
    return facts_block(
        [
            fact_element(
                fact.id,
                fact.source_id,
                publishers.get(fact.source_id, UNKNOWN_PUBLISHER),
                fact.text,
            )
            for fact in facts
        ]
    )


def _refused_answers_message(refused: Sequence[RefusedAnswer]) -> str:
    """The refused answers as a fenced block; empty when nothing was refused, so the first
    choice's message has no trace of it."""
    if not refused:
        return ""
    elements = [
        refused_answer_element(
            refused_answer.text, refused_answer.claim_ids, refused_answer.reasons
        )
        for refused_answer in refused
    ]
    return f"{refused_answers_block(elements)}\n"


def choose_main_answer(
    question: AngleQuestion,
    facts: Sequence[IdentifiedCandidate],
    sources: Sequence[SourceDoc],
    llm: StructuredLLM,
    prompt: FetchedPrompt,
    *,
    topic: str,
    refused: Sequence[RefusedAnswer] = (),
) -> MainAnswerChoice:
    """Pick the one answer worth building the brief around, from ``facts``.

    The model sees ``topic``, as the owner typed it, so a sharpened question stays about it. It
    also sees every answer ``refused`` so far, with the reasons.

    ``prompt`` is the fetched ``simone/choose_main_answer`` text. Raises ``LLMCallError`` (kind
    ``schema``) when the chosen answer cites a fact that was not given, or, for Simone's own
    question, comes with a sharpened question that is not a proper question.
    """
    output = llm.structured(
        "choose_main_answer",
        system=prompt.text,
        user=(
            f"<topic>{topic}</topic>\n{question_block(question.text)}\n"
            f"<asked_by>{question.source}</asked_by>\n"
            f"{_refused_answers_message(refused)}{_facts_message(facts, sources)}"
        ),
        schema=ChooseMainAnswerOutput,
    )
    chosen = output.candidates[output.chosen - 1]
    _refuse_unknown_fact_ids(chosen.fact_ids, facts)
    main_answer = MainAnswer(
        text=chosen.main_answer,
        claim_ids=tuple(chosen.fact_ids),
        question=_question_of_answer(question, chosen),
    )
    return MainAnswerChoice(main_answer, output.candidates, output.why, output.chosen)
