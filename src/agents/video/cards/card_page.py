"""The editorial-stack page: code fills the fixed template from the card plan, the pictures and
the word timings, and lays out a HyperFrames project that ``hyperframes check`` and ``render``
can open (ADR 0056: no AI writes page code).

    index.html                the filled-in ``card_page_template.html``
    assets/fonts/*.woff2      the stored fonts (nothing is fetched during a render)
    assets/sounds/*.mp3       the paper, tick and whoosh effects
    assets/photos/*           the cards' photos
    assets/clips/*            the cards' AI video clips
    assets/audio.<ext>        the voice

The look is ported from the sample the owner approved,
``docs/research/2026-12-09-style-samples/make_editorial_stack.py``: the same colours, sizes,
pile offsets and tilts, wipe timings, push-in, captions, sound cues and arrows. A photo card
with an arrow tip (``arrow_placing``) gets the sample's saffron arrow drawn onto the tip as its
``arrow_draw_word`` is said, and its photo pushes in toward the tip; without one the push-in
goes to the photo's centre. A card without its own photo (a text or number card, or a photo card
that found none) is never blank: the photo before it stays on the pile, its words under it, and
drifts slowly back out or in. A stand-in photo (not what the line names, only close to it) says
on the photo what it really shows. The number card, the text card's layout, the one-row fan, the
takeaway and the headline sizes follow the spec's council changes 2 and 11; a long takeaway
shrinks from 72 px toward 48 px so it ends above the bottom of the page (``takeaway_layout``).

All times are seconds on the voice's clock. The voice ends at ``total_seconds``; the fan opens
then, and the video ends 3 s later (``card_video_seconds``).
"""

import html
import math
import re
import shutil
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from urllib.parse import quote

from agents.scriptwriter.script_form import ScriptForm
from agents.video.cards.ai_card_clips import SLOWEST_PLAYBACK_RATE
from agents.video.cards.card_plan import (
    CardKind,
    CardPlan,
    CardTime,
    PlannedCard,
    card_times,
    matching_words_of,
)
from agents.video.cards.diagram_page import (
    DIAGRAM_CAPTIONS_TOP_PX,
    DiagramDrawing,
    diagram_markup,
    diagram_timeline,
)
from agents.video.cards.headline_widths import headline_text_width_px
from agents.video.video_working_folder import copy_file_in_one_piece, save_text_in_one_piece
from agents.video.word_timing import TimedScriptWord, WordAlignment

__all__ = [
    "CARD_HEIGHT_PX",
    "CARD_WIDTH_PX",
    "GSAP_URL",
    "ArrowShape",
    "ArrowTip",
    "CardPhoto",
    "HeadlineLayout",
    "TakeawayLayout",
    "arrow_shape",
    "build_card_project",
    "build_diagram_project",
    "card_video_seconds",
    "headline_layout",
    "is_plain_quantity",
    "takeaway_layout",
]

CARDS_DIR = Path(__file__).parent
PAGE_TEMPLATE_PATH = CARDS_DIR / "card_page_template.html"
FONTS_DIR = CARDS_DIR / "fonts"
SOUNDS_DIR = CARDS_DIR / "sounds"
FONT_FILE_NAMES = (
    "playfair-display-latin-900-italic.woff2",
    "inter-latin-400-normal.woff2",
    "inter-latin-700-normal.woff2",
    "inter-latin-900-normal.woff2",
)
ASSETS_FOLDER_NAME = "assets"
AUDIO_FILE_STEM = "audio"
# HyperFrames 0.9.58's default GSAP: its CLI serves this exact URL from the copy bundled with it,
# so nothing is fetched during a render. It is the page's only URL.
GSAP_URL = "https://cdn.jsdelivr.net/npm/gsap@3.15.0/dist/gsap.min.js"

# --- the look (from the sample) --------------------------------------------------------------
SECONDS_AFTER_VOICE = 3.0  # the fan and the takeaway play after the voice
CARD_LEFT, CARD_TOP = 70, 250
CARD_WIDTH_PX, CARD_HEIGHT_PX = 920, 640
CARD_CENTRE_X = CARD_LEFT + CARD_WIDTH_PX / 2
PILE_STEP_UP_PX = -30  # each card further down the pile sits this much higher...
PILE_STEP_SMALLER = 0.045  # ...and this much smaller...
PILE_TILT_DEGREES = (0.0, -2.5, 2.2, -1.6)  # ...and tilted; deeper cards are hidden
PUSH_IN_SCALE = 1.14
# A card's AI clip plays at most this much slower to fill a card longer than the clip
# (ai_card_clips picks the clip length with the same rate).
SLOWEST_CLIP_RATE = SLOWEST_PLAYBACK_RATE
CLIP_TRACK_INDEX = 6  # the clips' own HyperFrames track; they never overlap in time
PUSH_IN_SECONDS = 3.6
WIPE_IN_SECONDS = 0.2
WIPE_OUT_SECONDS = 0.26
WHOOSH_LEAD_SECONDS = 0.24
SOUND_SECONDS = {"paper": 1.0, "tick": 0.2, "whoosh": 0.8}
SOUND_VOLUME = {"paper": 0.5, "tick": 0.45, "whoosh": 0.35}
WORDS_PER_CAPTION = 3
CAPTIONS_TOP_PX = 1190

# --- arrows (the sample's arrow()) ----------------------------------------------------------
ARROW_LENGTH_PX = 280  # from the tail to the tip
# The tail comes in at this angle from the level, from the side of the tip with more room.
ARROW_ANGLE_DEGREES = 40
ARROW_BEND = 0.12  # how far the shaft bows to one side, as a share of its length
ARROW_HEAD_PX = 46  # each side of the arrowhead
ARROW_HEAD_SPREAD_RADIANS = 0.5
ARROW_LANDS_AFTER_SECONDS = 0.5  # the card has landed on the pile by then
ARROW_FALLBACK_AFTER_SECONDS = 0.6  # when the draw word isn't said on the card
ARROW_DRAW_SECONDS = 0.55
ARROW_HEAD_AFTER_SECONDS = 0.5  # the head pops on (with the tick) as the shaft arrives
ARROW_NEEDS_SECONDS = 0.7  # the draw and the head pop, finished before the card ends

# --- headlines and numbers (council changes 2 and 11) ----------------------------------------
COLUMN_PX = 940
HEADLINE_SIZES_PX = (132, 120, 108, 96)
# A headline too long for two lines even at 96 px shrinks to fit rather than run off the page.
SMALLEST_SHRUNK_HEADLINE_PX = 72
PHOTO_HEADLINE_TOP_PX = 960
TEXT_HEADLINE_TOP_PX = 420
SUB_LINE_GAP_PX = 18
SUB_LINE_HEIGHT_PX = 48
CAPTION_GAP_PX = 32
NUMBER_LARGEST_PX = 330
NUMBER_SMALLEST_PX = 120
NUMBER_TOP_PX = 360
UNIT_TOP_PX = 760
# Under a kept photo the number is smaller, so it, its unit and the captions all fit.
NUMBER_UNDER_PHOTO_LARGEST_PX = 200
NUMBER_UNDER_PHOTO_TOP_PX = 950
UNIT_FONT_PX = 72
UNIT_LINE_HEIGHT = 1.05
UNIT_GAP_PX = 14
NUMBER_EM_PER_CHARACTER = 0.66  # digits measured about 0.64 em on the page
COUNT_UP_SECONDS = 0.9
COUNTED_NUMBER_READ_SECONDS = 0.4  # the counted number stays still this long before the cut

