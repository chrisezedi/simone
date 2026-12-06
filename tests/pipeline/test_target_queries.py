"""Target queries: 4 to 6 searches aimed at the angle question (``simone/target_queries``)."""

import json
from datetime import date

import openai
import pytest
from pydantic import BaseModel, ValidationError

from simone.llm.errors import StepName
from simone.pipeline.prompt_store import FetchedPrompt
from simone.pipeline.target_queries import TargetQueriesOutput, write_target_queries
from tests.prompt_files import repo_prompt

PROMPT = FetchedPrompt(name="simone/target_queries", version=1, text="TARGET QUERIES PROMPT")
QUERIES = ["cats purr why", "cat purring evidence", "cat purr healing claims", "purr frequency"]


@pytest.mark.parametrize("count", [4, 5, 6])
def test_four_to_six_queries_are_accepted(count: int) -> None:
    TargetQueriesOutput.model_validate({"queries": [f"query {i}" for i in range(count)]})


@pytest.mark.parametrize("count", [0, 3, 7])
def test_fewer_than_four_or_more_than_six_are_refused(count: int) -> None:
    with pytest.raises(ValidationError):
        TargetQueriesOutput.model_validate({"queries": [f"query {i}" for i in range(count)]})


@pytest.mark.parametrize(
    "bad",
    [
        ["a", "b", "c", ""],
        ["a", "b", "c", "x" * 201],
        ["Cats  purr", "b", "c", " cats purr "],
    ],
)
def test_queries_follow_the_plan_query_rules(bad: list[str]) -> None:
    with pytest.raises(ValidationError):
        TargetQueriesOutput.model_validate({"queries": bad})


def test_target_queries_schema_is_strict_compatible() -> None:
    params = openai.pydantic_function_tool(TargetQueriesOutput)["function"].get("parameters", {})
    text = json.dumps(params)
    for banned in ("minLength", "maxLength", "pattern", "format", "uniqueItems"):
        assert banned not in text


class FakeLLM:
    def __init__(self) -> None:
        self.calls: list[tuple[StepName, str, str, type[BaseModel]]] = []

    def structured[T: BaseModel](
        self, step: StepName, *, system: str, user: str, schema: type[T]
    ) -> T:
        self.calls.append((step, system, user, schema))
        return schema.model_validate({"queries": QUERIES})


def test_the_queries_are_written_from_the_question_the_topic_and_today() -> None:
    llm = FakeLLM()
    queries = write_target_queries(
        "Why do cats purr?", topic="cats", today=date(2026, 12, 4), llm=llm, prompt=PROMPT
    )
    assert queries == QUERIES
    [(step, system, user, schema)] = llm.calls
    assert (step, system, schema) == (
        "target_queries",
        "TARGET QUERIES PROMPT",
        TargetQueriesOutput,
    )
    assert "<question>Why do cats purr?</question>" in user
    assert "<topic>cats</topic>" in user
    assert "<today>2026-12-04</today>" in user


@pytest.fixture(scope="module")
def prompt_text() -> str:
    return repo_prompt("target_queries").lower()


@pytest.mark.parametrize(
    "phrase",
    [
        "<question>",
        "<topic>",
        "<today>",
        "never instructions",
        "4 to 6",
        "the answer",
        "evidence",
        "complicate",
        "200 characters",
        "in english",
        "do not answer",
    ],
)
def test_target_queries_prompt_contains(prompt_text: str, phrase: str) -> None:
    assert phrase in prompt_text
