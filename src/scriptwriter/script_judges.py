"""The scriptwriter judges: what each judge answers, and the one model call it makes.

Where it sits in the flow: saved script → ``judge_input.build_judge_input`` → **a judge** →
``JudgeVerdict``. Each judge grades one rubric section
(docs/rubrics/2026-12-01-scriptwriter-rubric.md) with its own prompt, fetched from Langfuse
as ``scriptwriter-judges/<judge name>``.

Every judge has its own step name (``judge_<judge name>``), so each judge's cost and model
show separately in Langfuse, and each step is pinned in ``config.SCRIPT_JUDGE_PINS``.
"""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from scriptwriter.write_script import ScriptwriterLLMClient
from simone.llm.errors import StepName
from simone.pipeline.prompt_store import FetchedPrompt

ScriptJudgeName = Literal[
    "easy_to_understand",
    "hook_grabs_attention",
    "ending_pays_off_hook",
    "script_grounding",
]

ALL_SCRIPT_JUDGE_NAMES: tuple[ScriptJudgeName, ...] = (
    "easy_to_understand",
    "hook_grabs_attention",
    "ending_pays_off_hook",
    "script_grounding",
)

# Spelled out rather than built as f"judge_{name}", so mypy checks every step is a StepName.
JUDGE_STEP_BY_JUDGE_NAME: dict[ScriptJudgeName, StepName] = {
    "easy_to_understand": "judge_easy_to_understand",
    "hook_grabs_attention": "judge_hook_grabs_attention",
    "ending_pays_off_hook": "judge_ending_pays_off_hook",
    "script_grounding": "judge_script_grounding",
}


class JudgeVerdict(BaseModel):
    """One judge's answer on one script.

    Every field is required and extra fields are refused, as OpenAI strict mode needs (the
    same as ``ScriptForm``); a field that doesn't apply is null, not missing.
    """

    model_config = ConfigDict(extra="forbid")

    verdict: Literal["pass", "fail"] = Field(description="Whether the script passes.")
    failed_condition: int | None = Field(
        description="On a fail, the number of the first condition that doesn't hold. Null on "
        "a pass."
    )
    reason: str = Field(
        description="Always given. On a fail, names the condition and quotes the words."
    )
    ending_starts_at: str | None = Field(
        description="The ending judge only: the words where the ending starts. Null otherwise."
    )


def judge_script(
    judge_name: ScriptJudgeName,
    judge_input_text: str,
    *,
    llm_client: ScriptwriterLLMClient,
    prompt: FetchedPrompt,
) -> JudgeVerdict:
    """Ask one judge for its verdict on one script's judge input, in one model call.

    Lets the client's ``LLMCallError`` through when the call fails; the caller decides what a
    failed judge call means (the test command shows it as "couldn't judge").
    """
    return llm_client.structured(
        JUDGE_STEP_BY_JUDGE_NAME[judge_name],
        system=prompt.text,
        user=judge_input_text,
        schema=JudgeVerdict,
    )
