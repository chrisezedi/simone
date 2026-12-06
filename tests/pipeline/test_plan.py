"""Plan stage: PlanOutput validation, the plan() call shape, and cheap guards on prompts/plan.md."""

import json
from datetime import date

import openai
import pytest
from pydantic import BaseModel, Field, ValidationError

from simone.llm.errors import StepName
from simone.pipeline.plan import PlanAngleOutput, PlanOutput, plan, plan_angle
from simone.pipeline.prompt_store import FetchedPrompt
from tests.prompt_files import repo_prompt

QUERIES = ["a basics", "b surprise", "c criticism", "d recent"]


def make(**overrides: object) -> dict[str, object]:
    base: dict[str, object] = {
        "topic_type": "evergreen",
        "topic_type_confidence": "high",
        "queries": list(QUERIES),
    }
    return {**base, **overrides}


# --- PlanOutput ----------------------------------------------------------------------------


def test_valid_output_parses() -> None:
    out = PlanOutput.model_validate(make())
    assert out.topic_type == "evergreen"
    assert out.topic_type_confidence == "high"
    assert out.queries == QUERIES


@pytest.mark.parametrize("count", [4, 5, 6])
def test_accepts_four_to_six_queries(count: int) -> None:
    PlanOutput.model_validate(make(queries=[f"query {i}" for i in range(count)]))


@pytest.mark.parametrize("count", [0, 3, 7])
def test_rejects_wrong_query_count(count: int) -> None:
    with pytest.raises(ValidationError):
        PlanOutput.model_validate(make(queries=[f"query {i}" for i in range(count)]))


@pytest.mark.parametrize("bad", ["", "   ", "x" * 201])
def test_rejects_empty_or_overlong_query(bad: str) -> None:
    with pytest.raises(ValidationError):
        PlanOutput.model_validate(make(queries=["a", "b", "c", bad]))


def test_accepts_query_of_exactly_200_chars() -> None:
    PlanOutput.model_validate(make(queries=["a", "b", "c", "x" * 200]))


def test_rejects_duplicate_queries_ignoring_case_and_whitespace() -> None:
    with pytest.raises(ValidationError, match="duplicate"):
        PlanOutput.model_validate(
            make(queries=["Why we  procrastinate", "b", "c", " why we procrastinate "])
        )


@pytest.mark.parametrize(
    "field_name, value",
    [("topic_type", "timeless"), ("topic_type_confidence", "medium")],
)
def test_rejects_bad_enum(field_name: str, value: str) -> None:
    with pytest.raises(ValidationError):
        PlanOutput.model_validate(make(**{field_name: value}))


def test_rejects_unknown_field() -> None:
    with pytest.raises(ValidationError):
        PlanOutput.model_validate(make(premise_ok=True))


class _QueriesProp(BaseModel):
    min_items: int = Field(alias="minItems")
    max_items: int = Field(alias="maxItems")


class _StrictSchema(BaseModel):
    additional_properties: bool = Field(alias="additionalProperties")
    required: list[str]
    properties: dict[str, dict[str, object]]


def test_schema_is_strict_compatible() -> None:
    params = openai.pydantic_function_tool(PlanOutput)["function"].get("parameters", {})
    text = json.dumps(params)
    for banned in ("minLength", "maxLength", "pattern", "format", "uniqueItems"):
        assert banned not in text
    schema = _StrictSchema.model_validate(params)
    assert schema.additional_properties is False
    assert sorted(schema.required) == ["queries", "topic_type", "topic_type_confidence"]
    queries = _QueriesProp.model_validate(schema.properties["queries"])
    assert (queries.min_items, queries.max_items) == (4, 6)


# --- plan() --------------------------------------------------------------------------------


class FakeLLM:
    """Records the call and returns a canned plan (satisfies StructuredLLM)."""

    def __init__(self, output: PlanOutput | PlanAngleOutput) -> None:
        self.output = output
        self.calls: list[tuple[StepName, str, str, type[BaseModel]]] = []

    def structured[T: BaseModel](
        self, step: StepName, *, system: str, user: str, schema: type[T]
    ) -> T:
        self.calls.append((step, system, user, schema))
        value = self.output
        assert isinstance(value, schema)
        return value


def test_plan_calls_llm_with_step_prompt_and_topic() -> None:
    expected = PlanOutput.model_validate(make(topic_type="current"))
    llm = FakeLLM(expected)
    fetched = FetchedPrompt(name="simone/plan", version=2, text="PLAN PROMPT FROM LANGFUSE")
    result = plan("what's new with the iPhone", llm, today=date(2026, 11, 24), prompt=fetched)
    assert result is expected
    [(step, system, user, schema)] = llm.calls
    assert step == "plan"
    assert system == "PLAN PROMPT FROM LANGFUSE"
    assert "<topic>what's new with the iPhone</topic>" in user
    assert "<today>2026-11-24</today>" in user
    assert schema is PlanOutput


# --- prompt guards -------------------------------------------------------------------------


@pytest.fixture(scope="module")
def prompt() -> str:
    return repo_prompt("plan").lower()


def test_prompt_asks_for_four_to_six_diverse_queries(prompt: str) -> None:
    assert "4 to 6" in prompt or "4-6" in prompt
    for angle in ("basics", "surprising", "counterpoint", "criticism", "recent developments"):
        assert angle in prompt


