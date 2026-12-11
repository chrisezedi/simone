"""The storyboard markdown: turns a script into the text of HyperFrames' STORYBOARD.md.

Where it sits in the flow: brief → model input → script → **storyboard markdown** → Langfuse.
The model fills in a ``ScriptForm``; this module writes it out in the layout HyperFrames reads
(``@hyperframes/core`` 0.9.58, ``parseStoryboard.ts``), so the owner can read each script in
Langfuse and HyperFrames can later turn it into a video. Everything here is a pure function.

``round_frame_duration`` and ``decimal_seconds_to_text`` are shared: the review page uses them
too, so the frame times on the page and the durations in the markdown always agree.
"""

import math
from collections.abc import Sequence
from decimal import ROUND_HALF_UP, Context, Decimal

from agents.scriptwriter.script_form import ScriptForm, ScriptFrame

# HyperFrames' own examples write frame headings as "## Frame 3 — Title" with an em dash.
# Written as a named escape so the character can't be mistaken for an en dash or a hyphen.
EM_DASH = "\N{EM DASH}"

# HyperFrames splits the file on "\n" and reads each field from a single line (META_RE in
# parseStoryboard.ts), so a line break inside a value would cut the field short and turn the
# rest into free text. These are every character that starts a new line in some reader.
LINE_BREAKS = ("\r\n", "\r", "\n", "\u2028", "\u2029", "\u0085")

# META_RE needs at least one character after "key:", and an empty value would silently drop
# the field, so an empty value is written as this word instead.
EMPTY_VALUE = "none"

ONE_TENTH = Decimal("0.1")

# The form only accepts frame durations above 0, but a very short one (under 0.05 s) would
# round to "0s", and HyperFrames would read a frame that never shows. So a frame is never
# written shorter than this.
SHORTEST_FRAME_SECONDS = ONE_TENTH

# The default decimal context keeps 28 digits, which is too few to round a huge float to a
# tenth or add huge ones up. 400 digits covers the largest float (about 1.8e308) with room.
# It is passed explicitly (to quantize, and as ``.add`` instead of ``+``), because ``+`` and a
# plain quantize use the default 28-digit context.
WIDE_ENOUGH_FOR_ANY_FLOAT = Context(prec=400)


def format_seconds(seconds: float) -> str:
    """Write a number of seconds rounded to 0.1 s, e.g. 3 → "3", 2.5 → "2.5", 2.95 → "3".

    Halves round up (0.25 → "0.3"), the way a person rounds, not to the nearest even digit.
    A time under 0.05 s is written as "0" (fine for a start time; a frame's own duration
    goes through ``round_frame_duration`` instead, which never writes 0). Never uses an
    exponent, and never writes a trailing ".0". Negative and not-finite numbers are refused:
    no time in a script can be either.
    """
    return decimal_seconds_to_text(round_to_tenths_of_a_second(seconds))


def round_to_tenths_of_a_second(seconds: float) -> Decimal:
    """Round to the nearest tenth of a second, halves up.

    Negative and not-finite numbers raise ``ValueError``. They aren't reachable today: the form
    only accepts durations above 0, and feature 2 passes start times of 0 or more. The check
    stays so a future caller can't write a wrong time silently.
    """
    if not math.isfinite(seconds) or seconds < 0:
        raise ValueError(f"seconds must be a finite number of 0 or more, got {seconds!r}")
    # str() gives the shortest decimal that reads back as the same float ("2.95", not the
    # binary 2.9500000000000001776...), so halves round the way they look on screen.
    seconds_as_written = Decimal(str(seconds))
    return seconds_as_written.quantize(
        ONE_TENTH, rounding=ROUND_HALF_UP, context=WIDE_ENOUGH_FOR_ANY_FLOAT
    )


def decimal_seconds_to_text(rounded_seconds: Decimal) -> str:
    """Write an already rounded number of seconds with no exponent and no trailing ".0"."""
    # Rounding -0.0 gives a Decimal that keeps its sign and would be written as "-0".
    # copy_abs drops that sign; real negative numbers were already refused when rounding.
    seconds_text = format(rounded_seconds.copy_abs(), "f")
    if seconds_text.endswith(".0"):
        return seconds_text.removesuffix(".0")
    return seconds_text


def build_storyboard_markdown(script: ScriptForm) -> str:
    """Write the whole STORYBOARD.md: the top block, then one section per frame."""
    sections = [build_top_block(script)]
    for frame_number, frame in enumerate(script.frames, start=1):
        sections.append(build_frame_section(frame_number, frame))
    return "\n".join(sections)


