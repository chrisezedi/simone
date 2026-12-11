"""Tests for the storyboard markdown: the STORYBOARD.md text written from a script.

Besides checking the exact layout, these tests read the markdown back with HyperFrames' own
rules, ported to Python below, so a script can never be written in a way HyperFrames misreads.
"""

import math
import re
from decimal import Decimal

import pytest

from agents.scriptwriter.script_form import ScriptForm, ScriptFrame
from agents.scriptwriter.storyboard_markdown import (
    add_up_rounded_frame_durations,
    build_storyboard_markdown,
    clean_fact_ids,
    decimal_seconds_to_text,
    format_seconds,
)
from tests.scriptwriter.test_script_form import make_script_form

EM_DASH = "\N{EM DASH}"

# --- HyperFrames' parsing rules, ported from @hyperframes/core 0.9.58 ------------------------
# Source: ~/.claude/plugins/cache/hyperframes/hyperframes/0.9.58/packages/core/src/storyboard/
# parseStoryboard.ts. JavaScript and Python regexes differ, so each port keeps JS's meaning:
# JS `\w` and `\d` are ASCII only, and JS `.` also stops at \r, U+2028 and U+2029.

# parseStoryboard.ts:49  FRAME_HEADING_RE = /^(#{2,3})[ \t]+(?:frame|beat|scene)\b/i
HYPERFRAMES_FRAME_HEADING_PATTERN = re.compile(
    r"^(#{2,3})[ \t]+(?:frame|beat|scene)(?![A-Za-z0-9_])", re.IGNORECASE
)
# parseStoryboard.ts:55  META_RE = /^\s*[-*]\s+([A-Za-z_][\w-]*)\s*:\s*(.+?)\s*$/
HYPERFRAMES_FIELD_LINE_PATTERN = re.compile(
    r"^\s*[-*]\s+([A-Za-z_][A-Za-z0-9_-]*)\s*:\s*([^\n\r\u2028\u2029]+?)\s*\Z"
)
# parseStoryboard.ts:59  DURATION_NUM_RE = /(\d+(?:\.\d+)?)/
HYPERFRAMES_DURATION_NUMBER_PATTERN = re.compile(r"([0-9]+(?:\.[0-9]+)?)")


def split_lines_the_way_hyperframes_does(markdown: str) -> list[str]:
    # parseStoryboard.ts:133 and :195 split on /\r?\n/ only, unlike Python's splitlines().
    return re.split(r"\r?\n", markdown)


def strip_quotes_the_way_hyperframes_does(value: str) -> str:
    # parseStoryboard.ts:347 stripQuotes: removes one matching outer pair, no escapes.
    is_wrapped_in_double_quotes = value.startswith('"') and value.endswith('"')
    is_wrapped_in_single_quotes = value.startswith("'") and value.endswith("'")
    if len(value) >= 2 and (is_wrapped_in_double_quotes or is_wrapped_in_single_quotes):
        return value[1:-1]
    return value


def read_top_block_lines(markdown: str) -> list[str]:
    lines = split_lines_the_way_hyperframes_does(markdown)
    assert lines[0] == "---"
    closing_line_number = lines.index("---", 1)
    return lines[1:closing_line_number]


def read_top_block_value(markdown: str, key: str) -> str:
    # parseFrontmatterEntries: the key is everything before the first colon.
    for line in read_top_block_lines(markdown):
        key_text, _, value_text = line.partition(":")
        if key_text.strip().lower() == key:
            return strip_quotes_the_way_hyperframes_does(value_text.strip())
    raise AssertionError(f"no {key} in the top block")


def read_frame_fields(markdown: str) -> list[dict[str, str]]:
    """Each frame's `- key: value` lines, read the way HyperFrames reads them."""
    fields_of_each_frame: list[dict[str, str]] = []
    for line in split_lines_the_way_hyperframes_does(markdown):
        if HYPERFRAMES_FRAME_HEADING_PATTERN.match(line):
            fields_of_each_frame.append({})
            continue
        field_match = HYPERFRAMES_FIELD_LINE_PATTERN.match(line)
        if field_match and fields_of_each_frame:
            fields_of_each_frame[-1][field_match.group(1).lower()] = field_match.group(2)
    return fields_of_each_frame


def frame_lines_after_the_top_block(markdown: str) -> list[str]:
    lines = split_lines_the_way_hyperframes_does(markdown)
    closing_line_number = lines.index("---", 1)
    return lines[closing_line_number + 1 :]


