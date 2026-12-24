"""AI video clips for editorial-stack photo cards with no real clip or photo (owner, 2026-12-17:
real photos before AI videos; before that, clips came first).

Where it sits in the flow: card plan → finding pictures (real clips → real photos → **AI clips**
for the cards still without a picture → AI images → stand-ins) → arrows → page.

1. ``why_no_ai_clip`` says which cards may not have a clip: every card the no-AI rule keeps from
   an AI image (a named person or place, a border or map, a likely name on the card), and a card
   whose line names a part for an arrow to point at (an arrow can't follow a moving picture).
2. ``card_clip_prompt`` writes the clip prompt in code, like the AI image's: only content words
   with no capital letter (what the card should show, then the line's), a generic example and
   never a real place, landmark, brand or person, one continuous shot with gentle motion, and no
   text, faces, maps or logos.
3. ``make_checked_ai_clips`` starts every card's clip at once (a clip takes about 3 minutes to
   make, so ten one after another would take half an hour), waits for them all, and has Opus
   check three frames of each (``video/check_ai_clip``). A clip the check turns down is made once
   more; a second "no", a clip that couldn't be made, or a clip that didn't arrive in time leaves
   the card to an AI image. OpenRouter refusing the key or being out of credit fails the
   step.

Each started clip's job is saved (``<card id>.clip-job.json``) before waiting, so a stopped or
crashed run picks the same job up again on Retry instead of paying for a new clip. A passed clip
is saved as ``<card id>.mp4`` with its last frame as ``<card id>.jpg``: the card shows the frame
on the pile and in the closing fan once the clip has played.

Each clip is checked against the cost limit at its exact price before it is started (a clip the
limit has no room for is skipped), and each check at its Opus worst
case. What they cost goes on the ledger under "making_pictures" (shown as "Finding pictures").
"""

import base64
import logging
import subprocess
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from agents.video.cards.ai_card_images import generic_words, why_no_ai_image
from agents.video.cards.card_plan import PlannedCard
from agents.video.cards.photo_picking import FAILS_EVERY_PICK, PhotoPicker
from agents.video.openrouter_media_client import ClipJobState, MediaCallError
from agents.video.video_cost_ledger import (
    IMAGE_AS_CHARACTERS,
    CostLedger,
    CostLimitReachedError,
    worst_case_call_cost_usd,
)
from agents.video.video_steps import VideoStepError
from agents.video.video_working_folder import save_bytes_in_one_piece, save_text_in_one_piece
from core.config import (
    AI_CLIP_MODEL,
    AI_CLIP_MOST_USD_PER_RUN,
    AI_CLIP_SECOND_CHOICES,
    AI_CLIP_USD_PER_SECOND,
    VIDEO_OPUS_PRICE,
)
from core.costs import metered
from core.llm.client import MAX_TOKENS, StructuredResult
from core.llm.errors import LLMCallError, StepName
from core.prompt_store import FetchedPrompt

__all__ = [
    "AI_CLIP_CREDIT_LINE",
    "CHECK_AI_CLIP_PROMPT_NAME",
    "CHECK_AI_CLIP_STEP",
    "SLOWEST_PLAYBACK_RATE",
    "AiClipCheck",
    "CardClipMaker",
    "ClipFrameTaker",
    "ClipFrames",
    "ClipRequest",
    "MadeClip",
    "NoClip",
    "card_clip_prompt",
    "clip_seconds_for",
    "make_checked_ai_clips",
    "still_at",
    "take_clip_frames",
    "why_no_ai_clip",
]

logger = logging.getLogger(__name__)

