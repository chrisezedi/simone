"""The full HD file Instagram downloads.

Instagram stops a download after about two minutes: a 147 MB video never arrived, while 44 MB and
58 MB did (seen live, 2026-12-25). So a big video gets a lighter copy that looks the same: the same
width and height, and a bitrate high enough that no difference can be seen. There is no smaller or
softer copy: the owner wants full HD or no post at all. The finished video itself is never changed.
"""

import logging
import subprocess
from pathlib import Path

logger = logging.getLogger(__name__)

MOST_BYTES_SENT_AS_IT_IS = 60_000_000
COPY_FILE_NAME = "instagram-full-hd.mp4"
COPY_TIME_LIMIT_SECONDS = 10 * 60
LONGEST_LOGGED_ERROR = 500
COPY_RECIPE = (
    "-c:v", "libx264", "-preset", "medium",
    "-b:v", "3500k", "-maxrate", "5000k", "-bufsize", "7000k",
    "-pix_fmt", "yuv420p",
    "-c:a", "aac", "-b:a", "128k", "-ar", "48000",
    "-movflags", "+faststart",
)  # fmt: skip


def full_hd_file_for_instagram(video_path: Path, folder: Path) -> Path | None:
    """The finished video itself, or for a big one a lighter copy in ``folder``, which the caller
    removes. ``None`` when there is no usable file; the log says why."""
    try:
        file_size = video_path.stat().st_size
    except OSError:
        logger.warning("the video file couldn't be read")
        return None
    if file_size <= MOST_BYTES_SENT_AS_IT_IS:
        return video_path
    copy_path = folder / COPY_FILE_NAME
    command = [
        "ffmpeg", "-v", "error", "-nostdin", "-y", "-i", str(video_path),
        *COPY_RECIPE, str(copy_path),
    ]  # fmt: skip
    return copy_path if _run_ffmpeg(command) else None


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
        logger.exception("ffmpeg couldn't make the full HD copy")
        return False
    if finished.returncode != 0:
        logger.warning(
            "ffmpeg couldn't make the full HD copy: %s", finished.stderr[-LONGEST_LOGGED_ERROR:]
        )
    return finished.returncode == 0
