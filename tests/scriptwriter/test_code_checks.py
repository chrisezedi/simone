"""Tests for the four code checks: plain functions, no Langfuse (spec 2026-12-01, ADR 0022)."""

import pytest

from agents.scriptwriter.code_checks import (
    CODE_CHECK_NAMES,
    CheckResult,
    check_fact_tags_exist_in_brief,
    check_length_within_60_to_120_seconds,
    check_on_screen_text_is_short,
    check_voiceover_fits_frame_duration,
    count_words,
)
from agents.scriptwriter.script_form import ScriptFrame
from tests.scriptwriter.test_storyboard_markdown import make_frame


def frames_lasting(*durations_in_seconds: float) -> list[ScriptFrame]:
    """Frames with these durations, each with a short voiceover that fits easily."""
    return [
        make_frame(duration_seconds=duration_in_seconds, voiceover="Short line.")
        for duration_in_seconds in durations_in_seconds
    ]


# --- counting words -------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "expected_word_count"),
    [
        ("Vox had fifty-two seats", 4),
        ("It goes back to 1999.", 5),
        ("Wait — what?", 2),
        ("", 0),
        ("   ", 0),
        ("one\ntwo\tthree", 3),
        ("… & —", 0),
    ],
)
def test_a_word_is_any_piece_between_whitespace_with_a_letter_or_digit(
    text: str, expected_word_count: int
) -> None:
    assert count_words(text) == expected_word_count


# --- every check says its name and its limit ------------------------------------------------------


def test_the_four_checks_are_named_in_the_order_the_page_shows_them() -> None:
    assert CODE_CHECK_NAMES == (
        "fact_tags_exist_in_brief",
        "length_within_60_to_120_seconds",
        "voiceover_fits_frame_duration",
        "on_screen_text_is_short",
    )


def test_a_passing_check_has_no_reason_but_always_says_its_limit() -> None:
    result = check_on_screen_text_is_short([make_frame(on_screen_text="Bluetooth stays on?")])

    assert result == CheckResult(
        check_name="on_screen_text_is_short",
        passed=True,
        reason=None,
        limit="at most 6 words",
    )


# --- fact_tags_exist_in_brief ---------------------------------------------------------------------


def test_fact_tags_that_are_all_in_the_brief_pass() -> None:
    frames = [make_frame(facts=["C1", "C4"]), make_frame(facts=[])]

    result = check_fact_tags_exist_in_brief(frames, fact_ids_in_brief={"C1", "C4", "C9"})

    assert result.passed
    assert result.check_name == "fact_tags_exist_in_brief"
    assert result.limit == "every fact tag is a fact in the brief"


def test_a_tag_missing_from_the_brief_fails_and_names_its_frame() -> None:
    frames = [make_frame(facts=["C1"]), make_frame(facts=["C1"]), make_frame(facts=["C99"])]

    result = check_fact_tags_exist_in_brief(frames, fact_ids_in_brief={"C1"})

    assert not result.passed
    assert result.reason == "Frame 3 tags C99, which isn't in the brief"


def test_every_frame_with_missing_tags_is_listed() -> None:
    frames = [make_frame(facts=["C98", "C99", "C1"]), make_frame(facts=["C97"])]

    result = check_fact_tags_exist_in_brief(frames, fact_ids_in_brief={"C1"})

    assert result.reason == (
        "Frame 1 tags C98 and C99, which aren't in the brief; "
        "Frame 2 tags C97, which isn't in the brief"
    )


def test_tags_are_cleaned_the_way_the_storyboard_cleans_them() -> None:
    # " C1 " is written as "C1" in the storyboard, and an empty tag is left out.
    frames = [make_frame(facts=[" C1 ", "", "  "])]

    assert check_fact_tags_exist_in_brief(frames, fact_ids_in_brief={"C1"}).passed


def test_a_tag_repeated_in_one_frame_is_named_once() -> None:
    frames = [make_frame(facts=["C99", "C99"])]

    result = check_fact_tags_exist_in_brief(frames, fact_ids_in_brief=set())

    assert result.reason == "Frame 1 tags C99, which isn't in the brief"


