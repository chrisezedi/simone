"""Step 3, timing: when each frame's picture shows (ADR 0037, the simple timing).

Each frame gets its share of the voice by its share of the script's characters, over the voice's
length as FFprobe measures it. A frame with no words gets 1.5 s, taken out of the voice's length
so the later frames stay roughly with their words. The last frame holds 0.5 s after the voice.

Timing from speech-to-text (each picture changing exactly as its sentence starts) comes later;
until then every video is "timed roughly", and says so in its notes.
"""

from collections.abc import Sequence
from typing import Literal

from pydantic import BaseModel, ValidationError

from simone.video.video_working_folder import VideoWorkingFolder, save_text_in_one_piece

WORDLESS_FRAME_SECONDS = 1.5
END_PADDING_SECONDS = 0.5
TIMED_ROUGHLY_NOTE = "Frames timed roughly"


class FrameTime(BaseModel):
    start: float
    duration: float


class FrameTimings(BaseModel):
    """Every frame's start and length, saved as ``timing.json``."""

    frames: list[FrameTime]
    total_seconds: float
    method: Literal["share_of_characters"] = "share_of_characters"


def time_frames_by_share_of_characters(
    voiceovers: Sequence[str], voice_seconds: float
) -> FrameTimings:
    """Time each frame by its share of the characters spoken, over ``voice_seconds``."""
    character_counts = [len(voiceover.strip()) for voiceover in voiceovers]
    wordless_count = sum(1 for count in character_counts if count == 0)
    spoken_characters = sum(character_counts)
    seconds_for_spoken_frames = max(voice_seconds - wordless_count * WORDLESS_FRAME_SECONDS, 0.0)
    durations: list[float] = []
    for count in character_counts:
        if count == 0 or spoken_characters == 0:
            durations.append(WORDLESS_FRAME_SECONDS)
        else:
            durations.append(seconds_for_spoken_frames * count / spoken_characters)
    if durations:
        durations[-1] += END_PADDING_SECONDS
    return _timings_from_durations(durations)


def _timings_from_durations(durations: Sequence[float]) -> FrameTimings:
    """Lay the frames end to end, to the millisecond, so they add up to the total exactly."""
    frames: list[FrameTime] = []
    start = 0.0
    for duration in durations:
        rounded_end = round(start + duration, 3)
        frames.append(FrameTime(start=start, duration=round(rounded_end - start, 3)))
        start = rounded_end
    return FrameTimings(frames=frames, total_seconds=start)


def time_and_save_frames(
    voiceovers: Sequence[str], voice_seconds: float, folder: VideoWorkingFolder
) -> FrameTimings:
    """Time the frames and save the timings as ``timing.json``."""
    timings = time_frames_by_share_of_characters(voiceovers, voice_seconds)
    save_text_in_one_piece(folder.timing_path, timings.model_dump_json(indent=2))
    return timings


def saved_frame_timings(folder: VideoWorkingFolder, frame_count: int) -> FrameTimings | None:
    """The saved timings, when they are saved, readable and for this many frames."""
    try:
        timings = FrameTimings.model_validate_json(folder.timing_path.read_bytes())
    except (OSError, ValidationError):
        return None
    if len(timings.frames) != frame_count or timings.total_seconds <= 0:
        return None
    return timings
