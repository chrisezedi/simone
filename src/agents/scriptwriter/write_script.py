"""Write one script: one model call for one brief, saved as its dataset item's output.

Where it sits in the flow: brief → model input → **script** → storyboard markdown → Langfuse.
``write_script_for_brief`` builds the model input from the brief, asks the model to fill in the
script form, and writes the storyboard markdown from the script. It raises on any failure;
``run_on_dataset`` turns a failure into a ``FailedScriptOutput`` so one bad brief never stops a
run.

Each brief's output is saved as its dataset item's output in Langfuse, in one of two shapes:
``{"status": "ok", "script": {...}, "storyboard_markdown": "..."}`` or
``{"status": "error", "error_detail": "..."}``.
"""

from typing import Literal, Protocol

from pydantic import BaseModel

from agents.scriptwriter.brief_to_model_input import UnvalidatedBrief, build_model_input_from_brief
from agents.scriptwriter.script_form import ScriptForm
from agents.scriptwriter.storyboard_markdown import build_storyboard_markdown
from core.llm.errors import StepName
from core.prompt_store import FetchedPrompt


class ScriptwriterLLMClient(Protocol):
    """The one method of Simone's ``LLMClient`` the scriptwriter uses (tests pass a fake)."""

    def structured[T: BaseModel](
        self, step: StepName, *, system: str, user: str, schema: type[T]
    ) -> T: ...


class ScriptOutput(BaseModel):
    """The output of a brief whose script was written: the script and its STORYBOARD.md text."""

    status: Literal["ok"] = "ok"
    script: ScriptForm
    storyboard_markdown: str


class FailedScriptOutput(BaseModel):
    """The output of a brief whose script could not be written: the reason."""

    status: Literal["error"] = "error"
    error_detail: str


# What one brief's dataset item gets as its output in Langfuse: either of the two above.
ScriptOutputForDatasetItem = ScriptOutput | FailedScriptOutput


def write_script_for_brief(
    unvalidated_brief: UnvalidatedBrief, *, llm_client: ScriptwriterLLMClient, prompt: FetchedPrompt
) -> ScriptOutput:
    """Write the script for one dataset item's brief, straight from Langfuse.

    ``prompt`` is the brief's own instructions, from ``script_prompt.build_script_prompt``.

    Raises ``InvalidBriefError`` for a brief it can't read, before any model call, and lets
    the client's ``LLMCallError`` through when the model call fails.
    """
    model_input_text = build_model_input_from_brief(unvalidated_brief)
    script = llm_client.structured(
        "write_script", system=prompt.text, user=model_input_text, schema=ScriptForm
    )
    return ScriptOutput(script=script, storyboard_markdown=build_storyboard_markdown(script))