# --- length_within_60_to_120_seconds --------------------------------------------------------------


@pytest.mark.parametrize("durations", [(30.0, 30.0), (60.0, 60.0), (45.5, 29.5)])
def test_a_script_from_60_to_120_seconds_passes_ends_included(durations: tuple[float, ...]) -> None:
    result = check_length_within_60_to_120_seconds(frames_lasting(*durations))

    assert result.passed
    assert result.limit == "60 to 120 seconds"


def test_a_script_under_60_seconds_fails_with_its_total() -> None:
    result = check_length_within_60_to_120_seconds(frames_lasting(30.0, 28.2))

    assert not result.passed
    assert result.reason == "Total length 58.2 s"


def test_a_script_over_120_seconds_fails_with_its_total() -> None:
    result = check_length_within_60_to_120_seconds(frames_lasting(60.0, 60.1))

    assert result.reason == "Total length 120.1 s"


def test_the_length_is_the_storyboards_rounded_total() -> None:
    # 59.96 s would round to 60.0 s per frame as written, so the storyboard says 60 and it passes.
    assert check_length_within_60_to_120_seconds(frames_lasting(59.96)).passed


# --- voiceover_fits_frame_duration ----------------------------------------------------------------


def test_a_voiceover_at_exactly_3_words_a_second_passes() -> None:
    frames = [make_frame(duration_seconds=2.0, voiceover="one two three four five six")]

    result = check_voiceover_fits_frame_duration(frames)

    assert result.passed
    assert result.limit == "at most 3 words a second"


def test_a_rushed_frame_fails_with_its_words_time_and_pace() -> None:
    frames = [
        make_frame(duration_seconds=4.0, voiceover="This one is fine."),
        make_frame(
            duration_seconds=2.5,
            voiceover="Vox had fifty-two seats, bringing the two parties together",
        ),
    ]

    result = check_voiceover_fits_frame_duration(frames)

    assert not result.passed
    assert result.reason == "Frame 2: 9 words in 2.5 s (3.6 a second)"


def test_every_rushed_frame_is_listed() -> None:
    frames = [
        make_frame(duration_seconds=1.0, voiceover="one two three four"),
        make_frame(duration_seconds=1.0, voiceover="ok"),
        make_frame(duration_seconds=1.0, voiceover="one two three four five"),
    ]

    result = check_voiceover_fits_frame_duration(frames)

    assert result.reason == (
        "Frame 1: 4 words in 1 s (4 a second); Frame 3: 5 words in 1 s (5 a second)"
    )


def test_a_frame_with_no_voiceover_passes() -> None:
    assert check_voiceover_fits_frame_duration([make_frame(voiceover="")]).passed


def test_the_pace_uses_the_frames_duration_as_the_storyboard_writes_it() -> None:
    # 0.04 s is written as 0.1 s (the shortest frame), so 1 word needs 10 words a second.
    frames = [make_frame(duration_seconds=0.04, voiceover="Hi")]

    result = check_voiceover_fits_frame_duration(frames)

    assert result.reason == "Frame 1: 1 word in 0.1 s (10 a second)"


# --- on_screen_text_is_short ----------------------------------------------------------------------


def test_on_screen_text_of_exactly_6_words_passes() -> None:
    frames = [make_frame(on_screen_text="A possible first since democracy returned")]

    assert check_on_screen_text_is_short(frames).passed


def test_long_on_screen_text_fails_quoting_the_text_and_its_word_count() -> None:
    frames = [
        make_frame(on_screen_text="Short"),
        make_frame(on_screen_text="A possible first since democracy returned to Spain"),
    ]

    result = check_on_screen_text_is_short(frames)

    assert not result.passed
    assert result.reason == (
        "Frame 2: 'A possible first since democracy returned to Spain' (8 words)"
    )


def test_a_frame_with_no_on_screen_text_passes() -> None:
    assert check_on_screen_text_is_short([make_frame(on_screen_text="")]).passed
