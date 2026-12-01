"""Tests for the script form: the shape the model must fill in (shape rules only, ADR 0021)."""

import json
import math

import openai
import pytest
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from scriptwriter.script_form import ScriptForm, ScriptFrame

AIRPLANE_MODE_HOOK_OPTIONS = [
    "Airplane mode doesn't always turn off Bluetooth.",
    "Your phone keeps one radio on in airplane mode.",
    "What does airplane mode really switch off?",
]


def make_script_form(
    *, message: str, arc: str, frames: list[ScriptFrame], narration: str = ""
) -> ScriptForm:
    """A version-2 script with these frames; its hook options and answer are about airplane
    mode, and its narration is every frame's voiceover joined unless one is given."""
    if not narration:
        narration = " ".join(frame.voiceover for frame in frames)
    return ScriptForm(
        hook_options=AIRPLANE_MODE_HOOK_OPTIONS,
        chosen_hook=AIRPLANE_MODE_HOOK_OPTIONS[0],
        answer="Airplane mode turns off the cell radio, but Wi-Fi and Bluetooth can stay on.",
        narration=narration,
        message=message,
        arc=arc,
        frames=frames,
    )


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


def make_script_fields(frames: list[dict[str, object]]) -> dict[str, object]:
    """Every field of a version-2 script, with these frames."""
    return {
        "hook_options": AIRPLANE_MODE_HOOK_OPTIONS,
        "chosen_hook": AIRPLANE_MODE_HOOK_OPTIONS[0],
        "answer": "Airplane mode turns off the cell radio, but Wi-Fi and Bluetooth can stay on.",
        "narration": "Airplane mode doesn't always turn off Bluetooth. Here's why.",
        "message": "Airplane mode",
        "arc": "Hook → Ending",
        "frames": frames,
    }


def test_a_script_with_at_least_one_frame_is_accepted() -> None:
    script = ScriptForm.model_validate(make_script_fields([make_frame_fields(3.0)]))

    assert len(script.frames) == 1
    assert script.chosen_hook == "Airplane mode doesn't always turn off Bluetooth."


def test_a_script_with_no_frames_is_rejected() -> None:
    with pytest.raises(ValidationError):
        ScriptForm.model_validate(make_script_fields([]))


def test_a_script_with_an_unknown_field_is_rejected() -> None:
    script_fields = make_script_fields([make_frame_fields(3.0)])
    script_fields["extra"] = "no"

    with pytest.raises(ValidationError):
        ScriptForm.model_validate(script_fields)


@pytest.mark.parametrize("hook_option_count", [2, 4])
def test_a_script_must_have_exactly_three_hook_options(hook_option_count: int) -> None:
    script_fields = make_script_fields([make_frame_fields(3.0)])
    script_fields["hook_options"] = ["A hook."] * hook_option_count

    with pytest.raises(ValidationError):
        ScriptForm.model_validate(script_fields)


@pytest.mark.parametrize("version_2_field", ["hook_options", "chosen_hook", "answer", "narration"])
def test_a_script_without_one_of_the_version_2_fields_is_rejected(version_2_field: str) -> None:
    # Strict mode needs every field required, so none of the new fields may be left out.
    script_fields = make_script_fields([make_frame_fields(3.0)])
    del script_fields[version_2_field]

    with pytest.raises(ValidationError):
        ScriptForm.model_validate(script_fields)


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


def test_the_strict_schema_holds_the_three_shape_rules() -> None:
    schema = StrictSchemaWithDefinitions.model_validate(
        build_strict_schema_the_way_the_llm_client_does()
    )
    frame_schema = schema.definitions["ScriptFrame"]

    assert schema.properties["frames"]["minItems"] == 1
    assert schema.properties["hook_options"]["minItems"] == 3
    assert schema.properties["hook_options"]["maxItems"] == 3
    assert frame_schema.properties["duration_seconds"]["exclusiveMinimum"] == 0


def test_the_model_fills_in_the_hook_the_answer_and_the_narration_before_the_frames() -> None:
    # Structured output writes the fields in the schema's order, so this order makes the model
    # pick its hook, answer the question and write the whole voiceover before cutting frames.
    schema = StrictSchemaWithDefinitions.model_validate(
        build_strict_schema_the_way_the_llm_client_does()
    )

    assert list(schema.properties) == [
        "hook_options",
        "chosen_hook",
        "answer",
        "narration",
        "message",
        "arc",
        "frames",
    ]


def test_every_field_of_the_script_tells_the_model_what_to_write() -> None:
    schema = StrictSchemaWithDefinitions.model_validate(
        build_strict_schema_the_way_the_llm_client_does()
    )

    for field_name, field_schema in schema.properties.items():
        assert field_schema.get("description"), field_name


def test_the_strict_schema_has_no_keywords_strict_mode_rejects() -> None:
    schema_text = json.dumps(build_strict_schema_the_way_the_llm_client_does())

    for keyword_strict_mode_rejects in ("minLength", "maxLength", "pattern", "default"):
        assert keyword_strict_mode_rejects not in schema_text
