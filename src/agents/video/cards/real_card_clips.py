"""Real video clips for editorial-stack photo cards, tried before AI clips and photos (owner,
2026-12-10: "how about real videos?" — real footage looks more trustworthy and costs nothing).
The clips come from ``real_clip_sources``: Wikimedia Commons, then Pexels when it has a key.

For one card: each source is searched with the card's words, then the simpler words (``topic``
kept), until four wide clips of at least three seconds are gathered that no other card plays;
Opus sees each one's preview (a strip of three stills for Commons) and picks the one that shows
the card best, or none (``video/pick_real_clip``). The picked clip is saved as
``<card id>.mp4``, with the frame where the card stops playing it as ``<card id>.jpg`` (shown on
the pile and in the closing fan once the clip has played).

A card about a real place or person may take a real clip too, but only one Opus can tell is
that place or person; otherwise the card goes on to the photo search.

A source that doesn't answer is dropped from ``sources`` for the rest of the run; real clips
never fail the video. Each pick is checked against the cost limit at its Opus worst case and
goes on the ledger under "making_pictures".
"""

import base64
import json
import logging
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from pydantic import BaseModel, ConfigDict, Field

from agents.video.cards.photo_picking import FAILS_EVERY_PICK, PhotoPicker
from agents.video.cards.real_clip_sources import (
    RealClip,
    RealClipSource,
    RealClipSourceUnavailableError,
)
from agents.video.video_cost_ledger import (
    IMAGE_AS_CHARACTERS,
    CostLedger,
    CostLimitReachedError,
    worst_case_call_cost_usd,
)
from agents.video.video_steps import VideoStepError
from agents.video.video_working_folder import save_bytes_in_one_piece
from core.config import VIDEO_OPUS_PRICE
from core.costs import metered
from core.llm.client import MAX_TOKENS, StructuredResult
from core.llm.errors import LLMCallError, StepName
from core.prompt_store import FetchedPrompt

__all__ = [
    "PICK_REAL_CLIP_PROMPT_NAME",
    "PICK_REAL_CLIP_STEP",
    "FoundRealClip",
    "NoRealClip",
    "RealClipPick",
    "RealClipStillTaker",
    "find_real_clip",
]

logger = logging.getLogger(__name__)

PICK_REAL_CLIP_PROMPT_NAME = "video/pick_real_clip"
PICK_REAL_CLIP_STEP: StepName = "video_pick_real_clip"
MOST_CANDIDATES = 4
SHORTEST_CLIP_SECONDS = 3.0
WIDEST_SHAPE = 2.0  # width / height: a 16:9 video is 1.78
NARROWEST_SHAPE = 1.3


class RealClipStillTaker(Protocol):
    def __call__(self, clip_path: Path, seconds: float) -> bytes | None: ...


class RealClipPick(BaseModel):
    """Opus's answer. A strict format with no nullable fields: none is -1."""

    model_config = ConfigDict(extra="forbid")

    pick: int = Field(description="The picked candidate's number (0 for the first), or -1.")
    why: str = Field(description="One sentence: why that clip, or why none fits.")


@dataclass(frozen=True)
class FoundRealClip:
    """A picked clip, saved in the pictures folder."""

    clip: RealClip
    clip_file: str  # e.g. "sofa.mp4"
    still_file: str  # e.g. "sofa.jpg"
    clip_seconds: float  # as saved (a long clip is cut)


@dataclass(frozen=True)
class NoRealClip:
    """No real clip for the card; ``why`` is for the log."""

    why: str


@dataclass(frozen=True)
class _Candidate:
    clip: RealClip
    source: RealClipSource
    preview: bytes


def find_real_clip(
    *,
    topic: str,
    searches: Sequence[str],
    lines: Sequence[str],
    photo_search: str,
    named_place_or_person: str | None,
    card_seconds: float,
    sources: list[RealClipSource],
    picker: PhotoPicker,
    prompt: FetchedPrompt,
    still_at: RealClipStillTaker,
    ledger: CostLedger,
    cost_limit_usd: float,
    pictures_dir: Path,
    file_stem: str,
    leave_out: Collection[str],
    most_clip_seconds: float,
) -> FoundRealClip | NoRealClip:
    """The card's real clip, or why it has none. ``leave_out`` holds the clips other cards
    already play. A source that doesn't answer is removed from ``sources``. Raises
    ``VideoStepError`` when OpenRouter refuses the key or is out of credit for the pick."""
    candidates = _gather_candidates(searches, sources, leave_out)
    if not candidates:
        return NoRealClip("no fitting real video")
    pick = _pick(
        candidates, topic, lines, photo_search, named_place_or_person, picker, prompt, ledger,
        cost_limit_usd,
    )  # fmt: skip
    if isinstance(pick, NoRealClip):
        return pick
    if not 0 <= pick.pick < len(candidates):
        logger.info("no real clip of %s: %s", photo_search, pick.why)
        return NoRealClip("Opus picked none of the videos")
    chosen = candidates[pick.pick]
    clip_path = pictures_dir / f"{file_stem}.mp4"
    still_path = pictures_dir / f"{file_stem}.jpg"
    try:
        saved = chosen.source.save_mp4(chosen.clip, clip_path)
    except RealClipSourceUnavailableError as error:
        logger.warning("%s; no more clips from it this run", error.detail)
        sources.remove(chosen.source)
        saved = False
    clip_seconds = min(chosen.clip.seconds, most_clip_seconds)
    # The card stops the clip at its end: the still is the last frame it plays.
    still = still_at(clip_path, min(card_seconds, clip_seconds) - 0.1) if saved else None
    if still is None:
        clip_path.unlink(missing_ok=True)
        return NoRealClip("the video couldn't be saved")
    save_bytes_in_one_piece(still_path, still)
    return FoundRealClip(
        clip=chosen.clip,
        clip_file=clip_path.name,
        still_file=still_path.name,
        clip_seconds=clip_seconds,
    )


