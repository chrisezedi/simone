"""Arrow placing for an editorial-stack photo card: where on the photo the arrow's tip lands.

Where it sits in the flow: card plan → finding pictures (the photos, then **the arrows**) → page.

A photo card gets an arrow only when its line names a part (``arrow_part``) and it has a real
photo: never on an AI image, whose parts may be wrong.
A wrong arrow is worse than none, so an arrow is shown only when two separate Opus calls agree
(the probe of 2026-12-09 landed 5 tips of 5 this way):

1. ``crop_to_card_view`` makes the **visible card crop**: the photo cover-cropped to 920x640 and
   centred, exactly as the page shows it (``object-fit: cover``). The tip's pixels are then the
   card's own pixels (council change 4).
2. Opus is shown that crop (``video/place_arrow``) and answers the pixel point of the part, or
   that the part isn't clearly visible.
3. A tip within 40 px of an edge is rejected: the arrowhead would sit on the card's border.
4. ``mark_the_tip`` cuts a 300x300 piece around the tip, puts an orange square on the tip, and
   scales it to 600x600. Opus is shown it (``video/check_arrow``) and says whether the square
   sits on the part.

A "no" from either call, or a tip by an edge, means no arrow. Each card's result is saved as
``arrows/<card id>.json`` with a mark of what it was made from (the photo file, the part and the
two prompt texts), so a resume reuses it. A call that fails for a passing reason is not
saved, so Retry asks again. Each call is checked against the cost limit at its worst case before
it is made, and what it cost goes on the ledger under "making_pictures" ("Finding pictures").
"""

import base64
import hashlib
import json
import logging
import re
import subprocess
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from agents.scriptwriter.script_form import ScriptForm
from agents.video.cards.card_pictures import CardPicture
from agents.video.cards.card_plan import CardPlan, PlannedCard, card_lines
from agents.video.cards.photo_picking import FAILS_EVERY_PICK, PhotoPicker
from agents.video.opus_failure_reasons import plain_reason_for_opus_failure
from agents.video.resume_marks import fingerprint_of
from agents.video.video_cost_ledger import IMAGE_AS_CHARACTERS, CostLedger, worst_case_call_cost_usd
from agents.video.video_steps import VideoStepError, VideoStoppedError
from agents.video.video_working_folder import save_text_in_one_piece
from core.config import VIDEO_OPUS_PRICE
from core.costs import metered
from core.llm.client import MAX_TOKENS, StructuredResult
from core.llm.errors import LLMCallError, StepName
from core.prompt_store import FetchedPrompt

__all__ = [
    "CARD_HEIGHT_PX",
    "CARD_WIDTH_PX",
    "CHECK_ARROW_PROMPT_NAME",
    "CHECK_ARROW_STEP",
    "EDGE_MARGIN_PX",
    "PLACE_ARROW_PROMPT_NAME",
    "PLACE_ARROW_STEP",
    "ArrowCheckAnswer",
    "ArrowPlacingProgress",
    "ArrowPlacingTools",
    "ArrowTipAnswer",
    "CardArrow",
    "CardViewCropper",
    "CheckCropBox",
    "CoverCrop",
    "SavedCardArrow",
    "TipMarker",
    "card_view_crop",
    "check_crop_box",
    "crop_to_card_view",
    "is_too_near_an_edge",
    "mark_the_tip",
    "place_card_arrows",
]

logger = logging.getLogger(__name__)

PLACE_ARROW_PROMPT_NAME = "video/place_arrow"
CHECK_ARROW_PROMPT_NAME = "video/check_arrow"
PLACE_ARROW_STEP: StepName = "video_place_arrow"
CHECK_ARROW_STEP: StepName = "video_check_arrow"

# The photo card on the page (card_page_template.html's .pile-card).
CARD_WIDTH_PX = 920
CARD_HEIGHT_PX = 640
# A tip this close to the card's edge is rejected: the arrowhead would sit on the border.
EDGE_MARGIN_PX = 40
# The checking crop: this much of the card around the tip, scaled up so the part is easy to see.
CHECK_CROP_PX = 300
CHECK_CROP_SHOWN_PX = 600
MARK_SQUARE_PX = 16  # in card pixels, so 32 px on the shown crop
MARK_COLOUR = "orange"
FFMPEG_TIME_LIMIT_SECONDS = 30


