"""The picture that stands for a finished video on the board: its first picture card.

Card videos open on a picture card, always in the same place, so one crop works for them all; a
video that opens on a diagram gets a picture of part of it. The picture is made the first time it
is asked for and kept beside the video.
"""

import logging
import subprocess
from pathlib import Path

from agents.video.cards.card_page import CARD_HEIGHT_PX, CARD_LEFT, CARD_TOP, CARD_WIDTH_PX
from agents.video.video_working_folder import save_bytes_in_one_piece

logger = logging.getLogger(__name__)

# By now the first card has landed.
COVER_AT_SECONDS = 1
COVER_WIDTH_PX = 640
FFMPEG_TIME_LIMIT_SECONDS = 20


def load_or_make_cover_picture(video_path: Path) -> bytes | None:
    """The video's cover as a JPEG, made and saved on the first request; ``None`` when ffmpeg can't
    make one."""
    cover_path = video_path.with_name(f"{video_path.stem} cover.jpg")
    saved = _read_saved_cover(cover_path, video_path)
    if saved is not None:
        return saved
    cover = _cut_first_card(video_path)
    if cover is not None:
        _save_cover(cover_path, cover)
    return cover


def _read_saved_cover(cover_path: Path, video_path: Path) -> bytes | None:
    """The cover made earlier, unless the video is newer than it."""
    try:
        if cover_path.stat().st_mtime < video_path.stat().st_mtime:
            return None
        return cover_path.read_bytes() or None
    except OSError:
        return None


def _save_cover(cover_path: Path, cover: bytes) -> None:
    """Save the cover for next time. The board can show it even when it can't be saved."""
    try:
        save_bytes_in_one_piece(cover_path, cover)
    except OSError as error:
        logger.warning("couldn't keep a video's cover picture: %s", type(error).__name__)


def _cut_first_card(video_path: Path) -> bytes | None:
    """The first picture card, cut out of the video's 1080x1920 frame by ffmpeg."""
    crop_filter = (
        f"scale=1080:1920,crop={CARD_WIDTH_PX}:{CARD_HEIGHT_PX}:{CARD_LEFT}:{CARD_TOP},"
        f"scale={COVER_WIDTH_PX}:-2"
    )
    try:
        cover = subprocess.run(
            ["ffmpeg", "-v", "error", "-nostdin", "-ss", str(COVER_AT_SECONDS),
             "-i", str(video_path), "-vf", crop_filter, "-frames:v", "1",
             "-f", "image2pipe", "-c:v", "mjpeg", "-q:v", "4", "pipe:1"],
            check=True, capture_output=True, timeout=FFMPEG_TIME_LIMIT_SECONDS,
        ).stdout  # fmt: skip
    except (OSError, subprocess.SubprocessError) as error:
        logger.warning("couldn't make a video's cover picture: %s", type(error).__name__)
        return None
    return cover or None
