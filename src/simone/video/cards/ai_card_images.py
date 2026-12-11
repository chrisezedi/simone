"""AI images for editorial-stack photo cards that have no fitting real photo (ADRs 0047, 0058).

Where it sits in the flow: card plan → finding pictures (Commons search → simpler search →
**an AI image**) → arrows → page.

1. ``why_no_ai_image`` is the no-AI rule. A card about a named person or a named real place, a
   card showing a border or a map, or a card whose Commons photos the picker labelled with a
   place (on either search, a "none" included), never gets an AI image: AI must not invent a
   likeness, pretend to be a real place or draw a false border. As a backstop for a plan that
   forgot to name the place, a likely name anywhere on the card blocks it too: a capitalised
   word in the photo search, or one that doesn't start a sentence in the headline or the
   spoken lines ("dam spillway Nigeria", "Why Aswan?"), and so does a search the plan repair
   copied from the headline. Such a card stays a text card, with a note: a text card is the
   safe outcome.
2. ``card_image_prompt`` writes the Seedream prompt in code, only from content words with no
   capital letter (what the card should show, then the line's), so no name ever reaches the
   image model, in the cinematic photo style the owner liked (2026-12-09 style samples): a
   realistic photograph in natural light of a generic example, not any specific real place,
   landmark, brand or person, with no text, faces, maps or logos.
3. ``make_checked_ai_image`` makes the image (Seedream 5.5, 3:2) and has Opus check it
   (``video/check_ai_image``): does it clearly show the subject, with no text, no recognisable
   real person, no map or flag, nothing that looks like a specific real place or landmark, and
   no obvious AI mistakes? On a "no" one more image is made; on a second "no" the card stays a
   text card. An image that couldn't be made or checked this time fails the step (Retry).

An AI image never gets an arrow (``arrow_placing``): an AI picture's parts may be wrong. Its
credit line under the card is "AI image".

Each image is checked against the cost limit at Seedream's worst case, and each check at its
Opus worst case, before it is made. What they cost goes on the ledger under "making_pictures"
(shown as "Finding pictures").
"""

import base64
import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Protocol

from pydantic import BaseModel, ConfigDict, Field

from simone.config import SEEDREAM_FIRST_MODEL, SEEDREAM_WORST_CASE_USD, VIDEO_OPUS_PRICE
from simone.costs import metered
from simone.llm.client import MAX_TOKENS, StructuredResult
from simone.llm.errors import LLMCallError, StepName
from simone.pipeline.prompt_store import FetchedPrompt
from simone.video.cards.card_plan import STOP_WORDS, PlannedCard
from simone.video.cards.photo_picking import FAILS_EVERY_PICK, PhotoPicker, PhotoShrinker
from simone.video.openrouter_media_client import GeneratedPicture, MediaCallError
from simone.video.opus_failure_reasons import plain_reason_for_opus_failure
from simone.video.video_cost_ledger import IMAGE_AS_CHARACTERS, CostLedger, worst_case_call_cost_usd
from simone.video.video_steps import VideoStepError

__all__ = [
    "AI_IMAGE_CREDIT_LINE",
    "AI_IMAGE_MODEL",
    "CHECK_AI_IMAGE_PROMPT_NAME",
    "CHECK_AI_IMAGE_STEP",
    "MOST_AI_IMAGE_TRIES",
    "AcceptedAiImage",
    "AiImageCheck",
    "AiImageMakingProgress",
    "AiImageUnavailable",
    "CardImageMaker",
    "RejectedAiImages",
    "card_image_prompt",
    "check_request",
    "generic_words",
    "likely_name_on_card",
    "make_checked_ai_image",
    "why_no_ai_image",
]

logger = logging.getLogger(__name__)

CHECK_AI_IMAGE_PROMPT_NAME = "video/check_ai_image"
CHECK_AI_IMAGE_STEP: StepName = "video_check_ai_image"
AI_IMAGE_MODEL = SEEDREAM_FIRST_MODEL
AI_IMAGE_CREDIT_LINE = "AI image"  # under the card
# The first image, and one more when the check says no.
MOST_AI_IMAGE_TRIES = 2
# A long line adds little to the picture and may get drawn as text.
MOST_LINE_CHARACTERS_IN_THE_PROMPT = 240
# Answers from OpenRouter that no other card's image would get past either.
FAILS_EVERY_IMAGE = ("auth", "credits")


