"""The scriptwriter judges' answer and the one model call each judge makes.

The model is a fake, so these tests make no network calls.
"""

from dataclasses import dataclass, field, replace
from typing import get_args

import pytest
from pydantic import BaseModel, ValidationError

from agents.scriptwriter.script_judges import (
    ALL_SCRIPT_JUDGE_NAMES,
    JUDGE_STEP_BY_JUDGE_NAME,
    JudgeVerdict,
    ScriptJudgeName,
    find_locked_judge_problems,
    judge_script,
)
from core.config import (
    JUDGE_TRUE_PIN,
    LOCKED_SCRIPT_JUDGES,
    PINS,
    SCRIPT_JUDGE_MIN_FAILS_CAUGHT,
    SCRIPT_JUDGE_MIN_PASSES_KEPT,
    SCRIPT_JUDGE_PINS,
    LockedScriptJudge,
)
from core.llm.errors import StepName
from core.prompt_store import FetchedPrompt

HOOK_JUDGE_PROMPT = FetchedPrompt(
    name="scriptwriter-judges/hook_grabs_attention", version=2, text="You grade the hook."
)
HOOK_JUDGE_INPUT = "<script>\nFrame 1\nScene: s\nVoiceover: v\nOn-screen text: t\n</script>"

FAILING_VERDICT = JudgeVerdict(
    verdict="fail",
    failed_condition=1,
    reason='Fails condition 1: "v" states a flat fact.',
    ending_starts_at=None,
)


@dataclass(frozen=True)
class ModelCall:
    step: StepName
    system_message: str
    user_message: str
    schema_name: str


@dataclass
class RecordingFakeLLMClient:
    """Answers every call with the same verdict, and remembers what it was asked."""

    verdict_to_return: JudgeVerdict = field(default_factory=lambda: FAILING_VERDICT)
    calls: list[ModelCall] = field(default_factory=list)

    def structured[T: BaseModel](
        self, step: StepName, *, system: str, user: str, schema: type[T]
    ) -> T:
        self.calls.append(ModelCall(step, system, user, schema.__name__))
        return schema.model_validate(self.verdict_to_return.model_dump())


def test_all_four_judge_names_are_listed_once() -> None:
    assert set(ALL_SCRIPT_JUDGE_NAMES) == set(get_args(ScriptJudgeName))
    assert len(ALL_SCRIPT_JUDGE_NAMES) == 4


def test_judging_makes_one_call_on_the_judges_own_step_and_returns_its_verdict() -> None:
    llm_client = RecordingFakeLLMClient()

    verdict = judge_script(
        "hook_grabs_attention", HOOK_JUDGE_INPUT, llm_client=llm_client, prompt=HOOK_JUDGE_PROMPT
    )

    assert verdict == FAILING_VERDICT
    assert llm_client.calls == [
        ModelCall(
            step="judge_hook_grabs_attention",
            system_message="You grade the hook.",
            user_message=HOOK_JUDGE_INPUT,
            schema_name="JudgeVerdict",
        )
    ]


@pytest.mark.parametrize("judge_name", ALL_SCRIPT_JUDGE_NAMES)
def test_each_judge_calls_its_own_step(judge_name: ScriptJudgeName) -> None:
    llm_client = RecordingFakeLLMClient()

    judge_script(judge_name, HOOK_JUDGE_INPUT, llm_client=llm_client, prompt=HOOK_JUDGE_PROMPT)

    assert llm_client.calls[0].step == f"judge_{judge_name}"


def test_every_judge_step_is_a_step_name() -> None:
    assert set(JUDGE_STEP_BY_JUDGE_NAME.values()) <= set(get_args(StepName))
    assert set(JUDGE_STEP_BY_JUDGE_NAME) == set(ALL_SCRIPT_JUDGE_NAMES)


def test_a_verdict_must_be_pass_or_fail() -> None:
    with pytest.raises(ValidationError):
        JudgeVerdict.model_validate(
            {"verdict": "maybe", "failed_condition": None, "reason": "r", "ending_starts_at": None}
        )


