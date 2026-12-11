"""The four code checks: fixed rules that code measures exactly on a script.

Each check is a plain function. It takes a script's frames (and, for the fact tags, the IDs of
the facts in the brief the scriptwriter was given) and returns a ``CheckResult``: pass or fail,
the reason on a fail, and the limit it used. There is no Langfuse, network or file access here,
so the same functions can run in three places (ADR 0022):
- in an experiment, where ``code_check_evaluators`` records the results in Langfuse;
- on the review page, which runs them while it builds (ADR 0025);
- later, as the production gate.

They take frames, not a whole script, because frames are the same in every version of the
scriptwriter, so a script being written and a script read back from Langfuse are checked alike.

Times and tags are measured exactly as the storyboard markdown writes them: each frame's
duration rounded to a tenth (never under 0.1 s), the total as the sum of those, and fact tags
cleaned by ``clean_fact_ids``. So a check never disagrees with the storyboard or the page.

Each check is kept only where no judge would catch the problem (ADR 0024). The limits are the
owner's: 60 to 120 seconds, at most 3 words a second, at most 6 words on screen. The boundaries
pass (exactly 3 words a second, exactly 6 words, exactly 60 or 120 seconds).
"""

from collections.abc import Sequence
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal

from agents.scriptwriter.script_form import ScriptFrame
from agents.scriptwriter.storyboard_markdown import (
    ONE_TENTH,
    add_up_rounded_frame_durations,
    clean_fact_ids,
    decimal_seconds_to_text,
    round_frame_duration,
)

FACT_TAGS_EXIST_IN_BRIEF = "fact_tags_exist_in_brief"
LENGTH_WITHIN_60_TO_120_SECONDS = "length_within_60_to_120_seconds"
VOICEOVER_FITS_FRAME_DURATION = "voiceover_fits_frame_duration"
ON_SCREEN_TEXT_IS_SHORT = "on_screen_text_is_short"

# The four checks, in the order the review page and the terminal show them.
CODE_CHECK_NAMES = (
    FACT_TAGS_EXIST_IN_BRIEF,
    LENGTH_WITHIN_60_TO_120_SECONDS,
    VOICEOVER_FITS_FRAME_DURATION,
    ON_SCREEN_TEXT_IS_SHORT,
)

SHORTEST_SCRIPT_SECONDS = Decimal(60)
LONGEST_SCRIPT_SECONDS = Decimal(120)
MOST_WORDS_SPOKEN_PER_SECOND = Decimal(3)
MOST_ON_SCREEN_WORDS = 6

# Each check's rule, written the way it is shown beside its result and saved with its score.
FACT_TAGS_LIMIT = "every fact tag is a fact in the brief"
LENGTH_LIMIT = "60 to 120 seconds"
VOICEOVER_PACE_LIMIT = "at most 3 words a second"
ON_SCREEN_TEXT_LIMIT = "at most 6 words"

# How a reason that lists several frames separates them.
FRAME_PROBLEM_SEPARATOR = "; "


@dataclass(frozen=True)
class CheckResult:
    """What one code check found on one script."""

    check_name: str
    passed: bool
    reason: str | None  # on a fail: every frame or value that broke the rule; None on a pass
    limit: str  # the rule used, e.g. "at most 3 words a second"


# --- counting words -------------------------------------------------------------------------------


def count_words(text: str) -> int:
    """How many words the text has.

    The text is split on any whitespace (spaces, tabs, line breaks), and each piece with at least
    one letter or digit is one word: "fifty-two" is 1 word, "1999" is 1 word, a lone "—" is 0.
    Digits are not counted as the words they are spoken as; that is a known, accepted limit.
    """
    word_count = 0
    for piece in text.split():
        if any(character.isalnum() for character in piece):
            word_count += 1
    return word_count


# --- the four checks ------------------------------------------------------------------------------


def check_fact_tags_exist_in_brief(
    frames: Sequence[ScriptFrame], fact_ids_in_brief: set[str]
) -> CheckResult:
    """Pass when every fact tag in every frame is the ID of a fact in the brief."""
    frame_problems: list[str] = []
    for frame_number, frame in enumerate(frames, start=1):
        missing_fact_ids = list_tags_missing_from_brief(frame, fact_ids_in_brief)
        if missing_fact_ids:
            frame_problems.append(describe_tags_missing_from_brief(frame_number, missing_fact_ids))
    return build_check_result(FACT_TAGS_EXIST_IN_BRIEF, frame_problems, FACT_TAGS_LIMIT)