class CardImageMaker(Protocol):
    """``OpenRouterMediaClient.make_card_image`` (tests pass a fake). Raises
    ``MediaCallError``."""

    def make_card_image(self, prompt: str, *, model: str) -> GeneratedPicture: ...


class AiImageMakingProgress(Protocol):
    def picture_made(self, line: str) -> None: ...


class AiImageCheck(BaseModel):
    """Opus's check of an AI image. A strict format with no nullable fields."""

    model_config = ConfigDict(extra="forbid")

    fit_to_show: bool = Field(
        description="True only when the image clearly shows the card's subject, with no text, "
        "no recognisable real person, no map or flag, nothing that looks like a specific, "
        "recognisable real place or landmark, and no obvious AI mistakes."
    )
    why: str = Field(description="One sentence: what the image shows, and what is wrong if any.")


@dataclass(frozen=True)
class AcceptedAiImage:
    """An image that passed its check: the PNG as Seedream made it."""

    picture: bytes


@dataclass(frozen=True)
class RejectedAiImages:
    """Every image made was turned down by the check; ``why`` is the last check's reason."""

    why: str


@dataclass(frozen=True)
class AiImageUnavailable:
    """No image could be made or checked this time (a passing failure): Retry tries again."""

    plain_reason: str


# --- the no-AI rule --------------------------------------------------------------------------


def why_no_ai_image(
    card: PlannedCard, *, picker_place_label: str, lines: Sequence[str]
) -> str | None:
    """Why this card may not get an AI image, in words for the owner's note, or ``None`` when it
    may. ``picker_place_label`` is the first place label the photo picker gave on the card's
    failed searches ("" when it gave none); ``lines`` are the card's spoken lines.

    Besides the plan's named place or person, its border or map flag and the picker's label, a
    likely name anywhere on the card blocks it (``likely_name_on_card``): the plan may forget to
    name a place, and a text card is the safe outcome. So does a search the plan repair made:
    both repairs that give a photo card a search (a text card turned into a photo card, a photo
    card with no search) copy its headline word for word, so a search exactly equal to the
    headline was never chosen as a picture."""
    if card.named_place_or_person:
        return f"an AI image may not stand in for {card.named_place_or_person.strip()}"
    if card.shows_border_or_map:
        return "an AI image would invent the borders"
    place = " ".join(picker_place_label.split())
    if place:
        return f"an AI image may not stand in for {place}"
    if card.photo_search is not None and card.photo_search == card.headline:
        return "the plan repair made this card's search from its headline"
    name = likely_name_on_card(card, lines)
    if name is not None:
        return f'"{name}" may name a real place, person or brand an AI image may not stand in for'
    if not generic_words(card.photo_search or card.headline):
        return "there is nothing generic for an AI image to show"
    return None


def likely_name_on_card(card: PlannedCard, lines: Sequence[str]) -> str | None:
    """The first capitalised word on the card that is likely a name (a person, place or
    brand), or ``None``. In the headline and the spoken lines a capital that starts a sentence
    doesn't count (nor does "I"); the photo search is a few words, not a sentence, so any
    capital in it counts ("Aswan dam", "dam spillway Nigeria")."""
    for word in (card.photo_search or "").split():
        plain = _plain(word)
        if _is_capitalised(plain):
            return plain
    for text in (card.headline, *lines):
        name = _capitalised_word_inside_a_sentence(text)
        if name is not None:
            return name
    return None


_SENTENCE_ENDS = (".", "!", "?", "\u2026")
_PRONOUN_I = frozenset(
    {"I", "I'm", "I've", "I'd", "I'll", "I\u2019m", "I\u2019ve", "I\u2019d", "I\u2019ll"}
)
_EDGE_PUNCTUATION = "\"'.,;:!?()[]{}-\u2013\u2014\u2026\u201c\u201d\u2018\u2019"


