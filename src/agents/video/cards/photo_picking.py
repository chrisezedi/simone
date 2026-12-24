"""Photo picking for an editorial-stack photo card: the Commons candidates, and Opus's pick.

Where it sits in the flow: card plan → **finding pictures** (search → candidates → pick) → page.

1. ``card_photo_candidates`` searches Commons for the card's ``photo_search`` words and keeps, in
   search order, the results that fit the card (``fits_an_editorial_card``: a JPEG, under a
   licence the rules allow, not extremely wide or tall). The caller may shorten a long list to the
   most promising ones (``photo_shortlist``). It downloads them one at a time until it has
   ``MOST_CANDIDATES``, and shrinks each to 640 px wide with ffmpeg for the picker. A photo too
   tall for the 920x640 card is first put whole in the middle of a card-shaped picture, with a
   blurred copy of it behind, so the crop can't cut off a head. A photo that won't download or
   shrink is skipped, and
   so is a photo another card already shows (``leave_out``), so no photo appears twice. When a
   download stays busy (429 or 503 after its retries), the candidates already downloaded are
   used; with none downloaded, Commons counts as not answering.
2. ``pick_card_photo`` sends the shrunk candidates, in order, to Opus with the card's line, what
   the card should show, the real place or person it must be, and each candidate's Commons title
   and description. Opus answers with a candidate's number or -1 for none, one sentence why, and
   a short place label taken from the Commons text (or ""). A "none" may carry a label too, when
   the candidates clearly show the search is about one real place: the no-AI rule then keeps an
   AI image from standing in for it.

The pick is checked against the cost limit at its worst case before it is asked for, and what it
cost goes on the ledger under the "making_pictures" step (shown as "Finding pictures").
"""

import base64
import json
import logging
import subprocess
from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass
from typing import Protocol

from pydantic import BaseModel, ConfigDict, Field

from agents.video.cards.card_plan import STOP_WORDS
from agents.video.opus_failure_reasons import plain_reason_for_opus_failure
from agents.video.video_cost_ledger import IMAGE_AS_CHARACTERS, CostLedger, worst_case_call_cost_usd
from agents.video.video_steps import VideoStepError
from agents.video.wikimedia_client import (
    GENERIC_PHOTO_RESULTS,
    CommonsFile,
    DownloadedFile,
    WikimediaUnavailableError,
    commons_file_problem,
)
from core.config import VIDEO_OPUS_PRICE
from core.costs import metered
from core.llm.client import MAX_TOKENS, StructuredResult
from core.llm.errors import LLMCallError, StepName
from core.prompt_store import FetchedPrompt

__all__ = [
    "MOST_CANDIDATES",
    "PICK_PHOTO_PROMPT_NAME",
    "PICK_PHOTO_STEP",
    "CardPhotoCandidate",
    "CardPhotoLibrary",
    "PhotoPick",
    "PhotoPickUnavailableError",
    "PhotoPicker",
    "PhotoShrinker",
    "card_photo_candidates",
    "fit_tall_photo_to_the_card",
    "fits_an_editorial_card",
    "pick_card_photo",
    "pick_request",
    "shrink_to_candidate_width",
    "simpler_photo_search",
]

logger = logging.getLogger(__name__)

PICK_PHOTO_PROMPT_NAME = "video/pick_photo"
PICK_PHOTO_STEP: StepName = "video_pick_photo"
MOST_CANDIDATES = 10
CANDIDATE_WIDTH_PX = 640
# Shapes are width / height. The card is 920x640 (1.44): between 1.1 and 1.9 a photo loses little
# to the crop. A narrower one is shown whole with blurred sides, down to 0.4 (a very tall photo
# would be a thin strip).
NARROWEST_CARD_PHOTO_SHAPE = 0.4
NARROWEST_SHAPE_THAT_FILLS_THE_CARD = 1.1
WIDEST_CARD_PHOTO_SHAPE = 1.9
# A card-shaped picture, half as big again as the card, so it stays sharp when the card zooms in.
CARD_SHAPED_WIDTH_PX = 1380
CARD_SHAPED_HEIGHT_PX = 960
# The simpler search keeps this many of the search's last content words.
SIMPLER_SEARCH_WORDS = 2
# When the search names the video's subject, it stays, with other words up to this many in all.
SIMPLER_SEARCH_WITH_SUBJECT_WORDS = 3
# A Commons description can be a long essay; the start says what the photo shows.
MOST_DESCRIPTION_CHARACTERS = 300
NO_PICK = -1
FFMPEG_TIME_LIMIT_SECONDS = 30
# OpenRouter answers that no other card's pick would get past either.
FAILS_EVERY_PICK = ("auth", "credits")