CHECK_AI_CLIP_PROMPT_NAME = "video/check_ai_clip"
CHECK_AI_CLIP_STEP: StepName = "video_check_ai_clip"
AI_CLIP_CREDIT_LINE = "AI video"  # under the card
MOST_AI_CLIP_TRIES = 2  # the first clip, and one more when the check says no
SECONDS_BETWEEN_LOOKS = 10.0  # how often the waiting clips are asked about
MOST_SECONDS_TO_WAIT = 900.0  # a round of clips still not made after this is given up on
MOST_LINE_CHARACTERS_IN_THE_PROMPT = 240
FAILS_EVERY_CLIP = ("auth", "credits")
FFMPEG_TIME_LIMIT_SECONDS = 60
FRAME_WIDTH_PX = 640  # what the check sees
CLIP_JOB_SUFFIX = ".clip-job.json"
SLOWEST_PLAYBACK_RATE = 0.8  # the page plays a clip at most this much slower to fill its card


# --- the services, faked in tests ------------------------------------------------------------


class CardClipMaker(Protocol):
    """``OpenRouterMediaClient``'s clip calls (tests pass a fake). Each raises
    ``MediaCallError``."""

    def start_card_clip(self, prompt: str, *, model: str, seconds: int) -> str: ...
    def card_clip_state(self, job_id: str) -> ClipJobState: ...
    def download_card_clip(self, job_id: str) -> bytes: ...


@dataclass(frozen=True)
class ClipFrames:
    """Three frames of a clip for the check (JPEGs 640 px wide: near the start, the middle and
    near the end) and its last frame at full size, shown once the clip has played."""

    small_frames: list[bytes]
    last_frame: bytes


class ClipFrameTaker(Protocol):
    def __call__(self, clip_path: Path, seconds: float) -> ClipFrames | None: ...


class ClipProgress(Protocol):
    def picture_made(self, line: str) -> None: ...


# --- what goes in and comes out --------------------------------------------------------------


@dataclass(frozen=True)
class ClipRequest:
    """A card that may have a clip: what it should show, its lines and its seconds on screen."""

    card_id: str
    file_stem: str  # the card's safe file name, e.g. "split_home"
    photo_search: str
    lines: list[str]
    card_seconds: float


@dataclass(frozen=True)
class MadeClip:
    """A clip that passed its check, saved in the pictures folder."""

    clip_file: str  # e.g. "split_home.mp4"
    still_file: str  # its last frame, e.g. "split_home.jpg"
    clip_seconds: float


@dataclass(frozen=True)
class NoClip:
    """The card gets no clip; ``why`` is for the log. ``worth_trying_later`` is True when the
    clip was never really tried (no money or room this run): a Retry tries it again."""

    why: str
    worth_trying_later: bool = False


class AiClipCheck(BaseModel):
    """Opus's check of an AI clip. A strict format with no nullable fields."""

    model_config = ConfigDict(extra="forbid")

    fit_to_show: bool = Field(
        description="True only when the clip clearly shows the card's subject in every frame, "
        "with no text, no recognisable real person, no map or flag, nothing that looks like a "
        "specific real place, and no obvious AI mistakes or sudden changes between frames."
    )
    why: str = Field(description="One sentence: what the clip shows, and what is wrong if no.")


class _SavedClipJob(BaseModel):
    """``<card id>.clip-job.json``: a clip started but not yet saved, so Retry waits for the same
    job instead of paying for another."""

    job_id: str
    prompt: str
    seconds: int
    try_number: int


# --- the rules -------------------------------------------------------------------------------


def why_no_ai_clip(
    card: PlannedCard, lines: Sequence[str], *, picker_place_label: str = ""
) -> str | None:
    """Why the card may not have an AI clip, or ``None`` when it may. ``picker_place_label`` is
    the real place its failed photo searches were about ("" when none)."""
    if card.arrow_part:
        return "an arrow points at a part of its picture"
    return why_no_ai_image(card, picker_place_label=picker_place_label, lines=lines)


