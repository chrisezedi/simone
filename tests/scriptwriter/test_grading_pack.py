"""The ending grading page for Gemini: the task, the rubric, and each script's frames.

The page holds only what the viewer gets (ADR 0031): every frame's scene, voiceover and
on-screen text. The script's planning fields, fact tags, frame titles and the brief stay out.
"""

import html
from datetime import UTC, datetime

from agents.scriptwriter.grading_pack import (
    EASY_TO_UNDERSTAND_ANSWER_SHAPE,
    EASY_TO_UNDERSTAND_FAIL_CONDITIONS,
    EASY_TO_UNDERSTAND_GRADING_RUBRIC,
    EASY_TO_UNDERSTAND_MAIN_POINT_TEST,
    EASY_TO_UNDERSTAND_QUESTION,
    EASY_TO_UNDERSTAND_UNCOMMON_WORDS,
    ENDING_ANSWER_SHAPE,
    ENDING_RUBRIC_CONDITIONS,
    ENDING_RUBRIC_EXAMPLES,
    render_ending_grading_pack,
    render_grading_pack,
)
from agents.scriptwriter.review_page_data import SavedScript, ScriptwriterRunDetails
from agents.scriptwriter.run_scripts import NumberedScript
from agents.scriptwriter.script_form import HardWord, ScriptForm, ScriptFrame

RUN_NAME = "scriptwriter-v3-on-stress-test-round-1 - 2026-12-02T10:00:00.000000Z"

# Distinctive text in every field the page must leave out.
PLANNING_HOOK_OPTION = "PLANNING-HOOK-OPTION-TWO"
PLANNING_HOOK_CHOICE_REASON = "PLANNING-HOOK-CHOICE-REASON"
PLANNING_ANSWER = "PLANNING-ANSWER"
PLANNING_CLOSING_LINE = "PLANNING-CLOSING-LINE"
PLANNING_HARD_WORD = "PLANNING-HARD-WORD"
PLANNING_NARRATION = "PLANNING-NARRATION"
PLANNING_MESSAGE = "PLANNING-MESSAGE"
PLANNING_ARC = "PLANNING-ARC"
FRAME_TITLE = "FRAME-TITLE-PAYOFF"
FACT_TAG = "FACT-TAG-Q7"


def make_frame(frame_name: str) -> ScriptFrame:
    return ScriptFrame(
        title=FRAME_TITLE,
        duration_seconds=4,
        scene=f"{frame_name} scene",
        voiceover=f"{frame_name} voiceover",
        on_screen_text=f"{frame_name} on-screen text",
        facts=[FACT_TAG],
    )


def make_saved_script(frames: list[ScriptFrame]) -> SavedScript:
    script_form = ScriptForm(
        hook_options=["first hook", PLANNING_HOOK_OPTION, "third hook"],
        hook_choice_reason=PLANNING_HOOK_CHOICE_REASON,
        chosen_hook="first hook",
        answer=PLANNING_ANSWER,
        closing_line=PLANNING_CLOSING_LINE,
        hard_words=[HardWord(word=PLANNING_HARD_WORD, how_it_is_said="plainly")],
        narration=PLANNING_NARRATION,
        message=PLANNING_MESSAGE,
        arc=PLANNING_ARC,
        frames=frames,
    )
    return SavedScript.model_validate(script_form.model_dump())


def gradable_script(number: int, topic: str, frames: list[ScriptFrame]) -> NumberedScript:
    return NumberedScript(
        number=number,
        topic=topic,
        trace_id=f"trace-{number}",
        saved_script=make_saved_script(frames),
        problem=None,
    )


def failed_script(number: int, topic: str, problem: str) -> NumberedScript:
    return NumberedScript(
        number=number, topic=topic, trace_id=f"trace-{number}", saved_script=None, problem=problem
    )


def run_details() -> ScriptwriterRunDetails:
    return ScriptwriterRunDetails(
        run_name=RUN_NAME,
        started_at=datetime(2026, 12, 2, 10, 0, tzinfo=UTC),
        model=None,
        provider=None,
        reasoning_effort=None,
        prompt_name_and_version=None,
    )


def three_scripts() -> list[NumberedScript]:
    return [
        failed_script(1, "Why did the 1904 marathon go so wrong?", "credits (402)"),
        gradable_script(
            2, "Do we use only 10% of our brains?", [make_frame("brain-1"), make_frame("brain-2")]
        ),
        gradable_script(3, "Can robots fold laundry?", [make_frame("robot-1")]),
    ]


def page_text_of(scripts: list[NumberedScript]) -> str:
    """The page with its HTML escapes undone, so plain text can be looked for."""
    return html.unescape(render_ending_grading_pack(run_details(), scripts))


# --- the task and the rubric ----------------------------------------------------------------------


def test_the_page_is_a_standalone_html_page_naming_the_run() -> None:
    page_html = render_ending_grading_pack(run_details(), three_scripts())

    assert page_html.startswith("<!doctype html>")
    assert "<title>" in page_html
    assert RUN_NAME in html.unescape(page_html)


