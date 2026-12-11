"""The finding-pictures step of an editorial-stack video: a real Commons photo for every photo
card, else a checked AI image, else a text card with a note.

Where it sits in the flow: card plan → **finding pictures** → checking → page → render.

For each photo card, in plan order:
1. a saved record (``<card id>.json`` in the pictures folder) is reused when it was made for the
   same search words and named place or person, and its picture is still there;
2. otherwise Commons is searched for the card's ``photo_search`` (its headline when it has
   none), and the fitting results become candidates (``photo_picking``);
3. Opus picks one, or none;
4. when nothing fits, Commons is searched once more with a simpler search (the video's subject
   word when the search names it, and the last content words, after the named place if any:
   ``simpler_photo_search``), and Opus picks again; when that fits nothing either and the card
   names a place or person, a last search for that name alone;
5. the picked photo is saved as ``<card id>.jpg`` (as downloaded, about 1080 px wide), with its
   credit line "Place label · Photo: creator · licence" ("Photo: creator · licence" when the
   Commons text gave no place label);
6. when both searches found nothing, the card gets an AI image (``ai_card_images``), unless the
   no-AI rule forbids it (a named person or place, a border or map). The image is checked by
   Opus, made once more on a "no", and saved as ``<card id>.png`` with the credit line
   "AI image".

A card with no picture shows as a text card (its headline alone), with a note for the owner
(saved, so a resume doesn't pay again):
- "No fitting free photo of X (why no AI image); shown as a text card" when the no-AI rule
  forbids an AI image. A place label Opus gave with a "none" on either search counts for the
  rule;
- "No fitting free photo of X, and the AI images didn't pass the check; shown as a text card"
  after two "no"s.

A passing outage never becomes a text card: it fails the step with a plain reason, and the
cards already found stay saved, so Retry carries on from the card that failed:
- "Wikimedia Commons didn't answer; press Retry to carry on" when Commons was down or kept
  answering 429 or 503;
- "Couldn't pick a photo (reason); press Retry to carry on" when Opus couldn't answer;
- "Couldn't make an AI image (reason); press Retry to carry on" when the image couldn't be made
  or checked.

No two cards show the same Commons photo: a photo an earlier card already shows is left out of
the next card's candidates, and a saved card whose photo an earlier card now shows is found
again.

The arrows are placed after the pictures, by ``arrow_placing``, and never on an AI image.
"""

import logging
import re
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal, Protocol

from pydantic import BaseModel, ValidationError

from scriptwriter.script_form import ScriptForm
from simone.config import AI_CLIP_MODEL
from simone.pipeline.prompt_store import FetchedPrompt
from simone.video.cards.ai_card_clips import (
    AI_CLIP_CREDIT_LINE,
    CardClipMaker,
    ClipFrameTaker,
    ClipRequest,
    MadeClip,
    make_checked_ai_clips,
    still_at,
    take_clip_frames,
    why_no_ai_clip,
)
from simone.video.cards.ai_card_images import (
    AI_IMAGE_CREDIT_LINE,
    AI_IMAGE_MODEL,
    AcceptedAiImage,
    AiImageUnavailable,
    CardImageMaker,
    make_checked_ai_image,
    why_no_ai_image,
)
from simone.video.cards.card_plan import CardPlan, PlannedCard, card_lines
from simone.video.cards.photo_picking import (
    CardPhotoCandidate,
    CardPhotoLibrary,
    PhotoPicker,
    PhotoPickUnavailableError,
    PhotoShrinker,
    card_photo_candidates,
    pick_card_photo,
    shrink_to_candidate_width,
    simpler_photo_search,
)
from simone.video.cards.real_card_clips import (
    PICK_REAL_CLIP_PROMPT_NAME,
    FoundRealClip,
    NoRealClip,
    RealClipStillTaker,
    find_real_clip,
)
from simone.video.cards.real_clip_sources import MOST_CLIP_SECONDS, RealClipSource
from simone.video.named_thing_photos import CommonsCandidate, commons_photo_credit
from simone.video.photo_credit import PhotoCredit, licence_name
from simone.video.video_cost_ledger import CostLedger
from simone.video.video_steps import VideoStepError, VideoStoppedError
from simone.video.video_working_folder import save_bytes_in_one_piece, save_text_in_one_piece
from simone.video.wikimedia_client import WikimediaUnavailableError