# --- the ending ------------------------------------------------------------------------------
GRID_FAN = ((-215, -60, -4.0), (235, -30, 3.0), (-215, 400, 2.5), (235, 430, -3.0))  # x, y, tilt
GRID_FAN_SCALE = 0.47
ROW_FAN_SCALE = 0.36
ROW_FAN_TOP_PX = 300
ROW_FAN_CENTRES = {2: (-200, 200), 3: (-315, 0, 315)}  # from the page's centre; 3 overlap a little
ROW_FAN_TILTS = (-3.0, 2.0, -2.0)
FEWEST_FAN_CARDS = 2
TAKEAWAY_DELAY_SECONDS = 0.3
# The takeaway starts at 1180 px (the template) and must end above the bottom margin: 72 px
# type fits about 8 lines of 26 characters; a longer last sentence shrinks, down to 48 px.
TAKEAWAY_TOP_PX = 1180
TAKEAWAY_BOTTOM_PX = 1840
TAKEAWAY_LARGEST_PX = 72
TAKEAWAY_SMALLEST_PX = 48
TAKEAWAY_LINE_HEIGHT = 1.1

_PLAIN_QUANTITY = re.compile(r"^\d{1,3}(?:,\d{3})+(?:\.\d+)?%?$|^\d+(?:\.\d+)?%?$")
_YEAR = re.compile(r"^(1[0-9]|20)\d\d$")
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+")
_EDGE_PUNCTUATION = "\"'.,;:!?()[]{}-\u2013\u2014\u2026\u201c\u201d\u2018\u2019"


@dataclass(frozen=True)
class CardPhoto:
    """A card's picture: the file in the pictures folder and the credit line shown under it.
    A card with an AI clip also has the clip's file and seconds: the clip plays from the card's
    start, and ``file`` (its last frame) shows once it has played. ``stand_in_label`` says what
    a stand-in photo really shows; None for a photo of what the line names."""

    file: str
    credit: str
    clip_file: str | None = None
    clip_seconds: float | None = None
    stand_in_label: str | None = None


@dataclass(frozen=True)
class ArrowTip:
    """Where a card's arrow points, in card pixels (920x640, as the card shows its photo)."""

    x: int
    y: int


@dataclass(frozen=True)
class ArrowShape:
    """An arrow in card pixels: a shaft bowed through ``bend`` from ``tail`` to ``tip``, and
    the two sides of its head, which end at ``head_barbs``."""

    tail: tuple[float, float]
    bend: tuple[float, float]
    tip: tuple[float, float]
    head_barbs: tuple[tuple[float, float], tuple[float, float]]

    def shaft_path(self) -> str:
        (tail_x, tail_y), (bend_x, bend_y), (tip_x, tip_y) = self.tail, self.bend, self.tip
        return f"M{tail_x:.0f} {tail_y:.0f} Q{bend_x:.0f} {bend_y:.0f} {tip_x:.0f} {tip_y:.0f}"

    def head_path(self) -> str:
        tip_x, tip_y = self.tip
        return " ".join(
            f"M{barb_x:.0f} {barb_y:.0f} L{tip_x:.0f} {tip_y:.0f}"
            for barb_x, barb_y in self.head_barbs
        )


def arrow_shape(tip: ArrowTip) -> ArrowShape:
    """The sample's arrow onto ``tip``: a 280 px shaft coming in at 40 degrees from the side
    with more room (left or right, above or below), so its tail stays well inside the card for
    any tip at least 40 px from the edge; slightly bowed, with a two-sided head."""
    going_right = 1 if tip.x <= CARD_WIDTH_PX / 2 else -1
    going_down = 1 if tip.y <= CARD_HEIGHT_PX / 2 else -1
    angle = math.radians(ARROW_ANGLE_DEGREES)
    tail_x = tip.x + going_right * ARROW_LENGTH_PX * math.cos(angle)
    tail_y = tip.y + going_down * ARROW_LENGTH_PX * math.sin(angle)
    bend_x = (tail_x + tip.x) / 2 + (tip.y - tail_y) * ARROW_BEND
    bend_y = (tail_y + tip.y) / 2 - (tip.x - tail_x) * ARROW_BEND
    pointing = math.atan2(tip.y - bend_y, tip.x - bend_x)
    left_barb, right_barb = (
        (
            tip.x + ARROW_HEAD_PX * math.cos(pointing + math.pi + side * ARROW_HEAD_SPREAD_RADIANS),
            tip.y + ARROW_HEAD_PX * math.sin(pointing + math.pi + side * ARROW_HEAD_SPREAD_RADIANS),
        )
        for side in (-1, 1)
    )
    return ArrowShape(
        tail=(tail_x, tail_y),
        bend=(bend_x, bend_y),
        tip=(float(tip.x), float(tip.y)),
        head_barbs=(left_barb, right_barb),
    )


@dataclass(frozen=True)
class HeadlineLayout:
    """A headline's font size and its lines (one or two)."""

    font_px: int
    lines: list[str]


def card_video_seconds(total_seconds: float) -> float:
    """The video's length: the voice, then 3 s for the fan and the takeaway."""
    return total_seconds + SECONDS_AFTER_VOICE


# --- text fitting ----------------------------------------------------------------------------


def _fits(line: str, font_px: int) -> bool:
    return headline_text_width_px(line, font_px) <= COLUMN_PX


def _best_two_lines(words: Sequence[str]) -> list[str]:
    """The words on one line, or split in two where the longer line is shortest."""
    if len(words) < 2:
        return [" ".join(words)]
    splits = [[" ".join(words[:cut]), " ".join(words[cut:])] for cut in range(1, len(words))]
    return min(splits, key=_widest_line_px)


def _widest_line_px(lines: Sequence[str], font_px: int = 100) -> float:
    return max(headline_text_width_px(line, font_px) for line in lines)


def headline_layout(headline: str) -> HeadlineLayout:
    """The largest size from 132 px down to 96 px at which the headline fits the 940 px column
    on one line, else on two. A headline too long even then (a very long word) is shrunk on
    two lines until it fits, down to 72 px."""
    words = headline.split()
    one_line = " ".join(words)
    two_lines = _best_two_lines(words)
    for font_px in HEADLINE_SIZES_PX:
        if _fits(one_line, font_px):
            return HeadlineLayout(font_px=font_px, lines=[one_line])
    for font_px in HEADLINE_SIZES_PX:
        if all(_fits(line, font_px) for line in two_lines):
            return HeadlineLayout(font_px=font_px, lines=two_lines)
    fitting_px = int(COLUMN_PX / _widest_line_px(two_lines, font_px=1))
    return HeadlineLayout(font_px=max(SMALLEST_SHRUNK_HEADLINE_PX, fitting_px), lines=two_lines)


@dataclass(frozen=True)
class TakeawayLayout:
    """The takeaway's type size, and how many lines it wraps to at that size."""

    font_px: int
    line_count: int


def _wrapped_line_count(text: str, font_px: int) -> int:
    """How many lines the words take in the column at that size (a word wider than the column
    gets a line of its own)."""
    lines = 0
    line = ""
    for word in text.split():
        longer_line = f"{line} {word}"
        if line and _fits(longer_line, font_px):
            line = longer_line
        else:
            lines += 1
            line = word
    return lines


