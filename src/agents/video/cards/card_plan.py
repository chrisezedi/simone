"""The card plan: Opus's plan for an editorial-stack video, its free checks and its code repairs.

Where it sits in the flow: script → voice → word timing → **card plan** → pictures → page.

The plan has a topic tag (``title``), the script's frames grouped into ``parts`` (the number in
the tag changes with the part), and the ``cards`` in order. Every frame belongs to exactly one
card, so a card's *lines* are the voiceovers of its frames. Frame numbers are 1-based, as in the
word timings and the director plan.

The plan is sent to Opus as a strict answer format. Anthropic refuses a format with many fields
that may be null ("The compiled grammar is too large"), so every "none" here is asked for as
empty text and read back as ``None`` (``TextOrNone``); the format has no nullable fields at all.

``find_card_plan_problems`` lists, in plain sentences, every way the plan breaks the spec's free
rules; they go back to Opus once. ``repair_card_plan`` then fixes in code what is left. Repairs
only ever make the plan valid, with one exception the spec asks for: a plan whose cards don't
cover every frame once and in order is left as it is, so the step fails with a plain reason.
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Annotated, Literal

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, WithJsonSchema

from agents.scriptwriter.script_form import ScriptForm
from agents.video.word_timing import WordAlignment

__all__ = [
    "CardKind",
    "CardPlan",
    "CardTime",
    "PlannedCard",
    "card_lines",
    "card_times",
    "card_words",
    "find_card_plan_problems",
    "matching_words_of",
    "repair_card_plan",
    "words_are_in_lines",
    "words_run_in_lines",
]

CardKind = Literal["photo", "text", "number"]

MOST_TITLE_WORDS = 4
MOST_HEADLINE_WORDS = 4
REBUILT_HEADLINE_WORDS = 3
MOST_SUB_LINE_WORDS = 6
MOST_CAPTION_KEY_WORDS = 3
MOST_NUMBER_CARDS = 3
MOST_KEY_CARDS = 4
MOST_HIDDEN_PROCESS_CARDS = 3  # each is an animated diagram, which costs about $0.35
CARDS_PER_TEXT_CARD = 3  # at most one card in three is a text card
SHORTEST_CARD_SECONDS = 1.2
CARD_LEAD_IN_SECONDS = 0.1  # a card shows just before its first word is said
# Parts: 3 to 5 for a normal script. A script with fewer than 3 frames can't have 3 parts, so
# it may have 1 part up to one per frame; and no script has more parts than frames.
FEWEST_PARTS = 3
MOST_PARTS = 5
FRAMES_PER_REBUILT_PART = 3
FALLBACK_TITLE = "VIDEO"

# Little words that never make a headline or a highlighted caption word on their own.
STOP_WORDS = frozenset({
    "a", "an", "the", "and", "or", "but", "so", "of", "in", "on", "at", "to", "for", "from",
    "by", "with", "about", "as", "into", "onto", "than", "then", "it", "its", "is", "are",
    "was", "were", "be", "been", "being", "this", "that", "these", "those", "every", "each",
    "some", "any", "we", "you", "they", "he", "she", "i", "me", "us", "our", "your", "their",
    "his", "her", "my", "not", "no", "do", "does", "did", "has", "have", "had", "will",
    "would", "can", "could", "should", "just", "there", "here", "what", "why", "how", "when",
    "where", "which", "who", "whom", "because", "if", "nor", "also", "very",
})  # fmt: skip

_NUMBER_WORDS = {
    "zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7,
    "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13,
    "fourteen": 14, "fifteen": 15, "sixteen": 16, "seventeen": 17, "eighteen": 18,
    "nineteen": 19, "twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60,
    "seventy": 70, "eighty": 80, "ninety": 90, "hundred": 100, "thousand": 1000,
}  # fmt: skip
_MATCHING_WORD = re.compile(r"\d+(?:[.,/]\d+)*%?|[^\W\d_]+")
_THOUSANDS_COMMA = re.compile(r"(?<=\d),(?=\d{3}\b)")
# Quotes, brackets, stops and dashes, curly quotes and long dashes included.
_EDGE_PUNCTUATION = "\"'.,;:!?()[]{}-\u2013\u2014\u2026\u201c\u201d\u2018\u2019"


# --- the answer format -----------------------------------------------------------------------


def _empty_means_none(value: object) -> object:
    return None if value == "" else value


TextOrNone = Annotated[
    str | None, BeforeValidator(_empty_means_none), WithJsonSchema({"type": "string"})
]


class PlannedCard(BaseModel):
    """One card: a photo, big words (text) or a big number, shown while its frames are said."""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(description="A short unique id, e.g. 'turbine'.")
    kind: CardKind = Field(
        description="'photo' for a real photo, 'text' for big words alone (a question or a "
        "turning point), 'number' for one big number."
    )
    frames: list[int] = Field(
        description="The script frames this card is shown for: consecutive numbers, 1 for the "
        "first frame. Every frame is on exactly one card."
    )
    headline: str = Field(description="1 to 4 words, taken from the card's own lines.")
    sub_line: TextOrNone = Field(
        description="An optional short line under the headline, at most 6 words, taken from "
        "the card's lines; empty if none."
    )
    number: TextOrNone = Field(
        description="For a number card, the number as it is written in its lines, e.g. "
        "'4 billion'; empty for other cards."
    )
    unit: TextOrNone = Field(
        description="For a number card, the short line under the number, e.g. 'homes'; empty "
        "for other cards."
    )
    # Answered before the search, so the search names the right kind of thing. Only the planner
    # uses it; None on a plan repaired by code.
    picture_subject: TextOrNone = Field(
        description="For a photo card, what its picture must show: 'person', 'animal', 'place' "
        "or 'thing', then which one exactly in this video's story, e.g. 'thing: the hull of a "
        "wooden ship'; empty for other cards."
    )
    photo_search: TextOrNone = Field(
        description="For a photo card, 2 to 5 words to search for a real photo; empty for "
        "other cards."
    )
    backup_photo_search: TextOrNone = Field(
        description="For a photo card, 2 to 5 words to search for the next closest real thing, "
        "shown when no free photo of photo_search exists; empty for other cards."
    )
    arrow_part: TextOrNone = Field(
        description="For a photo card, a part the line names that is clearly visible in the "
        "photo, e.g. 'spillway'; empty if none."
    )
    arrow_draw_word: TextOrNone = Field(
        description="A word in the card's lines: the arrow draws when it is said; empty if "
        "there is no arrow."
    )
    named_place_or_person: TextOrNone = Field(
        description="The real place or person the line or the photo search names, e.g. "
        "'Hoover Dam', or 'Nigeria' for 'dam spillway Nigeria'; empty if none."
    )
    # Set only when no camera could film what the card explains: an animated diagram then shows
    # it, and photo_search is what is shown if that diagram doesn't work out.
    hidden_process: TextOrNone = Field(
        description="For a photo card whose line explains something no camera could film, what "
        "the viewer must understand from its animated diagram, in 1 to 3 sentences; empty for "
        "every other card."
    )
    shows_border_or_map: bool = Field(
        description="True when the card is about a border, a country's shape or a map."
    )
    caption_key_words: list[str] = Field(
        description="1 to 3 words from the card's lines to highlight in the captions."
    )
    emphasis_word: TextOrNone = Field(
        description="For a text card, one word of the headline to show in dark saffron; empty "
        "for other cards."
    )
    key: bool = Field(
        description="True for the (at most 4) photo cards that best tell the story; they fan "
        "out at the end."
    )


class CardPlan(BaseModel):
    """The whole plan: the topic tag, the parts and the cards in order."""

    model_config = ConfigDict(extra="forbid")

    title: str = Field(
        description="The topic tag, at most 4 words, upper case, each a word of the topic or "
        "of the script's lines."
    )
    parts: list[list[int]] = Field(
        description="The frames grouped into 3 to 5 consecutive ideas; every frame exactly "
        "once, in order."
    )
    cards: list[PlannedCard]


# --- words ---------------------------------------------------------------------------------


def matching_words_of(text: str | None) -> list[str]:
    """The text's words as they are compared: lower case, punctuation gone, number words as
    digits ("ten" = "10"), thousands commas gone ("2,335" = "2335"), decimal points kept
    ("2.3" is never "23"). Never raises."""
    if not text:
        return []
    words: list[str] = []
    for token in _MATCHING_WORD.findall(text.lower()):
        if token in _NUMBER_WORDS:
            words.append(str(_NUMBER_WORDS[token]))
        elif token[0].isdigit():
            words.append(_THOUSANDS_COMMA.sub("", token))
        else:
            words.append(token)
    return words


def card_lines(card: PlannedCard, script: ScriptForm) -> list[str]:
    """The voiceovers of the card's frames, in order; frames not in the script are skipped."""
    return [
        script.frames[frame_number - 1].voiceover
        for frame_number in card.frames
        if 1 <= frame_number <= len(script.frames)
    ]