__all__ = [
    "CardPicture",
    "CardPictureProgress",
    "CardPictureTools",
    "SavedCardPicture",
    "card_credit_line",
    "find_card_pictures",
]

logger = logging.getLogger(__name__)

# The credit line sits under the 920 px card in small type: a longer creator is shortened.
CARD_CREDIT_LINE_MOST_CHARACTERS = 90
SHORTEST_KEPT_CREATOR = 8
NO_CREATOR = "Wikimedia Commons"


class CardPicture(BaseModel):
    """A photo card's picture: a Commons photo and its credit, an AI image (``ai_model`` set),
    or (``file`` is ``None``) a note saying why it shows as a text card."""

    card_id: str
    file: str | None  # the picture's file name in the pictures folder, e.g. "turbine.jpg"
    credit_line: str | None  # shown under the picture; None without one
    place_label: str  # what or where the photo shows, from its Commons text; "" when unknown
    note: str | None  # for the owner, when the card shows as a text card
    credit: PhotoCredit | None  # a Commons photo's full credit (with its page); None otherwise
    # The model that made an AI image or clip (e.g. "bytedance-seed/seedream-5-5"); None for a
    # Commons photo or a text card.
    ai_model: str | None = None
    # An AI clip's file in the pictures folder (e.g. "sofa.mp4") and its seconds; ``file`` is
    # then its last frame, shown once the clip has played. None for a still picture.
    clip_file: str | None = None
    clip_seconds: float | None = None

    def is_ai_image(self) -> bool:
        return self.file is not None and self.ai_model is not None


# 2: the simpler search keeps the video's subject, and a named place is searched alone last.
SEARCH_RULES = 2


class SavedCardPicture(BaseModel):
    """What ``<card id>.json`` holds: the picture, and what it was found for, so a resume can
    tell whether the card still asks for the same photo."""

    photo_search: str
    named_place_or_person: str | None
    picture: CardPicture
    # False in records saved before AI images: such a text card is found again, so it can get
    # the simpler search and an AI image.
    ai_image_considered: bool = False
    # The search rules the card was found under (``SEARCH_RULES``); a text card found under
    # older rules is found again, as the newer searches may find it a photo.
    search_rules: int = 1


class CardPictureProgress(Protocol):
    def picture_made(self, line: str) -> None: ...


@dataclass(frozen=True)
class CardPictureTools:
    commons: CardPhotoLibrary  # WikimediaClient
    picker: PhotoPicker  # LLMClient: the photo picks and the AI image checks
    image_maker: CardImageMaker  # OpenRouterMediaClient
    shrink: PhotoShrinker = shrink_to_candidate_width  # ffmpeg; tests pass a fake
    # OpenRouterMediaClient's clip calls; None makes no clips (every card gets a photo).
    clip_maker: CardClipMaker | None = None
    take_frames: ClipFrameTaker = take_clip_frames  # ffmpeg; tests pass a fake
    sleep: Callable[[float], None] = time.sleep  # between looks at the clips being made
    clock: Callable[[], float] = time.monotonic
    # Where real video clips come from, in order (Commons, then Pexels with a key); tried
    # first. Empty: no real clips.
    real_clip_sources: Sequence[RealClipSource] = ()
    still_at: RealClipStillTaker = still_at  # ffmpeg; tests pass a fake


def card_credit_line(credit: PhotoCredit, place_label: str, *, is_video: bool = False) -> str:
    """ "Place label · Photo: creator · licence", or "Photo: creator · licence" with no place
    label ("Video: ..." for a real clip, and "· Pexels" for a Pexels one); a long creator is
    shortened so the line fits under the card."""
    creator = " ".join((credit.creator or NO_CREATOR).split())
    kind = "Video" if is_video else "Photo"
    before = f"{place_label} · " if place_label else ""
    after = " · Pexels" if credit.source == "pexels" else f" · {licence_name(credit)}"
    line = f"{before}{kind}: {creator}{after}"
    if len(line) <= CARD_CREDIT_LINE_MOST_CHARACTERS:
        return line
    room = CARD_CREDIT_LINE_MOST_CHARACTERS - len(f"{before}{kind}: …{after}")
    shortened = creator[: max(room, SHORTEST_KEPT_CREATOR)].rstrip()
    return f"{before}{kind}: {shortened}…{after}"


