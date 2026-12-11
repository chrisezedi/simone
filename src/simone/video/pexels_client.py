"""Pexels (https://www.pexels.com/api/documentation/): free real video clips for editorial-stack
cards. The owner's free key (``PEXELS_API_KEY``) goes in a plain ``Authorization`` header, only
on searches; the video files are downloaded from Pexels' file links without it.

- ``search_videos`` finds wide videos for a few words (``/v1/videos/search``,
  orientation landscape), each with the MP4 file the card plays: the one closest to 1280 px
  wide, so a clip stays a few megabytes.
- ``download_video`` fetches that file.

Rules from the docs and licence (read 2026-12-10): 200 requests an hour and 20,000 a month;
show a prominent link to Pexels and credit the creator when possible (the credits do both);
videos may be edited and used in published videos; identifiable people may not be shown in a
bad light, and no endorsement by people or brands in a video may be implied.

Both calls raise ``PexelsUnavailableError`` when Pexels doesn't answer usefully (refused key,
rate limit, outage): the caller skips real clips for the run, it never fails the video.
"""

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass

import httpx2
from pydantic import BaseModel, ValidationError

from simone.llm.client import (
    CallFailure,
    call_with_retry_rules,
    failure_for_status,
    retry_after_seconds,
)

__all__ = [
    "PEXELS_LICENCE_URL",
    "PexelsClient",
    "PexelsUnavailableError",
    "PexelsVideo",
    "best_card_file",
]

logger = logging.getLogger(__name__)

SEARCH_URL = "https://api.pexels.com/v1/videos/search"
PEXELS_LICENCE_URL = "https://www.pexels.com/license/"
TIMEOUT_SECONDS = 60.0
RESULTS_PER_SEARCH = 15
CARD_FILE_WIDTH_PX = 1280  # the card is 920 px wide; the push-in needs a little more
MOST_FILE_WIDTH_PX = 1920
MOST_DOWNLOAD_BYTES = 60_000_000


class PexelsUnavailableError(Exception):
    """Pexels didn't answer usefully; ``detail`` never holds the key."""

    def __init__(self, detail: str) -> None:
        super().__init__(f"Pexels unavailable: {detail}")
        self.detail = detail


@dataclass(frozen=True)
class PexelsVideo:
    """One search result, with what the pick, the card and the credits need."""

    video_id: int
    page_url: str  # e.g. "https://www.pexels.com/video/a-cat-sleeping-on-a-sofa-123/"
    creator: str
    creator_url: str | None
    seconds: float
    width: int
    height: int
    thumbnail_url: str  # a still of the video, for the pick
    file_url: str  # the MP4 the card plays

    @property
    def description(self) -> str:
        """What the page address says the video shows: "a cat sleeping on a sofa"."""
        slug = self.page_url.rstrip("/").rsplit("/", 1)[-1]
        words = slug.split("-")
        if words and words[-1].isdigit():
            words = words[:-1]
        return " ".join(words)


# --- the answer, read leniently -------------------------------------------------------------


class _Lenient(BaseModel):
    model_config = {"extra": "ignore"}


class _User(_Lenient):
    name: str = ""
    url: str | None = None


class _VideoFile(_Lenient):
    file_type: str | None = None
    width: int | None = None
    height: int | None = None
    link: str = ""


class _Video(_Lenient):
    id: int
    url: str = ""
    image: str = ""
    duration: float = 0.0
    width: int = 0
    height: int = 0
    user: _User = _User()
    video_files: list[_VideoFile] = []


class _SearchAnswer(_Lenient):
    videos: list[_Video] = []


def best_card_file(files: list[_VideoFile]) -> _VideoFile | None:
    """The MP4 closest to 1280 px wide and no wider than 1920 (a stream playlist has no
    width and is never chosen)."""
    fitting = [
        file
        for file in files
        if file.file_type == "video/mp4"
        and file.link
        and file.width
        and file.width <= MOST_FILE_WIDTH_PX
    ]
    if not fitting:
        return None
    return min(fitting, key=lambda file: abs((file.width or 0) - CARD_FILE_WIDTH_PX))


def _as_pexels_video(video: _Video) -> PexelsVideo | None:
    file = best_card_file(video.video_files)
    if file is None or not video.url or not video.image:
        return None
    return PexelsVideo(
        video_id=video.id,
        page_url=video.url,
        creator=" ".join(video.user.name.split()) or "a Pexels creator",
        creator_url=video.user.url,
        seconds=video.duration,
        width=video.width,
        height=video.height,
        thumbnail_url=video.image,
        file_url=file.link,
    )


# --- the client -----------------------------------------------------------------------------


class PexelsClient:
    """Searches and downloads Pexels videos. Pass an ``httpx2.Client`` in tests."""

    def __init__(
        self,
        api_key: str,
        http_client: httpx2.Client | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._api_key = api_key
        self._http = http_client or httpx2.Client(timeout=TIMEOUT_SECONDS)
        self._sleep = sleep

    def search_videos(self, words: str) -> list[PexelsVideo]:
        """Wide videos for ``words``, in Pexels' order; those without a fitting MP4 are left
        out. Raises ``PexelsUnavailableError``."""
        outcome = call_with_retry_rules(lambda: self._search_once(words), sleep=self._sleep)
        if isinstance(outcome, CallFailure):
            raise PexelsUnavailableError(outcome.detail)
        return outcome

    def _search_once(self, words: str) -> list[PexelsVideo] | CallFailure:
        params = {
            "query": words,
            "orientation": "landscape",
            "per_page": str(RESULTS_PER_SEARCH),
        }
        try:
            response = self._http.get(
                SEARCH_URL,
                params=params,
                headers={"Authorization": self._api_key},
                follow_redirects=False,  # the key never goes to another host
            )
        except httpx2.TimeoutException:
            return CallFailure("timeout", "search timed out", None, "transient")
        except httpx2.TransportError as error:
            return CallFailure(
                "http", f"transport error: {type(error).__name__}", None, "transient"
            )
        if response.status_code != 200:
            return failure_for_status(
                response.status_code,
                f"search status {response.status_code}",
                delay=retry_after_seconds(response.headers),
            )
        try:
            answer = _SearchAnswer.model_validate_json(response.content)
        except ValidationError:
            return CallFailure("provider_error", "unreadable search answer", 200, "never")
        found = [_as_pexels_video(video) for video in answer.videos]
        return [video for video in found if video is not None]

    def download_video(self, url: str) -> bytes:
        """The file at ``url`` (a ``PexelsVideo``'s ``file_url`` or ``thumbnail_url``), fetched
        without the key. Raises ``PexelsUnavailableError``."""
        outcome = call_with_retry_rules(lambda: self._download_once(url), sleep=self._sleep)
        if isinstance(outcome, CallFailure):
            raise PexelsUnavailableError(outcome.detail)
        return outcome

    def _download_once(self, url: str) -> bytes | CallFailure:
        try:
            response = self._http.get(url, follow_redirects=True)
        except httpx2.TimeoutException:
            return CallFailure("timeout", "download timed out", None, "transient")
        except httpx2.TransportError as error:
            return CallFailure(
                "http", f"transport error: {type(error).__name__}", None, "transient"
            )
        if response.status_code != 200:
            return failure_for_status(
                response.status_code,
                f"download status {response.status_code}",
                delay=retry_after_seconds(response.headers),
            )
        if not response.content or len(response.content) > MOST_DOWNLOAD_BYTES:
            return CallFailure("empty", "empty or too big", 200, "never")
        return response.content