def card_words(card: PlannedCard, script: ScriptForm) -> list[str]:
    """The card's spoken words as written in the script, punctuation included."""
    return [word for line in card_lines(card, script) for word in line.split()]


def words_are_in_lines(text: str | None, lines: Sequence[str]) -> bool:
    """True when every word of the text is somewhere in the lines (any order). Empty text is
    never in the lines. Never raises."""
    wanted = matching_words_of(text)
    if not wanted:
        return False
    said = {word for line in lines for word in matching_words_of(line)}
    return all(word in said for word in wanted)


def words_run_in_lines(text: str | None, lines: Sequence[str]) -> bool:
    """True when the text's words appear in the lines next to each other, in order (how a
    number must appear: "4 billion"). Never raises."""
    wanted = matching_words_of(text)
    if not wanted:
        return False
    said = [word for line in lines for word in matching_words_of(line)]
    return any(said[start : start + len(wanted)] == wanted for start in range(len(said)))


def _word_count(text: str | None) -> int:
    return len(text.split()) if text else 0


def _plain_word(word: str) -> str:
    """A script word without the punctuation around it ("wall." -> "wall")."""
    return word.strip(_EDGE_PUNCTUATION)


def _is_content_word(word: str) -> bool:
    matching = matching_words_of(word)
    return bool(matching) and "".join(matching) not in STOP_WORDS and matching[0] not in STOP_WORDS