def takeaway_layout(text: str) -> TakeawayLayout:
    """The largest size from 72 px down to 48 px at which the takeaway, wrapped to the 940 px
    column, ends above the page's bottom margin; 48 px when even that doesn't fit."""
    room_px = TAKEAWAY_BOTTOM_PX - TAKEAWAY_TOP_PX
    for font_px in range(TAKEAWAY_LARGEST_PX, TAKEAWAY_SMALLEST_PX - 1, -1):
        line_count = _wrapped_line_count(text, font_px)
        if line_count * font_px * TAKEAWAY_LINE_HEIGHT <= room_px:
            return TakeawayLayout(font_px=font_px, line_count=line_count)
    return TakeawayLayout(
        font_px=TAKEAWAY_SMALLEST_PX,
        line_count=_wrapped_line_count(text, TAKEAWAY_SMALLEST_PX),
    )


def _number_font_px(number: str, largest_px: int) -> int:
    """``largest_px``, smaller for a long number so it stays inside the column."""
    fitting = int(COLUMN_PX / (max(len(number), 1) * NUMBER_EM_PER_CHARACTER))
    return max(NUMBER_SMALLEST_PX, min(largest_px, fitting))


def is_plain_quantity(number: str) -> bool:
    """True for a number that can count up from 0: digits, with thousands commas, a decimal
    point or a % sign ("4,000", "2.5", "40%"). Years ("1972"), money ("$2.3bn"), numbers with
    words ("4 billion") and ratios ("one in ten", "3:1") show as they are."""
    text = number.strip()
    return bool(_PLAIN_QUANTITY.match(text)) and not _YEAR.match(text)


@dataclass(frozen=True)
class _CountUp:
    target_digits: str  # the number as a JS literal, e.g. "1234567" or "2.5", never rounded
    decimals: int
    uses_commas: bool
    suffix: str

    def shown_at_zero(self) -> str:
        return f"{0:.{self.decimals}f}{self.suffix}"


def _count_up_of(number: str) -> _CountUp | None:
    text = number.strip()
    if not is_plain_quantity(text):
        return None
    suffix = "%" if text.endswith("%") else ""
    digits = text.removesuffix("%").replace(",", "")
    decimals = len(digits.split(".")[1]) if "." in digits else 0
    return _CountUp(target_digits=digits, decimals=decimals, uses_commas="," in text, suffix=suffix)


def _last_sentence(text: str) -> str:
    sentences = [sentence for sentence in _SENTENCE_END.split(text.strip()) if sentence]
    return sentences[-1] if sentences else ""


# --- what each card shows --------------------------------------------------------------------


@dataclass(frozen=True)
class _ShownCard:
    """A card as it is drawn: its place in the plan, its kind once pictures are known (a photo
    card without a photo is drawn as a text card) and its seconds, rounded as the page has
    them so neighbouring clips meet exactly."""

    index: int
    card: PlannedCard
    kind: CardKind
    start: float
    end: float
    photo: CardPhoto | None
    arrow_tip: ArrowTip | None  # only on a photo card with a photo
    # Another card's photo that stays on screen over a card without its own.
    kept_photo: CardPhoto | None = None
    # An animated diagram that covers the pile while the card lasts, in place of a photo and words.
    diagram: DiagramDrawing | None = None

    def photo_on_screen(self) -> CardPhoto | None:
        return self.photo or self.kept_photo


def _shown_cards(
    plan: CardPlan,
    times: Sequence[CardTime],
    pictures: Mapping[str, CardPhoto | None],
    arrow_tips: Mapping[str, ArrowTip],
    diagrams: Mapping[str, DiagramDrawing],
) -> list[_ShownCard]:
    shown: list[_ShownCard] = []
    for index, (card, time) in enumerate(zip(plan.cards, times, strict=True)):
        start, end = round(time.start, 2), round(time.end, 2)
        if end <= start:
            continue  # a card with no time on screen can't be seen
        photo = pictures.get(card.id) if card.kind == "photo" else None
        kind: CardKind = "text" if card.kind == "photo" and photo is None else card.kind
        shown.append(
            _ShownCard(
                index=index,
                card=card,
                kind=kind,
                start=start,
                end=end,
                photo=photo,
                arrow_tip=arrow_tips.get(card.id) if kind == "photo" else None,
                diagram=diagrams.get(card.id),
            )
        )
    return _with_kept_photos(shown)


def _with_kept_photos(shown_cards: Sequence[_ShownCard]) -> list[_ShownCard]:
    """Each card without its own photo keeps the photo before it; the cards before the first
    photo show that first photo early. With no photo in the video, nothing is kept."""
    latest = next((shown.photo for shown in shown_cards if shown.photo is not None), None)
    with_kept: list[_ShownCard] = []
    for shown in shown_cards:
        if shown.photo is not None:
            latest = shown.photo
            with_kept.append(shown)
        else:
            with_kept.append(replace(shown, kept_photo=latest))
    return with_kept


def _card_words(card: PlannedCard, alignment: WordAlignment) -> list[TimedScriptWord]:
    frames = set(card.frames)
    return [word for word in alignment.words if word.frame_number in frames]


def _first_time_said(
    text: str | None, card: PlannedCard, alignment: WordAlignment, fallback: float
) -> float:
    """When the text's first word is first said on the card; ``fallback`` if it never is."""
    wanted = matching_words_of(text)
    if not wanted:
        return fallback
    for word in _card_words(card, alignment):
        if wanted[0] in matching_words_of(word.text):
            return word.start
    return fallback


def _escaped(text: str) -> str:
    return html.escape(text, quote=True)


def _seconds(value: float) -> str:
    return f"{value:.2f}"


def _headline_markup(shown: _ShownCard, layout: HeadlineLayout, top_px: int) -> str:
    emphasis = matching_words_of(shown.card.emphasis_word) if shown.kind == "text" else []
    lines: list[str] = []
    for line in layout.lines:
        words: list[str] = []
        for word in line.split():
            plain = word.strip(_EDGE_PUNCTUATION)
            if emphasis and plain and matching_words_of(plain) == emphasis:
                before, _, after = word.partition(plain)
                words.append(f"{_escaped(before)}<em>{_escaped(plain)}</em>{_escaped(after)}")
                emphasis = []  # only the first time the word is in the headline
            else:
                words.append(_escaped(word))
        lines.append(" ".join(words))
    return (
        f'<div id="headline-{shown.index}" class="headline" '
        f'style="font-size: {layout.font_px}px; top: {top_px}px">{"<br/>".join(lines)}</div>'
    )


def _sub_line_markup(shown: _ShownCard, top_px: int) -> str:
    if not shown.card.sub_line:
        return ""
    return (
        f'<div id="sub-{shown.index}" class="sub" style="top: {top_px}px">'
        f"{_escaped(shown.card.sub_line)}</div>"
    )


def _ends_with_question(lines: Sequence[str]) -> bool:
    return bool(lines) and lines[-1].strip().rstrip("\"'\u201d\u2019").endswith("?")


@dataclass(frozen=True)
class _CardPage:
    """A card's markup, its timeline lines, its sound cues and where its captions sit."""

    markup: str
    timeline: list[str]
    sounds: list[tuple[str, float]]
    captions_top_px: int


