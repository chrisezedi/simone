"""The script form: the shape the model must fill in when it writes a script.

Where it sits in the flow: brief → model input → **script** → storyboard markdown → Langfuse.
The LLM client sends ``ScriptForm`` to the model as a strict JSON schema, and checks the answer
against it. Only the shape is enforced here: at least one frame, and each frame's duration a
finite number above 0. What the script says (its length, its fact IDs, its style) is not
checked in this version, because the owner reads the outputs first (ADR 0021).

A ``ScriptForm`` value is what the code calls the script. Field names here are what the model
sees and fills in through the pushed prompt, so they are not renamed for readability.

Two words that are easy to mix up:
- a **frame** is one section of the video, in order (``ScriptFrame``; HyperFrames' "## Frame");
- a **scene** is one field of a frame: what the viewer sees during it.
"""

from pydantic import BaseModel, ConfigDict, Field


class ScriptFrame(BaseModel):
    """One frame of the video: what is seen, heard and shown on screen."""

    # Strict mode needs every object closed to extra fields.
    model_config = ConfigDict(extra="forbid")

    title: str = Field(description="A short name for this frame, e.g. 'Hook'.")
    # gt=0 alone lets infinity through, so non-finite numbers are refused separately.
    duration_seconds: float = Field(
        gt=0,
        allow_inf_nan=False,
        description="How long this frame lasts, in seconds.",
    )
    scene: str = Field(description="What the viewer sees in this frame.")
    voiceover: str = Field(description="The exact words spoken in this frame.")
    on_screen_text: str = Field(description="The text shown on screen in this frame.")
    # Holds fact IDs, not fact texts. Named ``facts`` because the model fills it in and the
    # prompt and HyperFrames' ``- facts:`` line both use that name.
    facts: list[str] = Field(
        description="The IDs of the facts this frame states, e.g. ['C1']. Empty when none."
    )


class ScriptForm(BaseModel):
    """A whole script: its message, its story shape and its frames in order."""

    model_config = ConfigDict(extra="forbid")

    message: str = Field(description="One line: what the video is about.")
    arc: str = Field(description="The story's shape, e.g. 'Hook → Cause → Effect → Ending'.")
    frames: list[ScriptFrame] = Field(min_length=1, description="The frames, in order.")