def find_card_pictures(
    plan: CardPlan,
    script: ScriptForm,
    *,
    tools: CardPictureTools,
    pictures_dir: Path,
    prompt: FetchedPrompt,
    fetch_prompt: Callable[[str], FetchedPrompt],
    ledger: CostLedger,
    cost_limit_usd: float,
    progress: CardPictureProgress,
    topic: str,
    card_seconds: Mapping[str, float],
    should_stop: Callable[[], bool] = lambda: False,
) -> list[CardPicture]:
    """A picture for every photo card, in plan order, each saved as soon as it is found.
    ``prompt`` is the photo pick's; ``fetch_prompt`` is only called when an AI image needs its
    check prompt. Raises ``VideoStoppedError`` when ``should_stop`` says so before a card,
    ``CostLimitReachedError`` before a paid call that could go past the limit, and
    ``VideoStepError`` when OpenRouter refuses the key or is out of credit, or when Commons,
    the pick or the AI image didn't answer this time (Retry carries on)."""
    pictures_dir.mkdir(parents=True, exist_ok=True)
    finder = _CardPictureFinder(
        script, tools, pictures_dir, prompt, fetch_prompt, ledger, cost_limit_usd, progress, topic
    )
    photo_cards = [card for card in plan.cards if card.kind == "photo"]
    finder.find_real_clips(photo_cards, card_seconds, should_stop)
    finder.make_clips(photo_cards, card_seconds, should_stop)
    pictures: list[CardPicture] = []
    for card in photo_cards:
        if should_stop():
            raise VideoStoppedError
        picture = finder.picture_for(card)
        if picture.credit is not None and picture.credit.commons_file:
            finder.photos_already_shown.add(picture.credit.commons_file)
        pictures.append(picture)
    return pictures


@dataclass(frozen=True)
class _NothingFits:
    """A search that found no fitting photo: Commons had none that fit, or Opus picked none.
    ``place_label`` is the label Opus gave with its "none" ("" when it gave none)."""

    place_label: str