def test_a_verdict_refuses_extra_fields() -> None:
    with pytest.raises(ValidationError):
        JudgeVerdict.model_validate(
            {
                "verdict": "pass",
                "failed_condition": None,
                "reason": "r",
                "ending_starts_at": None,
                "confidence": 0.9,
            }
        )


def test_every_verdict_field_is_required_as_strict_mode_needs() -> None:
    with pytest.raises(ValidationError):
        JudgeVerdict.model_validate({"verdict": "pass", "reason": "r"})
    assert set(JudgeVerdict.model_json_schema()["required"]) == {
        "verdict",
        "failed_condition",
        "reason",
        "ending_starts_at",
    }


@pytest.mark.parametrize("judge_name", ALL_SCRIPT_JUDGE_NAMES)
def test_every_judge_step_is_pinned_to_the_anthropic_judge_model(
    judge_name: ScriptJudgeName,
) -> None:
    judge_pin = SCRIPT_JUDGE_PINS.steps[f"judge_{judge_name}"]
    assert judge_pin.model == "anthropic/claude-sonnet-5.5"
    assert judge_pin.provider == "anthropic"
    assert judge_pin.reasoning_effort == "medium"
    assert judge_pin == JUDGE_TRUE_PIN


def test_the_script_judge_pins_are_never_copied_onto_simones_briefs() -> None:
    for judge_name in ALL_SCRIPT_JUDGE_NAMES:
        assert f"judge_{judge_name}" not in PINS.steps


def test_the_improving_bars_are_ninety_percent() -> None:
    assert SCRIPT_JUDGE_MIN_FAILS_CAUGHT == 0.90
    assert SCRIPT_JUDGE_MIN_PASSES_KEPT == 0.90


# --- the locked (trusted) judges in config ------------------------------------------------------


def make_locked_hook_judge(
    *, model: str = "anthropic/claude-sonnet-5.5", reasoning_effort: str = "medium"
) -> LockedScriptJudge:
    return LockedScriptJudge(
        prompt_version=3,
        model=model,
        reasoning_effort=reasoning_effort,
        test_set=3,
        fails_in_test_set=11,
    )


def test_a_locked_judge_that_matches_its_step_pin_has_no_problems() -> None:
    locked_judges = {"hook_grabs_attention": make_locked_hook_judge()}

    assert find_locked_judge_problems(locked_judges, SCRIPT_JUDGE_PINS) == []


def test_a_locked_judge_whose_model_differs_from_its_step_pin_is_a_problem() -> None:
    locked_judges = {"hook_grabs_attention": make_locked_hook_judge(model="openai/gpt-6.2-sol")}

    problems = find_locked_judge_problems(locked_judges, SCRIPT_JUDGE_PINS)

    assert len(problems) == 1
    assert "hook_grabs_attention" in problems[0]
    assert "model" in problems[0]


def test_a_locked_judge_whose_reasoning_differs_from_its_step_pin_is_a_problem() -> None:
    locked_judges = {"hook_grabs_attention": make_locked_hook_judge(reasoning_effort="high")}

    problems = find_locked_judge_problems(locked_judges, SCRIPT_JUDGE_PINS)

    assert len(problems) == 1
    assert "reasoning" in problems[0]


def test_a_locked_judge_with_an_unknown_name_is_a_problem() -> None:
    locked_judges = {"hook_judge": make_locked_hook_judge()}

    problems = find_locked_judge_problems(locked_judges, SCRIPT_JUDGE_PINS)

    assert problems == ['"hook_judge" is not a scriptwriter judge name']


def test_a_judge_locked_on_a_local_file_is_a_problem() -> None:
    """Version 0 stands for a local file, whose wording was never tested."""
    locked_judge = replace(make_locked_hook_judge(), prompt_version=0)

    problems = find_locked_judge_problems({"hook_grabs_attention": locked_judge}, SCRIPT_JUDGE_PINS)

    assert len(problems) == 1
    assert "version 0" in problems[0]


def test_the_locked_judges_in_config_have_no_problems() -> None:
    assert find_locked_judge_problems(LOCKED_SCRIPT_JUDGES, SCRIPT_JUDGE_PINS) == []