class CardPhotoLibrary(Protocol):
    """The Commons calls photo picking uses (``WikimediaClient``); tests pass a fake.
    Both raise ``WikimediaUnavailableError`` when Commons doesn't answer."""

    def photos_of(
        self, search_words: str, limit: int = GENERIC_PHOTO_RESULTS
    ) -> list[CommonsFile]: ...
    def download_photo(self, url: str) -> DownloadedFile | None: ...


class PhotoPicker(Protocol):
    """The one method of ``LLMClient`` the pick uses (tests pass a fake)."""

    def structured_with_usage[T: BaseModel](
        self,
        step: StepName,
        *,
        system: str,
        user: str,
        schema: type[T],
        images: Sequence[str] = (),
    ) -> StructuredResult[T]: ...


# Shrinks a downloaded photo to the picker's size; ``None`` when it can't be read.
PhotoShrinker = Callable[[bytes], bytes | None]
# Puts a tall photo whole in a card-shaped picture; ``None`` when it can't be read.
TallPhotoFitter = Callable[[bytes], bytes | None]
# Keeps the photos worth downloading from a long list, the most promising first.
PhotoShortlister = Callable[[list[CommonsFile]], list[CommonsFile]]


@dataclass(frozen=True)
class CardPhotoCandidate:
    """One Commons photo the picker may choose for a card."""

    file: CommonsFile
    # As downloaded (about 1080 px wide), or card-shaped when it was tall: saved as the card's
    # photo when picked.
    photo: bytes
    small_jpeg: bytes  # 640 px wide: what the picker sees


class PhotoPick(BaseModel):
    """Opus's answer. A strict format with no nullable fields: none is -1, no label is ""."""

    model_config = ConfigDict(extra="forbid")

    pick: int = Field(description="The picked candidate's number (0 for the first), or -1.")
    why: str = Field(description="One sentence: why that photo, or why none fits.")
    place_label: str = Field(
        description="What or where the picked photo shows, taken only from its Commons title "
        'or description, e.g. "Hoover Dam, Nevada"; with -1, the real place the candidates\' '
        'Commons text clearly shows the search is about; "" when they don\'t say.'
    )


class PhotoPickUnavailableError(Exception):
    """Opus couldn't make the pick. ``plain_reason`` says why, in words for the owner."""

    def __init__(self, plain_reason: str) -> None:
        super().__init__(f"Couldn't pick a photo: {plain_reason}")
        self.plain_reason = plain_reason


# --- the candidates -------------------------------------------------------------------------


def fits_an_editorial_card(file: CommonsFile) -> bool:
    """A JPEG photo the licence rules allow (as for a line about now), not extremely wide or
    tall."""
    shape = file.width / file.height if file.height else 0.0
    return (
        file.mime == "image/jpeg"
        and commons_file_problem(file, "modern") is None
        and NARROWEST_CARD_PHOTO_SHAPE <= shape <= WIDEST_CARD_PHOTO_SHAPE
    )


def is_too_tall_to_fill_the_card(file: CommonsFile) -> bool:
    """Whether cropping the photo to the card would cut off too much of it."""
    return file.width / file.height < NARROWEST_SHAPE_THAT_FILLS_THE_CARD


def fit_tall_photo_to_the_card(photo: bytes) -> bytes | None:
    """The whole photo in the middle of a card-shaped JPEG, over a blurred, slightly darker copy
    of itself, by ffmpeg; ``None`` when ffmpeg can't read it."""
    size = f"{CARD_SHAPED_WIDTH_PX}:{CARD_SHAPED_HEIGHT_PX}"
    layers = (
        "[0:v]split[behind][whole];"
        f"[behind]scale={size}:force_original_aspect_ratio=increase,crop={size},"
        "boxblur=30:2,eq=brightness=-0.08[blurred];"
        f"[whole]scale={size}:force_original_aspect_ratio=decrease[photo];"
        "[blurred][photo]overlay=(W-w)/2:(H-h)/2"
    )
    try:
        fitted = subprocess.run(
            ["ffmpeg", "-v", "error", "-i", "pipe:0", "-filter_complex", layers, "-frames:v", "1",
             "-f", "image2pipe", "-c:v", "mjpeg", "-q:v", "2", "pipe:1"],
            input=photo, check=True, capture_output=True, timeout=FFMPEG_TIME_LIMIT_SECONDS,
        ).stdout  # fmt: skip
    except (OSError, subprocess.SubprocessError) as error:
        logger.warning("couldn't fit a tall photo to the card: %s", type(error).__name__)
        return None
    return fitted or None