def _displayed_headline(headline: str) -> str:
    """The headline as shown: its first letter capitalised ("water's motion" -> "Water's
    motion"); the plan itself is not changed."""
    text = headline.strip()
    return text[:1].upper() + text[1:]


def _credit_markup(shown: _ShownCard) -> str:
    photo = shown.photo_on_screen()
    credit = _escaped(photo.credit) if photo else ""
    return f'<div id="credit-{shown.index}" class="credit">{credit}</div>'


def _credit_timeline(shown: _ShownCard) -> str:
    return (
        f'tl.fromTo("#credit-{shown.index}", {{opacity: 0}}, {{opacity: 1, duration: 0.3}}, '
        f"{_seconds(shown.start + 0.4)});"
    )


def _words_under_photo_page(shown: _ShownCard, alignment: WordAlignment) -> _CardPage:
    """A photo card's words, or a text card's under the photo kept on screen."""
    layout = headline_layout(_displayed_headline(shown.card.headline))
    headline_bottom = PHOTO_HEADLINE_TOP_PX + layout.font_px * len(layout.lines)
    sub_top = headline_bottom + SUB_LINE_GAP_PX
    words_bottom = sub_top + SUB_LINE_HEIGHT_PX if shown.card.sub_line else headline_bottom
    i, start = shown.index, shown.start
    markup = (
        f"{_credit_markup(shown)}"
        f"{_headline_markup(shown, layout, PHOTO_HEADLINE_TOP_PX)}"
        f"{_sub_line_markup(shown, sub_top)}"
    )
    timeline = [
        _credit_timeline(shown),
        f'tl.fromTo("#headline-{i}", {{opacity: 0, x: -40}}, '
        f'{{opacity: 1, x: 0, duration: 0.28, ease: "power3.out"}}, {_seconds(start + 0.45)});',
    ]
    if shown.card.sub_line:
        sub_time = max(
            _first_time_said(shown.card.sub_line, shown.card, alignment, start + 1.0),
            start + 0.45,
        )
        timeline.append(
            f'tl.fromTo("#sub-{i}", {{opacity: 0, y: 12}}, {{opacity: 1, y: 0, duration: 0.25}}, '
            f"{_seconds(sub_time)});"
        )
    captions_top = max(CAPTIONS_TOP_PX, words_bottom + CAPTION_GAP_PX)
    return _CardPage(markup=markup, timeline=timeline, sounds=[], captions_top_px=captions_top)


def _text_card_page(shown: _ShownCard, script: ScriptForm) -> _CardPage:
    """Words alone on the page: only in a video with no photo at all."""
    layout = headline_layout(_displayed_headline(shown.card.headline))
    sub_top = TEXT_HEADLINE_TOP_PX + layout.font_px * len(layout.lines) + SUB_LINE_GAP_PX
    lines = [
        script.frames[frame - 1].voiceover
        for frame in shown.card.frames
        if 1 <= frame <= len(script.frames)
    ]
    i, start = shown.index, shown.start
    is_question = _ends_with_question(lines)
    question = f'<div id="scene-{i}-question" class="big-question">?</div>' if is_question else ""
    markup = (
        f"{question}{_headline_markup(shown, layout, TEXT_HEADLINE_TOP_PX)}"
        f"{_sub_line_markup(shown, sub_top)}"
    )
    timeline: list[str] = []
    if is_question:
        timeline.append(
            f'tl.fromTo("#scene-{i}-question", {{opacity: 0, scale: 0.6, rotation: -8}}, '
            f'{{opacity: 1, scale: 1, rotation: 0, duration: 0.35, ease: "back.out(2)"}}, '
            f"{_seconds(start + 0.2)});"
        )
    timeline.append(
        f'tl.fromTo("#headline-{i}", {{opacity: 0, x: -40}}, '
        f'{{opacity: 1, x: 0, duration: 0.28, ease: "power3.out"}}, {_seconds(start + 0.5)});'
    )
    if shown.card.sub_line:
        timeline.append(
            f'tl.fromTo("#sub-{i}", {{opacity: 0, y: 12}}, {{opacity: 1, y: 0, duration: 0.25}}, '
            f"{_seconds(start + 1.0)});"
        )
    return _CardPage(markup=markup, timeline=timeline, sounds=[], captions_top_px=CAPTIONS_TOP_PX)


def _number_card_page(shown: _ShownCard, alignment: WordAlignment) -> _CardPage:
    number = (shown.card.number or shown.card.headline).strip()
    unit = shown.card.unit or ""
    i, start = shown.index, shown.start
    under_photo = shown.kept_photo is not None
    number_px = _number_font_px(
        number, NUMBER_UNDER_PHOTO_LARGEST_PX if under_photo else NUMBER_LARGEST_PX
    )
    number_top = NUMBER_UNDER_PHOTO_TOP_PX if under_photo else NUMBER_TOP_PX
    unit_top = number_top + number_px + UNIT_GAP_PX if under_photo else UNIT_TOP_PX
    latest_count_start = shown.end - COUNT_UP_SECONDS - COUNTED_NUMBER_READ_SECONDS
    # On a card too short to finish counting, the number shows as it is.
    count_up = _count_up_of(number) if latest_count_start >= start + 0.2 else None
    shown_first = count_up.shown_at_zero() if count_up else number
    markup = (
        f"{_credit_markup(shown) if under_photo else ''}"
        f'<div id="number-{i}" class="number" '
        f'style="font-size: {number_px}px; top: {number_top}px">{_escaped(shown_first)}</div>'
        f'<div id="unit-{i}" class="unit" style="top: {unit_top}px">{_escaped(unit)}</div>'
    )
    timeline = [
        *([_credit_timeline(shown)] if under_photo else []),
        f'tl.fromTo("#number-{i}", {{opacity: 0, y: 40}}, '
        f'{{opacity: 1, y: 0, duration: 0.3, ease: "power3.out"}}, {_seconds(start + 0.2)});',
        f'tl.fromTo("#unit-{i}", {{opacity: 0, x: -40}}, '
        f'{{opacity: 1, x: 0, duration: 0.28, ease: "power3.out"}}, {_seconds(start + 0.45)});',
    ]
    if count_up is not None:
        said_at = _first_time_said(number, shown.card, alignment, start + 0.2)
        count_from = min(max(said_at, start + 0.2), latest_count_start)
        commas = "true" if count_up.uses_commas else "false"
        timeline.append(
            f'countUp("#number-{i}", {count_up.target_digits}, {count_up.decimals}, {commas}, '
            f'"{count_up.suffix}", {_seconds(count_from)});'
        )
    unit_lines = _wrapped_line_count(unit, UNIT_FONT_PX)
    unit_bottom = unit_top + math.ceil(unit_lines * UNIT_FONT_PX * UNIT_LINE_HEIGHT)
    captions_top = max(CAPTIONS_TOP_PX, unit_bottom + CAPTION_GAP_PX)
    return _CardPage(markup=markup, timeline=timeline, sounds=[], captions_top_px=captions_top)


def _diagram_card_page() -> _CardPage:
    """A diagram's card has no words of its own: its labels and the captions say it all. The
    diagram itself lies over the pile (``_diagrams``)."""
    return _CardPage(markup="", timeline=[], sounds=[], captions_top_px=DIAGRAM_CAPTIONS_TOP_PX)


def _diagram_id(shown: _ShownCard) -> str:
    return f"diagram-{shown.index}"


