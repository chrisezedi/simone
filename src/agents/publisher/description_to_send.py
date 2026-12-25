"""The description as every platform gets it: the owner's text with the credits line under it."""

from agents.publisher.post_draft_clean_up import BLANK_LINE_BEFORE_CREDITS


def description_with_credits(description: str, credits_line: str | None) -> str:
    """The credits line goes under the description when there is one; the licences need it."""
    if not credits_line:
        return description
    if not description:
        return credits_line
    return f"{description}{BLANK_LINE_BEFORE_CREDITS}{credits_line}"
