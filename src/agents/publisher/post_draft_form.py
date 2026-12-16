"""The post draft form: the shape the model must fill in when it writes a post.

The LLM client sends ``PostDraftForm`` to the model as a strict JSON schema and checks the
answer against it. Only the shape is enforced here; the limits (100 characters, no ``<``) are
kept by the code's clean-up afterwards (``post_draft_clean_up``).

The order matters: the model writes the title first, then the description.
"""

from pydantic import BaseModel, ConfigDict, Field


class PostDraftForm(BaseModel):
    """A post's title and description, in the order the model writes them."""

    # Strict mode needs every object closed to extra fields.
    model_config = ConfigDict(extra="forbid")

    title: str = Field(
        description=(
            "The post's title: makes a stranger curious, is true, and is well under 100 characters."
        )
    )
    description: str = Field(
        description=(
            "Two or three short paragraphs that add to the video rather than retell it, in "
            "plain everyday words. No hashtags, no links, no emojis."
        )
    )