def _diagrams_markup(shown_cards: Sequence[_ShownCard]) -> str:
    """Each diagram over the pile, for as long as its card lasts."""
    return "\n".join(
        f'<div id="{_diagram_id(shown)}-scene" class="scene clip" '
        f'data-start="{_seconds(shown.start)}" '
        f'data-duration="{_seconds(shown.end - shown.start)}" data-track-index="7">'
        f"{diagram_markup(_diagram_id(shown), shown.diagram)}</div>"
        for shown in shown_cards
        if shown.diagram is not None
    )


def _diagrams_timeline(
    shown_cards: Sequence[_ShownCard],
) -> tuple[list[str], list[tuple[str, float]]]:
    """Each diagram lands like a photo card, then plays its own motion."""
    timeline: list[str] = []
    sounds: list[tuple[str, float]] = []
    for shown in shown_cards:
        if shown.diagram is None:
            continue
        timeline.append(
            f'tl.fromTo("#{_diagram_id(shown)}", {{opacity: 0, y: 90}}, '
            f'{{opacity: 1, y: 0, duration: 0.45, ease: "back.out(1.4)"}}, '
            f"{_seconds(shown.start + 0.12)});"
        )
        timeline.append(diagram_timeline(_diagram_id(shown), shown.diagram, shown.start))
        sounds.append(("paper", shown.start + 0.12))
    return timeline, sounds


def _card_scene(shown: _ShownCard, page: _CardPage) -> str:
    return (
        f'<div id="scene-{shown.index}" class="scene clip" data-card-kind="{shown.kind}" '
        f'data-start="{_seconds(shown.start)}" '
        f'data-duration="{_seconds(shown.end - shown.start)}" data-track-index="1">'
        f"{page.markup}</div>"
    )


# --- the pile, the wipes and the fan ---------------------------------------------------------


def _arrow_markup(shown: _ShownCard) -> str:
    """The arrow over the card's photo, beside it rather than in it, so the push-in (which is
    centred on the tip) leaves the tip on its part."""
    if shown.arrow_tip is None:
        return ""
    shape = arrow_shape(shown.arrow_tip)
    shaft, head = shape.shaft_path(), shape.head_path()
    i = shown.index
    return (
        f'<svg class="arrow" viewBox="0 0 {CARD_WIDTH_PX} {CARD_HEIGHT_PX}" '
        f'width="{CARD_WIDTH_PX}" height="{CARD_HEIGHT_PX}">'
        f'<path id="arrow-shadow-{i}" class="arrow-shadow" d="{shaft} {head}"/>'
        f'<path id="arrow-shaft-{i}" class="arrow-line" d="{shaft}" pathLength="1"/>'
        f'<path id="arrow-head-{i}" class="arrow-line" d="{head}"/></svg>'
    )


def _pile_card_markup(shown: _ShownCard, lands_at: float) -> str:
    """A photo card on the pile; ``lands_at`` is when it lands (the first photo may land before
    its own card starts)."""
    file = shown.photo.file if shown.photo else ""
    source = _escaped(f"{ASSETS_FOLDER_NAME}/photos/{quote(file)}")
    return (
        f'<div id="pile-card-{shown.index}" class="pile-card">'
        f'<div class="block"></div><div class="photo"><img src="{source}" alt=""/>'
        f"{_clip_markup(shown, lands_at)}</div>"
        f"{_arrow_markup(shown)}{_stand_in_label_markup(shown)}</div>"
    )


def _pile_markup(photo_cards: Sequence[_ShownCard], first_card: _ShownCard | None) -> str:
    """Every photo card, the first one landing with the video's first card."""
    return "".join(
        _pile_card_markup(
            shown, first_card.start if place == 0 and first_card is not None else shown.start
        )
        for place, shown in enumerate(photo_cards)
    )


def _stand_in_label_markup(shown: _ShownCard) -> str:
    """What a stand-in photo really shows, on the photo, so nobody takes it for what the
    headline names."""
    if shown.photo is None or not shown.photo.stand_in_label:
        return ""
    return f'<div class="stand-in-label">Shown: {_escaped(shown.photo.stand_in_label)}</div>'


def _clip_markup(shown: _ShownCard, lands_at: float) -> str:
    """The card's AI clip over its still: from when the card lands, a little slower when the card
    is longer than the clip (never slower than ``SLOWEST_CLIP_RATE``), and gone once played or
    when the card ends, whichever is first. HyperFrames times a video itself, so it sits in the
    untimed ``#stack``."""
    photo = shown.photo
    if photo is None or photo.clip_file is None or not photo.clip_seconds:
        return ""
    card_seconds = shown.end - lands_at
    rate = max(SLOWEST_CLIP_RATE, min(1.0, photo.clip_seconds / card_seconds))
    duration = min(photo.clip_seconds / rate, card_seconds)
    source = _escaped(f"{ASSETS_FOLDER_NAME}/clips/{quote(photo.clip_file)}")
    return (
        f'<video id="pile-clip-{shown.index}" class="clip" src="{source}" muted playsinline '
        f'data-start="{_seconds(lands_at)}" data-duration="{_seconds(duration)}" '
        f'data-playback-rate="{rate:.2f}" data-track-index="{CLIP_TRACK_INDEX}"></video>'
    )


def _push_in_origin(shown: _ShownCard) -> str:
    """Where the photo pushes in toward: the arrow's tip, or the photo's centre."""
    if shown.arrow_tip is None:
        return "50% 50%"
    x_share = shown.arrow_tip.x / CARD_WIDTH_PX * 100
    y_share = shown.arrow_tip.y / CARD_HEIGHT_PX * 100
    return f"{x_share:.0f}% {y_share:.0f}%"


def _arrow_draw_second(shown: _ShownCard, alignment: WordAlignment) -> float:
    """When the arrow starts to draw: as its word is said, or 0.6 s into the card when the
    word isn't said on it; never before the card has landed (0.5 s in), and early enough for
    the head to pop on before the card ends."""
    landed = shown.start + ARROW_LANDS_AFTER_SECONDS
    said = _first_time_said(
        shown.card.arrow_draw_word,
        shown.card,
        alignment,
        shown.start + ARROW_FALLBACK_AFTER_SECONDS,
    )
    return max(min(max(said, landed), shown.end - ARROW_NEEDS_SECONDS), landed)


def _arrow_timeline(
    shown: _ShownCard, alignment: WordAlignment
) -> tuple[list[str], list[tuple[str, float]]]:
    """The shaft draws along its length, its shadow fades in, then the head pops on with a
    tick (as in the sample)."""
    if shown.arrow_tip is None:
        return [], []
    i = shown.index
    draw = _arrow_draw_second(shown, alignment)
    head = draw + ARROW_HEAD_AFTER_SECONDS
    timeline = [
        f'tl.fromTo("#arrow-shaft-{i}", {{strokeDasharray: 1, strokeDashoffset: 1}}, '
        f'{{strokeDashoffset: 0, duration: {ARROW_DRAW_SECONDS}, ease: "power2.inOut"}}, '
        f"{_seconds(draw)});",
        f'tl.fromTo("#arrow-shadow-{i}", {{opacity: 0}}, {{opacity: 1, duration: 0.3}}, '
        f"{_seconds(draw + 0.25)});",
        f'tl.fromTo("#arrow-head-{i}", {{opacity: 0, scale: 0.4, transformOrigin: "50% 50%"}}, '
        f'{{opacity: 1, scale: 1, duration: 0.18, ease: "back.out(3)"}}, {_seconds(head)});',
    ]
    return timeline, [("tick", head)]