def shrink_to_candidate_width(photo: bytes) -> bytes | None:
    """The photo as a JPEG 640 px wide (never made bigger), by ffmpeg; ``None`` when ffmpeg
    can't read it."""
    scale = f"scale='min({CANDIDATE_WIDTH_PX},iw)':-2"
    try:
        shrunk = subprocess.run(
            ["ffmpeg", "-v", "error", "-i", "pipe:0", "-vf", scale, "-frames:v", "1",
             "-f", "image2pipe", "-c:v", "mjpeg", "-q:v", "3", "pipe:1"],
            input=photo, check=True, capture_output=True, timeout=FFMPEG_TIME_LIMIT_SECONDS,
        ).stdout  # fmt: skip
    except (OSError, subprocess.SubprocessError) as error:
        logger.warning("couldn't shrink a candidate photo: %s", type(error).__name__)
        return None
    return shrunk or None


def card_photo_candidates(
    commons: CardPhotoLibrary,
    photo_search: str,
    *,
    limit: int = MOST_CANDIDATES,
    shrink: PhotoShrinker = shrink_to_candidate_width,
    leave_out: Collection[str] = (),
    fit_tall_photo: TallPhotoFitter = fit_tall_photo_to_the_card,
    shortlist: PhotoShortlister = lambda files: files,
) -> list[CardPhotoCandidate]:
    """Up to ``limit`` search results that fit a card, downloaded and shrunk, in search order
    unless ``shortlist`` changes it. A tall photo is made card-shaped first.
    Results whose Commons title is in ``leave_out`` (photos other cards already show) are
    skipped before they are downloaded. Raises ``WikimediaUnavailableError`` when the search
    gets no answer, or when a download stays busy before any candidate was downloaded; a busy
    download after that ends the list with the candidates already downloaded."""
    candidates: list[CardPhotoCandidate] = []
    fitting = [
        file
        for file in commons.photos_of(photo_search)
        if file.title not in leave_out and fits_an_editorial_card(file)
    ]
    for file in shortlist(fitting):
        if len(candidates) >= limit:
            break
        try:
            downloaded = commons.download_photo(file.picture_url)
        except WikimediaUnavailableError:
            if not candidates:
                raise
            # Still busy after its retries: the photos already downloaded are enough to pick from.
            logger.warning("Commons stayed busy; picking from %d candidates", len(candidates))
            break
        if downloaded is None or not downloaded.data:
            continue
        photo = (
            fit_tall_photo(downloaded.data)
            if is_too_tall_to_fill_the_card(file)
            else downloaded.data
        )
        small = shrink(photo) if photo is not None else None
        if photo is None or small is None:
            continue
        candidates.append(CardPhotoCandidate(file=file, photo=photo, small_jpeg=small))
    return candidates


def name_the_photo_must_show(photo_search: str, named_place_or_person: str | None) -> str | None:
    """The named place or person, only when the search asks for them (shares a word of their
    name). A line may name a researcher while its picture is of something else: "fossil bones"
    must not be turned down for not being a photo of the researcher."""
    searched_words = {word.casefold() for word in photo_search.split()}
    name_words = {word.casefold() for word in (named_place_or_person or "").split()} - STOP_WORDS
    return named_place_or_person if name_words & searched_words else None


def simpler_photo_search(
    photo_search: str, named_place_or_person: str | None, *, topic: str = ""
) -> str | None:
    """A shorter search for when ``photo_search`` found no fitting photo, after the named place
    (when the card names one):
    - when the search names the video's subject (a word of ``topic``, singular or plural), that
      word stays, with the last other content words, 3 words at most and always fewer than
      before: "purring cat close up" in a video about cats -> "cat close up";
    - otherwise its last 2 content words: "tall concrete arch dam" -> "arch dam" and "Hoover
      Dam intake towers at dusk" -> "Hoover Dam towers dusk".
    ``None`` when it would be the same search."""
    place = " ".join((named_place_or_person or "").split())
    place_words = {word.casefold() for word in place.split()}
    content_words = [
        word
        for word in photo_search.split()
        if word.casefold() not in STOP_WORDS and word.casefold() not in place_words
    ]
    kept_words = _words_kept_for_simpler_search(content_words, topic)
    simpler = " ".join([*([place] if place else []), *kept_words])
    if not simpler or simpler.casefold() == " ".join(photo_search.split()).casefold():
        return None
    return simpler