# --- the geometry ----------------------------------------------------------------------------


@dataclass(frozen=True)
class CoverCrop:
    """How a photo becomes the 920x640 card view: scaled to ``scaled_width`` x
    ``scaled_height`` (the smallest size that covers the card), then cut at ``left``, ``top``."""

    scaled_width: int
    scaled_height: int
    left: int
    top: int


def card_view_crop(photo_width: int, photo_height: int) -> CoverCrop:
    """The cover crop the page's ``object-fit: cover`` makes: the photo scaled until it covers
    the whole card, then centred, so a wide photo loses its sides and a tall one its top and
    bottom."""
    scale = max(CARD_WIDTH_PX / photo_width, CARD_HEIGHT_PX / photo_height)
    scaled_width = max(CARD_WIDTH_PX, round(photo_width * scale))
    scaled_height = max(CARD_HEIGHT_PX, round(photo_height * scale))
    return CoverCrop(
        scaled_width=scaled_width,
        scaled_height=scaled_height,
        left=(scaled_width - CARD_WIDTH_PX) // 2,
        top=(scaled_height - CARD_HEIGHT_PX) // 2,
    )


def is_too_near_an_edge(tip_x: int, tip_y: int) -> bool:
    """True for a tip within 40 px of the card's edge, or off the card."""
    return not (
        EDGE_MARGIN_PX <= tip_x <= CARD_WIDTH_PX - EDGE_MARGIN_PX
        and EDGE_MARGIN_PX <= tip_y <= CARD_HEIGHT_PX - EDGE_MARGIN_PX
    )


@dataclass(frozen=True)
class CheckCropBox:
    """The 300x300 piece of the card view cut around a tip (its top-left corner), and where the
    tip falls inside it."""

    left: int
    top: int
    tip_x_inside: int
    tip_y_inside: int


def check_crop_box(tip_x: int, tip_y: int) -> CheckCropBox:
    """The 300x300 piece centred on the tip, moved back inside the card when the tip is near an
    edge (the tip then sits off the piece's centre)."""
    half = CHECK_CROP_PX // 2
    left = min(max(tip_x - half, 0), CARD_WIDTH_PX - CHECK_CROP_PX)
    top = min(max(tip_y - half, 0), CARD_HEIGHT_PX - CHECK_CROP_PX)
    return CheckCropBox(left=left, top=top, tip_x_inside=tip_x - left, tip_y_inside=tip_y - top)


# --- the pictures Opus is shown (ffmpeg) -----------------------------------------------------

# Makes the 920x640 card view of a photo file as a JPEG; ``None`` when it can't be read.
CardViewCropper = Callable[[Path], bytes | None]
# Makes the 600x600 checking picture from the card view and the tip; ``None`` when it can't.
TipMarker = Callable[[bytes, int, int], bytes | None]


def _photo_size(photo: Path) -> tuple[int, int] | None:
    try:
        shown = subprocess.run(
            ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
             "stream=width,height", "-of", "csv=p=0", str(photo)],
            check=True, capture_output=True, text=True, timeout=FFMPEG_TIME_LIMIT_SECONDS,
        ).stdout.strip()  # fmt: skip
    except (OSError, subprocess.SubprocessError) as error:
        logger.warning("couldn't read the size of %s: %s", photo.name, type(error).__name__)
        return None
    found = re.match(r"^(\d+),(\d+)", shown)
    if found is None or int(found.group(1)) == 0 or int(found.group(2)) == 0:
        return None
    return int(found.group(1)), int(found.group(2))