def _content_words(words: Sequence[str]) -> list[str]:
    """The words worth showing, without their punctuation; all the words when none is."""
    plain = [_plain_word(word) for word in words if matching_words_of(word)]
    content = [word for word in plain if _is_content_word(word)]
    return content or plain


# --- timing ----------------------------------------------------------------------------------


@dataclass(frozen=True)
class CardTime:
    """When a card is on screen, in seconds from the start of the voice."""

    start: float
    end: float


def card_times(plan: CardPlan, alignment: WordAlignment, total_seconds: float) -> list[CardTime]:
    """Each card starts 0.1 s before its first word is said (the first card at 0) and ends
    where the next card starts; the last card runs to ``total_seconds``. A card with no
    spoken words starts at the next word said after it. Never raises."""
    starts: list[float] = []
    for index, card in enumerate(plan.cards):
        previous_start = starts[-1] if starts else 0.0
        if index == 0:
            starts.append(0.0)
            continue
        first_frame = card.frames[0] if card.frames else None
        word_start = next(
            (
                word.start
                for word in alignment.words
                if first_frame is not None and word.frame_number >= first_frame
            ),
            total_seconds,
        )
        starts.append(max(word_start - CARD_LEAD_IN_SECONDS, previous_start, 0.0))
    ends = [*starts[1:], total_seconds]
    return [
        CardTime(start=start, end=max(end, start)) for start, end in zip(starts, ends, strict=True)
    ]