def test_the_task_asks_for_the_ending_only_in_one_json_block_of_the_exact_shape() -> None:
    page_text = page_text_of(three_scripts())

    assert "ending_pays_off_hook" in page_text
    assert ENDING_ANSWER_SHAPE in page_text
    assert ENDING_ANSWER_SHAPE == (
        '[{"script": 1, "topic": "...", "grade": "pass" | "fail", '
        '"ending_starts_at": "...", "reason": "..."}]'
    )
    assert "one JSON block" in page_text


def test_the_task_says_a_fail_needs_a_reason_naming_the_condition_and_quoting_words() -> None:
    page_text = page_text_of(three_scripts())

    assert "reason" in page_text
    assert "names the condition" in page_text
    assert "quotes the words" in page_text
    assert "ending_starts_at" in page_text


def test_the_task_says_to_keep_the_numbers_shown_and_copy_each_topic_exactly() -> None:
    page_text = page_text_of(three_scripts())

    assert "copy its topic exactly" in page_text
    assert "the numbers shown" in page_text


def test_the_rubric_holds_its_three_conditions_and_its_examples() -> None:
    page_text = page_text_of(three_scripts())

    assert len(ENDING_RUBRIC_CONDITIONS) == 3
    for condition_name, condition_text in ENDING_RUBRIC_CONDITIONS:
        assert condition_name in page_text
        assert condition_text in page_text
    assert "It pays off the hook." in page_text
    assert "It's clear on its own." in page_text
    assert "It feels finished." in page_text
    assert len(ENDING_RUBRIC_EXAMPLES) == 4
    for ending, grade, why in ENDING_RUBRIC_EXAMPLES:
        assert ending in page_text
        assert grade in page_text
        assert why in page_text


# --- the scripts ----------------------------------------------------------------------------------


def test_each_gradable_script_shows_its_number_topic_and_every_frame_in_order() -> None:
    page_text = page_text_of(three_scripts())

    assert "Script 2" in page_text
    assert "Do we use only 10% of our brains?" in page_text
    assert "Script 3" in page_text
    brain_frame_texts = [
        "brain-1 scene",
        "brain-1 voiceover",
        "brain-1 on-screen text",
        "brain-2 scene",
        "brain-2 voiceover",
        "brain-2 on-screen text",
        "robot-1 scene",
        "robot-1 voiceover",
        "robot-1 on-screen text",
    ]
    positions = [page_text.index(frame_text) for frame_text in brain_frame_texts]
    assert positions == sorted(positions)
    assert page_text.index("Script 2") < page_text.index("brain-1 scene")
    assert page_text.index("Script 3") < page_text.index("robot-1 scene")


def test_each_frame_names_its_scene_voiceover_and_on_screen_text() -> None:
    page_text = page_text_of(three_scripts())

    assert "Frame 1" in page_text
    assert "Frame 2" in page_text
    assert "Scene" in page_text
    assert "Voiceover" in page_text
    assert "On-screen text" in page_text


def test_planning_fields_fact_tags_and_frame_titles_are_left_out() -> None:
    page_text = page_text_of(three_scripts())

    for left_out_text in [
        PLANNING_HOOK_OPTION,
        PLANNING_HOOK_CHOICE_REASON,
        PLANNING_ANSWER,
        PLANNING_CLOSING_LINE,
        PLANNING_HARD_WORD,
        PLANNING_NARRATION,
        PLANNING_MESSAGE,
        PLANNING_ARC,
        FRAME_TITLE,
        FACT_TAG,
    ]:
        assert left_out_text not in page_text


def test_a_failed_script_is_left_out_and_listed_at_the_end_with_its_problem() -> None:
    page_text = page_text_of(three_scripts())

    assert "Script 1" not in page_text
    not_included_at = page_text.index("Not included")
    assert not_included_at > page_text.index("robot-1 on-screen text")
    not_included_part = page_text[not_included_at:]
    assert "script 1" in not_included_part
    assert "Why did the 1904 marathon go so wrong?" in not_included_part
    assert "credits (402)" in not_included_part


def test_a_script_without_a_trace_id_is_left_out_and_listed() -> None:
    written_without_trace = NumberedScript(
        number=4,
        topic="Untraced topic",
        trace_id=None,
        saved_script=make_saved_script([make_frame("untraced")]),
        problem="no trace ID was saved",
    )

    page_text = page_text_of([*three_scripts(), written_without_trace])

    assert "untraced scene" not in page_text
    not_included_part = page_text[page_text.index("Not included") :]
    assert "script 4" in not_included_part
    assert "no trace ID was saved" in not_included_part


def test_a_failed_script_with_no_problem_recorded_still_says_something() -> None:
    no_problem_recorded = NumberedScript(
        number=1, topic="Quiet failure", trace_id="trace-1", saved_script=None, problem=None
    )

    page_text = page_text_of([no_problem_recorded])

    not_included_part = page_text[page_text.index("Not included") :]
    assert "Quiet failure" in not_included_part
    assert "None" not in not_included_part


