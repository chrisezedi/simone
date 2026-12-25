"""The rules for a post's text, and the sentence for each one that is broken.

One text goes to every platform. YouTube needs a title and takes a description of 5,000
characters; Instagram takes no title and 2,200 characters. Both limits count the credits line and
the blank line above it.
"""

from collections.abc import Collection

from agents.publisher.description_to_send import description_with_credits
from agents.publisher.post_draft_clean_up import DESCRIPTION_LIMIT, TITLE_LIMIT
from core.db.post_deliveries_repo import PostPlatform

INSTAGRAM_DESCRIPTION_LIMIT = 2200

TITLE_IS_EMPTY = "The title can't be empty."
TITLE_TOO_LONG = f"The title can be at most {TITLE_LIMIT} characters."
DESCRIPTION_TOO_LONG = f"The description can be at most {DESCRIPTION_LIMIT:,} characters."
DESCRIPTION_WITH_CREDITS_TOO_LONG = (
    f"The description and the credits line under it can be at most {DESCRIPTION_LIMIT:,} "
    "characters together."
)
DESCRIPTION_TOO_LONG_FOR_INSTAGRAM = (
    f"For Instagram, the description can be at most {INSTAGRAM_DESCRIPTION_LIMIT:,} characters. "
    "Shorten it, or untick Instagram."
)
DESCRIPTION_WITH_CREDITS_TOO_LONG_FOR_INSTAGRAM = (
    "For Instagram, the description and the credits line under it can be at most "
    f"{INSTAGRAM_DESCRIPTION_LIMIT:,} characters together. Shorten it, or untick Instagram."
)
ANGLE_BRACKETS_REFUSED = "The title and description can't contain < or >."


def sentence_for_title(title: str, *, is_needed: bool) -> str | None:
    """Why this title is refused, or ``None``. A title nobody gets may be empty, but is still
    stored, so it can't be too long."""
    if is_needed and not title.strip():
        return TITLE_IS_EMPTY
    return TITLE_TOO_LONG if len(title) > TITLE_LIMIT else None


def sentence_for_description(
    description: str, credits_line: str | None, *, goes_to_instagram: bool
) -> str | None:
    """Why this description is refused, or ``None``."""
    limit = INSTAGRAM_DESCRIPTION_LIMIT if goes_to_instagram else DESCRIPTION_LIMIT
    if len(description_with_credits(description, credits_line)) <= limit:
        return None
    if goes_to_instagram:
        return (
            DESCRIPTION_WITH_CREDITS_TOO_LONG_FOR_INSTAGRAM
            if credits_line
            else DESCRIPTION_TOO_LONG_FOR_INSTAGRAM
        )
    return DESCRIPTION_WITH_CREDITS_TOO_LONG if credits_line else DESCRIPTION_TOO_LONG


def sentence_for_angle_brackets(title: str, description: str) -> str | None:
    """YouTube refuses ``<`` and ``>``, and the text is the same for every platform."""
    has_brackets = any(mark in text for text in (title, description) for mark in "<>")
    return ANGLE_BRACKETS_REFUSED if has_brackets else None


def sentence_for_text_to_post(
    title: str, description: str, credits_line: str | None, platforms: Collection[PostPlatform]
) -> str | None:
    """Why this text can't go to these platforms, or ``None`` when it can."""
    return (
        sentence_for_title(title, is_needed="youtube" in platforms)
        or sentence_for_description(
            description, credits_line, goes_to_instagram="instagram" in platforms
        )
        or sentence_for_angle_brackets(title, description)
    )