# --- the checks ------------------------------------------------------------------------------


def find_card_plan_problems(
    plan: CardPlan,
    script: ScriptForm,
    alignment: WordAlignment,
    total_seconds: float,
    *,
    topic: str,
) -> list[str]:
    """Every way the plan breaks the free rules, as plain sentences; empty when it keeps them.
    ``topic`` is the video's topic: the title's words must come from it or the script's lines.
    Card lengths are only checked once the cards cover the frames properly."""
    frame_count = len(script.frames)
    coverage_problems = _frame_coverage_problems(plan, frame_count)
    problems = [
        *coverage_problems,
        *_title_problems(plan.title, topic, script),
        *_part_problems(plan, frame_count),
        *_id_problems(plan),
        *_kind_count_problems(plan),
        *_key_card_problems(plan),
        *_hidden_process_problems(plan),
    ]
    for card in plan.cards:
        problems.extend(_card_word_problems(card, script))
    if not coverage_problems:
        problems.extend(_card_length_problems(plan, alignment, total_seconds))
    return problems


def _frame_coverage_problems(plan: CardPlan, frame_count: int) -> list[str]:
    if not plan.cards:
        return ["The plan has no cards."]
    covered = [frame for card in plan.cards for frame in card.frames]
    expected = list(range(1, frame_count + 1))
    if covered == expected:
        return []
    problems: list[str] = []
    missing = [frame for frame in expected if frame not in covered]
    if missing:
        problems.append(f"Frames {missing} are on no card; every frame must be on one card.")
    repeated = sorted({frame for frame in covered if covered.count(frame) > 1})
    if repeated:
        problems.append(f"Frames {repeated} are on more than one card; each goes on one card.")
    unknown = sorted({frame for frame in covered if frame not in expected})
    if unknown:
        problems.append(f"Frames {unknown} aren't in the script, which has {frame_count}.")
    if not problems:
        problems.append(
            f"The cards' frames must run in order, 1 to {frame_count}; they run {covered}."
        )
    return problems


def _title_problems(title: str, topic: str, script: ScriptForm) -> list[str]:
    """The title (the topic tag, on screen the whole video) is 1 to 4 words, each said in the
    topic or the script's lines (any order, matched as the cards' words are)."""
    words = _word_count(title)
    if not 1 <= words <= MOST_TITLE_WORDS:
        return [f"The title must be 1 to {MOST_TITLE_WORDS} words; '{title}' has {words}."]
    if not words_are_in_lines(title, [topic, *_all_lines(script)]):
        return [
            f"The title '{title}' has words not in the topic or the script's lines; take its "
            "words from them."
        ]
    return []


def _all_lines(script: ScriptForm) -> list[str]:
    return [frame.voiceover for frame in script.frames]


def _parts_range(frame_count: int) -> tuple[int, int]:
    if frame_count < FEWEST_PARTS:
        return min(1, frame_count), frame_count
    return FEWEST_PARTS, min(MOST_PARTS, frame_count)


def _part_problems(plan: CardPlan, frame_count: int) -> list[str]:
    problems: list[str] = []
    fewest, most = _parts_range(frame_count)
    if not fewest <= len(plan.parts) <= most:
        problems.append(
            f"The script needs {fewest} to {most} parts; the plan has {len(plan.parts)}."
        )
    in_parts = [frame for part in plan.parts for frame in part]
    if in_parts != list(range(1, frame_count + 1)) or any(not part for part in plan.parts):
        problems.append(
            f"The parts must hold every frame once, in order, 1 to {frame_count}; they hold "
            f"{plan.parts}."
        )
    return problems


