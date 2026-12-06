"""Word-by-word captions: what shows on screen, and exactly when (owner rules, 2026-12-03/04).

The rules, all decided here in code (no model):
- **Only exact timing gets captions.** A roughly timed video has none: a caption must never show
  a word before it is spoken, and rough times can't promise that.
- **Never early.** Each word appears on its own, ``CAPTION_REVEAL_DELAY_SECONDS`` after the
  transcript says it starts (Whisper's starts run up to about 0.1 s early after a pause), so
  a group builds up word by word as it is spoken. The word being said is highlighted until the
  next word appears.
- **Groups of 1-3 words, by short phrase,** never across two frames: a group ends after a word
  with punctuation, at a pause of 0.3 s or more, before a word that starts a new phrase ("and",
  "but", "because"...) once it has two words, and at three words.
- **One group at a time.** A group goes 0.3 s after its last word ends, or when the next group
  appears, whichever is first.
- **Emphasis:** numbers, and capitalised words that don't start a sentence (names), get the
  accent colour.
- **Placement:** inside the safe box (x 120-888, y 288-1248 on 1080x1920); low in the box,
  or high when the frame's subject (its focal point) is in the lower third.
"""

import math
import re
from collections.abc import Mapping, Sequence
from typing import Literal

from pydantic import BaseModel

from simone.video.frame_timing import FrameTimings
from simone.video.word_timing import TimedScriptWord, WordAlignment, normalised_word

CAPTION_REVEAL_DELAY_SECONDS = 0.12
GROUP_HOLD_SECONDS = 0.3  # how long a group stays after its last word ends
PAUSE_ENDS_GROUP_SECONDS = 0.3
MAX_WORDS_PER_GROUP = 3
LOWER_THIRD_STARTS_AT = 2 / 3  # a focal point below this moves the captions up
SAFE_BOX_WIDTH_PX = 768  # x 120-888
MAX_FONT_PX = 88
MIN_FONT_PX = 48
AVERAGE_LETTER_WIDTH_EM = 0.66  # a heavy sans letter's width, roughly, as a share of its size
WORD_MARGINS_EM = 0.2  # 0.1 em each side (render_page), so a highlighted word keeps its space
HIGHLIGHT_SCALE = 1.08  # the spoken word grows this much (render_page)

PHRASE_STARTERS = frozenset(
    {"and", "but", "or", "so", "because", "which", "that", "while", "when", "where", "who",
     "then", "if", "until", "although", "though", "since", "unless"}
)  # fmt: skip
ENDS_A_PHRASE = (".", ",", ";", ":", "!", "?", "…", "\u2014", "\u2013", ")", '"', "”")
ENDS_A_SENTENCE = (".", "!", "?", "…")

CaptionPlacement = Literal["low", "high"]


class CaptionWord(BaseModel):
    text: str  # as written in the script
    show_at: float  # never before the word is spoken
    highlight_until: float  # the next word's show time, or the group's end
    emphasis: bool  # a number or a name: the accent colour


class CaptionGroup(BaseModel):
    frame_number: int
    words: list[CaptionWord]
    spoken_words: list[TimedScriptWord]  # the timed script words the caption words show
    show_at: float  # its first word's show time
    hide_at: float
    placement: CaptionPlacement
    font_px: int


def is_emphasis_word(text: str, previous_text: str | None) -> bool:
    """A number, or a capitalised word that doesn't start a sentence (most likely a name)."""
    if any(character.isdigit() for character in text):
        return True
    letters = normalised_word(text)
    if not letters or letters == "i" or re.match(r"I['\u2019]", text):  # "I", "I'm", "I'll"
        return False
    starts_sentence = previous_text is None or previous_text.rstrip("\"”')").endswith(
        ENDS_A_SENTENCE
    )
    first_letter = next((character for character in text if character.isalpha()), "")
    return first_letter.isupper() and not starts_sentence


def build_caption_groups(
    alignment: WordAlignment,
    timings: FrameTimings,
    focal_y_by_frame: Mapping[int, float],
) -> list[CaptionGroup]:
    """Every caption group in order; none at all when the timing is rough."""
    if timings.method != "word_timings":
        return []
    word_groups = _group_words(alignment.words)
    previous_text_of = _previous_texts(alignment.words)
    groups: list[CaptionGroup] = []
    for index, spoken in enumerate(word_groups):
        show_times = [_reveal_time(word.start) for word in spoken]
        next_group_show = (
            _reveal_time(word_groups[index + 1][0].start)
            if index + 1 < len(word_groups)
            else timings.total_seconds
        )
        hide_at = min(
            _round_up(spoken[-1].end + CAPTION_REVEAL_DELAY_SECONDS + GROUP_HOLD_SECONDS),
            next_group_show,
            timings.total_seconds,
        )
        if hide_at <= show_times[0]:
            continue  # its words are said in the same instant as the next group's: skip it
        words = [
            CaptionWord(
                text=word.text,
                show_at=show_at,
                highlight_until=show_times[position + 1] if position + 1 < len(spoken) else hide_at,
                emphasis=is_emphasis_word(word.text, previous_text_of[id(word)]),
            )
            for position, (word, show_at) in enumerate(zip(spoken, show_times, strict=True))
        ]
        frame_number = spoken[0].frame_number
        focal_y = focal_y_by_frame.get(frame_number, 0.5)
        groups.append(
            CaptionGroup(
                frame_number=frame_number,
                words=words,
                spoken_words=list(spoken),
                show_at=show_times[0],
                hide_at=hide_at,
                placement="high" if focal_y > LOWER_THIRD_STARTS_AT else "low",
                font_px=_font_px(spoken),
            )
        )
    return groups


def _group_words(words: Sequence[TimedScriptWord]) -> list[list[TimedScriptWord]]:
    groups: list[list[TimedScriptWord]] = []
    current: list[TimedScriptWord] = []
    for word in words:
        if current and _starts_new_group(current, word):
            groups.append(current)
            current = []
        current.append(word)
    if current:
        groups.append(current)
    return groups


def _starts_new_group(current: list[TimedScriptWord], word: TimedScriptWord) -> bool:
    last = current[-1]
    return (
        word.frame_number != last.frame_number
        or len(current) >= MAX_WORDS_PER_GROUP
        or last.text.endswith(ENDS_A_PHRASE)
        or word.start - last.end >= PAUSE_ENDS_GROUP_SECONDS
        or (len(current) >= 2 and normalised_word(word.text) in PHRASE_STARTERS)
    )


def _previous_texts(words: Sequence[TimedScriptWord]) -> dict[int, str | None]:
    previous: dict[int, str | None] = {}
    before: str | None = None
    for word in words:
        previous[id(word)] = before
        before = word.text
    return previous


def _reveal_time(spoken_start: float) -> float:
    return _round_up(spoken_start + CAPTION_REVEAL_DELAY_SECONDS)


def _round_up(seconds: float) -> float:
    """To the millisecond, upwards, so rounding can never make a word show early."""
    return math.ceil(round(seconds * 1000, 6)) / 1000


def _font_px(words: Sequence[TimedScriptWord]) -> int:
    """As big as fits: the longest word, with its margins and while highlighted, must fit the
    safe box's width on its own line."""
    longest = max(len(word.text) for word in words)
    width_em = (AVERAGE_LETTER_WIDTH_EM * longest + WORD_MARGINS_EM) * HIGHLIGHT_SCALE
    fitting = int(SAFE_BOX_WIDTH_PX / width_em)
    return max(MIN_FONT_PX, min(MAX_FONT_PX, fitting))