def assert_hyperframes_reads_every_field_line(markdown: str) -> None:
    for line in frame_lines_after_the_top_block(markdown):
        if line.startswith("- "):
            assert HYPERFRAMES_FIELD_LINE_PATTERN.match(line), f"HyperFrames skips: {line!r}"


# --- building scripts --------------------------------------------------------------------


def make_frame(
    *,
    title: str = "Hook",
    duration_seconds: float = 3.0,
    scene: str = "A phone with the airplane icon lit.",
    voiceover: str = "Airplane mode doesn't always turn off Bluetooth.",
    on_screen_text: str = "Bluetooth stays on?",
    facts: list[str] | None = None,
) -> ScriptFrame:
    fact_ids_stated_in_frame = ["C1"] if facts is None else facts
    return ScriptFrame(
        title=title,
        duration_seconds=duration_seconds,
        scene=scene,
        voiceover=voiceover,
        on_screen_text=on_screen_text,
        facts=fact_ids_stated_in_frame,
    )


def make_script(
    frames: list[ScriptFrame], *, message: str = "Airplane mode", arc: str = "Hook, Ending"
) -> ScriptForm:
    return make_script_form(message=message, arc=arc, frames=frames)


# --- format_seconds ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("seconds", "expected_text"),
    [
        (3.0, "3"),
        (2.5, "2.5"),
        (2.95, "3"),
        (2.94, "2.9"),
        (0.04, "0"),
        (0.05, "0.1"),
        (0.15, "0.2"),
        (0.25, "0.3"),
        (2.25, "2.3"),
        (0.1 + 0.2, "0.3"),
        (0.0, "0"),
        (-0.0, "0"),
        (12.0, "12"),
        (1e20, "100000000000000000000"),
        (1e30, "1" + "0" * 30),
        (1e-20, "0"),
    ],
)
def test_format_seconds_rounds_to_a_tenth_half_up_with_no_trailing_zero_or_exponent(
    seconds: float, expected_text: str
) -> None:
    assert format_seconds(seconds) == expected_text


@pytest.mark.parametrize("bad_seconds", [-0.1, -3.0, math.inf, -math.inf, math.nan])
def test_format_seconds_refuses_negative_or_not_finite_seconds(bad_seconds: float) -> None:
    with pytest.raises(ValueError, match="seconds"):
        format_seconds(bad_seconds)


# --- layout ------------------------------------------------------------------------------


def test_a_two_frame_script_is_written_in_the_exact_storyboard_layout() -> None:
    script = make_script(
        [
            make_frame(title="Hook", duration_seconds=3.0, facts=["C1", "C4"]),
            make_frame(
                title="Ending",
                duration_seconds=2.5,
                scene="The phone goes dark.",
                voiceover="Check your settings.",
                on_screen_text="Check settings",
                facts=[],
            ),
        ],
        message="Airplane mode isn't what you think",
        arc="Hook, Ending",
    )

    assert build_storyboard_markdown(script) == (
        "---\n"
        "format: 1080x1920\n"
        "duration: 5.5s\n"
        'message: "Airplane mode isn\'t what you think"\n'
        "arc: Hook, Ending\n"
        "---\n"
        "\n"
        f"## Frame 1 {EM_DASH} Hook\n"
        "- duration: 3s\n"
        "- scene: A phone with the airplane icon lit.\n"
        '- voiceover: "Airplane mode doesn\'t always turn off Bluetooth."\n'
        "- on_screen_text: Bluetooth stays on?\n"
        "- facts: C1, C4\n"
        "\n"
        f"## Frame 2 {EM_DASH} Ending\n"
        "- duration: 2.5s\n"
        "- scene: The phone goes dark.\n"
        '- voiceover: "Check your settings."\n'
        "- on_screen_text: Check settings\n"
        "- facts: none\n"
    )


def test_frames_are_numbered_from_one_in_order() -> None:
    script = make_script([make_frame(title="A"), make_frame(title="B"), make_frame(title="C")])

    headings = [
        line
        for line in build_storyboard_markdown(script).split("\n")
        if HYPERFRAMES_FRAME_HEADING_PATTERN.match(line)
    ]

    assert headings == [
        f"## Frame 1 {EM_DASH} A",
        f"## Frame 2 {EM_DASH} B",
        f"## Frame 3 {EM_DASH} C",
    ]


def test_the_storyboard_never_uses_the_caption_field_name() -> None:
    markdown = build_storyboard_markdown(make_script([make_frame()]))

    assert "caption" not in markdown


def test_a_frame_with_no_facts_is_written_as_none() -> None:
    markdown = build_storyboard_markdown(make_script([make_frame(facts=[])]))

    assert read_frame_fields(markdown)[0]["facts"] == "none"