def _id_problems(plan: CardPlan) -> list[str]:
    ids = [card.id for card in plan.cards]
    repeated = sorted({card_id for card_id in ids if ids.count(card_id) > 1})
    return [f"Card id '{card_id}' is used more than once; ids must differ." for card_id in repeated]


def _kind_count_problems(plan: CardPlan) -> list[str]:
    problems: list[str] = []
    kinds = [card.kind for card in plan.cards]
    text_count = kinds.count("text")
    if text_count * CARDS_PER_TEXT_CARD > len(kinds):
        problems.append(
            f"There are {text_count} text cards in {len(kinds)} cards; at most one card in "
            f"{CARDS_PER_TEXT_CARD} may be a text card."
        )
    number_count = kinds.count("number")
    if number_count > MOST_NUMBER_CARDS:
        problems.append(
            f"There are {number_count} number cards; at most {MOST_NUMBER_CARDS} are allowed."
        )
    return problems


def _key_card_problems(plan: CardPlan) -> list[str]:
    problems: list[str] = []
    key_cards = [card for card in plan.cards if card.key]
    if len(key_cards) > MOST_KEY_CARDS:
        problems.append(
            f"There are {len(key_cards)} key cards; at most {MOST_KEY_CARDS} are allowed."
        )
    problems.extend(
        f"Card '{card.id}' is a key card but a {card.kind} card; only photo cards may be key."
        for card in key_cards
        if card.kind != "photo"
    )
    return problems


def _hidden_process_problems(plan: CardPlan) -> list[str]:
    """Only a few photo cards may explain something no camera could film, and never with an
    arrow, or in the pile of photos at the end."""
    explaining = [card for card in plan.cards if card.hidden_process]
    problems: list[str] = []
    if len(explaining) > MOST_HIDDEN_PROCESS_CARDS:
        problems.append(
            f"There are {len(explaining)} cards with a hidden process; at most "
            f"{MOST_HIDDEN_PROCESS_CARDS} are allowed."
        )
    for card in explaining:
        if card.kind != "photo":
            problems.append(
                f"Card '{card.id}' has a hidden process but is a {card.kind} card; only photo "
                "cards may have one."
            )
        elif card.arrow_part is not None:
            problems.append(
                f"Card '{card.id}' has both a hidden process and an arrow part; leave the arrow "
                "part empty."
            )
        if card.key:
            problems.append(
                f"Card '{card.id}' has a hidden process, so it can't be a key card: only "
                "photos fan out at the end."
            )
    return problems


def _card_word_problems(card: PlannedCard, script: ScriptForm) -> list[str]:
    """The card's on-screen words must come from its lines, and each kind of card must have
    what it needs."""
    lines = card_lines(card, script)
    name = f"Card '{card.id}'"
    return [
        *_headline_and_sub_line_problems(card, lines, name),
        *_card_kind_problems(card, lines, name),
        *_caption_key_word_problems(card, lines, name),
        *_emphasis_and_arrow_word_problems(card, lines, name),
    ]


def _headline_and_sub_line_problems(
    card: PlannedCard, lines: Sequence[str], name: str
) -> list[str]:
    """The headline and sub-line must be short enough and use only words from the lines."""
    problems: list[str] = []
    headline_words = _word_count(card.headline)
    if not 1 <= headline_words <= MOST_HEADLINE_WORDS:
        problems.append(
            f"{name}'s headline must be 1 to {MOST_HEADLINE_WORDS} words; "
            f"'{card.headline}' has {headline_words}."
        )
    if headline_words and not words_are_in_lines(card.headline, lines):
        problems.append(f"{name}'s headline '{card.headline}' has words not in its lines.")
    if card.sub_line is not None and (
        _word_count(card.sub_line) > MOST_SUB_LINE_WORDS
        or not words_are_in_lines(card.sub_line, lines)
    ):
        problems.append(
            f"{name}'s sub-line '{card.sub_line}' must be at most {MOST_SUB_LINE_WORDS} words, "
            "all from its lines."
        )
    return problems


