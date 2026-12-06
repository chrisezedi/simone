"""Openverse: real CC photos for the video's frames (ADR 0036), searched anonymously.

Every search asks only for photographs under CC BY, CC0 or the Public Domain Mark (no BY-SA,
BY-ND or NC: owner decision), not marked mature, 20 at a time (the most allowed without a
key), and leaves out Flickr unless asked (Flickr uploaders set their own licences, which
Openverse can't vouch for: the likely route of an agency photo marked CC). Without a key
Openverse allows 100 requests a minute and 1,000 a day; a 429 means one of
those limits was reached, and the video fails plainly rather than waiting.

The same client downloads thumbnails and full photos, with a generic User-Agent (Openverse
asks automated clients for one) and a size limit.
"""

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass

import httpx2
from pydantic import BaseModel, ValidationError

from simone.llm.client import CallFailure, call_with_retry_rules, failure_for_status

logger = logging.getLogger(__name__)

SEARCH_URL = "https://api.openverse.org/v1/images/"
USER_AGENT = "simone-video-agent/0.1"
TIMEOUT_SECONDS = 30.0
RESULTS_PER_SEARCH = 20  # the most an anonymous search may ask for
ALLOWED_LICENCES = "by,cc0,pdm"
UNRELIABLE_LICENCE_SOURCE = "flickr"
MAX_DOWNLOAD_BYTES = 25_000_000


class _Lenient(BaseModel):
    model_config = {"extra": "ignore"}


class OpenversePhoto(_Lenient):
    """One search result, with what its credit and the candidate ranking need."""

    id: str
    title: str | None = None
    creator: str | None = None
    creator_url: str | None = None
    license: str = ""
    license_version: str | None = None
    license_url: str | None = None
    foreign_landing_url: str | None = None
    url: str | None = None  # the full photo
    thumbnail: str | None = None
    width: int | None = None
    height: int | None = None
    filetype: str | None = None
    source: str | None = None  # where Openverse found it, e.g. "flickr" or "wikimedia"


class _SearchResults(_Lenient):
    results: list[OpenversePhoto] = []


class OpenverseLimitReachedError(Exception):
    """Openverse answered 429: its per-minute or daily limit was reached."""


class OpenverseUnavailableError(Exception):
    """Openverse couldn't be reached, or kept failing, after the retries."""


@dataclass(frozen=True)
class DownloadedFile:
    data: bytes
    content_type: str | None


class OpenverseClient:
    """Searches Openverse and downloads pictures. Pass an ``httpx2.Client`` in tests."""

    def __init__(
        self,
        http_client: httpx2.Client | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._http = http_client or httpx2.Client(timeout=TIMEOUT_SECONDS)
        self._sleep = sleep

    def search_photos(self, phrase: str, *, allow_flickr: bool = False) -> list[OpenversePhoto]:
        """One search for ``phrase``, without Flickr unless ``allow_flickr``. Raises
        ``OpenverseLimitReachedError`` on a 429 and ``OpenverseUnavailableError`` when Openverse
        keeps failing."""
        params = {
            "q": phrase,
            "license": ALLOWED_LICENCES,
            "category": "photograph",
            "mature": "false",
            "page_size": str(RESULTS_PER_SEARCH),
        }
        if not allow_flickr:
            params["excluded_source"] = UNRELIABLE_LICENCE_SOURCE
        outcome = call_with_retry_rules(lambda: self._search_once(params), sleep=self._sleep)
        if isinstance(outcome, CallFailure):
            logger.error("Openverse search for %r failed: %s", phrase, outcome.detail)
            raise OpenverseUnavailableError(outcome.detail)
        return outcome

    def _search_once(self, params: dict[str, str]) -> list[OpenversePhoto] | CallFailure:
        try:
            response = self._http.get(SEARCH_URL, params=params, headers={"User-Agent": USER_AGENT})
        except httpx2.TransportError as error:
            return CallFailure(
                "http", f"transport error: {type(error).__name__}", None, "transient"
            )
        if response.status_code == 429:
            raise OpenverseLimitReachedError
        if response.status_code != 200:
            return failure_for_status(response.status_code, f"status {response.status_code}")
        try:
            return _SearchResults.model_validate_json(response.content).results
        except ValidationError:
            return CallFailure("provider_error", "unreadable search results", 200, "transient")

    def download(self, url: str) -> DownloadedFile | None:
        """Download a picture; ``None`` when it can't be fetched (the caller falls back)."""
        try:
            response = self._http.get(
                url, headers={"User-Agent": USER_AGENT}, follow_redirects=True
            )
        except httpx2.TransportError as error:
            logger.warning("couldn't download %s: %s", url, type(error).__name__)
            return None
        if response.status_code != 200:
            logger.warning("couldn't download %s: status %s", url, response.status_code)
            return None
        if len(response.content) > MAX_DOWNLOAD_BYTES:
            logger.warning("didn't use %s: %d bytes is too big", url, len(response.content))
            return None
        content_type = response.headers.get("content-type")
        return DownloadedFile(data=response.content, content_type=content_type)
