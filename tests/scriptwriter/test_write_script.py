"""Writing one script: one model call per brief, saved as its dataset item's output.

The model is a fake, so these tests make no network calls.
"""

import json
from dataclasses import dataclass, field

import pytest
from pydantic import BaseModel

from agents.scriptwriter.brief_to_model_input import InvalidBriefError, build_model_input_from_brief
from agents.scriptwriter.script_form import ScriptForm, ScriptFrame
from agents.scriptwriter.storyboard_markdown import build_storyboard_markdown
from agents.scriptwriter.write_script import (
    FailedScriptOutput,
    write_script_for_brief,
)
from core.llm.errors import StepName
from core.prompt_store import FetchedPrompt
from tests.scriptwriter.test_brief_to_model_input import airplane_mode_brief
from tests.scriptwriter.test_script_form import make_script_form

WRITE_SCRIPT_PROMPT = FetchedPrompt(
    name="scriptwriter/write_script", version=3, text="You write scripts for reels."
)


def make_script() -> ScriptForm:
    return make_script_form(
        message="Airplane mode turns off your phone's radios.",
        arc="Hook → Cause → Ending",
        frames=[
            ScriptFrame(
                title="Hook",
                duration_seconds=3,
                scene="A phone on a tray table.",
                voiceover="What does airplane mode really do?",
                on_screen_text="Airplane mode?",
                facts=["C1"],
            ),
            ScriptFrame(
                title="Ending",
                duration_seconds=2.5,
                scene="The phone goes dark.",
                voiceover="Now you know.",
                on_screen_text="",
                facts=[],
            ),
        ],
    )


@dataclass(frozen=True)
class ModelCall:
    step: StepName
    system_message: str
    user_message: str
    schema_name: str


@dataclass
class RecordingFakeLLMClient:
    """Answers every call with the same script, and remembers what it was asked."""

    script_to_return: ScriptForm = field(default_factory=make_script)
    calls: list[ModelCall] = field(default_factory=list)

    def structured[T: BaseModel](
        self, step: StepName, *, system: str, user: str, schema: type[T]
    ) -> T:
        self.calls.append(ModelCall(step, system, user, schema.__name__))
        return schema.model_validate(self.script_to_return.model_dump())


def test_one_brief_makes_exactly_one_write_script_call_with_the_script_form() -> None:
    llm_client = RecordingFakeLLMClient()

    write_script_for_brief(airplane_mode_brief(), llm_client=llm_client, prompt=WRITE_SCRIPT_PROMPT)

    assert len(llm_client.calls) == 1
    assert llm_client.calls[0].step == "write_script"
    assert llm_client.calls[0].schema_name == "ScriptForm"


def test_the_system_message_is_the_fetched_prompt_text() -> None:
    llm_client = RecordingFakeLLMClient()

    write_script_for_brief(airplane_mode_brief(), llm_client=llm_client, prompt=WRITE_SCRIPT_PROMPT)

    assert llm_client.calls[0].system_message == "You write scripts for reels."


def test_the_user_message_is_exactly_the_model_input_built_from_the_brief() -> None:
    llm_client = RecordingFakeLLMClient()

    write_script_for_brief(airplane_mode_brief(), llm_client=llm_client, prompt=WRITE_SCRIPT_PROMPT)

    assert llm_client.calls[0].user_message == build_model_input_from_brief(airplane_mode_brief())


def test_a_brief_given_as_a_json_string_gets_the_same_user_message() -> None:
    llm_client = RecordingFakeLLMClient()
    brief_as_json_string = json.dumps(airplane_mode_brief())

    write_script_for_brief(brief_as_json_string, llm_client=llm_client, prompt=WRITE_SCRIPT_PROMPT)

    assert llm_client.calls[0].user_message == build_model_input_from_brief(airplane_mode_brief())


def test_the_result_holds_the_script_and_its_storyboard_markdown() -> None:
    script_output = write_script_for_brief(
        airplane_mode_brief(), llm_client=RecordingFakeLLMClient(), prompt=WRITE_SCRIPT_PROMPT
    )

    assert script_output.script == make_script()
    assert script_output.storyboard_markdown == build_storyboard_markdown(make_script())


def test_a_written_script_is_saved_as_status_ok_script_and_storyboard_markdown() -> None:
    script_output = write_script_for_brief(
        airplane_mode_brief(), llm_client=RecordingFakeLLMClient(), prompt=WRITE_SCRIPT_PROMPT
    )

    assert script_output.model_dump(mode="json") == {
        "status": "ok",
        "script": make_script().model_dump(mode="json"),
        "storyboard_markdown": build_storyboard_markdown(make_script()),
    }


def test_a_failed_script_is_saved_as_status_error_and_the_reason() -> None:
    failed_script_result = FailedScriptOutput(error_detail="openrouter:write_script: http (503)")

    assert failed_script_result.model_dump(mode="json") == {
        "status": "error",
        "error_detail": "openrouter:write_script: http (503)",
    }


def test_an_invalid_brief_raises_before_any_model_call() -> None:
    llm_client = RecordingFakeLLMClient()

    with pytest.raises(InvalidBriefError):
        write_script_for_brief({"topic": 1}, llm_client=llm_client, prompt=WRITE_SCRIPT_PROMPT)

    assert llm_client.calls == []