def _plain(word: str) -> str:
    """The word without the punctuation around it, and without a possessive "'s"."""
    plain = word.strip(_EDGE_PUNCTUATION)
    for possessive in ("'s", "\u2019s"):
        plain = plain.removesuffix(possessive)
    return plain


def _is_capitalised(plain_word: str) -> bool:
    return bool(plain_word) and plain_word[0].isupper() and plain_word not in _PRONOUN_I


def _capitalised_word_inside_a_sentence(text: str) -> str | None:
    """The first capitalised word that doesn't start a sentence; the text's first word starts
    one, and so does each word after ".", "!", "?" or "…"."""
    starts_a_sentence = True
    for word in text.split():
        plain = _plain(word)
        if plain and not starts_a_sentence and _is_capitalised(plain):
            return plain
        if plain:
            starts_a_sentence = False
        if word.rstrip("\"')]}\u201d\u2019").endswith(_SENTENCE_ENDS):
            starts_a_sentence = True
    return None


def generic_words(text: str | None) -> list[str]:
    """The text's content words with no capital letter in them: what an AI image may be
    asked to show (no names, even one that starts a sentence)."""
    words: list[str] = []
    for word in (text or "").split():
        plain = _plain(word)
        if not plain or any(letter.isupper() for letter in plain):
            continue
        if plain.casefold() in STOP_WORDS:
            continue
        words.append(plain)
    return words


# --- the prompt ------------------------------------------------------------------------------


def card_image_prompt(photo_search: str, lines: Sequence[str]) -> str:
    """The Seedream prompt for a card's AI image, in the cinematic photo style, with nothing an
    AI image may not show. It is built only from content words with no capital letter in them
    (what the card should show, then the line's), so no name ever reaches the image model, and
    it asks for a generic example, never a real place, landmark, brand or person."""
    subject = " ".join(generic_words(photo_search)) or "the subject"
    about = " ".join(generic_words(" ".join(lines)))
    if len(about) > MOST_LINE_CHARACTERS_IN_THE_PROMPT:
        about = about[:MOST_LINE_CHARACTERS_IN_THE_PROMPT].rsplit(" ", 1)[0]
    return (
        f"Realistic cinematic photograph of {subject}, a generic example, not any specific real "
        "place, landmark, brand or person. "
        + (f"The picture is about: {about}. " if about else "")
        + "The subject is large, sharp and easy to recognise, filling most of a wide horizontal "
        "frame. Natural light with soft warm and cool highlights, rich but true colours, shallow "
        "depth of field, ultra detailed, like a professional documentary photo. "
        "No text, no letters, no numbers, no signs, no labels, no logos, no watermark. "
        "No people's faces. No maps, no flags, no diagrams."
    )


# --- making and checking ---------------------------------------------------------------------


def make_checked_ai_image(
    *,
    lines: Sequence[str],
    photo_search: str,
    maker: CardImageMaker,
    checker: PhotoPicker,
    shrink: PhotoShrinker,
    fetch_prompt: Callable[[str], FetchedPrompt],
    ledger: CostLedger,
    cost_limit_usd: float,
    progress: AiImageMakingProgress,
) -> AcceptedAiImage | RejectedAiImages | AiImageUnavailable:
    """Make the card's AI image and check it; one more image when the check says no. The check
    sees the image shrunk to 640 px wide. Raises ``CostLimitReachedError`` before a call that
    could go past the limit, and ``VideoStepError`` when OpenRouter refuses the key or is out
    of credit. The check prompt is fetched first, so a prompt that can't be fetched stops the
    step before any image is paid for."""
    check_prompt = fetch_prompt(CHECK_AI_IMAGE_PROMPT_NAME)
    prompt = card_image_prompt(photo_search, lines)
    last_why = ""
    for try_number in range(1, MOST_AI_IMAGE_TRIES + 1):
        picture = _make_one_image(prompt, maker, ledger, cost_limit_usd)
        if isinstance(picture, AiImageUnavailable):
            return picture
        small = shrink(picture)
        if small is None:
            return AiImageUnavailable("the AI image couldn't be read")
        check = _check_one_image(
            lines, photo_search, small, checker, check_prompt, ledger, cost_limit_usd
        )
        if isinstance(check, AiImageUnavailable):
            return check
        if check.fit_to_show:
            progress.picture_made(f"Made an AI image of {photo_search}")
            return AcceptedAiImage(picture=picture)
        logger.info("AI image %d of %s turned down: %s", try_number, photo_search, check.why)
        last_why = check.why
        if try_number < MOST_AI_IMAGE_TRIES:
            progress.picture_made(f"The AI image of {photo_search} didn't pass; making another")
    return RejectedAiImages(why=last_why)