def clip_seconds_for(card_seconds: float) -> int:
    """The shortest clip the model makes that covers the card (a clip may play a little slower
    to fill it); the longest one for a longer card, whose last frame then holds."""
    for seconds in AI_CLIP_SECOND_CHOICES:
        if seconds >= card_seconds * SLOWEST_PLAYBACK_RATE:
            return seconds
    return AI_CLIP_SECOND_CHOICES[-1]


def card_clip_prompt(photo_search: str, lines: Sequence[str]) -> str:
    """The clip prompt, built only from content words with no capital letter in them, so no name
    ever reaches the video model."""
    subject = " ".join(generic_words(photo_search)) or "the subject"
    about = " ".join(generic_words(" ".join(lines)))
    if len(about) > MOST_LINE_CHARACTERS_IN_THE_PROMPT:
        about = about[:MOST_LINE_CHARACTERS_IN_THE_PROMPT].rsplit(" ", 1)[0]
    return (
        f"Realistic cinematic footage of {subject}, a generic example, not any specific real "
        "place, landmark, brand or person. "
        + (f"The clip is about: {about}. " if about else "")
        + "One continuous shot with no cuts. The subject is large, sharp and easy to recognise, "
        "filling most of a wide horizontal frame, with gentle natural motion and a slow, steady "
        "camera move. Natural light, rich but true colours, like a professional documentary. "
        "No text, no letters, no numbers, no signs, no labels, no logos, no watermark. "
        "No people's faces. No maps, no flags, no diagrams."
    )


def check_request(lines: Sequence[str], photo_search: str) -> str:
    """What Opus reads besides the frames: the line and what the card should show."""
    return (
        f"<line>\n{' '.join(line.strip() for line in lines)}\n</line>\n\n"
        f"<card_should_show>\n{photo_search}\n</card_should_show>"
    )


# --- frames, by ffmpeg -----------------------------------------------------------------------


def take_clip_frames(clip_path: Path, seconds: float) -> ClipFrames | None:
    """Three 640 px frames (at 10%, 50% and 90% of the clip) and the full-size last frame;
    ``None`` when ffmpeg can't read the clip."""
    small_frames: list[bytes] = []
    for share in (0.1, 0.5, 0.9):
        frame = _frame_at(clip_path, ["-ss", f"{seconds * share:.2f}"], FRAME_WIDTH_PX)
        if frame is None:
            return None
        small_frames.append(frame)
    last_frame = _frame_at(clip_path, ["-sseof", "-0.1"], None)
    if last_frame is None:
        return None
    return ClipFrames(small_frames=small_frames, last_frame=last_frame)


def still_at(clip_path: Path, seconds: float) -> bytes | None:
    """The full-size frame ``seconds`` into the clip (the last one the card plays, for a clip
    longer than its card); ``None`` when ffmpeg can't read it."""
    return _frame_at(clip_path, ["-ss", f"{max(seconds, 0.0):.2f}"], None)


def _frame_at(clip_path: Path, seek: list[str], width: int | None) -> bytes | None:
    scale = ["-vf", f"scale={width}:-2"] if width else []
    try:
        frame = subprocess.run(
            ["ffmpeg", "-v", "error", *seek, "-i", str(clip_path), *scale, "-frames:v", "1",
             "-f", "image2pipe", "-c:v", "mjpeg", "-q:v", "2", "pipe:1"],
            check=True, capture_output=True, timeout=FFMPEG_TIME_LIMIT_SECONDS,
        ).stdout  # fmt: skip
    except (OSError, subprocess.SubprocessError) as error:
        logger.warning("couldn't take a frame of %s: %s", clip_path.name, type(error).__name__)
        return None
    return frame or None


# --- making and checking ---------------------------------------------------------------------


@dataclass
class _Waiting:
    """A clip being made for a card."""

    request: ClipRequest
    job: _SavedClipJob


