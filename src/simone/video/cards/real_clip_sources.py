"""Where real video clips for cards come from, behind one interface (``RealClipSource``):
Wikimedia Commons first (free, no key, and the only one likely to have a specific real place),
then Pexels when ``PEXELS_API_KEY`` is set (paused for new keys since 2026).

Each source searches for clips, makes a preview for Opus's pick, and saves a picked clip as the
silent H.264 MP4 the card plays. A source that doesn't answer raises
``RealClipSourceUnavailableError``: the picture step stops using it for the run.

Commons' rules are the photos' (an allowed licence, no restriction, not satire, not old for a
modern line), and a clip must have a version 720p to 1080p wide; it is converted from WebM to
MP4, at most ``MOST_CLIP_SECONDS`` long. Its preview is a strip of three stills (near the start,
the middle and the end, made by Commons), so the pick can see a shaky or changing shot.
"""

import logging
import subprocess
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from simone.video.named_thing_photos import CommonsCandidate, commons_photo_credit
from simone.video.pexels_client import (
    PEXELS_LICENCE_URL,
    PexelsClient,
    PexelsUnavailableError,
)
from simone.video.photo_credit import PhotoCredit
from simone.video.wikimedia_client import (
    CommonsVideo,
    DownloadedFile,
    WikimediaUnavailableError,
    commons_video_problem,
)

__all__ = [
    "MOST_CLIP_SECONDS",
    "CommonsClipSource",
    "CommonsVideoLibrary",
    "PexelsClipSource",
    "RealClip",
    "RealClipSource",
    "RealClipSourceUnavailableError",
]

logger = logging.getLogger(__name__)

MOST_CLIP_SECONDS = 20.0  # a card is rarely longer; the rest isn't kept
FFMPEG_TIME_LIMIT_SECONDS = 180
PREVIEW_WIDTH_PX = 1200  # what the pick sees of one candidate
STRIP_SHARES = (0.15, 0.5, 0.85)  # where the preview's three stills are, as parts of the clip


class RealClipSourceUnavailableError(Exception):
    """A source didn't answer usefully; ``detail`` is for the log."""

    def __init__(self, detail: str) -> None:
        super().__init__(detail)
        self.detail = detail


@dataclass(frozen=True)
class RealClip:
    """A clip a source found: what it is, how long, and its credit. ``key`` tells one clip from
    another, so no clip plays on two cards."""

    key: str
    description: str  # what the source says it shows, for the pick
    seconds: float
    width: int
    height: int
    credit: PhotoCredit


class RealClipSource(Protocol):
    """One source of real clips (tests pass a fake)."""

    def search_clips(self, words: str) -> list[RealClip]: ...
    def preview(self, clip: RealClip) -> bytes | None: ...
    def save_mp4(self, clip: RealClip, path: Path) -> bool: ...


# --- Wikimedia Commons ------------------------------------------------------------------------


class CommonsVideoLibrary(Protocol):
    """The ``WikimediaClient`` calls the Commons source uses (tests pass a fake). Each raises
    ``WikimediaUnavailableError`` when Commons stays busy."""

    def videos_of(self, search_words: str) -> list[CommonsVideo]: ...
    def download_photo(self, url: str) -> DownloadedFile | None: ...
    def download_video(self, url: str) -> bytes | None: ...


class CommonsClipSource:
    """Commons videos, under the photos' licence rules."""

    def __init__(
        self,
        commons: CommonsVideoLibrary,
        to_mp4: Callable[[bytes, Path], bool] | None = None,
        join_stills: Callable[[list[bytes]], bytes | None] | None = None,
    ) -> None:
        self._commons = commons
        self._to_mp4 = to_mp4 or convert_to_card_mp4
        self._join_stills = join_stills or join_stills_side_by_side
        self._videos: dict[str, CommonsVideo] = {}

    def search_clips(self, words: str) -> list[RealClip]:
        try:
            videos = self._commons.videos_of(words)
        except WikimediaUnavailableError as error:
            raise RealClipSourceUnavailableError(f"Commons: {error}") from None
        clips: list[RealClip] = []
        for video in videos:
            problem = commons_video_problem(video.file, "modern")
            if problem is not None:
                logger.info("skipped %s: %s", video.file.title, problem)
                continue
            self._videos[video.file.title] = video
            title = video.file.title.removeprefix("File:").rsplit(".", 1)[0]
            said = (title, video.file.description)
            description = " — ".join(part for part in said if part)[:300]
            clips.append(
                RealClip(
                    key=video.file.title,
                    description=description,
                    seconds=video.seconds,
                    width=video.file.width,
                    height=video.file.height,
                    credit=commons_photo_credit(CommonsCandidate(video.file, qid=None)),
                )
            )
        return clips

    def preview(self, clip: RealClip) -> bytes | None:
        video = self._videos.get(clip.key)
        if video is None:
            return None
        stills: list[bytes] = []
        for share in STRIP_SHARES:
            try:
                downloaded = self._commons.download_photo(video.still_at(video.seconds * share))
            except WikimediaUnavailableError as error:
                raise RealClipSourceUnavailableError(f"Commons: {error}") from None
            if downloaded is None:
                return None
            stills.append(downloaded.data)
        return self._join_stills(stills)

    def save_mp4(self, clip: RealClip, path: Path) -> bool:
        video = self._videos.get(clip.key)
        if video is None:
            return False
        try:
            data = self._commons.download_video(video.download_url)
        except WikimediaUnavailableError as error:
            raise RealClipSourceUnavailableError(f"Commons: {error}") from None
        return data is not None and self._to_mp4(data, path)