def _pile_timeline(
    photo_cards: Sequence[_ShownCard], first_card: _ShownCard | None, alignment: WordAlignment
) -> tuple[list[str], list[tuple[str, float]]]:
    """Each photo card lands on top; the older ones step up, shrink and tilt, and the fourth
    one down is hidden. The photo pushes in slowly toward its arrow's tip (or its centre), and
    the arrow draws on. The first photo lands with the video's first card, even one without its
    own photo."""
    timeline: list[str] = []
    sounds: list[tuple[str, float]] = []
    arrived: list[_ShownCard] = []
    for shown in photo_cards:
        lands_with = first_card if first_card is not None and not arrived else shown
        start = lands_with.start
        for depth, older in enumerate(reversed(arrived), start=1):
            if depth < len(PILE_TILT_DEGREES):
                timeline.append(
                    f'tl.to("#pile-card-{older.index}", {{y: {PILE_STEP_UP_PX * depth}, '
                    f"scale: {1 - PILE_STEP_SMALLER * depth:.3f}, "
                    f"rotation: {PILE_TILT_DEGREES[depth]}, "
                    f'duration: 0.4, ease: "power3.out"}}, {_seconds(start + 0.05)});'
                )
            elif depth == len(PILE_TILT_DEGREES):
                timeline.append(
                    f'tl.to("#pile-card-{older.index}", {{opacity: 0, duration: 0.3}}, '
                    f"{_seconds(start + 0.05)});"
                )
        timeline.append(
            f'tl.fromTo("#pile-card-{shown.index}", '
            f'{{opacity: 0, y: 90, rotation: 4, scale: 1, transformOrigin: "50% 0%"}}, '
            f'{{opacity: 1, y: 0, rotation: 0, duration: 0.45, ease: "back.out(1.4)"}}, '
            f"{_seconds(start + 0.12)});"
        )
        timeline.append(
            f'tl.fromTo("#pile-card-{shown.index} .photo > *", '
            f'{{scale: 1.0, transformOrigin: "{_push_in_origin(shown)}"}}, '
            f"{{scale: {PUSH_IN_SCALE}, duration: {_seconds(_drift_seconds(lands_with))}, "
            f'ease: "sine.inOut"}}, {_seconds(start)});'
        )
        sounds.append(("paper", start + 0.12))
        arrow_lines, arrow_sounds = _arrow_timeline(shown, alignment)
        timeline.extend(arrow_lines)
        sounds.extend(arrow_sounds)
        arrived.append(shown)
    return timeline, sounds


def _drift_seconds(shown: _ShownCard) -> float:
    """How long the photo moves on a card: done by the card's end, so the next move of the same
    photo starts where this one stopped."""
    return min(PUSH_IN_SECONDS, shown.end - shown.start)


def _kept_photo_timeline(shown_cards: Sequence[_ShownCard]) -> list[str]:
    """While a card keeps another card's photo, the photo drifts back out, then in again on the
    next such card, and its arrow goes (it points at what the card before it said)."""
    timeline: list[str] = []
    on_screen: _ShownCard | None = None
    is_pushed_in = False
    for shown in shown_cards:
        if shown.photo is not None:
            on_screen, is_pushed_in = shown, True
            continue
        if on_screen is None:
            continue  # before the first photo card: its photo is pushing in already
        scale = 1.0 if is_pushed_in else PUSH_IN_SCALE
        is_pushed_in = not is_pushed_in
        pile_card = f"#pile-card-{on_screen.index}"
        timeline.append(
            f'tl.to("{pile_card} .photo > *", {{scale: {scale}, '
            f'duration: {_seconds(_drift_seconds(shown))}, ease: "sine.inOut"}}, '
            f"{_seconds(shown.start)});"
        )
        if on_screen.arrow_tip is not None:
            timeline.append(
                f'tl.to("{pile_card} .arrow", {{opacity: 0, duration: 0.2}}, '
                f"{_seconds(shown.start)});"
            )
    return timeline


def _fan_places(count: int) -> list[tuple[float, float, float, float]]:
    """Where each fanned card goes, as (x, y, scale, tilt) moves from its place on the page."""
    if count == len(GRID_FAN):
        return [(x, y, GRID_FAN_SCALE, tilt) for x, y, tilt in GRID_FAN]
    centres = ROW_FAN_CENTRES.get(count, ())
    return [
        (540 + centre - CARD_CENTRE_X, ROW_FAN_TOP_PX - CARD_TOP, ROW_FAN_SCALE, tilt)
        for centre, tilt in zip(centres, ROW_FAN_TILTS, strict=False)
    ]


def _fan_timeline(
    photo_cards: Sequence[_ShownCard], fan_at: float
) -> tuple[list[str], list[tuple[str, float]]]:
    """At voice end the key photo cards fan out (4 in a grid, 2-3 in a row); every other card
    fades. Fewer than 2 key photo cards: no fan, and all the cards go."""
    key_cards = [shown for shown in photo_cards if shown.card.key][: len(GRID_FAN)]
    if len(key_cards) < FEWEST_FAN_CARDS:
        key_cards = []
    timeline: list[str] = []
    for shown in photo_cards:
        if shown in key_cards:
            continue
        timeline.append(
            f'tl.to("#pile-card-{shown.index}", {{opacity: 0, duration: 0.4}}, {_seconds(fan_at)});'
        )
    for shown, (x, y, scale, tilt) in zip(key_cards, _fan_places(len(key_cards)), strict=True):
        timeline.append(
            f'tl.to("#pile-card-{shown.index}", {{x: {x:g}, y: {y:g}, scale: {scale}, '
            f'rotation: {tilt}, opacity: 1, duration: 0.7, ease: "power3.inOut"}}, '
            f"{_seconds(fan_at)});"
        )
    if not key_cards:
        return timeline, []
    return timeline, [("paper", fan_at)]


def _wipe_timeline(shown_cards: Sequence[_ShownCard]) -> tuple[list[str], list[tuple[str, float]]]:
    """The saffron band sweeps across the screen at every card change, then leaves right."""
    timeline = ['tl.set("#wipe", {scaleX: 0, transformOrigin: "0% 50%"}, 0);']
    sounds: list[tuple[str, float]] = []
    for shown in shown_cards[1:]:
        boundary = shown.start
        sounds.append(("whoosh", max(boundary - WHOOSH_LEAD_SECONDS, 0.0)))
        timeline.append(
            f'tl.fromTo("#wipe", {{scaleX: 0, transformOrigin: "0% 50%"}}, '
            f'{{scaleX: 1, duration: {WIPE_IN_SECONDS}, ease: "power3.in", '
            f"immediateRender: false}}, {_seconds(max(boundary - WIPE_IN_SECONDS, 0.0))});"
        )
        timeline.append(
            f'tl.fromTo("#wipe", {{scaleX: 1, transformOrigin: "100% 50%"}}, '
            f'{{scaleX: 0, duration: {WIPE_OUT_SECONDS}, ease: "power3.out", '
            f"immediateRender: false}}, {_seconds(boundary)});"
        )
    return timeline, sounds


# --- the topic tag ---------------------------------------------------------------------------