def check_length_within_60_to_120_seconds(frames: Sequence[ScriptFrame]) -> CheckResult:
    """Pass when the script runs 60 to 120 seconds (both ends included), by the storyboard's
    total."""
    total_seconds = add_up_rounded_frame_durations(frames)
    problems: list[str] = []
    if not SHORTEST_SCRIPT_SECONDS <= total_seconds <= LONGEST_SCRIPT_SECONDS:
        problems.append(f"Total length {decimal_seconds_to_text(total_seconds)} s")
    return build_check_result(LENGTH_WITHIN_60_TO_120_SECONDS, problems, LENGTH_LIMIT)


def check_voiceover_fits_frame_duration(frames: Sequence[ScriptFrame]) -> CheckResult:
    """Pass when no frame needs more than 3 words a second to speak its voiceover."""
    frame_problems: list[str] = []
    for frame_number, frame in enumerate(frames, start=1):
        word_count = count_words(frame.voiceover)
        frame_seconds = round_frame_duration(frame)
        # Compared without dividing, so the boundary (exactly 3 words a second) is exact.
        if word_count > MOST_WORDS_SPOKEN_PER_SECOND * frame_seconds:
            frame_problems.append(describe_rushed_frame(frame_number, word_count, frame_seconds))
    return build_check_result(VOICEOVER_FITS_FRAME_DURATION, frame_problems, VOICEOVER_PACE_LIMIT)


def check_on_screen_text_is_short(frames: Sequence[ScriptFrame]) -> CheckResult:
    """Pass when no frame's on-screen text has more than 6 words."""
    frame_problems: list[str] = []
    for frame_number, frame in enumerate(frames, start=1):
        word_count = count_words(frame.on_screen_text)
        if word_count > MOST_ON_SCREEN_WORDS:
            frame_problems.append(
                f"Frame {frame_number}: '{frame.on_screen_text}' ({word_count} words)"
            )
    return build_check_result(ON_SCREEN_TEXT_IS_SHORT, frame_problems, ON_SCREEN_TEXT_LIMIT)


# --- helpers --------------------------------------------------------------------------------------


def build_check_result(check_name: str, problems: list[str], limit: str) -> CheckResult:
    """A pass when there are no problems; otherwise a fail whose reason lists every problem."""
    if not problems:
        return CheckResult(check_name=check_name, passed=True, reason=None, limit=limit)
    reason = FRAME_PROBLEM_SEPARATOR.join(problems)
    return CheckResult(check_name=check_name, passed=False, reason=reason, limit=limit)


def list_tags_missing_from_brief(frame: ScriptFrame, fact_ids_in_brief: set[str]) -> list[str]:
    """The frame's cleaned tags that match no fact in the brief, each once, in the frame's order."""
    missing_fact_ids: list[str] = []
    for fact_id in clean_fact_ids(frame.facts):
        if fact_id not in fact_ids_in_brief and fact_id not in missing_fact_ids:
            missing_fact_ids.append(fact_id)
    return missing_fact_ids


def describe_tags_missing_from_brief(frame_number: int, missing_fact_ids: list[str]) -> str:
    """For example "Frame 4 tags C99, which isn't in the brief"."""
    if len(missing_fact_ids) == 1:
        return f"Frame {frame_number} tags {missing_fact_ids[0]}, which isn't in the brief"
    listed_fact_ids = ", ".join(missing_fact_ids[:-1]) + f" and {missing_fact_ids[-1]}"
    return f"Frame {frame_number} tags {listed_fact_ids}, which aren't in the brief"


def describe_rushed_frame(frame_number: int, word_count: int, frame_seconds: Decimal) -> str:
    """For example "Frame 7: 9 words in 2.5 s (3.6 a second)"."""
    words_per_second = (Decimal(word_count) / frame_seconds).quantize(
        ONE_TENTH, rounding=ROUND_HALF_UP
    )
    word_or_words = "word" if word_count == 1 else "words"
    return (
        f"Frame {frame_number}: {word_count} {word_or_words} in "
        f"{decimal_seconds_to_text(frame_seconds)} s "
        f"({decimal_seconds_to_text(words_per_second)} a second)"
    )
