"""The video agent's five steps, their labels, and the one error each step raises."""

from pathlib import Path

from simone.db.videos_repo import VIDEO_STEPS_IN_ORDER, VideoStep

__all__ = [
    "STEP_LABELS",
    "VIDEO_STEPS_IN_ORDER",
    "VideoStep",
    "VideoStepError",
    "VideoStoppedError",
    "step_number",
]

STEP_LABELS: dict[VideoStep, str] = {
    "finding_pictures": "Finding pictures",
    "voicing": "Voicing",
    "timing": "Timing",
    "rendering": "Rendering",
    "saving": "Saving",
}


def step_number(step: VideoStep) -> int:
    """1 to 5, as in "Step 2 of 5: Voicing"."""
    return VIDEO_STEPS_IN_ORDER.index(step) + 1


class VideoStepError(Exception):
    """A step couldn't finish. ``reason`` is the plain-words sentence the owner sees, e.g.
    "Couldn't render: frame 7's picture couldn't be read"; ``file`` is the file it is about,
    when there is one. Raw provider messages never go here, only to the log."""

    def __init__(self, step: VideoStep, reason: str, file: Path | None = None) -> None:
        super().__init__(reason)
        self.step = step
        self.reason = reason
        self.file = file


class VideoStoppedError(Exception):
    """The video was asked to stop (shutdown, or Ctrl+C) between steps or frames."""