def _part_starts(
    plan: CardPlan, shown_cards: Sequence[_ShownCard], alignment: WordAlignment
) -> list[float]:
    """When each part starts: with the card that starts on its first frame, else just before
    that frame's first word."""
    starts: list[float] = []
    for number, part in enumerate(plan.parts):
        if number == 0 or not part:
            starts.append(0.0)
            continue
        first_frame = part[0]
        card_start = next(
            (shown.start for shown in shown_cards if shown.card.frames[:1] == [first_frame]),
            None,
        )
        if card_start is None:
            word_start = next(
                (word.start for word in alignment.words if word.frame_number >= first_frame),
                starts[-1],
            )
            card_start = round(max(word_start - 0.1, starts[-1]), 2)
        starts.append(max(card_start, starts[-1]))
    return starts


def _tag_markup(title: str, part_count: int) -> str:
    numbers = "".join(
        f'<span id="part-{number}" class="part-number">{number}</span>'
        for number in range(1, part_count + 1)
    )
    return (
        f'<div class="tag">{_escaped(title.upper())} <span class="part-numbers">{numbers}</span>'
        f'<span class="of">/ {part_count}</span></div>'
    )


def _tag_timeline(part_starts: Sequence[float]) -> list[str]:
    timeline: list[str] = []
    for number, start in enumerate(part_starts, start=1):
        timeline.append(f'tl.set("#part-{number}", {{opacity: 1}}, {_seconds(start)});')
        if number < len(part_starts):
            timeline.append(
                f'tl.set("#part-{number}", {{opacity: 0}}, {_seconds(part_starts[number])});'
            )
    return timeline


# --- captions --------------------------------------------------------------------------------


@dataclass(frozen=True)
class _CaptionGroup:
    start: float
    end: float
    words: list[TimedScriptWord]


def _caption_groups(
    alignment: WordAlignment, card_by_frame: Mapping[int, int], voice_end: float
) -> list[_CaptionGroup]:
    """Up to 3 words, broken early at a punctuation mark or a pause (as in the sample) and at
    a card change, so a group sits where its own card puts captions."""
    groups: list[list[TimedScriptWord]] = []
    for word in alignment.words:
        current = groups[-1] if groups else []
        if (
            not current
            or len(current) >= WORDS_PER_CAPTION
            or card_by_frame.get(word.frame_number) != card_by_frame.get(current[-1].frame_number)
            or current[-1].text[-1] in ".,?!"
            or word.start - current[-1].end > 0.15
        ):
            groups.append([word])
        else:
            current.append(word)
    caption_groups: list[_CaptionGroup] = []
    for index, words in enumerate(groups):
        start = max(words[0].start - 0.05, 0.15)
        next_start = groups[index + 1][0].start - 0.05 if index + 1 < len(groups) else voice_end
        end = min(max(words[-1].end + 0.25, start + 0.5), next_start)
        caption_groups.append(_CaptionGroup(start=round(start, 2), end=round(end, 2), words=words))
    return caption_groups


def _captions(
    alignment: WordAlignment,
    plan: CardPlan,
    captions_top_by_card: Mapping[int, int],
    voice_end: float,
) -> tuple[str, list[str]]:
    card_by_frame = {frame: index for index, card in enumerate(plan.cards) for frame in card.frames}
    key_words_by_card = {
        index: {word for key in card.caption_key_words for word in matching_words_of(key)}
        for index, card in enumerate(plan.cards)
    }
    markup: list[str] = []
    timeline: list[str] = []
    for group_number, group in enumerate(_caption_groups(alignment, card_by_frame, voice_end)):
        group_card = card_by_frame.get(group.words[0].frame_number, -1)
        offset = captions_top_by_card.get(group_card, CAPTIONS_TOP_PX) - CAPTIONS_TOP_PX
        spans: list[str] = []
        for word_number, word in enumerate(group.words):
            word_id = f"caption-{group_number}-{word_number}"
            key_words = key_words_by_card.get(card_by_frame.get(word.frame_number, -1), set())
            is_key = bool(key_words.intersection(matching_words_of(word.text)))
            css_class = "caption-word key" if is_key else "caption-word"
            spans.append(f'<span id="{word_id}" class="{css_class}">{_escaped(word.text)}</span>')
            timeline.append(
                f'tl.fromTo("#{word_id}", {{opacity: 0.3}}, {{opacity: 1, duration: 0.08}}, '
                f"{_seconds(word.start)});"
            )
            if is_key:
                timeline.append(
                    f'tl.fromTo("#{word_id}", {{backgroundSize: "0% 42%"}}, '
                    f'{{backgroundSize: "100% 42%", duration: 0.25, ease: "power2.out"}}, '
                    f"{_seconds(word.start)});"
                )
        style = f' style="top: {offset}px"' if offset else ""
        markup.append(
            f'<div id="caption-group-{group_number}" class="caption-group"{style}>'
            f"{' '.join(spans)}</div>"
        )
        timeline.append(
            f'tl.fromTo("#caption-group-{group_number}", {{opacity: 0, y: 14}}, '
            f'{{opacity: 1, y: 0, duration: 0.14, ease: "power3.out"}}, {_seconds(group.start)});'
        )
        timeline.append(
            f'tl.set("#caption-group-{group_number}", {{opacity: 0}}, {_seconds(group.end)});'
        )
    clip = (
        f'<div id="captions" class="clip" data-start="0" data-duration="{_seconds(voice_end)}" '
        f'data-track-index="3">{"".join(markup)}</div>'
    )
    return clip, timeline


# --- sounds ----------------------------------------------------------------------------------


def _sound_markup(cues: Sequence[tuple[str, float]]) -> str:
    """One <audio> per cue; overlapping cues get their own Studio lane (as in the sample)."""
    lanes_end: list[float] = []
    tags: list[str] = []
    for index, (name, start) in enumerate(sorted(cues, key=lambda cue: cue[1])):
        length = SOUND_SECONDS[name]
        lane = next((number for number, end in enumerate(lanes_end) if end <= start), None)
        if lane is None:
            lanes_end.append(0.0)
            lane = len(lanes_end) - 1
        lanes_end[lane] = start + length
        tags.append(
            f'<audio id="sound-{index}" class="clip" src="{ASSETS_FOLDER_NAME}/sounds/{name}.mp3" '
            f'data-start="{_seconds(start)}" data-duration="{length}" '
            f'data-track-index="{10 + lane}" data-volume="{SOUND_VOLUME[name]}"></audio>'
        )
    return "\n".join(tags)


# --- the whole page --------------------------------------------------------------------------


