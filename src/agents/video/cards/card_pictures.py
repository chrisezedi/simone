"""The finding-pictures step of an editorial-stack video: for every photo card a real clip, else a
real Commons photo, else a checked AI clip, else a checked AI image, else a stand-in (the next
closest real photo, labelled with what it really shows), else no picture and a note. Real comes
before AI (owner, 2026-12-17): AI only fills the gaps. A card that explains something no camera
could film (its ``hidden_process``) gets an animated diagram first (``diagram_drawing``; owner,
2026-12-21), and goes through the steps below only when none works.

Where it sits in the flow: card plan → **finding pictures** → checking → page → render.

In this order:
1. a saved record (``<card id>.json`` in the pictures folder) is reused when it was made for the
   same search words and named place or person, and its picture is still there;
2. a **real clip** for every card that may have one (``real_card_clips``);
3. a **real photo** for each card left: a search for its ``photo_search`` (its headline when it has
   none); a long list is cut to the most promising by title (``photo_shortlist``), those are
   downloaded (``photo_picking``) and Opus picks one, or none. When nothing fits, a simpler search
   (``simpler_photo_search``), and when the card names a place or person, that name alone;
4. an **AI clip** (``ai_card_clips``) for each card left, all made at once, then an **AI image**
   (``ai_card_images``), unless the no-AI rule forbids it (a named person or place, a border or
   map). Opus checks each, and one turned down is made once more;
5. a **stand-in**: a photo from the plan's ``backup_photo_search`` (then a simpler search of it). It
   needs not be the named place, but it must have a place label, which the page shows on the
   photo, and the owner gets a note: "No fitting free photo of X; showing Y instead".

A photo is saved as ``<card id>.jpg`` with its credit line "Place label · Photo: creator ·
licence" ("Photo: creator · licence" when the Commons text gave no place label), an AI image as
``<card id>.png`` with "AI image".

A card with no picture at all keeps another card's photo on screen (``card_page``), with a note
for the owner (saved, so a resume doesn't pay again):
- "No fitting free photo of X (why no AI image); shown with another card's photo" when the
  no-AI rule forbids an AI image. A place label Opus gave with a "none" on either search counts
  for the rule;
- "No fitting free photo of X, and the AI images didn't pass the check; shown with another
  card's photo" after two "no"s.

A search Commons keeps refusing doesn't stop the video: the card is set aside, the other cards
are found first, and then it is tried once more. When its search is still refused, it gets a
stand-in (step 5), with a note saying Wikimedia was too busy.

A passing outage never leaves a card without a picture: it fails the step with a plain reason,
and the cards already found stay saved, so Retry carries on from the cards still missing:
- "Wikimedia Commons didn't answer; press Retry to carry on" when a card that was set aside
  couldn't get a stand-in either;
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

from agents.scriptwriter.script_form import ScriptForm
from agents.video.cards.ai_card_clips import (
    AI_CLIP_CREDIT_LINE,
    CardClipMaker,
    ClipFrameTaker,
    ClipRequest,
    MadeClip,
    NoClip,
    make_checked_ai_clips,
    still_at,
    take_clip_frames,
    why_no_ai_clip,
)
from agents.video.cards.ai_card_images import (
    AI_IMAGE_CREDIT_LINE,
    AI_IMAGE_MODEL,
    AcceptedAiImage,
    AiImageUnavailable,
    CardImageMaker,
    make_checked_ai_image,
    why_no_ai_image,
)
from agents.video.cards.card_page import build_diagram_project
from agents.video.cards.card_plan import CardPlan, PlannedCard, card_lines
from agents.video.cards.diagram_drawing import (
    DRAW_DIAGRAM_PROMPT_NAME,
    DiagramFrameTaker,
    DiagramRequest,
    NoDiagram,
    SpokenWord,
    draw_diagrams,
    take_diagram_frames,
)
from agents.video.cards.diagram_page import DiagramDrawing
from agents.video.cards.photo_picking import (
    MOST_CANDIDATES,
    CardPhotoCandidate,
    CardPhotoLibrary,
    PhotoPicker,
    PhotoPickUnavailableError,
    PhotoShrinker,
    TallPhotoFitter,
    card_photo_candidates,
    fit_tall_photo_to_the_card,
    name_the_photo_must_show,
    pick_card_photo,
    shrink_to_candidate_width,
    simpler_photo_search,
)
from agents.video.cards.photo_shortlist import SHORTLIST_PHOTOS_PROMPT_NAME, shortlist_photos
from agents.video.cards.real_card_clips import (
    PICK_REAL_CLIP_PROMPT_NAME,
    FoundRealClip,
    NoRealClip,
    RealClipStillTaker,
    find_real_clip,
)
from agents.video.cards.real_clip_sources import MOST_CLIP_SECONDS, RealClipSource
from agents.video.hyperframes_render import VideoRenderer
from agents.video.named_thing_photos import CommonsCandidate, commons_photo_credit
from agents.video.photo_credit import PhotoCredit, licence_name
from agents.video.video_cost_ledger import CostLedger
from agents.video.video_steps import VideoStepError, VideoStoppedError
from agents.video.video_working_folder import save_bytes_in_one_piece, save_text_in_one_piece
from agents.video.wikimedia_client import CommonsFile, WikimediaUnavailableError
from core.config import AI_CLIP_MODEL
from core.costs import metered
from core.prompt_store import FetchedPrompt

__all__ = [
    "CardPicture",
    "CardPictureProgress",
    "CardPictureTools",
    "SavedCardPicture",
    "card_credit_line",
    "find_card_pictures",
]

logger = logging.getLogger(__name__)

# How long to leave Commons alone before going back to the cards whose search it kept refusing.
SECONDS_BEFORE_THE_CARDS_SET_ASIDE = 30.0

# The credit line sits under the 920 px card in small type: a longer creator is shortened.
CARD_CREDIT_LINE_MOST_CHARACTERS = 90
SHORTEST_KEPT_CREATOR = 8
NO_CREATOR = "Wikimedia Commons"


class CardPicture(BaseModel):
    """A photo card's picture: a Commons photo and its credit, an AI image (``ai_model`` set),
    or (``file`` is ``None``) a note saying why it has none."""

    card_id: str
    file: str | None  # the picture's file name in the pictures folder, e.g. "turbine.jpg"
    credit_line: str | None  # shown under the picture; None without one
    place_label: str  # what or where the photo shows, from its Commons text; "" when unknown
    note: str | None  # for the owner, when the card has a stand-in or no picture
    credit: PhotoCredit | None  # a Commons photo's full credit (with its page); None otherwise
    # The model that made an AI image or clip (e.g. "bytedance-seed/seedream-5-5"); None for a
    # Commons photo or a text card.
    ai_model: str | None = None
    # An AI clip's file in the pictures folder (e.g. "sofa.mp4") and its seconds; ``file`` is
    # then its last frame, shown once the clip has played. None for a still picture.
    clip_file: str | None = None
    clip_seconds: float | None = None
    # True when no free photo of what the line names exists and this is the next closest thing;
    # ``place_label`` then says what it really shows, and the page writes it on the photo.
    stand_in: bool = False
    # An animated diagram drawn for the card, shown in place of a picture (``file`` is None).
    diagram: DiagramDrawing | None = None

    def is_ai_image(self) -> bool:
        return self.file is not None and self.ai_model is not None


# 2: the simpler search keeps the video's subject, and a named place is searched alone last.
# 3: CC BY-SA photos are allowed, and a card with no photo gets a stand-in.
# 4: Exa finds the photos, tall ones are allowed, and a long list is scanned by title.
SEARCH_RULES = 4


class SavedCardPicture(BaseModel):
    """What ``<card id>.json`` holds: the picture, and what it was found for, so a resume can
    tell whether the card still asks for the same photo."""

    photo_search: str
    named_place_or_person: str | None
    picture: CardPicture
    backup_photo_search: str | None = None
    # False in records saved before AI images: such a text card is found again, so it can get
    # the simpler search and an AI image.
    ai_image_considered: bool = False
    # The search rules the card was found under (``SEARCH_RULES``); a text card found under
    # older rules is found again, as the newer searches may find it a photo.
    search_rules: int = 1
    hidden_process: str | None = None  # what its diagram explains


class CardPictureProgress(Protocol):
    def picture_made(self, line: str) -> None: ...


@dataclass(frozen=True)
class CardPictureTools:
    commons: CardPhotoLibrary  # ExaFirstPhotoLibrary
    picker: PhotoPicker  # LLMClient: the photo picks and the AI image checks
    image_maker: CardImageMaker  # OpenRouterMediaClient
    photo_search_usd: float = 0.0  # the most one photo search can cost
    shrink: PhotoShrinker = shrink_to_candidate_width  # ffmpeg; tests pass a fake
    fit_tall_photo: TallPhotoFitter = fit_tall_photo_to_the_card  # ffmpeg
    # OpenRouterMediaClient's clip calls; None makes no clips.
    clip_maker: CardClipMaker | None = None
    take_frames: ClipFrameTaker = take_clip_frames  # ffmpeg; tests pass a fake
    sleep: Callable[[float], None] = time.sleep  # between clip checks and Commons tries
    clock: Callable[[], float] = time.monotonic
    # Where real video clips come from, in order (Commons, then Pexels with a key); tried
    # first. Empty: no real clips.
    real_clip_sources: Sequence[RealClipSource] = ()
    still_at: RealClipStillTaker = still_at  # ffmpeg; tests pass a fake
    # HyperFramesRenderer, to look at a diagram before it is used; None draws no diagrams.
    diagram_renderer: VideoRenderer | None = None
    take_diagram_frames: DiagramFrameTaker = take_diagram_frames  # ffmpeg; tests pass a fake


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
    card_words: Mapping[str, list[SpokenWord]] | None = None,
    should_stop: Callable[[], bool] = lambda: False,
) -> list[CardPicture]:
    """A picture for every photo card, in plan order, each saved as soon as it is found.
    ``card_words`` are each card's words and when they are said, for its diagram.
    ``prompt`` is the photo pick's; ``fetch_prompt`` is only called when an AI image needs its
    check prompt. Raises ``VideoStoppedError`` when ``should_stop`` says so before a card,
    ``CostLimitReachedError`` before a paid call that could go past the limit, and
    ``VideoStepError`` when OpenRouter refuses the key or is out of credit, or when Commons,
    the pick or the AI image didn't answer this time (Retry carries on)."""
    pictures_dir.mkdir(parents=True, exist_ok=True)
    finder = _CardPictureFinder(
        script,
        tools,
        pictures_dir,
        prompt,
        fetch_prompt,
        ledger,
        cost_limit_usd,
        progress,
        topic,
    )
    photo_cards = [card for card in plan.cards if card.kind == "photo"]
    finder.draw_the_diagrams(photo_cards, card_seconds, card_words or {}, should_stop)
    pictures_by_card = finder.find_all(photo_cards, card_seconds, should_stop)
    return [pictures_by_card[card.id] for card in photo_cards]