def build_top_block(script: ScriptForm) -> str:
    return (
        "---\n"
        "format: 1080x1920\n"
        f"duration: {format_total_duration(script.frames)}s\n"
        f"message: {quote_or_none(script.message)}\n"
        f"arc: {one_line_or_none(script.arc)}\n"
        "---\n"
    )


def round_frame_duration(frame: ScriptFrame) -> Decimal:
    """The frame's duration as written: rounded to a tenth, and never shorter than 0.1 s."""
    rounded_seconds = round_to_tenths_of_a_second(frame.duration_seconds)
    return max(rounded_seconds, SHORTEST_FRAME_SECONDS)


def format_total_duration(frames: list[ScriptFrame]) -> str:
    return decimal_seconds_to_text(add_up_rounded_frame_durations(frames))


def add_up_rounded_frame_durations(frames: Sequence[ScriptFrame]) -> Decimal:
    """The script's total length, adding up each frame's duration as it is written (rounded).

    The total adds up the rounded durations, not the raw form values, so the numbers in the
    markdown always add up exactly. Adding Decimals also avoids float sums like
    0.1 + 0.2 = 0.30000000000000004. The code checks and the review page use this same total.
    """
    total_rounded_seconds = Decimal(0)
    for frame in frames:
        frame_rounded_seconds = round_frame_duration(frame)
        total_rounded_seconds = WIDE_ENOUGH_FOR_ANY_FLOAT.add(
            total_rounded_seconds, frame_rounded_seconds
        )
    return total_rounded_seconds


def build_frame_section(frame_number: int, frame: ScriptFrame) -> str:
    return (
        f"## Frame {frame_number} {EM_DASH} {one_line_or_none(frame.title)}\n"
        f"- duration: {decimal_seconds_to_text(round_frame_duration(frame))}s\n"
        f"- scene: {one_line_or_none(frame.scene)}\n"
        f"- voiceover: {quote_or_none(frame.voiceover)}\n"
        f"- on_screen_text: {one_line_or_none(frame.on_screen_text)}\n"
        f"- facts: {format_fact_ids(frame.facts)}\n"
    )


def format_fact_ids(fact_ids_stated_in_frame: list[str]) -> str:
    """Write the fact IDs as "C1, C4", leaving out any that are empty; "none" if none are left."""
    cleaned_fact_ids = clean_fact_ids(fact_ids_stated_in_frame)
    if not cleaned_fact_ids:
        return EMPTY_VALUE
    return ", ".join(cleaned_fact_ids)


def clean_fact_ids(fact_ids_as_written: list[str]) -> list[str]:
    """Each fact ID put on one line and trimmed, in order, leaving out any that are empty.

    Duplicates are kept. The code checks and the review page clean tags with this too.
    """
    cleaned_fact_ids: list[str] = []
    for fact_id in fact_ids_as_written:
        cleaned_fact_id = put_on_one_line(fact_id)
        if not is_empty(cleaned_fact_id):
            cleaned_fact_ids.append(cleaned_fact_id)
    return cleaned_fact_ids


def put_on_one_line(text: str) -> str:
    """Replace every line break with a space and trim the ends.

    HyperFrames reads each field from one line, so a value that spilled onto a new line could
    start a new field or a frame heading of its own.
    """
    one_line_text = text
    for line_break in LINE_BREAKS:
        one_line_text = one_line_text.replace(line_break, " ")
    return one_line_text.strip()


def one_line_or_none(text: str) -> str:
    """Put the text on one line, or give "none" when nothing is left."""
    one_line_text = put_on_one_line(text)
    if is_empty(one_line_text):
        return EMPTY_VALUE
    return one_line_text


def is_empty(one_line_text: str) -> bool:
    """Whether nothing is left of a value once on one line, so it must be written as "none"."""
    return one_line_text == ""


def quote_or_none(text: str) -> str:
    """Put the text on one line in double quotes, as the spec writes the voiceover and message.

    Quotes inside the text are left as they are, with no escaping. HyperFrames' stripQuotes
    removes exactly one outer pair and knows no escape characters, so it reads back the text
    unchanged, while a backslash escape would end up in the text it reads. An empty value is
    written as a bare "none", like every other empty field.
    """
    one_line_text = put_on_one_line(text)
    if is_empty(one_line_text):
        return EMPTY_VALUE
    return f'"{one_line_text}"'
