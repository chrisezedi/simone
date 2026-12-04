"""The checks a saved file must pass before a step counts it as saved (ADR 0035, amended).

FFprobe reads the file; small pure functions decide whether it is good enough and, if not, say
why in plain words that name what is wrong (the caller adds which file it was):
- a picture opens, is a JPEG, PNG or WebP, and is at least 600 px on its shorter side;
- the voice opens and its length is plausible for the script (about 10-25 characters a second);
- the rendered MP4 opens, has a picture, and is within 1 s of the frames' total length.
"""

import logging
import subprocess
from pathlib import Path

from pydantic import BaseModel, ValidationError

logger = logging.getLogger(__name__)

PICTURE_MIN_SHORT_SIDE_PX = 600
# FFprobe's codec names for the picture kinds HyperFrames' Chrome shows reliably.
PICTURE_EXTENSION_BY_CODEC = {"mjpeg": "jpg", "png": "png", "webp": "webp"}
VOICE_MIN_CHARACTERS_PER_SECOND = 10.0
VOICE_MAX_CHARACTERS_PER_SECOND = 25.0
VOICE_TYPICAL_CHARACTERS_PER_SECOND = 16.0  # the cats script: 870 characters in 52 s
VIDEO_LENGTH_TOLERANCE_SECONDS = 1.0
FFPROBE_TIME_LIMIT_SECONDS = 60


class _Lenient(BaseModel):
    model_config = {"extra": "ignore"}


class ProbedStream(_Lenient):
    codec_type: str | None = None
    codec_name: str | None = None
    width: int | None = None
    height: int | None = None


class _ProbedFormat(_Lenient):
    format_name: str | None = None
    duration: float | None = None


class _FfprobeOutput(_Lenient):
    streams: list[ProbedStream] = []
    format: _ProbedFormat | None = None


class ProbedMedia(BaseModel):
    """What FFprobe found in a file."""

    format_name: str | None
    duration_seconds: float | None
    streams: list[ProbedStream]

    def first_stream(self, codec_type: str) -> ProbedStream | None:
        return next((s for s in self.streams if s.codec_type == codec_type), None)


def parse_ffprobe_output(output: str) -> ProbedMedia | None:
    """FFprobe's JSON, or ``None`` when it can't be read."""
    try:
        parsed = _FfprobeOutput.model_validate_json(output)
    except ValidationError:
        return None
    media_format = parsed.format or _ProbedFormat()
    return ProbedMedia(
        format_name=media_format.format_name,
        duration_seconds=media_format.duration,
        streams=parsed.streams,
    )


def probe_media(path: Path) -> ProbedMedia | None:
    """Open ``path`` with FFprobe; ``None`` when it isn't a media file FFprobe can read."""
    command = [
        "ffprobe",
        "-v",
        "error",
        "-show_entries",
        "format=format_name,duration:stream=codec_type,codec_name,width,height",
        "-of",
        "json",
        str(path),
    ]
    try:
        finished = subprocess.run(
            command,
            capture_output=True,
            text=True,
            stdin=subprocess.DEVNULL,
            timeout=FFPROBE_TIME_LIMIT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        logger.exception("ffprobe couldn't run on %s", path)
        return None
    if finished.returncode != 0:
        return None
    return parse_ffprobe_output(finished.stdout)


def picture_extension(probed: ProbedMedia) -> str | None:
    """The file extension for a picture that passed its check (jpg, png or webp)."""
    stream = probed.first_stream("video")
    if stream is None or stream.codec_name is None:
        return None
    return PICTURE_EXTENSION_BY_CODEC.get(stream.codec_name)


def picture_problem(probed: ProbedMedia | None) -> str | None:
    """What is wrong with a picture, or ``None`` when it is good enough to use."""
    if probed is None:
        return "couldn't be read"
    stream = probed.first_stream("video")
    if stream is None or picture_extension(probed) is None:
        return "isn't a JPEG, PNG or WebP picture"
    if not stream.width or not stream.height:  # FFprobe reports 0 x 0 for a broken file
        return "couldn't be read"
    short_side = min(stream.width, stream.height)
    if short_side < PICTURE_MIN_SHORT_SIDE_PX:
        return (
            f"is too small ({short_side} px on its shorter side; "
            f"at least {PICTURE_MIN_SHORT_SIDE_PX} needed)"
        )
    return None


def expected_voice_seconds(character_count: int) -> float:
    return character_count / VOICE_TYPICAL_CHARACTERS_PER_SECOND


def voice_problem(duration_seconds: float | None, *, character_count: int) -> str | None:
    """What is wrong with the voice, or ``None`` when its length is plausible for the script."""
    if duration_seconds is None or duration_seconds <= 0:
        return "the audio couldn't be read"
    characters_per_second = character_count / duration_seconds
    if VOICE_MIN_CHARACTERS_PER_SECOND <= characters_per_second <= VOICE_MAX_CHARACTERS_PER_SECOND:
        return None
    expected = expected_voice_seconds(character_count)
    return f"the audio was {duration_seconds:.0f} s long, expected about {expected:.0f} s"


def video_problem(probed: ProbedMedia | None, *, expected_seconds: float) -> str | None:
    """What is wrong with the rendered video, or ``None`` when it is the length of the frames."""
    if probed is None or probed.duration_seconds is None:
        return "the video file couldn't be read"
    if probed.first_stream("video") is None:
        return "the video has no picture"
    if abs(probed.duration_seconds - expected_seconds) > VIDEO_LENGTH_TOLERANCE_SECONDS:
        return (
            f"the video was {probed.duration_seconds:.1f} s long, expected {expected_seconds:.1f} s"
        )
    return None