def _run_ffmpeg_to_jpeg(input_args: Sequence[str], video_filter: str, data: bytes | None) -> bytes:
    """One JPEG frame out of ffmpeg; raises ``OSError`` or ``SubprocessError`` when it fails."""
    return subprocess.run(
        ["ffmpeg", "-v", "error", *input_args, "-vf", video_filter, "-frames:v", "1",
         "-f", "image2pipe", "-c:v", "mjpeg", "-q:v", "2", "pipe:1"],
        input=data, check=True, capture_output=True, timeout=FFMPEG_TIME_LIMIT_SECONDS,
    ).stdout  # fmt: skip


def crop_to_card_view(photo: Path) -> bytes | None:
    """The photo as the card shows it: cover-cropped to 920x640, centred, as a JPEG."""
    size = _photo_size(photo)
    if size is None:
        return None
    crop = card_view_crop(*size)
    video_filter = (
        f"scale={crop.scaled_width}:{crop.scaled_height},"
        f"crop={CARD_WIDTH_PX}:{CARD_HEIGHT_PX}:{crop.left}:{crop.top}"
    )
    try:
        card_view = _run_ffmpeg_to_jpeg(["-i", str(photo)], video_filter, None)
    except (OSError, subprocess.SubprocessError) as error:
        logger.warning("couldn't crop %s to the card: %s", photo.name, type(error).__name__)
        return None
    return card_view or None


def mark_the_tip(card_view: bytes, tip_x: int, tip_y: int) -> bytes | None:
    """The 300x300 piece of the card view around the tip, an orange square on the tip, scaled
    to 600x600, as a JPEG."""
    box = check_crop_box(tip_x, tip_y)
    half_mark = MARK_SQUARE_PX // 2
    video_filter = (
        f"crop={CHECK_CROP_PX}:{CHECK_CROP_PX}:{box.left}:{box.top},"
        f"drawbox=x={box.tip_x_inside - half_mark}:y={box.tip_y_inside - half_mark}:"
        f"w={MARK_SQUARE_PX}:h={MARK_SQUARE_PX}:color={MARK_COLOUR}:t=fill,"
        f"scale={CHECK_CROP_SHOWN_PX}:{CHECK_CROP_SHOWN_PX}"
    )
    try:
        marked = _run_ffmpeg_to_jpeg(["-i", "pipe:0"], video_filter, card_view)
    except (OSError, subprocess.SubprocessError) as error:
        logger.warning("couldn't mark the arrow tip: %s", type(error).__name__)
        return None
    return marked or None


# --- the answers and the saved result --------------------------------------------------------


class ArrowTipAnswer(BaseModel):
    """Opus's tip. A strict format with no nullable fields: a part not clearly visible is
    ``part_is_visible`` false (the point is then ignored)."""

    model_config = ConfigDict(extra="forbid")

    part_is_visible: bool = Field(description="True when the part is clearly visible.")
    x: int = Field(description="The tip's x in image pixels, from the left (0 when not visible).")
    y: int = Field(description="The tip's y in image pixels, from the top (0 when not visible).")
    why: str = Field(description="One sentence: what is at the point, or why it isn't visible.")


class ArrowCheckAnswer(BaseModel):
    """Opus's check of the marked tip."""

    model_config = ConfigDict(extra="forbid")

    square_is_on_the_part: bool = Field(description="True when the orange square sits on it.")
    why: str = Field(description="One sentence: what the orange square sits on.")


class CardArrow(BaseModel):
    """A card's arrow: its tip in card pixels (920x640), or no tip and why not."""

    card_id: str
    part: str
    tip_x: int | None
    tip_y: int | None
    why: str


class SavedCardArrow(BaseModel):
    """What ``arrows/<card id>.json`` holds: the arrow and the mark of what it was made from."""

    made_from: str
    arrow: CardArrow


class ArrowPlacingProgress(Protocol):
    def picture_made(self, line: str) -> None: ...


@dataclass(frozen=True)
class ArrowPlacingTools:
    llm: PhotoPicker  # LLMClient: structured calls with images
    crop_to_card_view: CardViewCropper = crop_to_card_view  # ffmpeg; tests pass a fake
    mark_the_tip: TipMarker = mark_the_tip  # ffmpeg; tests pass a fake