def _card_kind_problems(card: PlannedCard, lines: Sequence[str], name: str) -> list[str]:
    """A number card needs a number that is said, and a photo card needs a photo search."""
    problems: list[str] = []
    if card.kind == "number" and card.number is None:
        problems.append(f"{name} is a number card with no number.")
    if (
        card.kind == "number"
        and card.number is not None
        and not words_run_in_lines(card.number, lines)
    ):
        problems.append(f"{name}'s number '{card.number}' isn't said in its lines.")
    if card.kind == "photo" and not card.photo_search:
        problems.append(f"{name} is a photo card with no photo search.")
    return problems


def _caption_key_word_problems(card: PlannedCard, lines: Sequence[str], name: str) -> list[str]:
    """The card needs a few caption key words, each said in its lines."""
    problems: list[str] = []
    if not 1 <= len(card.caption_key_words) <= MOST_CAPTION_KEY_WORDS:
        problems.append(
            f"{name} has {len(card.caption_key_words)} caption key words; it needs 1 to "
            f"{MOST_CAPTION_KEY_WORDS}."
        )
    problems.extend(
        f"{name}'s caption key word '{word}' isn't in its lines."
        for word in card.caption_key_words
        if not words_are_in_lines(word, lines)
    )
    return problems


def _emphasis_and_arrow_word_problems(
    card: PlannedCard, lines: Sequence[str], name: str
) -> list[str]:
    """The emphasis word (text cards only) and the arrow draw word must be said in the lines."""
    problems: list[str] = []
    if card.emphasis_word is not None and card.kind != "text":
        problems.append(f"{name} has an emphasis word, but only text cards may have one.")
    if card.emphasis_word is not None and not words_are_in_lines(card.emphasis_word, lines):
        problems.append(f"{name}'s emphasis word '{card.emphasis_word}' isn't in its lines.")
    if card.arrow_draw_word is not None and not words_are_in_lines(card.arrow_draw_word, lines):
        problems.append(f"{name}'s arrow draw word '{card.arrow_draw_word}' isn't in its lines.")
    return problems


def _card_length_problems(
    plan: CardPlan, alignment: WordAlignment, total_seconds: float
) -> list[str]:
    return [
        f"Card '{card.id}' is too short: {time.end - time.start:.1f} seconds; every card lasts "
        f"at least {SHORTEST_CARD_SECONDS} seconds."
        for card, time in zip(plan.cards, card_times(plan, alignment, total_seconds), strict=True)
        if time.end - time.start < SHORTEST_CARD_SECONDS
    ]


# --- the repairs -----------------------------------------------------------------------------


def repair_card_plan(
    plan: CardPlan,
    script: ScriptForm,
    alignment: WordAlignment,
    total_seconds: float,
    *,
    topic: str,
) -> CardPlan:
    """Fix in code what the checks find, in an order where no repair undoes another:
    1. cards too short, or with no spoken words, merge into the card before (the first card
       into the one after), which only gives a card more lines;
    2. repeated ids get a number;
    3. headlines not from the lines are rebuilt from the first 3 content words of the lines;
    4. number cards without their number, and extra number cards, become text cards; then
       extra text cards become photo cards searched by their headline;
    5. words not in the lines are dropped (a card left with no caption key word gets its
       first content word), and a photo card with no search searches by its headline;
    6. only photo cards stay key, and only the first 4;
    7. only photo cards keep a hidden process, only the first 3, and none keeps an arrow or
       stays key;
    8. broken parts are rebuilt evenly, and a broken title becomes the topic, upper-cased and
       cut to 4 words (the first 4 content words of the lines when the topic has no words).
    A plan whose cards don't cover the frames is not touched by step 1 (the step fails). The
    plan given is never changed."""
    cards = list(plan.cards)
    if not _frame_coverage_problems(plan, len(script.frames)):
        cards = _merge_short_and_wordless_cards(plan, script, alignment, total_seconds)
    cards = _with_unique_ids(cards)
    cards = [_with_headline_from_lines(card, script) for card in cards]
    cards = _with_number_cards_capped(cards, script)
    cards = _with_text_cards_capped(cards)
    cards = [_with_words_from_lines(card, script) for card in cards]
    cards = _with_key_cards_capped(cards)
    cards = _with_hidden_processes_capped(cards)
    return CardPlan(
        title=_repaired_title(plan.title, topic, script),
        parts=_repaired_parts(plan.parts, len(script.frames)),
        cards=cards,
    )