def _make_one_image(
    prompt: str, maker: CardImageMaker, ledger: CostLedger, cost_limit_usd: float
) -> bytes | AiImageUnavailable:
    ledger.make_sure_there_is_room_for(
        worst_case_usd=SEEDREAM_WORST_CASE_USD, limit_usd=cost_limit_usd
    )
    picture: GeneratedPicture | None = None
    failure: MediaCallError | None = None
    with metered() as meter:
        try:
            picture = maker.make_card_image(prompt, model=AI_IMAGE_MODEL)
        except MediaCallError as error:
            failure = error
    spent = meter.summary()["llm"]
    if spent:
        ledger.add_openrouter_spend("making_pictures", spent)
    if picture is not None and picture.data:
        return picture.data
    if failure is not None and failure.kind in FAILS_EVERY_IMAGE:
        raise VideoStepError(
            "making_pictures",
            "Couldn't make AI images: OpenRouter refused the key or is out of credit",
        )
    logger.warning("couldn't make an AI image: %s", failure.detail if failure else "no picture")
    return AiImageUnavailable("Seedream didn't make the image")


def check_request(lines: Sequence[str], photo_search: str) -> str:
    """What Opus reads besides the image: the line and what the card should show."""
    return (
        f"<line>\n{' '.join(line.strip() for line in lines)}\n</line>\n\n"
        f"<card_should_show>\n{photo_search}\n</card_should_show>"
    )


def _check_one_image(
    lines: Sequence[str],
    photo_search: str,
    small_jpeg: bytes,
    checker: PhotoPicker,
    prompt: FetchedPrompt,
    ledger: CostLedger,
    cost_limit_usd: float,
) -> AiImageCheck | AiImageUnavailable:
    """One paid check: against the cost limit first, and on the ledger after (a failed call is
    paid for too)."""
    request = check_request(lines, photo_search)
    ledger.make_sure_there_is_room_for(
        worst_case_usd=worst_case_call_cost_usd(
            prompt_characters=len(prompt.text) + len(request) + IMAGE_AS_CHARACTERS,
            max_tokens=MAX_TOKENS[CHECK_AI_IMAGE_STEP],
            price=VIDEO_OPUS_PRICE,
        ),
        limit_usd=cost_limit_usd,
    )
    result: StructuredResult[AiImageCheck] | None = None
    failure: LLMCallError | None = None
    with metered() as meter:
        try:
            result = checker.structured_with_usage(
                CHECK_AI_IMAGE_STEP,
                system=prompt.text,
                user=request,
                schema=AiImageCheck,
                images=["data:image/jpeg;base64," + base64.b64encode(small_jpeg).decode()],
            )
        except LLMCallError as error:
            failure = error
    spent = meter.summary()["llm"]
    if spent:
        ledger.add_claude_spend(
            "making_pictures",
            result.usage.model if result else None,
            total_usd=spent,
            is_byok=result.usage.is_byok if result else None,
        )
    if result is not None:
        return result.value
    kind = failure.kind if failure else "http"
    if kind in FAILS_EVERY_PICK:
        raise VideoStepError(
            "making_pictures",
            "Couldn't check AI images: OpenRouter refused the key or is out of credit",
        )
    return AiImageUnavailable(plain_reason_for_opus_failure(kind))