def test_with_every_script_gradable_there_is_no_not_included_list() -> None:
    page_text = page_text_of(three_scripts()[1:])

    assert "Not included" not in page_text


def test_everything_from_the_run_is_escaped() -> None:
    dangerous = "<script>alert('x')</script>"
    hostile_frame = ScriptFrame(
        title="t",
        duration_seconds=1,
        scene=f"scene {dangerous}",
        voiceover=f"voiceover {dangerous}",
        on_screen_text=f"text {dangerous}",
        facts=[],
    )
    scripts = [
        gradable_script(1, f"topic {dangerous}", [hostile_frame]),
        failed_script(2, f"failed topic {dangerous}", f"problem {dangerous}"),
    ]

    page_html = render_ending_grading_pack(run_details(), scripts)

    assert "<script>" not in page_html
    assert "&lt;script&gt;" in page_html
    assert "problem &lt;script&gt;" in page_html


# --- the easy_to_understand page ------------------------------------------------------------------


def easy_page_text_of(scripts: list[NumberedScript]) -> str:
    return html.unescape(
        render_grading_pack(EASY_TO_UNDERSTAND_GRADING_RUBRIC, run_details(), scripts)
    )


def test_the_easy_page_asks_for_easy_to_understand_only_and_not_the_ending() -> None:
    page_text = easy_page_text_of(three_scripts())

    assert "Grade every script below on easy_to_understand only" in page_text
    assert "one JSON block" in page_text
    assert "ending_pays_off_hook" not in page_text
    assert "It pays off the hook." not in page_text


def test_the_easy_answer_shape_has_no_ending_starts_at() -> None:
    page_text = easy_page_text_of(three_scripts())

    assert EASY_TO_UNDERSTAND_ANSWER_SHAPE == (
        '[{"script": 1, "topic": "...", "grade": "pass" | "fail", "reason": "..."}]'
    )
    assert EASY_TO_UNDERSTAND_ANSWER_SHAPE in page_text
    assert "ending_starts_at" not in page_text


def test_the_easy_page_holds_the_question_the_main_point_test_and_the_uncommon_words_rule() -> None:
    page_text = easy_page_text_of(three_scripts())

    assert EASY_TO_UNDERSTAND_QUESTION in page_text
    assert EASY_TO_UNDERSTAND_MAIN_POINT_TEST in page_text
    assert "10% of our brains" in EASY_TO_UNDERSTAND_MAIN_POINT_TEST
    assert EASY_TO_UNDERSTAND_UNCOMMON_WORDS in page_text
    assert "NASA, Google or Wi-Fi" in EASY_TO_UNDERSTAND_UNCOMMON_WORDS
    assert "does not count" in EASY_TO_UNDERSTAND_UNCOMMON_WORDS


def test_the_easy_page_holds_both_fail_conditions_and_that_one_or_two_words_can_pass() -> None:
    page_text = easy_page_text_of(three_scripts())

    assert len(EASY_TO_UNDERSTAND_FAIL_CONDITIONS) == 2
    for fail_condition in EASY_TO_UNDERSTAND_FAIL_CONDITIONS:
        assert fail_condition in page_text
    assert "3 or more unexplained uncommon words" in page_text
    assert "fails the main point test" in page_text
    assert "One or two unexplained uncommon words can still pass." in page_text


def test_the_easy_task_says_a_fail_names_the_condition_and_quotes_each_uncommon_word() -> None:
    page_text = easy_page_text_of(three_scripts())

    assert "reason is required on a fail" in page_text
    assert "names the condition that failed" in page_text
    assert "each unexplained uncommon word" in page_text
    assert "quotes the words" in page_text
    assert "copy its topic exactly" in page_text
    assert "the numbers shown" in page_text


def test_the_easy_page_shows_the_same_frames_and_leaves_out_the_same_fields() -> None:
    page_text = easy_page_text_of(three_scripts())

    assert "brain-2 on-screen text" in page_text
    assert "robot-1 voiceover" in page_text
    assert "Script 1" not in page_text
    assert "credits (402)" in page_text[page_text.index("Not included") :]
    for left_out_text in [PLANNING_ANSWER, PLANNING_CLOSING_LINE, FRAME_TITLE, FACT_TAG]:
        assert left_out_text not in page_text


def test_the_easy_page_renders_a_script_saved_before_version_2() -> None:
    version_1_script = SavedScript.model_validate(
        {
            "message": "v1 message",
            "arc": "v1 arc",
            "frames": [make_frame("version-1").model_dump()],
        }
    )
    old_script = NumberedScript(
        number=1,
        topic="Old topic",
        trace_id="trace-1",
        saved_script=version_1_script,
        problem=None,
    )

    page_text = easy_page_text_of([old_script])

    assert "version-1 voiceover" in page_text
    assert "v1 message" not in page_text