@dataclass
class _CardPictureFinder:
    script: ScriptForm
    tools: CardPictureTools
    pictures_dir: Path
    prompt: FetchedPrompt
    fetch_prompt: Callable[[str], FetchedPrompt]
    ledger: CostLedger
    cost_limit_usd: float
    progress: CardPictureProgress
    # The video's topic: its subject words stay in a simpler search ("cat" in a video on cats).
    topic: str
    # The Commons titles ("File:...") of the photos earlier cards show.
    photos_already_shown: set[str] = field(default_factory=set)

    def find_real_clips(
        self,
        photo_cards: Sequence[PlannedCard],
        card_seconds: Mapping[str, float],
        should_stop: Callable[[], bool],
    ) -> None:
        """A real Pexels clip for every photo card with no saved picture and no arrow, saved as
        the card's picture so ``picture_for`` finds it. A card with none goes on to an AI clip
        or a photo; Pexels not answering ends the real clips for this run."""
        sources = list(self.tools.real_clip_sources)  # one that stops answering is dropped
        if not sources:
            return
        pick_prompt = self.fetch_prompt(PICK_REAL_CLIP_PROMPT_NAME)
        clips_already_played: set[str] = set()
        for card in photo_cards:
            if should_stop():
                raise VideoStoppedError
            if not sources:
                return
            search_words = card.photo_search or card.headline
            if card.arrow_part or self.saved_picture(card, search_words) is not None:
                continue
            if _tried_for(self.tried_path(card, "real"), search_words):
                continue  # no real clip for it in an earlier run
            simpler = simpler_photo_search(
                search_words, card.named_place_or_person, topic=self.topic
            )
            sources_before = len(sources)
            found = find_real_clip(
                searches=[words for words in (search_words, simpler) if words],
                lines=card_lines(card, self.script),
                photo_search=search_words,
                named_place_or_person=card.named_place_or_person,
                card_seconds=card_seconds.get(card.id, 0.0),
                sources=sources,
                picker=self.tools.picker,
                prompt=pick_prompt,
                still_at=self.tools.still_at,
                ledger=self.ledger,
                cost_limit_usd=self.cost_limit_usd,
                pictures_dir=self.pictures_dir,
                file_stem=_safe_file_stem(card.id),
                leave_out=clips_already_played,
                most_clip_seconds=MOST_CLIP_SECONDS,
            )
            if isinstance(found, NoRealClip):
                if len(sources) == sources_before:  # every source answered: don't ask again
                    save_text_in_one_piece(self.tried_path(card, "real"), search_words)
                continue
            clips_already_played.add(found.clip.key)
            self.progress.picture_made(f"Found a real video of {search_words}")
            self.save_record(card, search_words, _real_clip_picture(card, found))

    def make_clips(
        self,
        photo_cards: Sequence[PlannedCard],
        card_seconds: Mapping[str, float],
        should_stop: Callable[[], bool],
    ) -> None:
        """An AI clip for every photo card that may have one and has no saved picture, all made
        at once; each passed clip is saved as the card's picture, so ``picture_for`` finds it.
        The cards without one get a photo from ``picture_for``. Raises ``VideoStoppedError``
        when a stop ended the wait (the clips still being made are picked up on Retry)."""
        if self.tools.clip_maker is None:
            return
        requests: list[ClipRequest] = []
        for card in photo_cards:
            search_words = card.photo_search or card.headline
            if self.saved_picture(card, search_words) is not None:
                continue
            if _tried_for(self.tried_path(card, "ai"), search_words):
                continue  # its clip didn't work out in an earlier run: straight to photos
            lines = card_lines(card, self.script)
            if why_no_ai_clip(card, lines) is not None:
                continue
            requests.append(
                ClipRequest(
                    card_id=card.id,
                    file_stem=_safe_file_stem(card.id),
                    photo_search=search_words,
                    lines=lines,
                    card_seconds=card_seconds.get(card.id, 0.0),
                )
            )
        clips = make_checked_ai_clips(
            requests,
            maker=self.tools.clip_maker,
            checker=self.tools.picker,
            take_frames=self.tools.take_frames,
            fetch_prompt=self.fetch_prompt,
            ledger=self.ledger,
            cost_limit_usd=self.cost_limit_usd,
            pictures_dir=self.pictures_dir,
            progress=self.progress,
            should_stop=should_stop,
            sleep=self.tools.sleep,
            clock=self.tools.clock,
        )
        cards_by_id = {card.id: card for card in photo_cards}
        for card_id, made in clips.items():
            card = cards_by_id[card_id]
            search_words = card.photo_search or card.headline
            if isinstance(made, MadeClip):
                self.save_record(card, search_words, _clip_picture(card, made))
            elif not made.worth_trying_later:
                save_text_in_one_piece(self.tried_path(card, "ai"), search_words)
        if any(one.card_id not in clips for one in requests):
            raise VideoStoppedError

    def picture_for(self, card: PlannedCard) -> CardPicture:
        search_words = card.photo_search or card.headline
        saved = self.saved_picture(card, search_words)
        if saved is not None:
            return saved
        found = self.search_and_pick(card, search_words, search_words)
        if isinstance(found, _NothingFits):
            first_label = found.place_label
            simpler = simpler_photo_search(
                search_words, card.named_place_or_person, topic=self.topic
            )
            if simpler is not None:
                logger.info("no photo of %r for %s; trying %r", search_words, card.id, simpler)
                found = self.search_and_pick(card, search_words, simpler)
            place_alone = _place_name_search(card, already_searched=(search_words, simpler))
            if isinstance(found, _NothingFits) and place_alone is not None:
                logger.info("no photo for %s; trying the place alone: %r", card.id, place_alone)
                found = self.search_and_pick(card, search_words, place_alone)
            if isinstance(found, _NothingFits):
                # A place any search's "none" named still keeps an AI image away.
                return self.no_fitting_photo(card, search_words, first_label or found.place_label)
        return found

    def search_and_pick(
        self, card: PlannedCard, search_words: str, searched_for: str
    ) -> CardPicture | _NothingFits:
        """One Commons search (``searched_for``) and Opus's pick: the saved photo, or nothing
        fits. Commons or Opus not answering fails the step (nothing is saved for this card, so
        Retry carries on from it)."""
        try:
            candidates = card_photo_candidates(
                self.tools.commons,
                searched_for,
                shrink=self.tools.shrink,
                leave_out=self.photos_already_shown,
            )
        except WikimediaUnavailableError:
            # Not the same as no photo existing: a passing outage, so the video waits for Retry.
            raise VideoStepError(
                "making_pictures", "Wikimedia Commons didn't answer; press Retry to carry on"
            ) from None
        if not candidates:
            return _NothingFits(place_label="")
        try:
            pick = pick_card_photo(
                lines=card_lines(card, self.script),
                photo_search=searched_for,
                named_place_or_person=card.named_place_or_person,
                candidates=candidates,
                picker=self.tools.picker,
                prompt=self.prompt,
                ledger=self.ledger,
                cost_limit_usd=self.cost_limit_usd,
            )
        except PhotoPickUnavailableError as error:
            raise VideoStepError(
                "making_pictures",
                f"Couldn't pick a photo ({error.plain_reason}); press Retry to carry on",
            ) from None
        if pick.pick < 0:
            logger.info("no photo picked for %s: %s", card.id, pick.why)
            return _NothingFits(place_label=pick.place_label)
        return self.save_photo(
            card, search_words, searched_for, candidates[pick.pick], pick.place_label
        )

    def no_fitting_photo(
        self, card: PlannedCard, search_words: str, picker_place_label: str
    ) -> CardPicture:
        """No real photo fits: a checked AI image when the no-AI rule allows one, else a text
        card with a note."""
        lines = card_lines(card, self.script)
        why_not = why_no_ai_image(card, picker_place_label=picker_place_label, lines=lines)
        if why_not is not None:
            self.progress.picture_made(f"No fitting free photo of {search_words}; a text card")
            picture = _text_card(
                card, f"No fitting free photo of {search_words} ({why_not}); shown as a text card"
            )
            self.save_record(card, search_words, picture)
            return picture
        outcome = make_checked_ai_image(
            lines=lines,
            photo_search=search_words,
            maker=self.tools.image_maker,
            checker=self.tools.picker,
            shrink=self.tools.shrink,
            fetch_prompt=self.fetch_prompt,
            ledger=self.ledger,
            cost_limit_usd=self.cost_limit_usd,
            progress=self.progress,
        )
        if isinstance(outcome, AcceptedAiImage):
            return self.save_ai_image(card, search_words, outcome.picture)
        if isinstance(outcome, AiImageUnavailable):
            # A passing failure: nothing saved for this card, so Retry tries again.
            raise VideoStepError(
                "making_pictures",
                f"Couldn't make an AI image ({outcome.plain_reason}); press Retry to carry on",
            )
        logger.info("AI images of %s turned down: %s", card.id, outcome.why)
        self.progress.picture_made(f"No AI image of {search_words} passed; a text card")
        picture = _text_card(
            card,
            f"No fitting free photo of {search_words}, and the AI images didn't pass the check; "
            "shown as a text card",
        )
        self.save_record(card, search_words, picture)
        return picture

    def save_ai_image(self, card: PlannedCard, search_words: str, image: bytes) -> CardPicture:
        file_name = f"{_safe_file_stem(card.id)}.png"
        save_bytes_in_one_piece(self.pictures_dir / file_name, image)
        picture = CardPicture(
            card_id=card.id,
            file=file_name,
            credit_line=AI_IMAGE_CREDIT_LINE,
            place_label="",
            note=None,
            credit=None,
            ai_model=AI_IMAGE_MODEL,
        )
        self.save_record(card, search_words, picture)
        return picture

    def save_photo(
        self,
        card: PlannedCard,
        search_words: str,
        searched_for: str,
        picked: CardPhotoCandidate,
        place_label: str,
    ) -> CardPicture:
        """Save the picked photo; the record keeps the card's own ``search_words`` so a resume
        finds it, and the progress line names what was searched for (the simpler search when
        that found it)."""
        file_name = f"{_safe_file_stem(card.id)}.jpg"
        save_bytes_in_one_piece(self.pictures_dir / file_name, picked.photo)
        credit = commons_photo_credit(CommonsCandidate(picked.file, qid=None))
        picture = CardPicture(
            card_id=card.id,
            file=file_name,
            credit_line=card_credit_line(credit, place_label),
            place_label=place_label,
            note=None,
            credit=credit,
        )
        self.save_record(card, search_words, picture)
        self.progress.picture_made(f"Found a photo of {searched_for} on Commons")
        return picture

    def save_record(self, card: PlannedCard, search_words: str, picture: CardPicture) -> None:
        record = SavedCardPicture(
            photo_search=search_words,
            named_place_or_person=card.named_place_or_person,
            picture=picture,
            ai_image_considered=True,
            search_rules=SEARCH_RULES,
        )
        save_text_in_one_piece(self.record_path(card), record.model_dump_json(indent=2))

    def saved_picture(self, card: PlannedCard, search_words: str) -> CardPicture | None:
        """The saved picture, when it was found for what the card asks now and its photo (if
        any) is still there; otherwise ``None``, and the card is found again."""
        path = self.record_path(card)
        if not path.exists():
            return None
        try:
            record = SavedCardPicture.model_validate_json(path.read_bytes())
        except (OSError, ValidationError):
            logger.warning("couldn't read %s; finding the picture again", path.name)
            return None
        asks_the_same = (
            record.photo_search == search_words
            and record.named_place_or_person == card.named_place_or_person
            and record.picture.card_id == card.id
        )
        photo = record.picture.file
        if not asks_the_same or (photo is not None and not (self.pictures_dir / photo).exists()):
            return None
        clip = record.picture.clip_file
        if clip is not None and not (self.pictures_dir / clip).exists():
            return None
        if photo is None and not record.ai_image_considered:
            return None  # a text card saved before AI images: try the simpler search and AI
        if photo is None and record.search_rules < SEARCH_RULES:
            return None  # a text card found under older search rules: try the newer ones
        credit = record.picture.credit
        if credit is not None and credit.commons_file in self.photos_already_shown:
            return None  # an earlier card shows this photo now
        return record.picture

    def tried_path(self, card: PlannedCard, kind: Literal["real", "ai"]) -> Path:
        """Marks that a real or AI clip was tried for the card and none was found (it holds the
        search words), so Retry doesn't search or pay again."""
        # "no-ai-clip": the older "no-clip" marks were also left by a lack of credit, so they
        # are ignored (no file is deleted).
        name = "no-real-clip" if kind == "real" else "no-ai-clip"
        return self.pictures_dir / f"{_safe_file_stem(card.id)}.{name}.txt"

    def record_path(self, card: PlannedCard) -> Path:
        return self.pictures_dir / f"{_safe_file_stem(card.id)}.json"