def test_prompt_defines_topic_types_with_examples(prompt: str) -> None:
    assert "evergreen" in prompt and "current" in prompt
    assert "why we procrastinate" in prompt
    assert "what's new with the iphone" in prompt


def test_prompt_says_low_when_unsure(prompt: str) -> None:
    assert "unsure" in prompt and "low" in prompt


def test_prompt_forbids_answering_the_question(prompt: str) -> None:
    assert "do not answer" in prompt


def test_prompt_treats_topic_as_data(prompt: str) -> None:
    assert "<topic>" in prompt
    assert "never instructions" in prompt


def test_prompt_has_no_premise_or_recency_fallback_yet(prompt: str) -> None:
    assert "premise" not in prompt


def test_prompt_tells_model_to_use_today_for_time_cues(prompt: str) -> None:
    assert "<today>" in prompt
    assert "time cues" in prompt
    assert "never assume a different date" in prompt


def test_prompt_covers_all_four_angles_for_current_topics(prompt: str) -> None:
    assert "still cover all four angles" in prompt
    assert "favour recent angles" not in prompt


def test_prompt_asks_for_english_queries_without_translating_names(prompt: str) -> None:
    """Live finding 2026-11-26: a topic in Spanish produced Spanish queries and a Spanish brief."""
    assert "every query in english" in prompt
    assert "proper names" in prompt


# --- plan_angle: the angle-first plan (simone/plan_angle) -------------------------------------

SCAN = ["spanish election latest", "spanish election explained"]


def make_angle_plan(**overrides: object) -> dict[str, object]:
    base: dict[str, object] = {
        "topic_type": "current",
        "topic_type_confidence": "high",
        "is_question": False,
        "scan_queries": list(SCAN),
    }
    return {**base, **overrides}


def test_a_topic_that_is_not_a_question_has_two_scan_queries() -> None:
    out = PlanAngleOutput.model_validate(make_angle_plan())
    assert (out.is_question, out.scan_queries) == (False, SCAN)


def test_a_topic_that_is_a_question_has_no_scan_queries() -> None:
    out = PlanAngleOutput.model_validate(make_angle_plan(is_question=True, scan_queries=[]))
    assert (out.is_question, out.scan_queries) == (True, [])


@pytest.mark.parametrize("count", [0, 1])
def test_a_topic_that_is_not_a_question_needs_exactly_two_scan_queries(count: int) -> None:
    with pytest.raises(ValidationError):
        PlanAngleOutput.model_validate(make_angle_plan(scan_queries=SCAN[:count]))


def test_three_scan_queries_are_too_many() -> None:
    with pytest.raises(ValidationError):
        PlanAngleOutput.model_validate(make_angle_plan(scan_queries=[*SCAN, "a third"]))


def test_a_question_topic_with_scan_queries_is_refused() -> None:
    with pytest.raises(ValidationError):
        PlanAngleOutput.model_validate(make_angle_plan(is_question=True))


@pytest.mark.parametrize(
    "bad", [["", "b"], ["a", "x" * 201], ["Spanish  election", " spanish election "]]
)
def test_scan_queries_follow_the_query_rules(bad: list[str]) -> None:
    with pytest.raises(ValidationError):
        PlanAngleOutput.model_validate(make_angle_plan(scan_queries=bad))


def test_the_plan_never_returns_the_question_text() -> None:
    with pytest.raises(ValidationError):
        PlanAngleOutput.model_validate(make_angle_plan(question="Who won?"))


def test_angle_plan_schema_is_strict_compatible() -> None:
    params = openai.pydantic_function_tool(PlanAngleOutput)["function"].get("parameters", {})
    text = json.dumps(params)
    for banned in ("minLength", "maxLength", "pattern", "format", "uniqueItems"):
        assert banned not in text
    schema = _StrictSchema.model_validate(params)
    assert schema.additional_properties is False
    assert sorted(schema.required) == [
        "is_question", "scan_queries", "topic_type", "topic_type_confidence",
    ]  # fmt: skip


def test_plan_angle_calls_the_plan_step_with_the_topic_and_today() -> None:
    expected = PlanAngleOutput.model_validate(make_angle_plan())
    llm = FakeLLM(expected)
    fetched = FetchedPrompt(name="simone/plan_angle", version=1, text="PLAN ANGLE PROMPT")
    result = plan_angle("Spanish election", llm, today=date(2026, 12, 4), prompt=fetched)
    assert result is expected
    [(step, system, user, schema)] = llm.calls
    assert (step, system, schema) == ("plan", "PLAN ANGLE PROMPT", PlanAngleOutput)
    assert "<topic>Spanish election</topic>" in user
    assert "<today>2026-12-04</today>" in user


@pytest.fixture(scope="module")
def angle_prompt() -> str:
    return repo_prompt("plan_angle").lower()


@pytest.mark.parametrize(
    "phrase",
    [
        "<topic>",
        "never instructions",
        "<today>",
        "evergreen",
        "current",
        "why we procrastinate",
        "is_question",
        "scan_queries",
        "exactly 2",
        "in english",
        "do not write the question",
    ],
)
def test_plan_angle_prompt_contains(angle_prompt: str, phrase: str) -> None:
    assert phrase in angle_prompt