class _ArrowCallFailedError(Exception):
    """An arrow call failed for a passing reason: no arrow this time, and nothing saved."""


# --- placing ---------------------------------------------------------------------------------


def place_card_arrows(
    plan: CardPlan,
    script: ScriptForm,
    pictures: Sequence[CardPicture],
    *,
    tools: ArrowPlacingTools,
    pictures_dir: Path,
    arrows_dir: Path,
    fetch_prompt: Callable[[str], FetchedPrompt],
    ledger: CostLedger,
    cost_limit_usd: float,
    progress: ArrowPlacingProgress,
    should_stop: Callable[[], bool] = lambda: False,
) -> list[CardArrow]:
    """The arrow of every photo card with an ``arrow_part`` and a real photo, in plan order (a card
    with no tip has ``tip_x`` None). ``fetch_prompt`` returns a prompt the job
    fetched before its first step. Raises ``VideoStoppedError`` when
    ``should_stop`` says so before a card, ``CostLimitReachedError`` before a call that could
    go past the limit, and ``VideoStepError`` when OpenRouter refuses the key or is out of
    credit."""
    # Real photos only: an AI image's parts may be wrong, so it never gets an arrow.
    photo_by_card = {
        picture.card_id: picture.file
        for picture in pictures
        if picture.file and not picture.is_ai_image() and not picture.stand_in
    }
    placer = _ArrowPlacer(script, tools, arrows_dir, fetch_prompt, ledger, cost_limit_usd, progress)
    arrows: list[CardArrow] = []
    for card in plan.cards:
        photo_file = photo_by_card.get(card.id)
        if card.kind != "photo" or not card.arrow_part or photo_file is None:
            continue
        if should_stop():
            raise VideoStoppedError
        arrows.append(placer.arrow_for(card, card.arrow_part, pictures_dir / photo_file))
    return arrows


