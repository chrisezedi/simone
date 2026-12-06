"""Guards on the wording of the scriptwriter prompt file, `prompts/scriptwriter/write_script.md`.

Version 4 (ADR 0041): a brief may carry the question the video answers. With one, the script
answers that question; without one, the instructions read as before and the scriptwriter
chooses the angle itself.
"""

import pytest

from tests.prompt_files import repo_prompt


@pytest.fixture(scope="module")
def prompt_text() -> str:
    return repo_prompt("scriptwriter/write_script").lower()


@pytest.mark.parametrize(
    "phrase",
    [
        # The input description names the optional question and says what it is.
        "the `topic`, sometimes a `question`, the `topic_type`",
        "the question this video answers",
        "chosen before the research, or typed by the owner",
        "never a claim of fact",
        '"the question" means the `question` when the brief has one',
        "the topic's question when it doesn't",
        # Rule 4: answer the given question, or the topic's question, from the brief's facts only.
        "when the brief has a `question`, answer that question",
        "otherwise answer the topic's question",
        "using only the brief's facts",
        "if the brief can't really answer the question, say so here in plain words",
        # The hook opens the question; rule 7 answers it clearly.
        "it creates curiosity about the question; it doesn't give the answer away",
        "**answer the question clearly.**",
        # Rule 8: answer the given question, or choose the angle as before.
        "answer the question. pick the facts and the order that answer it best, "
        "so the video builds to its payoff.",
        "you choose the angle",
        "decide which thread of the topic to pull and in what order",
    ],
)
def test_write_script_prompt_contains(prompt_text: str, phrase: str) -> None:
    assert phrase in prompt_text


def test_the_input_description_still_lists_every_brief_field(prompt_text: str) -> None:
    for field_name in ("`topic`", "`topic_type`", "`facts`", "`caveats`", "`question`"):
        assert field_name in prompt_text


def test_the_prompt_never_names_simones_own_answer_or_angle_as_input(prompt_text: str) -> None:
    # The scriptwriter is never sent Simone's answer, summary or key points (ADRs 0019, 0041).
    for field_name in ("`summary`", "`key_points`", "`angle`"):
        assert field_name not in prompt_text
