"""Make the copy of a finished video that is sent to Instagram.

Instagram loses uploads that take it longer than about 30 seconds to process (seen live,
2026-12-25), so a copy is made to fit a file size, whatever the video's length. The sharp copy is
tried once; longer videos mostly need the light one, which got through every time. A copy is only
for the upload; the owner's file is never changed.
"""

import logging
import subprocess
from dataclasses import dataclass
from pathlib import Path

from agents.video.media_checks import probe_media

logger = logging.getLogger(__name__)

HIGHEST_VIDEO_BITS_PER_SECOND = 2_000_000
# Kept free for the file's own index, and because ffmpeg only comes close to the rate it is given.
SHARE_OF_SIZE_KEPT_FREE = 0.05
COPY_FILE_NAME = "instagram.mp4"
COPY_TIME_LIMIT_SECONDS = 10 * 60
LONGEST_LOGGED_ERROR = 500


@dataclass(frozen=True)
class CopySize:
    """How light a copy is."""

    width: int
    most_bytes: int
    audio_bits_per_second: int
    # Below this the picture is too poor to post, so a very long video gets a bigger file instead.
    lowest_video_bits_per_second: int


SHARP_COPY = CopySize(720, 6_000_000, 128_000, 300_000)
LIGHT_COPY = CopySize(540, 3_300_000, 64_000, 160_000)
COPY_SIZES_IN_SENDING_ORDER = (SHARP_COPY, LIGHT_COPY, LIGHT_COPY)


def video_bits_per_second_for(duration_seconds: float, size: CopySize) -> int:
    """The bitrate for the picture, so that picture and sound together fit
    the copy's size, within the lowest and highest rates."""
    if duration_seconds <= 0:
        return HIGHEST_VIDEO_BITS_PER_SECOND
    bits_to_use = size.most_bytes * 8 * (1 - SHARE_OF_SIZE_KEPT_FREE)
    left_for_picture = int(bits_to_use / duration_seconds) - size.audio_bits_per_second
    return max(
        size.lowest_video_bits_per_second, min(left_for_picture, HIGHEST_VIDEO_BITS_PER_SECOND)
    )


def _copy_recipe(size: CopySize, video_bits_per_second: int) -> list[str]:
    """ffmpeg's settings. The picture keeps its own shape (H.264 needs an even height)."""
    return [
        "-vf", f"scale={size.width}:-2",
        "-c:v", "libx264", "-preset", "medium", "-tune", "fastdecode",
        "-b:v", str(video_bits_per_second), "-maxrate", str(video_bits_per_second),
        "-bufsize", str(2 * video_bits_per_second),
        "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", str(size.audio_bits_per_second), "-ar", "48000",
        "-use_editlist", "0", "-movflags", "+faststart",
    ]  # fmt: skip


def make_instagram_copy(video_path: Path, folder: Path, size: CopySize) -> Path | None:
    """Write the copy into ``folder``, which the caller removes, over any earlier copy there.
    ``None`` when it couldn't be made; the log says why."""
    probed = probe_media(video_path)
    if probed is None or probed.duration_seconds is None:
        logger.warning("ffprobe couldn't tell how long %s is, so no copy was made", video_path)
        return None
    copy_path = folder / COPY_FILE_NAME
    command = [
        "ffmpeg", "-v", "error", "-nostdin", "-y", "-i", str(video_path),
        *_copy_recipe(size, video_bits_per_second_for(probed.duration_seconds, size)),
        str(copy_path),
    ]  # fmt: skip
    return copy_path if _run_ffmpeg(command) and _has_content(copy_path) else None


def _run_ffmpeg(command: list[str]) -> bool:
    try:
        finished = subprocess.run(
            command,
            capture_output=True,
            text=True,
            errors="replace",
            stdin=subprocess.DEVNULL,
            timeout=COPY_TIME_LIMIT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        logger.exception("ffmpeg couldn't make the Instagram copy")
        return False
    if finished.returncode != 0:
        logger.warning(
            "ffmpeg couldn't make the Instagram copy: %s", finished.stderr[-LONGEST_LOGGED_ERROR:]
        )
    return finished.returncode == 0


def _has_content(path: Path) -> bool:
    try:
        return path.stat().st_size > 0
    except OSError:
        return False