def _words_kept_for_simpler_search(content_words: list[str], topic: str) -> list[str]:
    """The video's subject words, then the last other words, in the search's own order."""
    topic_words = {_without_plural_s(word) for word in topic.split()} - {""}
    is_subject = [_without_plural_s(word) in topic_words for word in content_words]
    if not any(is_subject):
        return content_words[-SIMPLER_SEARCH_WORDS:]
    words_to_keep = min(SIMPLER_SEARCH_WITH_SUBJECT_WORDS, len(content_words) - 1)
    other_positions = [index for index, subject in enumerate(is_subject) if not subject]
    subject_count = len(content_words) - len(other_positions)
    others_to_keep = max(words_to_keep - subject_count, 0)
    kept_others = set(other_positions[len(other_positions) - others_to_keep :])
    return [
        word
        for index, word in enumerate(content_words)
        if is_subject[index] or index in kept_others
    ]


def _without_plural_s(word: str) -> str:
    """A word compared without case, punctuation or a plural "s": "Cats?" -> "cat"."""
    letters = "".join(character for character in word.casefold() if character.isalnum())
    return letters[:-1] if len(letters) > 3 and letters.endswith("s") else letters


# --- the pick -------------------------------------------------------------------------------


def pick_request(
    *,
    topic: str,
    lines: Sequence[str],
    photo_search: str,
    named_place_or_person: str | None,
    candidates: Sequence[CardPhotoCandidate],
    stand_in_for: str = "",
) -> str:
    """What Opus reads besides the photos: the video's topic, the line, what the card should
    show, the place or person it must be, what it is a stand-in for ("" when it isn't one), and
    each candidate's Commons title and description, in image order."""
    listed = [
        {
            "number": number,
            "title": candidate.file.title.removeprefix("File:"),
            "description": candidate.file.description[:MOST_DESCRIPTION_CHARACTERS],
        }
        for number, candidate in enumerate(candidates)
    ]
    return (
        f"<topic>\n{topic}\n</topic>\n\n"
        f"<line>\n{' '.join(line.strip() for line in lines)}\n</line>\n\n"
        f"<card_should_show>\n{photo_search}\n</card_should_show>\n\n"
        f"<must_be>\n{named_place_or_person or ''}\n</must_be>\n\n"
        f"<stand_in_for>\n{stand_in_for}\n</stand_in_for>\n\n"
        f"<candidates>\n{json.dumps(listed, ensure_ascii=False, indent=2)}\n</candidates>"
    )


def pick_card_photo(
    *,
    topic: str,
    lines: Sequence[str],
    photo_search: str,
    named_place_or_person: str | None,
    candidates: Sequence[CardPhotoCandidate],
    picker: PhotoPicker,
    prompt: FetchedPrompt,
    ledger: CostLedger,
    cost_limit_usd: float,
    stand_in_for: str = "",
) -> PhotoPick:
    """Opus's pick among ``candidates``. ``stand_in_for`` says what has no free photo, when the
    candidates are only the next closest thing. A none (-1) keeps the place label Opus gave from the
    candidates' Commons text; any other number outside them counts as none with no label.
    Raises ``CostLimitReachedError`` before a call that could go past the limit,
    ``VideoStepError`` when OpenRouter refuses the key or is out of credit, and
    ``PhotoPickUnavailableError`` when Opus can't answer for another reason."""
    request = pick_request(
        topic=topic,
        lines=lines,
        photo_search=photo_search,
        named_place_or_person=named_place_or_person,
        candidates=candidates,
        stand_in_for=stand_in_for,
    )
    ledger.make_sure_there_is_room_for(
        worst_case_usd=worst_case_call_cost_usd(
            prompt_characters=len(prompt.text)
            + len(request)
            + IMAGE_AS_CHARACTERS * len(candidates),
            max_tokens=MAX_TOKENS[PICK_PHOTO_STEP],
            price=VIDEO_OPUS_PRICE,
        ),
        limit_usd=cost_limit_usd,
    )
    images = [
        "data:image/jpeg;base64," + base64.b64encode(candidate.small_jpeg).decode()
        for candidate in candidates
    ]
    result: StructuredResult[PhotoPick] | None = None
    failure: LLMCallError | None = None
    with metered() as meter:
        try:
            result = picker.structured_with_usage(
                PICK_PHOTO_STEP,
                system=prompt.text,
                user=request,
                schema=PhotoPick,
                images=images,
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
    if result is None:
        kind = failure.kind if failure else "http"
        if kind in FAILS_EVERY_PICK:
            raise VideoStepError(
                "making_pictures",
                "Couldn't pick photos: OpenRouter refused the key or is out of credit",
            )
        raise PhotoPickUnavailableError(plain_reason_for_opus_failure(kind))
    answer = result.value
    if answer.pick != NO_PICK and not 0 <= answer.pick < len(candidates):
        return PhotoPick(pick=NO_PICK, why=answer.why, place_label="")
    # A "none" keeps its label: it says the search is about a real place, so the card may not
    # get an AI image of it.
    return answer.model_copy(update={"place_label": " ".join(answer.place_label.split())})