def make_checked_ai_clips(
    requests: Sequence[ClipRequest],
    *,
    maker: CardClipMaker,
    checker: PhotoPicker,
    take_frames: ClipFrameTaker,
    fetch_prompt: Callable[[str], FetchedPrompt],
    ledger: CostLedger,
    cost_limit_usd: float,
    pictures_dir: Path,
    progress: ClipProgress,
    keep_outcome: Callable[[str, MadeClip | NoClip], None],
    should_stop: Callable[[], bool],
    sleep: Callable[[float], None],
    clock: Callable[[], float],
) -> dict[str, MadeClip | NoClip]:
    """A clip for each requested card, or why it has none. Clips are started together and waited
    for together; a clip the check turns down is made once more, with the other remakes.
    ``keep_outcome`` is told a card's id and outcome as soon as its clip is checked, so closing
    the server while others are remade doesn't lose a paid clip. Raises ``VideoStepError`` when
    OpenRouter refuses the key or is out of credit. A stop ends the wait early: the cards still
    waiting are left out of the result, their jobs saved for Retry (the caller then stops the
    step)."""
    if not requests:
        return {}
    check_prompt = fetch_prompt(CHECK_AI_CLIP_PROMPT_NAME)
    outcomes: dict[str, MadeClip | NoClip] = {}
    budget = _ClipBudget(left_usd=AI_CLIP_MOST_USD_PER_RUN)
    still_to_make = list(requests)
    for try_number in range(1, MOST_AI_CLIP_TRIES + 1):
        waiting = _start_clips(
            still_to_make, try_number, maker, ledger, cost_limit_usd, budget, pictures_dir,
            outcomes,
        )  # fmt: skip
        if not waiting:
            break
        progress.picture_made(f"Making {len(waiting)} AI video clips")
        finished = _wait_for_clips(waiting, maker, ledger, sleep, clock, should_stop, outcomes)
        still_to_make = []
        for one in finished:
            made = _save_and_check(
                one, maker, checker, take_frames, check_prompt, ledger, cost_limit_usd,
                pictures_dir,
            )  # fmt: skip
            if isinstance(made, _TurnedDown) and one.job.try_number < MOST_AI_CLIP_TRIES:
                progress.picture_made(
                    f"The AI clip of {one.request.photo_search} didn't pass; making another"
                )
                still_to_make.append(one.request)
                continue
            if isinstance(made, MadeClip):
                progress.picture_made(f"Made an AI video clip of {one.request.photo_search}")
                outcomes[one.request.card_id] = made
            else:
                outcomes[one.request.card_id] = NoClip(made.why)
            keep_outcome(one.request.card_id, outcomes[one.request.card_id])
        if should_stop():
            break
    return outcomes


@dataclass(frozen=True)
class _TurnedDown:
    why: str


def _job_path(pictures_dir: Path, request: ClipRequest) -> Path:
    return pictures_dir / f"{request.file_stem}{CLIP_JOB_SUFFIX}"


def _saved_job(path: Path, prompt: str) -> _SavedClipJob | None:
    """The job saved for this card, when it was started for the same prompt."""
    if not path.exists():
        return None
    try:
        job = _SavedClipJob.model_validate_json(path.read_bytes())
    except (OSError, ValidationError):
        return None
    return job if job.prompt == prompt else None


@dataclass
class _ClipBudget:
    """What clips may still cost this run (``AI_CLIP_MOST_USD_PER_RUN``), so the photo picks
    and arrows after them always keep room under the video's cost limit."""

    left_usd: float