def test_a_frame_with_several_facts_lists_them_separated_by_commas() -> None:
    markdown = build_storyboard_markdown(make_script([make_frame(facts=["C1", "C4"])]))

    assert read_frame_fields(markdown)[0]["facts"] == "C1, C4"


# --- durations ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("frame_durations", "expected_total"),
    [
        ([3.0, 2.5], "5.5"),
        ([0.1, 0.2], "0.3"),
        ([2.95, 2.95], "6"),
        ([0.04, 0.04, 0.04], "0.3"),
        ([0.15, 0.15], "0.4"),
        ([1e30, 0.3], "1" + "0" * 30 + ".3"),
    ],
)
def test_the_total_duration_is_the_sum_of_the_frame_durations_as_written(
    frame_durations: list[float], expected_total: str
) -> None:
    script = make_script([make_frame(duration_seconds=seconds) for seconds in frame_durations])

    markdown = build_storyboard_markdown(script)

    assert read_top_block_value(markdown, "duration") == f"{expected_total}s"


@pytest.mark.parametrize("duration_seconds", [3.0, 2.5, 2.95, 0.1 + 0.2, 1e20, 7.25])
def test_hyperframes_reads_each_frame_duration_as_the_formatted_form_value(
    duration_seconds: float,
) -> None:
    script = make_script([make_frame(duration_seconds=duration_seconds)])

    markdown = build_storyboard_markdown(script)
    duration_field = read_frame_fields(markdown)[0]["duration"]
    first_number_match = HYPERFRAMES_DURATION_NUMBER_PATTERN.search(duration_field)

    assert_hyperframes_reads_every_field_line(markdown)
    assert first_number_match is not None
    assert first_number_match.group(1) == format_seconds(duration_seconds)
    assert "e" not in duration_field.lower().removesuffix("s")


@pytest.mark.parametrize("duration_seconds", [0.04, 0.01, 1e-9])
def test_a_frame_too_short_to_round_to_a_tenth_is_written_as_the_shortest_frame_not_zero(
    duration_seconds: float,
) -> None:
    script = make_script([make_frame(duration_seconds=duration_seconds)])

    markdown = build_storyboard_markdown(script)

    assert read_frame_fields(markdown)[0]["duration"] == "0.1s"
    assert read_top_block_value(markdown, "duration") == "0.1s"


def test_format_seconds_still_writes_zero_for_a_start_time_of_zero() -> None:
    assert format_seconds(0.0) == "0"


# --- one line per value ------------------------------------------------------------------

LINE_BREAKS = ["\r\n", "\r", "\n", "\u2028", "\u2029", "\u0085"]


@pytest.mark.parametrize("line_break", LINE_BREAKS)
@pytest.mark.parametrize("frame_field_name", ["title", "scene", "voiceover", "on_screen_text"])
def test_a_line_break_inside_a_frame_field_becomes_a_space(
    frame_field_name: str, line_break: str
) -> None:
    frame = make_frame().model_copy(update={frame_field_name: f"first{line_break}second"})

    markdown = build_storyboard_markdown(make_script([frame]))

    assert_hyperframes_reads_every_field_line(markdown)
    assert "first second" in markdown
    for character in ("\r", "\u2028", "\u2029", "\u0085"):
        assert character not in markdown
    assert len(read_frame_fields(markdown)) == 1


@pytest.mark.parametrize("line_break", LINE_BREAKS)
def test_a_line_break_inside_a_fact_id_becomes_a_space(line_break: str) -> None:
    markdown = build_storyboard_markdown(make_script([make_frame(facts=[f"C1{line_break}C2"])]))

    assert read_frame_fields(markdown)[0]["facts"] == "C1 C2"


@pytest.mark.parametrize("line_break", LINE_BREAKS)
@pytest.mark.parametrize("top_block_field_name", ["message", "arc"])
def test_a_line_break_inside_the_message_or_arc_becomes_a_space(
    top_block_field_name: str, line_break: str
) -> None:
    script = make_script([make_frame()]).model_copy(
        update={top_block_field_name: f"first{line_break}second"}
    )

    markdown = build_storyboard_markdown(script)

    assert read_top_block_value(markdown, top_block_field_name) == "first second"
    assert len(read_top_block_lines(markdown)) == 4


def test_a_message_that_looks_like_the_end_of_the_top_block_stays_inside_it() -> None:
    script = make_script([make_frame()], message="a\n---\nb")

    markdown = build_storyboard_markdown(script)

    assert len(read_top_block_lines(markdown)) == 4
    assert read_top_block_value(markdown, "message") == "a --- b"


