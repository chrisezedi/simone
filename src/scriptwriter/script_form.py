"""The script form: the shape the model must fill in when it writes a script.

Where it sits in the flow: brief → model input → **script** → storyboard markdown → Langfuse.
The LLM client sends ``ScriptForm`` to the model as a strict JSON schema, and checks the answer
against it. Only the shape is enforced here: exactly three hook options, at least one frame,
and each frame's duration a finite number above 0. What the script says (its length, its fact
IDs, its style) is not checked in this version, because the owner reads the outputs first
(ADR 0021).

The order of ``ScriptForm``'s fields matters. Structured output writes the fields in the
schema's order, so the model first drafts three hooks and picks one, then answers the topic's
question in one sentence, then writes the whole voiceover as one flowing narration, and only
then cuts it into frames. That way the frames follow one story instead of being a list of
facts (version 2 of the scriptwriter, docs/review/2026-12-01-scriptwriter-baseline-review.md).

Scripts written before version 2 have no hook options, answer or narration. The review page
reads them with its own model (``review_page_data.SavedScript``), so every field here stays
required, as OpenAI strict mode needs.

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


# How many opening lines the model drafts before it picks the one the script opens with.
HOOK_OPTION_COUNT = 3


class ScriptForm(BaseModel):
    """A whole script: its hook, its answer, its narration, its message, its story shape and
    its frames in order. The fields are in the order the model must think about them."""

    model_config = ConfigDict(extra="forbid")

    # Strict mode accepts minItems and maxItems on a list, so "exactly three" is in the schema.
    hook_options: list[str] = Field(
        min_length=HOOK_OPTION_COUNT,
        max_length=HOOK_OPTION_COUNT,
        description=(
            "Three different opening lines the video could start with. Each is one complete, "
            "plain sentence that makes sense with sound alone and makes the viewer curious."
        ),
    )
    chosen_hook: str = Field(
        description=(
            "The opening line the script starts with: the strongest of the three options, "
            "word for word or improved."
        )
    )
    answer: str = Field(
        description=(
            "One plain sentence that answers the topic's question, using only the brief's "
            "facts. If the facts can't answer it, say that the brief can't answer it."
        )
    )
    narration: str = Field(
        description=(
            "The whole voiceover, written as one flowing piece from the chosen hook to the "
            "end, before it is cut into frames."
        )
    )
    message: str = Field(description="One line: what the video is about.")
    arc: str = Field(description="The story's shape, e.g. 'Hook → Cause → Effect → Ending'.")
    frames: list[ScriptFrame] = Field(
        min_length=1,
        description="The narration cut into frames, in order; together they speak it all.",
    )
