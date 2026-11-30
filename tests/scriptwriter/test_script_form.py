"""Tests for the script form: the shape the model must fill in (shape rules only, ADR 0021)."""

import json
import math

import openai
import pytest
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from scriptwriter.script_form import ScriptForm, ScriptFrame


def make_frame_fields(duration_seconds: float) -> dict[str, object]:
    return {
        "title": "Hook",
        "duration_seconds": duration_seconds,
        "scene": "A phone screen with the airplane icon lighting up.",
        "voiceover": "Airplane mode doesn't always turn off Bluetooth.",
        "on_screen_text": "Bluetooth stays on?",
        "facts": ["C1"],
    }


def test_a_frame_with_a_positive_duration_is_accepted() -> None:
    frame = ScriptFrame.model_validate(make_frame_fields(2.5))

    assert frame.duration_seconds == 2.5
    assert frame.facts == ["C1"]


@pytest.mark.parametrize("bad_duration", [0.0, -1.0, math.inf, -math.inf, math.nan])
def test_a_frame_with_a_zero_negative_or_not_finite_duration_is_rejected(
    bad_duration: float,
) -> None:
    with pytest.raises(ValidationError):
        ScriptFrame.model_validate(make_frame_fields(bad_duration))


def test_a_frame_with_no_facts_is_accepted() -> None:
    frame_fields = make_frame_fields(3.0)
    frame_fields["facts"] = []

    assert ScriptFrame.model_validate(frame_fields).facts == []


def test_a_frame_must_list_its_facts_even_when_there_are_none() -> None:
    frame_fields = make_frame_fields(3.0)
    del frame_fields["facts"]

    with pytest.raises(ValidationError):
        ScriptFrame.model_validate(frame_fields)


def test_a_script_with_at_least_one_frame_is_accepted() -> None:
    script = ScriptForm.model_validate(
        {"message": "Airplane mode", "arc": "Hook → Ending", "frames": [make_frame_fields(3.0)]}
    )

    assert len(script.frames) == 1


def test_a_script_with_no_frames_is_rejected() -> None:
    with pytest.raises(ValidationError):
        ScriptForm.model_validate({"message": "Airplane mode", "arc": "Hook", "frames": []})


def test_a_script_with_an_unknown_field_is_rejected() -> None:
    with pytest.raises(ValidationError):
        ScriptForm.model_validate(
            {"message": "m", "arc": "a", "frames": [make_frame_fields(3.0)], "extra": "no"}
        )


# --- the strict JSON schema the LLM client sends -------------------------------------------


class StrictObjectSchema(BaseModel):
    """The parts of one object in the schema that OpenAI strict mode cares about."""

    model_config = ConfigDict(populate_by_name=True)

    is_closed_to_extra_fields: bool = Field(alias="additionalProperties")
    required: list[str]
    properties: dict[str, dict[str, object]]


class StrictSchemaWithDefinitions(StrictObjectSchema):
    definitions: dict[str, StrictObjectSchema] = Field(alias="$defs")


def build_strict_schema_the_way_the_llm_client_does() -> dict[str, object]:
    # The same expression as LLMClient._attempt, so this test checks what is really sent.
    return openai.pydantic_function_tool(ScriptForm)["function"].get("parameters", {})


def test_the_strict_schema_builds_and_closes_both_objects() -> None:
    schema = StrictSchemaWithDefinitions.model_validate(
        build_strict_schema_the_way_the_llm_client_does()
    )
    frame_schema = schema.definitions["ScriptFrame"]

    assert schema.is_closed_to_extra_fields is False
    assert frame_schema.is_closed_to_extra_fields is False
    assert sorted(schema.required) == sorted(schema.properties)
    assert sorted(frame_schema.required) == sorted(frame_schema.properties)


def test_the_strict_schema_holds_the_two_shape_rules() -> None:
    schema = StrictSchemaWithDefinitions.model_validate(
        build_strict_schema_the_way_the_llm_client_does()
    )
    frame_schema = schema.definitions["ScriptFrame"]

    assert schema.properties["frames"]["minItems"] == 1
    assert frame_schema.properties["duration_seconds"]["exclusiveMinimum"] == 0


def test_the_strict_schema_has_no_keywords_strict_mode_rejects() -> None:
    schema_text = json.dumps(build_strict_schema_the_way_the_llm_client_does())

    for keyword_strict_mode_rejects in ("minLength", "maxLength", "pattern", "default"):
        assert keyword_strict_mode_rejects not in schema_text