def _start_clips(
    requests: Sequence[ClipRequest],
    try_number: int,
    maker: CardClipMaker,
    ledger: CostLedger,
    cost_limit_usd: float,
    budget: _ClipBudget,
    pictures_dir: Path,
    outcomes: dict[str, MadeClip | NoClip],
) -> list[_Waiting]:
    """Start each card's clip (or, on a first try, pick up the job a stopped run saved), saving
    each job as soon as it is started. A clip the clip budget or the cost limit has no room for,
    or that OpenRouter wouldn't start, is a ``NoClip``. No room for a first clip is worth trying
    later; no room for a remake isn't, or every Retry would pay for a first clip again."""
    nothing_paid_yet = try_number == 1
    waiting: list[_Waiting] = []
    reserved_usd = 0.0  # clips started but not yet on the ledger
    for request in requests:
        prompt = card_clip_prompt(request.photo_search, request.lines)
        job_path = _job_path(pictures_dir, request)
        saved = _saved_job(job_path, prompt) if try_number == 1 else None
        if saved is not None:
            budget.left_usd -= saved.seconds * AI_CLIP_USD_PER_SECOND
            waiting.append(_Waiting(request, saved))
            continue
        seconds = clip_seconds_for(request.card_seconds)
        price = seconds * AI_CLIP_USD_PER_SECOND
        if price > budget.left_usd + 1e-9:
            outcomes[request.card_id] = NoClip(
                "the clip budget is used up", worth_trying_later=nothing_paid_yet
            )
            continue
        try:
            ledger.make_sure_there_is_room_for(
                worst_case_usd=reserved_usd + price, limit_usd=cost_limit_usd
            )
        except CostLimitReachedError:
            outcomes[request.card_id] = NoClip(
                "the cost limit has no room for another clip", worth_trying_later=nothing_paid_yet
            )
            continue
        try:
            job_id = maker.start_card_clip(prompt, model=AI_CLIP_MODEL, seconds=seconds)
        except MediaCallError as error:
            if error.kind == "auth":
                raise VideoStepError(
                    "making_pictures", "Couldn't make AI clips: OpenRouter refused the key"
                ) from None
            if error.kind == "credits":
                # OpenRouter holds each clip's price while it is made, so a nearly empty
                # account refuses the next one: no more clips this run, photos instead.
                logger.warning("OpenRouter is out of credit for more clips; using photos")
                budget.left_usd = 0.0
                outcomes[request.card_id] = NoClip(
                    "OpenRouter is out of credit for clips", worth_trying_later=nothing_paid_yet
                )
                continue
            logger.warning("couldn't start a clip for %s: %s", request.card_id, error.detail)
            outcomes[request.card_id] = NoClip("the clip couldn't be started")
            continue
        reserved_usd += price
        budget.left_usd -= price
        job = _SavedClipJob(job_id=job_id, prompt=prompt, seconds=seconds, try_number=try_number)
        save_text_in_one_piece(job_path, job.model_dump_json(indent=2))
        waiting.append(_Waiting(request, job))
    return waiting


def _wait_for_clips(
    waiting: Sequence[_Waiting],
    maker: CardClipMaker,
    ledger: CostLedger,
    sleep: Callable[[float], None],
    clock: Callable[[], float],
    should_stop: Callable[[], bool],
    outcomes: dict[str, MadeClip | NoClip],
) -> list[_Waiting]:
    """Ask about every waiting clip every few seconds until each is done or failed, the wait
    runs out, or a stop is asked for. Returns the done ones; a failed clip is a ``NoClip``, and
    so is one still not made when the wait ran out. A stop leaves the jobs saved for Retry."""
    gives_up_at = clock() + MOST_SECONDS_TO_WAIT
    pending = list(waiting)
    done: list[_Waiting] = []
    while pending:
        if should_stop():
            return done
        if clock() >= gives_up_at:
            for one in pending:
                outcomes[one.request.card_id] = NoClip("the clip took too long to make")
            return done
        sleep(SECONDS_BETWEEN_LOOKS)
        still_pending: list[_Waiting] = []
        for one in pending:
            try:
                state = maker.card_clip_state(one.job.job_id)
            except MediaCallError as error:
                if error.kind in FAILS_EVERY_CLIP:
                    raise VideoStepError(
                        "making_pictures",
                        "Couldn't make AI clips: OpenRouter refused the key or is out of credit",
                    ) from None
                still_pending.append(one)  # asked again next time
                continue
            if state.status == "working":
                still_pending.append(one)
                continue
            if state.status == "done":
                ledger.add_openrouter_spend(
                    "making_pictures",
                    state.cost_usd
                    if state.cost_usd is not None
                    else one.job.seconds * AI_CLIP_USD_PER_SECOND,
                )
                done.append(one)
                continue
            logger.warning("the clip for %s wasn't made: %s", one.request.card_id, state.detail)
            outcomes[one.request.card_id] = NoClip("the clip wasn't made")
        pending = still_pending
    return done