def _commons_didnt_answer() -> VideoStepError:
    return VideoStepError(
        "making_pictures", "Wikimedia Commons didn't answer; press Retry to carry on"
    )


class _CommonsStaysBusyError(Exception):
    """Commons didn't answer one search, however often the client asked again. Not the same as no
    photo existing."""


@dataclass(frozen=True)
class _NothingFits:
    """A search that found no fitting photo: Commons had none that fit, or Opus picked none.
    ``place_label`` is the label Opus gave with its "none" ("" when it gave none)."""

    place_label: str


@dataclass(frozen=True)
class _PickedPhoto:
    """The photo Opus picked from one search, and what its Commons text says it shows."""

    candidate: CardPhotoCandidate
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
    # The (card id, search) pairs that gave nothing, so a card tried again after being set aside
    # doesn't pay for the same pick twice.
    searches_with_nothing: dict[tuple[str, str], _NothingFits] = field(default_factory=dict)
    # The cards whose search Commons refused twice, the second time after the other cards.
    refused_cards: list[PlannedCard] = field(default_factory=list)

    def find_all(
        self,
        photo_cards: Sequence[PlannedCard],
        card_seconds: Mapping[str, float],
        should_stop: Callable[[], bool],
    ) -> dict[str, CardPicture]:
        """Every card's picture by card id: real clips, then real photos, then AI clips for the
        cards left, then whatever each card still without a picture can have."""
        self.find_real_clips(photo_cards, card_seconds, should_stop)
        found = self.for_each_card(photo_cards, self.saved_or_real_photo, should_stop)
        for card in self.refused_cards:
            found[card.id] = self.stand_in_for_a_refused_card(card)
        without_a_photo = [card for card in photo_cards if found[card.id] is None]
        self.make_clips(without_a_photo, card_seconds, should_stop)
        self.refused_cards.clear()
        found |= self.for_each_card(without_a_photo, self.picture_without_a_real_photo, should_stop)
        if self.refused_cards:
            raise _commons_didnt_answer()
        return {card_id: picture for card_id, picture in found.items() if picture is not None}

    def draw_the_diagrams(
        self,
        photo_cards: Sequence[PlannedCard],
        card_seconds: Mapping[str, float],
        card_words: Mapping[str, list[SpokenWord]],
        should_stop: Callable[[], bool],
    ) -> None:
        """An animated diagram for every card with a hidden process and no saved picture, saved
        as the card's picture so the next steps leave it alone. A card whose diagram doesn't
        work out is marked, so Retry doesn't pay again, and gets a photo like the others."""
        if self.tools.diagram_renderer is None:
            return
        cards_by_id = {card.id: card for card in photo_cards}
        requests = [
            DiagramRequest(
                card_id=card.id,
                hidden_process=card.hidden_process,
                whole_script=" ".join(frame.voiceover for frame in self.script.frames),
                words=card_words.get(card.id, []),
                card_seconds=card_seconds.get(card.id, 0.0),
            )
            for card in photo_cards
            if card.hidden_process
            and self.saved_picture(card, card.photo_search or card.headline) is None
            and not _tried_for(self.tried_path(card, "diagram"), card.hidden_process)
        ]

        def keep_outcome(card_id: str, outcome: DiagramDrawing | NoDiagram) -> None:
            card = cards_by_id[card_id]
            if isinstance(outcome, DiagramDrawing):
                search_words = card.photo_search or card.headline
                self.save_record(card, search_words, _diagram_picture(card, outcome))
            elif not outcome.worth_trying_later:
                marker = self.tried_path(card, "diagram")
                save_text_in_one_piece(marker, card.hidden_process or "")

        if not requests:
            return
        diagrams_already_drawn: dict[str, DiagramDrawing] = {}
        for card in photo_cards:
            saved = self.saved_picture(card, card.photo_search or card.headline)
            if saved is not None and saved.diagram is not None:
                diagrams_already_drawn[card.id] = saved.diagram
        draw_diagrams(
            requests,
            diagrams_already_drawn=diagrams_already_drawn,
            card_ids_in_order=[card.id for card in photo_cards],
            artist=self.tools.picker,
            prompt=self.fetch_prompt(DRAW_DIAGRAM_PROMPT_NAME),
            renderer=self.tools.diagram_renderer,
            build_project=build_diagram_project,
            take_frames=self.tools.take_diagram_frames,
            ledger=self.ledger,
            cost_limit_usd=self.cost_limit_usd,
            progress=self.progress,
            keep_outcome=keep_outcome,
            should_stop=should_stop,
        )

    def for_each_card(
        self,
        cards: Sequence[PlannedCard],
        find: Callable[[PlannedCard], CardPicture | None],
        should_stop: Callable[[], bool],
    ) -> dict[str, CardPicture | None]:
        """What ``find`` gives for each card. A card whose search Commons kept refusing is set
        aside, then tried once more after the others; one refused again goes to
        ``refused_cards``."""
        found: dict[str, CardPicture | None] = {}
        set_aside: list[PlannedCard] = []
        for card in cards:
            if should_stop():
                raise VideoStoppedError
            try:
                found[card.id] = find(card)
            except _CommonsStaysBusyError:
                logger.warning("set %s aside: Commons kept refusing its search", card.id)
                set_aside.append(card)
        if set_aside and not should_stop():
            self.tools.sleep(SECONDS_BEFORE_THE_CARDS_SET_ASIDE)
        for card in set_aside:
            if should_stop():
                raise VideoStoppedError
            try:
                found[card.id] = find(card)
            except _CommonsStaysBusyError:
                logger.warning("Commons still refuses the search for %s", card.id)
                self.refused_cards.append(card)
        return found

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
            must_show = name_the_photo_must_show(search_words, card.named_place_or_person)
            simpler = simpler_photo_search(search_words, must_show, topic=self.topic)
            sources_before = len(sources)
            found = find_real_clip(
                topic=self.topic,
                searches=[words for words in (search_words, simpler) if words],
                lines=card_lines(card, self.script),
                photo_search=search_words,
                named_place_or_person=must_show,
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
        """An AI clip for every given card that may have one and has no saved picture, all made
        at once; each passed clip is saved as the card's picture, so the next step finds it.
        Raises ``VideoStoppedError``
        when a stop ended the wait (the clips still being made are picked up on Retry)."""
        if self.tools.clip_maker is None:
            return
        requests: list[ClipRequest] = []
        for card in photo_cards:
            search_words = card.photo_search or card.headline
            if self.saved_picture(card, search_words) is not None:
                continue
            if _tried_for(self.tried_path(card, "ai"), search_words):
                continue  # its clip didn't work out in an earlier run: straight to an AI image
            lines = card_lines(card, self.script)
            label = self.no_real_photo_label(card) or ""
            if why_no_ai_clip(card, lines, picker_place_label=label) is not None:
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
        cards_by_id = {card.id: card for card in photo_cards}

        def keep_outcome(card_id: str, outcome: MadeClip | NoClip) -> None:
            self.keep_clip_outcome(cards_by_id[card_id], outcome)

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
            keep_outcome=keep_outcome,
            should_stop=should_stop,
            sleep=self.tools.sleep,
            clock=self.tools.clock,
        )
        for card_id, outcome in clips.items():
            keep_outcome(card_id, outcome)  # the cards whose clip never got as far as the check
        if any(one.card_id not in clips for one in requests):
            raise VideoStoppedError

    def keep_clip_outcome(self, card: PlannedCard, outcome: MadeClip | NoClip) -> None:
        """Save a passed clip as the card's picture, or mark that its clip was tried and didn't
        work out, so Retry pays for neither again."""
        search_words = card.photo_search or card.headline
        if isinstance(outcome, MadeClip):
            self.save_record(card, search_words, _clip_picture(card, outcome))
        elif not outcome.worth_trying_later:
            save_text_in_one_piece(self.tried_path(card, "ai"), search_words)

    def saved_or_real_photo(self, card: PlannedCard) -> CardPicture | None:
        """The card's saved picture, or a real photo found now; ``None`` when no free photo fits
        (remembered, so Retry doesn't search or pay again). The photo is then kept from the
        other cards. Raises ``_CommonsStaysBusyError`` when Commons kept refusing a search."""
        search_words = card.photo_search or card.headline
        picture = self.saved_picture(card, search_words)
        if picture is None and self.no_real_photo_label(card) is None:
            found = self.find_real_photo(card, search_words)
            if isinstance(found, _NothingFits):
                self.remember_no_real_photo(card, found.place_label)
            else:
                picture = found
        if picture is not None:
            self.keep_from_other_cards(picture)
        return picture

    def find_real_photo(self, card: PlannedCard, search_words: str) -> CardPicture | _NothingFits:
        """The card's own search, then a simpler one, then its place or person alone. A place any
        search's "none" named is kept: it still keeps AI pictures away."""
        found = self.search_and_pick(card, search_words, search_words)
        if isinstance(found, CardPicture):
            return found
        first_label = found.place_label
        must_show = name_the_photo_must_show(search_words, card.named_place_or_person)
        simpler = simpler_photo_search(search_words, must_show, topic=self.topic)
        place_alone = _place_name_search(must_show, already_searched=(search_words, simpler))
        for shorter_search in (simpler, place_alone):
            if shorter_search is None:
                continue
            logger.info("no photo of %r for %s; trying %r", search_words, card.id, shorter_search)
            found = self.search_and_pick(card, search_words, shorter_search)
            if isinstance(found, CardPicture):
                return found
        return _NothingFits(place_label=first_label or found.place_label)

    def picture_without_a_real_photo(self, card: PlannedCard) -> CardPicture:
        """For a card no free photo fits: the AI clip just made for it, else an AI image, a
        stand-in or no picture."""
        search_words = card.photo_search or card.headline
        picture = self.saved_picture(card, search_words)
        if picture is None:
            label = self.no_real_photo_label(card) or ""
            picture = self.no_fitting_photo(card, search_words, label)
        self.keep_from_other_cards(picture)
        return picture

    def keep_from_other_cards(self, picture: CardPicture) -> None:
        if picture.credit is not None and picture.credit.commons_file:
            self.photos_already_shown.add(picture.credit.commons_file)

    def stand_in_for_a_refused_card(self, card: PlannedCard) -> CardPicture:
        """A stand-in from the backup search, for a card whose own search Commons kept refusing.
        Raises ``VideoStepError`` when there is none, so Retry can look again."""
        search_words = card.photo_search or card.headline
        try:
            stand_in = self.find_stand_in(
                card, search_words, why=f"Wikimedia was too busy to search for {search_words}"
            )
        except _CommonsStaysBusyError:
            stand_in = None
        if stand_in is None:
            raise _commons_didnt_answer()
        self.keep_from_other_cards(stand_in)
        return stand_in

    def no_real_photo_path(self, card: PlannedCard) -> Path:
        """Marks that no free photo fits the card: the search rules' version, the search words,
        and the place label the searches gave, one per line."""
        return self.pictures_dir / f"{_safe_file_stem(card.id)}.no-real-photo.txt"

    def remember_no_real_photo(self, card: PlannedCard, place_label: str) -> None:
        search_words = card.photo_search or card.headline
        save_text_in_one_piece(
            self.no_real_photo_path(card), f"{SEARCH_RULES}\n{search_words}\n{place_label}"
        )

    def no_real_photo_label(self, card: PlannedCard) -> str | None:
        """The place label kept when no free photo fitted this card's search ("" for none);
        ``None`` when it hasn't been searched for yet."""
        try:
            saved = self.no_real_photo_path(card).read_text(encoding="utf-8")
        except OSError:
            return None
        searched_for, _, place_label = saved.rpartition("\n")
        asked_now = f"{SEARCH_RULES}\n{card.photo_search or card.headline}"
        return place_label if searched_for == asked_now else None

    def search_and_pick(
        self, card: PlannedCard, search_words: str, searched_for: str
    ) -> CardPicture | _NothingFits:
        """One search for what the card shows: the saved photo, or nothing fits. However short
        ``searched_for`` is, the photo is judged by the card's own search words: "fossil dig
        Africa" cut down to "Africa" must not settle for any photo of Africa."""
        nothing_before = self.searches_with_nothing.get((card.id, searched_for))
        if nothing_before is not None:
            return nothing_before
        found = self.pick_from_commons(
            card,
            searched_for,
            should_show=search_words,
            named_place_or_person=name_the_photo_must_show(
                search_words, card.named_place_or_person
            ),
        )
        if isinstance(found, _NothingFits):
            self.searches_with_nothing[(card.id, searched_for)] = found
            return found
        return self.save_photo(card, search_words, searched_for, found)

    def find_stand_in(
        self, card: PlannedCard, search_words: str, *, why: str
    ) -> CardPicture | None:
        """The next closest real photo, for a card with no photo of its own: the plan's backup
        search, then a simpler one. One whose Commons text doesn't say what it shows isn't
        used, as viewers would take it for what the headline names. ``why`` the card needs one
        starts the owner's note. ``None`` when nothing fits, or the plan gave no backup."""
        backup = card.backup_photo_search
        if not backup:
            return None
        for searched_for in (backup, simpler_photo_search(backup, None, topic=self.topic)):
            if searched_for is None:
                continue
            found = self.pick_from_commons(
                card,
                searched_for,
                should_show=backup,
                named_place_or_person=None,
                stand_in_for=search_words,
            )
            if isinstance(found, _PickedPhoto) and found.place_label:
                return self.save_photo(
                    card, search_words, searched_for, found, stand_in_because=why
                )
        return None

    def pick_from_commons(
        self,
        card: PlannedCard,
        searched_for: str,
        *,
        should_show: str,
        named_place_or_person: str | None,
        stand_in_for: str = "",
    ) -> _PickedPhoto | _NothingFits:
        """One Commons search (``searched_for``) and Opus's pick, or nothing fits. Raises
        ``_CommonsStaysBusyError`` when Commons didn't answer. Opus not answering fails the step
        (nothing is saved for this card, so Retry carries on from it)."""
        candidates = self.candidates_from_commons(card, searched_for, should_show)
        if not candidates:
            return _NothingFits(place_label="")
        try:
            pick = pick_card_photo(
                topic=self.topic,
                lines=card_lines(card, self.script),
                photo_search=should_show,
                named_place_or_person=named_place_or_person,
                candidates=candidates,
                picker=self.tools.picker,
                prompt=self.prompt,
                ledger=self.ledger,
                cost_limit_usd=self.cost_limit_usd,
                stand_in_for=stand_in_for,
            )
        except PhotoPickUnavailableError as error:
            raise VideoStepError(
                "making_pictures",
                f"Couldn't pick a photo ({error.plain_reason}); press Retry to carry on",
            ) from None
        if pick.pick < 0:
            logger.info("no photo picked for %s: %s", card.id, pick.why)
            return _NothingFits(place_label=pick.place_label)
        return _PickedPhoto(candidates[pick.pick], pick.place_label)

    def candidates_from_commons(
        self, card: PlannedCard, searched_for: str, should_show: str
    ) -> list[CardPhotoCandidate]:
        """The search's fitting photos, the most promising of a long list. What the search cost
        goes on the ledger. Raises ``_CommonsStaysBusyError`` when Commons didn't answer (the
        client has already asked again many times)."""
        if self.tools.photo_search_usd:
            self.ledger.make_sure_there_is_room_for(
                worst_case_usd=self.tools.photo_search_usd, limit_usd=self.cost_limit_usd
            )

        def shortlist(files: list[CommonsFile]) -> list[CommonsFile]:
            return self.most_promising(files, card, should_show)

        try:
            with metered() as meter:
                try:
                    return card_photo_candidates(
                        self.tools.commons,
                        searched_for,
                        shrink=self.tools.shrink,
                        leave_out=self.photos_already_shown,
                        fit_tall_photo=self.tools.fit_tall_photo,
                        shortlist=shortlist,
                    )
                finally:
                    search_cost = meter.summary()["exa"]
                    if search_cost:
                        self.ledger.add_exa_spend("making_pictures", search_cost)
        except WikimediaUnavailableError as error:
            logger.warning("Commons didn't answer for %s: %s", card.id, error)
            raise _CommonsStaysBusyError from None

    def most_promising(
        self, files: list[CommonsFile], card: PlannedCard, should_show: str
    ) -> list[CommonsFile]:
        """A long list cut to the photos worth downloading, by their titles."""
        if len(files) <= MOST_CANDIDATES:
            return files
        return shortlist_photos(
            files,
            topic=self.topic,
            lines=card_lines(card, self.script),
            photo_search=should_show,
            picker=self.tools.picker,
            prompt=self.fetch_prompt(SHORTLIST_PHOTOS_PROMPT_NAME),
            ledger=self.ledger,
            cost_limit_usd=self.cost_limit_usd,
        )

    def no_fitting_photo(
        self, card: PlannedCard, search_words: str, picker_place_label: str
    ) -> CardPicture:
        """No real photo fits: a checked AI image when the no-AI rule allows one, else a
        stand-in, else no picture and a note."""
        lines = card_lines(card, self.script)
        why_not = why_no_ai_image(card, picker_place_label=picker_place_label, lines=lines)
        if why_not is not None:
            return self.stand_in_or_no_picture(
                card, search_words, why=f"No fitting free photo of {search_words} ({why_not})"
            )
        didnt_pass = (
            f"No fitting free photo of {search_words}, and the AI images didn't pass the check"
        )
        if _tried_for(self.tried_path(card, "ai_image"), search_words):
            return self.stand_in_or_no_picture(card, search_words, why=didnt_pass)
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
        # Marked before the stand-in search: Commons refusing that one mustn't buy them again.
        save_text_in_one_piece(self.tried_path(card, "ai_image"), search_words)
        return self.stand_in_or_no_picture(card, search_words, why=didnt_pass)

    def stand_in_or_no_picture(
        self, card: PlannedCard, search_words: str, *, why: str
    ) -> CardPicture:
        """The card's stand-in, else no picture, with a note that starts with ``why``."""
        stand_in = self.find_stand_in(
            card, search_words, why=f"No fitting free photo of {search_words}"
        )
        if stand_in is not None:
            return stand_in
        self.progress.picture_made(f"No picture of {search_words}; keeping another photo")
        picture = _no_picture(card, f"{why}; shown with another card's photo")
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
        picked: _PickedPhoto,
        *,
        stand_in_because: str | None = None,
    ) -> CardPicture:
        """Save the picked photo (a stand-in when ``stand_in_because`` says why). The record
        keeps the card's own ``search_words`` so a resume finds it, and the progress line names
        what was searched for (the simpler search when that found it)."""
        file_name = f"{_safe_file_stem(card.id)}.jpg"
        save_bytes_in_one_piece(self.pictures_dir / file_name, picked.candidate.photo)
        credit = commons_photo_credit(CommonsCandidate(picked.candidate.file, qid=None))
        place_label = picked.place_label
        is_stand_in = stand_in_because is not None
        note = f"{stand_in_because}; showing {place_label} instead" if is_stand_in else None
        picture = CardPicture(
            card_id=card.id,
            file=file_name,
            credit_line=card_credit_line(credit, place_label),
            place_label=place_label,
            note=note,
            credit=credit,
            stand_in=is_stand_in,
        )
        self.save_record(card, search_words, picture)
        self.progress.picture_made(f"Found a photo of {searched_for} on Commons")
        return picture

    def save_record(self, card: PlannedCard, search_words: str, picture: CardPicture) -> None:
        record = SavedCardPicture(
            photo_search=search_words,
            named_place_or_person=card.named_place_or_person,
            picture=picture,
            backup_photo_search=card.backup_photo_search,
            ai_image_considered=True,
            search_rules=SEARCH_RULES,
            hidden_process=card.hidden_process,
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
            and record.hidden_process == card.hidden_process
        )
        photo = record.picture.file
        if not asks_the_same or (photo is not None and not (self.pictures_dir / photo).exists()):
            return None
        if asks_the_same and record.picture.diagram is not None:
            return record.picture
        used_the_backup = record.picture.stand_in or photo is None
        if used_the_backup and record.backup_photo_search != card.backup_photo_search:
            return None  # the plan asks for another stand-in now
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

    def tried_path(
        self, card: PlannedCard, kind: Literal["real", "ai", "ai_image", "diagram"]
    ) -> Path:
        """Marks that a real clip, an AI clip, AI images or a diagram were tried for the card and
        none was good (it holds what was asked for), so nothing searches or pays for them again."""
        # "no-ai-clip": the older "no-clip" marks were also left by a lack of credit, so they
        # are ignored (no file is deleted).
        names = {
            "real": "no-real-clip",
            "ai": "no-ai-clip",
            "ai_image": "no-ai-image",
            "diagram": "no-diagram",
        }
        return self.pictures_dir / f"{_safe_file_stem(card.id)}.{names[kind]}.txt"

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


def _diagram_picture(card: PlannedCard, drawing: DiagramDrawing) -> CardPicture:
    """A card's animated diagram in place of a picture. Simone drew it, so it has no credit."""
    return CardPicture(
        card_id=card.id,
        file=None,
        credit_line=None,
        place_label="",
        note=None,
        credit=None,
        diagram=drawing,
    )


def _place_name_search(
    must_show: str | None, *, already_searched: tuple[str, str | None]
) -> str | None:
    """The place or person the photo must show on its own, the last search for such a card:
    a long search like "Baarle-Nassau border front door" finds nothing where "Baarle-Nassau"
    finds over a hundred photos. ``None`` when there is none, or it was already searched."""
    place = " ".join((must_show or "").split())
    searched = {" ".join(words.split()).casefold() for words in already_searched if words}
    if not place or place.casefold() in searched:
        return None
    return place


def _no_picture(card: PlannedCard, note: str) -> CardPicture:
    return CardPicture(
        card_id=card.id, file=None, credit_line=None, place_label="", note=note, credit=None
    )


def _safe_file_stem(card_id: str) -> str:
    """The card id as a file name: anything but letters, digits, "-" and "_" becomes "-"."""
    return re.sub(r"[^\w-]", "-", card_id) or "card"