def _tried_for(marker: Path, search_words: str) -> bool:
    """Whether ``marker`` says the card was tried for these same search words."""
    try:
        return marker.exists() and marker.read_text(encoding="utf-8") == search_words
    except OSError:
        return False


def _real_clip_picture(card: PlannedCard, found: FoundRealClip) -> CardPicture:
    """A card's real clip as its picture, credited to its creator and source."""
    return CardPicture(
        card_id=card.id,
        file=found.still_file,
        credit_line=card_credit_line(found.clip.credit, "", is_video=True),
        place_label="",
        note=None,
        credit=found.clip.credit,
        ai_model=None,
        clip_file=found.clip_file,
        clip_seconds=found.clip_seconds,
    )


def _clip_picture(card: PlannedCard, made: MadeClip) -> CardPicture:
    """A card's passed AI clip as its picture: the last frame is its still."""
    return CardPicture(
        card_id=card.id,
        file=made.still_file,
        credit_line=AI_CLIP_CREDIT_LINE,
        place_label="",
        note=None,
        credit=None,
        ai_model=AI_CLIP_MODEL,
        clip_file=made.clip_file,
        clip_seconds=made.clip_seconds,
    )


def _place_name_search(
    card: PlannedCard, *, already_searched: tuple[str, str | None]
) -> str | None:
    """The card's named place or person on its own, the last search for a card that names one:
    a long search like "Baarle-Nassau border front door" finds nothing where "Baarle-Nassau"
    finds over a hundred photos. ``None`` when the card names none, or it was already searched."""
    place = " ".join((card.named_place_or_person or "").split())
    searched = {" ".join(words.split()).casefold() for words in already_searched if words}
    if not place or place.casefold() in searched:
        return None
    return place


def _text_card(card: PlannedCard, note: str) -> CardPicture:
    return CardPicture(
        card_id=card.id, file=None, credit_line=None, place_label="", note=note, credit=None
    )


def _safe_file_stem(card_id: str) -> str:
    """The card id as a file name: anything but letters, digits, "-" and "_" becomes "-"."""
    return re.sub(r"[^\w-]", "-", card_id) or "card"