def _save_and_check(
    one: _Waiting,
    maker: CardClipMaker,
    checker: PhotoPicker,
    take_frames: ClipFrameTaker,
    check_prompt: FetchedPrompt,
    ledger: CostLedger,
    cost_limit_usd: float,
    pictures_dir: Path,
) -> MadeClip | _TurnedDown | NoClip:
    """Download the clip, save it with its last frame, and check it. Its job file is removed
    once the clip is saved or given up on, so Retry doesn't wait for it again."""
    request = one.request
    job_path = _job_path(pictures_dir, request)
    clip_path = pictures_dir / f"{request.file_stem}.mp4"
    still_path = pictures_dir / f"{request.file_stem}.jpg"
    try:
        clip = maker.download_card_clip(one.job.job_id)
    except MediaCallError as error:
        logger.warning("couldn't download the clip for %s: %s", request.card_id, error.detail)
        job_path.unlink(missing_ok=True)
        return NoClip("the clip couldn't be downloaded")
    save_bytes_in_one_piece(clip_path, clip)
    job_path.unlink(missing_ok=True)
    frames = take_frames(clip_path, float(one.job.seconds))
    if frames is None:
        return NoClip("the clip couldn't be read")
    check = _check_one_clip(request, frames, checker, check_prompt, ledger, cost_limit_usd)
    if isinstance(check, NoClip):
        return check
    if not check.fit_to_show:
        logger.info("AI clip of %s turned down: %s", request.photo_search, check.why)
        clip_path.unlink(missing_ok=True)
        return _TurnedDown(check.why)
    save_bytes_in_one_piece(still_path, frames.last_frame)
    return MadeClip(
        clip_file=clip_path.name, still_file=still_path.name, clip_seconds=float(one.job.seconds)
    )


def _check_one_clip(
    request: ClipRequest,
    frames: ClipFrames,
    checker: PhotoPicker,
    prompt: FetchedPrompt,
    ledger: CostLedger,
    cost_limit_usd: float,
) -> AiClipCheck | NoClip:
    """One paid check of three frames: against the cost limit first, and on the ledger after
    (a failed call is paid for too)."""
    text = check_request(request.lines, request.photo_search)
    try:
        ledger.make_sure_there_is_room_for(
            worst_case_usd=worst_case_call_cost_usd(
                prompt_characters=len(prompt.text)
                + len(text)
                + IMAGE_AS_CHARACTERS * len(frames.small_frames),
                max_tokens=MAX_TOKENS[CHECK_AI_CLIP_STEP],
                price=VIDEO_OPUS_PRICE,
            ),
            limit_usd=cost_limit_usd,
        )
    except CostLimitReachedError:
        return NoClip("the cost limit has no room to check the clip", worth_trying_later=True)
    result: StructuredResult[AiClipCheck] | None = None
    failure: LLMCallError | None = None
    with metered() as meter:
        try:
            result = checker.structured_with_usage(
                CHECK_AI_CLIP_STEP,
                system=prompt.text,
                user=text,
                schema=AiClipCheck,
                images=[
                    "data:image/jpeg;base64," + base64.b64encode(frame).decode()
                    for frame in frames.small_frames
                ],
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
            "Couldn't check AI clips: OpenRouter refused the key or is out of credit",
        )
    return NoClip("the clip couldn't be checked")