def _fits_a_card(clip: RealClip) -> bool:
    shape = clip.width / clip.height if clip.height else 0.0
    return clip.seconds >= SHORTEST_CLIP_SECONDS and NARROWEST_SHAPE <= shape <= WIDEST_SHAPE


def _gather_candidates(
    searches: Sequence[str],
    sources: list[RealClipSource],
    leave_out: Collection[str],
) -> list[_Candidate]:
    """Up to ``MOST_CANDIDATES``: each source in turn, each search in turn."""
    candidates: list[_Candidate] = []
    seen: set[str] = set(leave_out)
    for source in list(sources):
        try:
            for words in dict.fromkeys(search for search in searches if search.strip()):
                for clip in source.search_clips(words):
                    if len(candidates) >= MOST_CANDIDATES:
                        return candidates
                    if clip.key in seen or not _fits_a_card(clip):
                        continue
                    seen.add(clip.key)
                    preview = source.preview(clip)
                    if preview is not None:
                        candidates.append(_Candidate(clip, source, preview))
        except RealClipSourceUnavailableError as error:
            logger.warning("%s; no more clips from it this run", error.detail)
            sources.remove(source)
    return candidates


def pick_request(
    topic: str,
    lines: Sequence[str],
    photo_search: str,
    named_place_or_person: str | None,
    clips: Sequence[RealClip],
) -> str:
    """What Opus reads besides the previews."""
    listed = [
        {"number": number, "described_as": clip.description, "seconds": round(clip.seconds)}
        for number, clip in enumerate(clips)
    ]
    return (
        f"<topic>\n{topic}\n</topic>\n\n"
        f"<line>\n{' '.join(line.strip() for line in lines)}\n</line>\n\n"
        f"<card_should_show>\n{photo_search}\n</card_should_show>\n\n"
        f"<must_be>\n{named_place_or_person or ''}\n</must_be>\n\n"
        f"<candidates>\n{json.dumps(listed, ensure_ascii=False, indent=2)}\n</candidates>"
    )


def _pick(
    candidates: Sequence[_Candidate],
    topic: str,
    lines: Sequence[str],
    photo_search: str,
    named_place_or_person: str | None,
    picker: PhotoPicker,
    prompt: FetchedPrompt,
    ledger: CostLedger,
    cost_limit_usd: float,
) -> RealClipPick | NoRealClip:
    request = pick_request(
        topic, lines, photo_search, named_place_or_person, [one.clip for one in candidates]
    )
    try:
        ledger.make_sure_there_is_room_for(
            worst_case_usd=worst_case_call_cost_usd(
                prompt_characters=len(prompt.text)
                + len(request)
                + IMAGE_AS_CHARACTERS * len(candidates),
                max_tokens=MAX_TOKENS[PICK_REAL_CLIP_STEP],
                price=VIDEO_OPUS_PRICE,
            ),
            limit_usd=cost_limit_usd,
        )
    except CostLimitReachedError:
        return NoRealClip("the cost limit has no room for the pick")
    result: StructuredResult[RealClipPick] | None = None
    failure: LLMCallError | None = None
    with metered() as meter:
        try:
            result = picker.structured_with_usage(
                PICK_REAL_CLIP_STEP,
                system=prompt.text,
                user=request,
                schema=RealClipPick,
                images=[
                    "data:image/jpeg;base64," + base64.b64encode(one.preview).decode()
                    for one in candidates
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
    if failure is not None and failure.kind in FAILS_EVERY_PICK:
        raise VideoStepError(
            "making_pictures",
            "Couldn't pick real clips: OpenRouter refused the key or is out of credit",
        )
    return NoRealClip("the pick couldn't be made")