def _merge_short_and_wordless_cards(
    plan: CardPlan, script: ScriptForm, alignment: WordAlignment, total_seconds: float
) -> list[PlannedCard]:
    cards = list(plan.cards)
    while len(cards) > 1:
        times = card_times(plan.model_copy(update={"cards": cards}), alignment, total_seconds)
        needs_merging = next(
            (
                index
                for index, (card, time) in enumerate(zip(cards, times, strict=True))
                if not card_words(card, script) or time.end - time.start < SHORTEST_CARD_SECONDS
            ),
            None,
        )
        if needs_merging is None:
            break
        if needs_merging == 0:
            first, second = cards[0], cards[1]
            cards[0:2] = [second.model_copy(update={"frames": [*first.frames, *second.frames]})]
        else:
            before, short = cards[needs_merging - 1], cards[needs_merging]
            merged = before.model_copy(update={"frames": [*before.frames, *short.frames]})
            cards[needs_merging - 1 : needs_merging + 1] = [merged]
    return cards


def _with_unique_ids(cards: Sequence[PlannedCard]) -> list[PlannedCard]:
    used: set[str] = set()
    unique: list[PlannedCard] = []
    for card in cards:
        card_id = card.id
        suffix = 2
        while card_id in used:
            card_id = f"{card.id}-{suffix}"
            suffix += 1
        used.add(card_id)
        unique.append(card if card_id == card.id else card.model_copy(update={"id": card_id}))
    return unique


def _with_headline_from_lines(card: PlannedCard, script: ScriptForm) -> PlannedCard:
    lines = card_lines(card, script)
    if 1 <= _word_count(card.headline) <= MOST_HEADLINE_WORDS and words_are_in_lines(
        card.headline, lines
    ):
        return card
    rebuilt = " ".join(_content_words(card_words(card, script))[:REBUILT_HEADLINE_WORDS])
    return card.model_copy(update={"headline": rebuilt})


def _as_text_card(card: PlannedCard) -> PlannedCard:
    return card.model_copy(update={"kind": "text", "number": None, "unit": None, "key": False})


def _with_number_cards_capped(
    cards: Sequence[PlannedCard], script: ScriptForm
) -> list[PlannedCard]:
    """A number card without its number in its lines, or past the third, becomes a text card."""
    capped: list[PlannedCard] = []
    numbers_kept = 0
    for card in cards:
        if card.kind == "number":
            number_is_said = card.number is not None and words_run_in_lines(
                card.number, card_lines(card, script)
            )
            if number_is_said and numbers_kept < MOST_NUMBER_CARDS:
                numbers_kept += 1
            else:
                card = _as_text_card(card)
        capped.append(card)
    return capped


def _with_text_cards_capped(cards: Sequence[PlannedCard]) -> list[PlannedCard]:
    """Text cards past one in three become photo cards searched by their headline."""
    text_cards_allowed = len(cards) // CARDS_PER_TEXT_CARD
    capped: list[PlannedCard] = []
    text_cards_kept = 0
    for card in cards:
        if card.kind == "text":
            if text_cards_kept < text_cards_allowed:
                text_cards_kept += 1
            else:
                card = card.model_copy(
                    update={"kind": "photo", "photo_search": card.headline, "emphasis_word": None}
                )
        capped.append(card)
    return capped