def build_card_page(
    *,
    plan: CardPlan,
    script: ScriptForm,
    alignment: WordAlignment,
    total_seconds: float,
    pictures: Mapping[str, CardPhoto | None],
    audio_file_name: str,
    arrow_tips: Mapping[str, ArrowTip] | None = None,
    diagrams: Mapping[str, DiagramDrawing] | None = None,
) -> str:
    """The filled-in ``index.html``. ``arrow_tips`` are the cards' arrow tips and
    ``diagrams`` their animated diagrams, by card id."""
    video_seconds = card_video_seconds(total_seconds)
    times = card_times(plan, alignment, total_seconds)
    shown_cards = _shown_cards(plan, times, pictures, arrow_tips or {}, diagrams or {})
    photo_cards = [shown for shown in shown_cards if shown.kind == "photo"]

    scenes: list[str] = []
    timeline: list[str] = []
    sounds: list[tuple[str, float]] = []
    captions_top_by_card: dict[int, int] = {}
    for shown in shown_cards:
        if shown.diagram is not None:
            card_page = _diagram_card_page()
        elif shown.kind == "number":
            card_page = _number_card_page(shown, alignment)
        elif shown.photo_on_screen() is not None:
            card_page = _words_under_photo_page(shown, alignment)
        else:
            card_page = _text_card_page(shown, script)
        scenes.append(_card_scene(shown, card_page))
        timeline.extend(card_page.timeline)
        captions_top_by_card[shown.index] = card_page.captions_top_px

    part_starts = _part_starts(plan, shown_cards, alignment)
    timeline.extend(_tag_timeline(part_starts))
    wipe_lines, wipe_sounds = _wipe_timeline(shown_cards)
    first_card = shown_cards[0] if shown_cards else None
    pile_lines, pile_sounds = _pile_timeline(photo_cards, first_card, alignment)
    fan_lines, fan_sounds = _fan_timeline(photo_cards, total_seconds)
    kept_lines = _kept_photo_timeline(shown_cards)
    diagram_lines, diagram_sounds = _diagrams_timeline(shown_cards)
    timeline.extend([*wipe_lines, *pile_lines, *kept_lines, *fan_lines, *diagram_lines])
    sounds.extend([*wipe_sounds, *pile_sounds, *fan_sounds, *diagram_sounds])

    takeaway_text = _last_sentence(script.frames[-1].voiceover) if script.frames else ""
    timeline.append(
        f'tl.fromTo("#takeaway", {{opacity: 0, y: 20}}, '
        f'{{opacity: 1, y: 0, duration: 0.4, ease: "power3.out"}}, '
        f"{_seconds(total_seconds + TAKEAWAY_DELAY_SECONDS)});"
    )
    captions_clip, caption_lines = _captions(alignment, plan, captions_top_by_card, total_seconds)
    timeline.extend(caption_lines)

    video = _seconds(video_seconds)
    after_voice = _seconds(video_seconds - total_seconds)
    body = "\n".join(
        [
            f'<div id="paper" class="scene clip" data-start="0" data-duration="{video}" '
            f'data-track-index="0">{_tag_markup(plan.title, len(plan.parts))}</div>',
            *scenes,
            # Untimed: a clip's <video> can't sit in a timed element (HyperFrames times it).
            f'<div id="stack" class="scene" data-layout-allow-overlap>'
            f"{_pile_markup(photo_cards, first_card)}</div>",
            _diagrams_markup(shown_cards),
            f'<div id="ending" class="scene clip" data-start="{_seconds(total_seconds)}" '
            f'data-duration="{after_voice}" data-track-index="5">'
            f'<div id="takeaway" class="takeaway" '
            f'style="font-size: {takeaway_layout(takeaway_text).font_px}px">'
            f"{_escaped(takeaway_text)}</div></div>",
            f'<div id="band-layer" class="scene clip" data-start="0" data-duration="{video}" '
            f'data-track-index="4"><div id="band" class="band"></div>'
            f'<div id="wipe" class="wipe"></div></div>',
            captions_clip,
            f'<audio id="voice" class="clip" '
            f'src="{ASSETS_FOLDER_NAME}/{_escaped(audio_file_name)}" '
            f'data-start="0" data-duration="{_seconds(total_seconds)}" data-track-index="9" '
            f'data-volume="1"></audio>',
            _sound_markup(sounds),
        ]
    )
    return _filled_template(plan.title, video, body, timeline)


def _filled_template(title: str, video_seconds: str, body: str, timeline: Sequence[str]) -> str:
    replacements = {
        "{{TITLE}}": _escaped(title),
        "{{GSAP_URL}}": GSAP_URL,
        "{{VIDEO_SECONDS}}": video_seconds,
        "{{BODY}}": body,
        "{{TIMELINE}}": "\n".join(timeline),
    }
    page = PAGE_TEMPLATE_PATH.read_text(encoding="utf-8")
    for placeholder, value in replacements.items():
        page = page.replace(placeholder, value)
    return page


def build_diagram_project(project_dir: Path, drawing: DiagramDrawing, seconds: float) -> None:
    """A page with one diagram alone, for looking at it before it is used."""
    length = _seconds(seconds)
    body = (
        f'<div id="paper" class="scene clip" data-start="0" data-duration="{length}" '
        f'data-track-index="0">{diagram_markup("diagram-0", drawing)}</div>'
    )
    timeline = [
        'tl.set("#diagram-0", {opacity: 1}, 0);',
        diagram_timeline("diagram-0", drawing, 0.0),
    ]
    _copy_the_fonts(project_dir / ASSETS_FOLDER_NAME)
    page = _filled_template("Diagram", length, body, timeline)
    save_text_in_one_piece(project_dir / "index.html", page)


def _copy_the_fonts(assets_dir: Path) -> None:
    for font_file_name in FONT_FILE_NAMES:
        copy_file_in_one_piece(FONTS_DIR / font_file_name, assets_dir / "fonts" / font_file_name)


def build_card_project(
    project_dir: Path,
    *,
    plan: CardPlan,
    script: ScriptForm,
    alignment: WordAlignment,
    total_seconds: float,
    pictures: Mapping[str, CardPhoto | None],
    pictures_dir: Path,
    audio_path: Path,
    arrow_tips: Mapping[str, ArrowTip] | None = None,
    diagrams: Mapping[str, DiagramDrawing] | None = None,
) -> None:
    """Write ``index.html`` and copy the fonts, sounds, photos and voice into ``assets/``.
    ``total_seconds`` is when the voice ends; the video runs 3 s longer. ``arrow_tips`` are the
    cards' arrow tips by card id (none: no arrows), and ``diagrams`` their diagrams. The
    assets folder is replaced on every build; nothing else in ``project_dir`` is touched."""
    audio_file_name = f"{AUDIO_FILE_STEM}{audio_path.suffix}"
    page = build_card_page(
        plan=plan,
        script=script,
        alignment=alignment,
        total_seconds=total_seconds,
        pictures=pictures,
        audio_file_name=audio_file_name,
        arrow_tips=arrow_tips,
        diagrams=diagrams,
    )
    assets_dir = project_dir / ASSETS_FOLDER_NAME
    shutil.rmtree(assets_dir, ignore_errors=True)
    _copy_the_fonts(assets_dir)
    for sound_name in SOUND_SECONDS:
        copy_file_in_one_piece(
            SOUNDS_DIR / f"{sound_name}.mp3", assets_dir / "sounds" / f"{sound_name}.mp3"
        )
    used_photo_files = {
        photo.file
        for card in plan.cards
        if card.kind == "photo" and (photo := pictures.get(card.id)) is not None
    }
    for file_name in sorted(used_photo_files):
        copy_file_in_one_piece(pictures_dir / file_name, assets_dir / "photos" / file_name)
    used_clip_files = {
        photo.clip_file
        for card in plan.cards
        if card.kind == "photo"
        and (photo := pictures.get(card.id)) is not None
        and photo.clip_file is not None
    }
    for file_name in sorted(used_clip_files):
        copy_file_in_one_piece(pictures_dir / file_name, assets_dir / "clips" / file_name)
    copy_file_in_one_piece(audio_path, assets_dir / audio_file_name)
    save_text_in_one_piece(project_dir / "index.html", page)
