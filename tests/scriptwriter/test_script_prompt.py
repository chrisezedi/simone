"""Joining the scriptwriter's prompt files, and choosing how a video tells its story."""

from dataclasses import replace
from pathlib import Path

import pytest

from agents.scriptwriter.script_prompt import (
    ScriptPromptParts,
    ScriptPromptPartsError,
    build_script_prompt,
    does_question_ask_how_something_works,
    fill_gaps_in_rules,
)
from core.prompt_store import FetchedPrompt
from tests.prompt_files import repo_prompt
from tests.scriptwriter.small_script_prompts import SCRIPT_PROMPT_PARTS
from tests.scriptwriter.test_brief_to_model_input import airplane_mode_brief

PROMPT_BEFORE_THE_SPLIT = (
    Path(__file__).parent / "fixtures" / "write_script_prompt_before_the_split.md"
)


def repo_prompt_parts() -> ScriptPromptParts:
    """The three files in the repository's ``prompts/scriptwriter/`` folder."""
    names = ("script_rules", "why_story", "how_it_works_story")
    prompts = [
        FetchedPrompt(f"scriptwriter/{name}", 1, repo_prompt(f"scriptwriter/{name}"))
        for name in names
    ]
    return ScriptPromptParts(*prompts)


def test_a_why_video_gets_exactly_the_instructions_it_had_before_the_split() -> None:
    # When a shared rule or the why story is changed on purpose, change the saved copy with it.
    prompt = build_script_prompt({"topic": "Why do cats purr?"}, repo_prompt_parts())

    assert prompt.text.encode() == PROMPT_BEFORE_THE_SPLIT.read_bytes()


def test_a_how_it_works_video_gets_its_own_storytelling_and_no_gap_is_left() -> None:
    prompt = build_script_prompt({"topic": "How zips work"}, repo_prompt_parts())

    assert "## When the video explains how something works" in prompt.text
    assert "## When the brief has a `main_answer`" not in prompt.text
    assert "[[" not in prompt.text
    assert "=== " not in prompt.text


@pytest.mark.parametrize(
    "question",
    [
        "How solar panels work",
        "How Hydroelectric dams work",
        "how does a fridge work?",
        "How do vaccines work in the body?",
        "How the immune system works",
    ],
)
def test_a_question_about_how_something_works_is_recognised(question: str) -> None:
    assert does_question_ask_how_something_works(question)


@pytest.mark.parametrize(
    "question",
    [
        "Why do so many cultures have dragon stories",
        "Why don't my headphones work?",
        "How did the Apollo 11 astronauts get to the Moon and back?",
        "How did the first telephone work its way into homes?",
        "How fast are electric car sales growing in 2026?",
        "How many people work at night?",
        "How to work from home",
        "What is quantitative easing, and how does a central bank create money?",
        "is Japan's population really shrinking?",
        "",
    ],
)
def test_every_other_question_is_told_as_a_why_story(question: str) -> None:
    assert not does_question_ask_how_something_works(question)


def test_the_question_decides_before_the_topic() -> None:
    brief = {"topic": "How bridges work", "angle_question": "Why do bridges hum in the wind?"}

    assert build_script_prompt(brief, SCRIPT_PROMPT_PARTS).text.endswith("Say why.")


def test_a_blank_question_falls_back_to_the_topic() -> None:
    brief = {"topic": "How bridges work", "angle_question": "  "}

    assert build_script_prompt(brief, SCRIPT_PROMPT_PARTS).text.endswith("Say how.")


def test_a_whole_brief_can_be_read() -> None:
    brief = {**airplane_mode_brief(), "topic": "How airplane mode works"}

    assert build_script_prompt(brief, SCRIPT_PROMPT_PARTS).text.endswith("Say how.")


def test_the_name_and_version_say_which_files_were_used() -> None:
    prompt = build_script_prompt({"topic": "How bridges work"}, SCRIPT_PROMPT_PARTS)

    assert prompt.name == "scriptwriter/script_rules v4 + scriptwriter/how_it_works_story"
    assert prompt.version == 3


def test_a_brief_that_cannot_be_read_gets_the_why_story() -> None:
    assert build_script_prompt({"topic": 1}, SCRIPT_PROMPT_PARTS).text.endswith("Say why.")


def test_each_part_fills_the_gap_with_its_name() -> None:
    rules = "Start.\n1. [[ANSWER RULE]]\n2. [[LENGTH RULE]]\nEnd."
    story = "=== LENGTH RULE ===\nShort.\n=== ANSWER RULE ===\nOne.\n\nTwo.\n"

    assert fill_gaps_in_rules(rules, story) == "Start.\n1. One.\n\nTwo.\n2. Short.\nEnd."


@pytest.mark.parametrize("story", ["Say why.", "=== ENDING ===\nStop.\n"])
def test_a_story_file_that_does_not_fit_the_rules_is_refused(story: str) -> None:
    why_story = replace(SCRIPT_PROMPT_PARTS.why_story, text=story)

    with pytest.raises(ScriptPromptPartsError, match="STORYTELLING"):
        build_script_prompt({"topic": "x"}, replace(SCRIPT_PROMPT_PARTS, why_story=why_story))
