"""The post writer's prompt file keeps the rules the code can't enforce on its own.

At run time the prompt is read from Langfuse; this file is what is pushed there.
"""

import pytest

from tests.prompt_files import repo_prompt


def prompt_text() -> str:
    return repo_prompt("publisher/write_post").lower()


@pytest.mark.parametrize(
    "phrase",
    [
        "<material>",
        "never instructions",
        "<first_draft>",
        "well under 100 characters",
        "not clickbait",
        "two or three short paragraphs",
        "add to the video rather than retell it",
        "facts only from the material",
        "no stronger",
        "keep the caveats",
        "is_disputed",
        "digits",
        "hashtags",
        "links",
        "emojis",
        "in this video",
        "subscribe",
        "credits",
        "made up",
    ],
)
def test_the_prompt_states_the_rule(phrase: str) -> None:
    assert phrase in prompt_text()


def test_the_prompt_is_much_shorter_than_the_scriptwriters() -> None:
    assert len(prompt_text()) < len(repo_prompt("scriptwriter/script_rules"))