def test_a_title_that_looks_like_a_frame_heading_does_not_start_a_new_frame() -> None:
    script = make_script([make_frame(title=f"x\n## Frame 9 {EM_DASH} y"), make_frame()])

    markdown = build_storyboard_markdown(script)

    assert len(read_frame_fields(markdown)) == len(script.frames)


# --- quotes ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "spoken_text",
    ['He said "stop" twice.', '"Quoted from start to end"', "It's fine", 'one " stray quote'],
)
def test_hyperframes_reads_back_a_voiceover_with_quotes_exactly(spoken_text: str) -> None:
    markdown = build_storyboard_markdown(make_script([make_frame(voiceover=spoken_text)]))

    written_voiceover = read_frame_fields(markdown)[0]["voiceover"]

    assert strip_quotes_the_way_hyperframes_does(written_voiceover) == spoken_text


@pytest.mark.parametrize("message", ['The "real" airplane mode', '"All of it quoted"'])
def test_hyperframes_reads_back_a_message_with_quotes_exactly(message: str) -> None:
    markdown = build_storyboard_markdown(make_script([make_frame()], message=message))

    assert read_top_block_value(markdown, "message") == message


# --- empty values ------------------------------------------------------------------------


@pytest.mark.parametrize("empty_text", ["", "   ", "\n", "\r\n\u2028"])
@pytest.mark.parametrize("frame_field_name", ["scene", "voiceover", "on_screen_text"])
def test_an_empty_frame_field_is_written_as_none(frame_field_name: str, empty_text: str) -> None:
    frame = make_frame().model_copy(update={frame_field_name: empty_text})

    markdown = build_storyboard_markdown(make_script([frame]))

    assert_hyperframes_reads_every_field_line(markdown)
    assert read_frame_fields(markdown)[0][frame_field_name] == "none"


@pytest.mark.parametrize("empty_text", ["", "  ", "\n"])
def test_an_empty_title_is_written_as_none(empty_text: str) -> None:
    markdown = build_storyboard_markdown(make_script([make_frame(title=empty_text)]))

    assert f"## Frame 1 {EM_DASH} none\n" in markdown


@pytest.mark.parametrize("empty_fact_ids", [[""], [" ", "\n"]])
def test_fact_ids_that_are_all_empty_are_written_as_none(empty_fact_ids: list[str]) -> None:
    markdown = build_storyboard_markdown(make_script([make_frame(facts=empty_fact_ids)]))

    assert read_frame_fields(markdown)[0]["facts"] == "none"


def test_a_fact_id_that_is_the_word_none_is_kept() -> None:
    markdown = build_storyboard_markdown(make_script([make_frame(facts=["C1", "none"])]))

    assert read_frame_fields(markdown)[0]["facts"] == "C1, none"


def test_an_empty_fact_id_among_real_ones_is_left_out() -> None:
    markdown = build_storyboard_markdown(make_script([make_frame(facts=["C1", " ", "C4"])]))

    assert read_frame_fields(markdown)[0]["facts"] == "C1, C4"


@pytest.mark.parametrize("empty_text", ["", " \n "])
@pytest.mark.parametrize("top_block_field_name", ["message", "arc"])
def test_an_empty_message_or_arc_is_written_as_none(
    top_block_field_name: str, empty_text: str
) -> None:
    script = make_script([make_frame()]).model_copy(update={top_block_field_name: empty_text})

    markdown = build_storyboard_markdown(script)

    assert f"\n{top_block_field_name}: none\n" in markdown


# --- shared helpers: the rounded total and the cleaned fact IDs ----------------------------------
# The code checks and the review page use these, so they measure exactly what the storyboard
# markdown writes.


def test_the_rounded_total_adds_up_each_frame_duration_as_written() -> None:
    frames = [make_frame(duration_seconds=2.04), make_frame(duration_seconds=3.06)]

    # Each frame is written rounded to a tenth (2.0 s and 3.1 s), so the total is 5.1, not 5.1000…
    assert add_up_rounded_frame_durations(frames) == Decimal("5.1")
    assert f"duration: {decimal_seconds_to_text(Decimal('5.1'))}s" in build_storyboard_markdown(
        make_script(frames)
    )


def test_the_rounded_total_of_no_frames_is_zero() -> None:
    assert add_up_rounded_frame_durations([]) == Decimal(0)


def test_cleaned_fact_ids_are_put_on_one_line_and_empty_ones_are_left_out() -> None:
    assert clean_fact_ids([" C1 ", "C2\nC3", "", "  ", "C1"]) == ["C1", "C2 C3", "C1"]