# --- Pexels -----------------------------------------------------------------------------------


class PexelsClipSource:
    """Pexels videos (already MP4)."""

    def __init__(self, pexels: PexelsClient) -> None:
        self._pexels = pexels
        self._files: dict[str, str] = {}
        self._stills: dict[str, str] = {}

    def search_clips(self, words: str) -> list[RealClip]:
        try:
            videos = self._pexels.search_videos(words)
        except PexelsUnavailableError as error:
            raise RealClipSourceUnavailableError(f"Pexels: {error.detail}") from None
        clips: list[RealClip] = []
        for video in videos:
            key = f"pexels:{video.video_id}"
            self._files[key] = video.file_url
            self._stills[key] = video.thumbnail_url
            clips.append(
                RealClip(
                    key=key,
                    description=video.description,
                    seconds=video.seconds,
                    width=video.width,
                    height=video.height,
                    credit=PhotoCredit(
                        title=video.description or None,
                        creator=video.creator,
                        creator_url=video.creator_url,
                        license="Pexels License",
                        license_version=None,
                        license_url=PEXELS_LICENCE_URL,
                        source_page=video.page_url,
                        source="pexels",
                    ),
                )
            )
        return clips

    def preview(self, clip: RealClip) -> bytes | None:
        url = self._stills.get(clip.key)
        return shrink_preview(self._download(url)) if url else None

    def save_mp4(self, clip: RealClip, path: Path) -> bool:
        url = self._files.get(clip.key)
        data = self._download(url) if url else None
        if data is None:
            return False
        return convert_to_card_mp4(data, path)

    def _download(self, url: str) -> bytes:
        try:
            return self._pexels.download_video(url)
        except PexelsUnavailableError as error:
            raise RealClipSourceUnavailableError(f"Pexels: {error.detail}") from None


# --- ffmpeg -----------------------------------------------------------------------------------


def convert_to_card_mp4(data: bytes, path: Path) -> bool:
    """The video as the card plays it: H.264 MP4, no sound, at most 1920 px wide and
    ``MOST_CLIP_SECONDS`` long. ``False`` when ffmpeg can't read it."""
    with tempfile.TemporaryDirectory() as folder:
        source = Path(folder) / "source"
        source.write_bytes(data)
        converted = Path(folder) / "clip.mp4"
        try:
            subprocess.run(
                ["ffmpeg", "-v", "error", "-y", "-i", str(source), "-t", f"{MOST_CLIP_SECONDS:g}",
                 "-an", "-vf", "scale='min(1920,iw)':-2,fps=30", "-c:v", "libx264",
                 "-preset", "veryfast", "-crf", "21", "-pix_fmt", "yuv420p",
                 "-movflags", "+faststart", str(converted)],
                check=True, capture_output=True, timeout=FFMPEG_TIME_LIMIT_SECONDS,
            )  # fmt: skip
        except (OSError, subprocess.SubprocessError) as error:
            logger.warning("couldn't convert a clip: %s", type(error).__name__)
            return False
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(converted.read_bytes())
    return True


def shrink_preview(picture: bytes) -> bytes | None:
    """A picture as a JPEG at most ``PREVIEW_WIDTH_PX`` wide, for the pick."""
    try:
        shrunk = subprocess.run(
            ["ffmpeg", "-v", "error", "-i", "pipe:0", "-vf",
             f"scale='min({PREVIEW_WIDTH_PX},iw)':-2", "-frames:v", "1",
             "-f", "image2pipe", "-c:v", "mjpeg", "-q:v", "3", "pipe:1"],
            input=picture, check=True, capture_output=True, timeout=FFMPEG_TIME_LIMIT_SECONDS,
        ).stdout  # fmt: skip
    except (OSError, subprocess.SubprocessError) as error:
        logger.warning("couldn't shrink a preview: %s", type(error).__name__)
        return None
    return shrunk or None


def join_stills_side_by_side(stills: list[bytes]) -> bytes | None:
    """The stills as one JPEG strip, left to right (each scaled to the same height)."""
    with tempfile.TemporaryDirectory() as folder:
        inputs: list[str] = []
        for number, still in enumerate(stills):
            still_path = Path(folder) / f"still-{number}.jpg"
            still_path.write_bytes(still)
            inputs += ["-i", str(still_path)]
        scaled = "".join(f"[{n}:v]scale=-2:220[s{n}];" for n in range(len(stills)))
        joined = "".join(f"[s{n}]" for n in range(len(stills)))
        try:
            strip = subprocess.run(
                ["ffmpeg", "-v", "error", *inputs, "-filter_complex",
                 f"{scaled}{joined}hstack=inputs={len(stills)}", "-frames:v", "1",
                 "-f", "image2pipe", "-c:v", "mjpeg", "-q:v", "3", "pipe:1"],
                check=True, capture_output=True, timeout=FFMPEG_TIME_LIMIT_SECONDS,
            ).stdout  # fmt: skip
        except (OSError, subprocess.SubprocessError) as error:
            logger.warning("couldn't join stills: %s", type(error).__name__)
            return None
    return strip or None
