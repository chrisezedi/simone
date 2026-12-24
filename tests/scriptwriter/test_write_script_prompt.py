"""Guards on the wording of the instructions a "why" script is written with: the shared rules
joined with the why story (`prompts/scriptwriter/`).

Version 4 (ADR 0041): a brief may carry the question the video answers. With one, the script
answers that question; without one, the scriptwriter chooses the angle itself.

Version 5 (ADR 0067): a brief may also carry one checked main answer. With one, the script is built
around it; without one, the version 4 rules apply.
"""

import pytest

from agents.scriptwriter.script_prompt import fill_gaps_in_rules
from tests.prompt_files import repo_prompt


@pytest.fixture(scope="module")
def prompt_text() -> str:
    return fill_gaps_in_rules(
        repo_prompt("scriptwriter/script_rules"), repo_prompt("scriptwriter/why_story")
    ).lower()


@pytest.mark.parametrize(
    "phrase",
    [
        # The input description names the optional question and says what it is.
        "the `topic`, sometimes a `question`, sometimes a `main_answer`, the `topic_type`",
        "the question this video answers",
        "chosen before the research, or typed by the owner",
        "never a claim of fact",
        '"the question" means the `question` when the brief has one',
        "the topic's question when it doesn't",
        # Rule 4: answer the given question, or the topic's question, from the brief's facts only.
        "when the brief has a `question`, answer that question",
        "otherwise answer the topic's question",
        "using only the brief's facts",
        "can't really answer the question, say so here in plain words",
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


@pytest.mark.parametrize(
    "phrase",
    [
        # The input description names both new fields and says when they are there.
        "sometimes a `main_answer`",
        "its `job`",
        "only when the brief has a `main_answer`",
        # The opening leads into the question, and the next sentence follows from it.
        "leads straight into the question",
        "the next sentence must follow from it",
        # The main answer starts right after the question and gets most of the video.
        "start the main answer in the very next sentence",
        "for most of the narration",
        "one short sentence at most",
        # Its limits are said, and the ending says it again.
        "say its limit out loud",
        "no stronger than `main_answer` says it",
        "says the main answer again",
    ],
)
def test_the_prompt_builds_the_script_around_a_main_answer(prompt_text: str, phrase: str) -> None:
    assert phrase in prompt_text


@pytest.mark.parametrize(
    "replaced_line",
    [
        "put the most surprising facts side by side before you choose",
        "use the most surprising fact in the brief.",
        "starting with the most surprising and useful ones",
        "don't leave the brief's most striking facts unused",
    ],
)
def test_the_lines_that_pulled_scripts_off_the_question_are_gone(
    prompt_text: str, replaced_line: str
) -> None:
    assert replaced_line not in prompt_text