@dataclass
class _ArrowPlacer:
    script: ScriptForm
    tools: ArrowPlacingTools
    arrows_dir: Path
    fetch_prompt: Callable[[str], FetchedPrompt]
    ledger: CostLedger
    cost_limit_usd: float
    progress: ArrowPlacingProgress

    def arrow_for(self, card: PlannedCard, part: str, photo: Path) -> CardArrow:
        made_from = _made_from(
            photo,
            part,
            place_arrow_prompt=self.fetch_prompt(PLACE_ARROW_PROMPT_NAME),
            check_arrow_prompt=self.fetch_prompt(CHECK_ARROW_PROMPT_NAME),
        )
        saved = self.saved_arrow(card, made_from)
        if saved is not None:
            return saved
        card_view = self.tools.crop_to_card_view(photo)
        if card_view is None:
            return _no_arrow(card, part, "the photo couldn't be cropped to the card")
        try:
            arrow = self.place_and_check(card, part, card_view)
        except _ArrowCallFailedError as error:
            self.progress.picture_made(f"No arrow on {_the(part)} ({error})")
            return _no_arrow(card, part, str(error))
        self.save(card, made_from, arrow)
        if arrow.tip_x is None:
            logger.info("no arrow on %s's %s: %s", card.id, part, arrow.why)
            self.progress.picture_made(f"No arrow on {_the(part)}")
        else:
            self.progress.picture_made(f"An arrow points at {_the(part)}")
        return arrow

    def place_and_check(self, card: PlannedCard, part: str, card_view: bytes) -> CardArrow:
        lines = " ".join(line.strip() for line in card_lines(card, self.script))
        tip = self.ask(
            PLACE_ARROW_PROMPT_NAME,
            PLACE_ARROW_STEP,
            (
                f"<line>\n{lines}\n</line>\n\n<part>\n{part}\n</part>\n\n"
                f"<image_size>\n{CARD_WIDTH_PX} x {CARD_HEIGHT_PX} pixels\n</image_size>"
            ),
            card_view,
            ArrowTipAnswer,
        )
        if not tip.part_is_visible:
            return _no_arrow(card, part, tip.why)
        if is_too_near_an_edge(tip.x, tip.y):
            return _no_arrow(card, part, f"the tip ({tip.x}, {tip.y}) is too near the edge")
        marked = self.tools.mark_the_tip(card_view, tip.x, tip.y)
        if marked is None:
            raise _ArrowCallFailedError("the tip couldn't be marked")
        check = self.ask(
            CHECK_ARROW_PROMPT_NAME,
            CHECK_ARROW_STEP,
            f"<part>\n{part}\n</part>",
            marked,
            ArrowCheckAnswer,
        )
        if not check.square_is_on_the_part:
            return _no_arrow(card, part, f"the check said no: {check.why}")
        return CardArrow(card_id=card.id, part=part, tip_x=tip.x, tip_y=tip.y, why=tip.why)

    def ask[T: BaseModel](
        self, prompt_name: str, step: StepName, request: str, image: bytes, schema: type[T]
    ) -> T:
        """One paid call with one image: checked against the cost limit first, and put on the
        ledger after (a failed call is paid for too)."""
        prompt = self.fetch_prompt(prompt_name)
        self.ledger.make_sure_there_is_room_for(
            worst_case_usd=worst_case_call_cost_usd(
                prompt_characters=len(prompt.text) + len(request) + IMAGE_AS_CHARACTERS,
                max_tokens=MAX_TOKENS[step],
                price=VIDEO_OPUS_PRICE,
            ),
            limit_usd=self.cost_limit_usd,
        )
        result: StructuredResult[T] | None = None
        failure: LLMCallError | None = None
        with metered() as meter:
            try:
                result = self.tools.llm.structured_with_usage(
                    step,
                    system=prompt.text,
                    user=request,
                    schema=schema,
                    images=["data:image/jpeg;base64," + base64.b64encode(image).decode()],
                )
            except LLMCallError as error:
                failure = error
        spent = meter.summary()["llm"]
        if spent:
            self.ledger.add_claude_spend(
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
                    "Couldn't place arrows: OpenRouter refused the key or is out of credit",
                )
            raise _ArrowCallFailedError(plain_reason_for_opus_failure(kind))
        return result.value

    def save(self, card: PlannedCard, made_from: str, arrow: CardArrow) -> None:
        record = SavedCardArrow(made_from=made_from, arrow=arrow)
        save_text_in_one_piece(self.record_path(card), record.model_dump_json(indent=2))

    def saved_arrow(self, card: PlannedCard, made_from: str) -> CardArrow | None:
        """The saved arrow, when it was made from this photo, part and prompt texts."""
        path = self.record_path(card)
        if not path.exists():
            return None
        try:
            record = SavedCardArrow.model_validate_json(path.read_bytes())
        except (OSError, ValidationError):
            logger.warning("couldn't read %s; placing the arrow again", path.name)
            return None
        if record.made_from != made_from or record.arrow.card_id != card.id:
            return None
        return record.arrow

    def record_path(self, card: PlannedCard) -> Path:
        stem = re.sub(r"[^\w-]", "-", card.id) or "card"
        return self.arrows_dir / f"{stem}.json"


def _made_from(
    photo: Path,
    part: str,
    *,
    place_arrow_prompt: FetchedPrompt,
    check_arrow_prompt: FetchedPrompt,
) -> str:
    """The mark of what an arrow was made from: the photo file, the part and both prompts'
    texts."""
    try:
        photo_digest = hashlib.sha256(photo.read_bytes()).hexdigest()
    except OSError:
        photo_digest = ""
    return fingerprint_of(
        "arrow",
        photo_digest,
        part,
        json.dumps([place_arrow_prompt.text, check_arrow_prompt.text]),
    )


def _the(part: str) -> str:
    """The part as a progress line names it: "blades" -> "the blades"; "the pipe" stays."""
    if part.lower().startswith(("the ", "a ", "an ")):
        return part
    return f"the {part}"


def _no_arrow(card: PlannedCard, part: str, why: str) -> CardArrow:
    return CardArrow(card_id=card.id, part=part, tip_x=None, tip_y=None, why=why)