def _with_words_from_lines(card: PlannedCard, script: ScriptForm) -> PlannedCard:
    """Drop the on-screen words that aren't in the card's lines."""
    lines = card_lines(card, script)
    sub_line = card.sub_line
    if sub_line is not None and (
        _word_count(sub_line) > MOST_SUB_LINE_WORDS or not words_are_in_lines(sub_line, lines)
    ):
        sub_line = None
    key_words = [word for word in card.caption_key_words if words_are_in_lines(word, lines)]
    key_words = key_words[:MOST_CAPTION_KEY_WORDS] or _content_words(card_words(card, script))[:1]
    emphasis_word = card.emphasis_word
    if card.kind != "text" or not words_are_in_lines(emphasis_word, lines):
        emphasis_word = None
    arrow_draw_word = card.arrow_draw_word
    if not words_are_in_lines(arrow_draw_word, lines):
        arrow_draw_word = None
    photo_search = card.photo_search
    if card.kind == "photo" and not photo_search:
        photo_search = card.headline
    return card.model_copy(
        update={
            "sub_line": sub_line,
            "caption_key_words": key_words,
            "emphasis_word": emphasis_word,
            "arrow_draw_word": arrow_draw_word,
            "photo_search": photo_search,
        }
    )


def _with_key_cards_capped(cards: Sequence[PlannedCard]) -> list[PlannedCard]:
    """Only photo cards stay key, and only the first four of them."""
    capped: list[PlannedCard] = []
    keys_kept = 0
    for card in cards:
        stays_key = card.key and card.kind == "photo" and keys_kept < MOST_KEY_CARDS
        if stays_key:
            keys_kept += 1
        capped.append(card if card.key == stays_key else card.model_copy(update={"key": False}))
    return capped


def _with_hidden_processes_capped(cards: Sequence[PlannedCard]) -> list[PlannedCard]:
    """Only photo cards keep a hidden process, and only the first three of them; the others
    show a photo. A card that keeps one has no arrow and isn't key."""
    capped: list[PlannedCard] = []
    processes_kept = 0
    for card in cards:
        if card.hidden_process:
            if card.kind == "photo" and processes_kept < MOST_HIDDEN_PROCESS_CARDS:
                processes_kept += 1
                card = card.model_copy(
                    update={"arrow_part": None, "arrow_draw_word": None, "key": False}
                )
            else:
                card = card.model_copy(update={"hidden_process": None})
        capped.append(card)
    return capped


def _repaired_title(title: str, topic: str, script: ScriptForm) -> str:
    if not _title_problems(title, topic, script):
        return title
    from_topic = " ".join(topic.split()[:MOST_TITLE_WORDS]).upper()
    if matching_words_of(from_topic):
        return from_topic
    line_words = [word for line in _all_lines(script) for word in line.split()]
    from_lines = _content_words(line_words)[:MOST_TITLE_WORDS]
    return " ".join(from_lines).upper() or FALLBACK_TITLE


def _repaired_parts(parts: list[list[int]], frame_count: int) -> list[list[int]]:
    """The parts as they are when they keep the rules, else the frames split evenly."""
    fewest, most = _parts_range(frame_count)
    in_parts = [frame for part in parts for frame in part]
    if fewest <= len(parts) <= most and all(parts) and in_parts == list(range(1, frame_count + 1)):
        return parts
    part_count = min(most, max(fewest, round(frame_count / FRAMES_PER_REBUILT_PART)))
    if part_count == 0:
        return []
    rebuilt: list[list[int]] = []
    next_frame = 1
    for index in range(part_count):
        size = frame_count // part_count + (1 if index < frame_count % part_count else 0)
        rebuilt.append(list(range(next_frame, next_frame + size)))
        next_frame += size
    return rebuilt
