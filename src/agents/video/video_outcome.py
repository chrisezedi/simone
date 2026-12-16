"""How one run of a video ended, as the board's video lane records it: ready (with the file, its
credits and what it cost) or failed (with the step and the plain-words reason)."""

from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from agents.video.video_steps import VideoStep

__all__ = ["CREDITS_FILE_NAME", "CreditEntry", "VideoOutcome"]

# One credit as stored on the video's row for the board's panel: "kind" is "ai_picture",
# "commons_photo", "voice" or "music"; the other keys depend on it. A "commons_photo" also has
# "media": "photo", or "video" when a clip was shown (older stored entries lack it).
CreditEntry = dict[str, str | None]

CREDITS_FILE_NAME = "credits.txt"  # saved beside the video


@dataclass(frozen=True)
class VideoOutcome:
    status: Literal["ready", "failed"]
    failed_step: VideoStep | None = None
    reason: str | None = None
    file: Path | None = None  # the file a failure is about, when there is one
    video_path: Path | None = None
    credits_path: Path | None = None
    file_bytes: int | None = None
    anthropic_usd: float = 0.0  # across every run of this video
    openrouter_usd: float = 0.0
    total_usd: float = 0.0
    run_anthropic_usd: float = 0.0  # this run only
    run_openrouter_usd: float = 0.0
    run_total_usd: float = 0.0
    render_seconds: float | None = None
    notes: tuple[str, ...] = ()
    credits: tuple[CreditEntry, ...] = ()  # the credits file's lines as data, when ready
    part_names: tuple[str, ...] = ()  # the part-name labels shown, for the owner to check
