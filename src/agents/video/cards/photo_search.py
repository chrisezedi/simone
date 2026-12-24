"""Where a card's photos are searched for: Exa first, then Commons' own search.

Commons' search matches words, so "human fossils" finds monkey skulls and maps, and it often
answers "too busy". Exa understands what is meant. It is asked only for pages on Wikimedia
Commons, so every photo it finds still has a licence the code checks itself, and the photo and its
details come from Commons as before (neither uses Commons' busy search).

Commons' own search is the backup: when Exa doesn't answer, or finds no photo a card may show.
"""

import logging
from typing import Protocol
from urllib.parse import unquote, urlsplit

import requests
from exa_py import Exa, ExaTimeoutError

from agents.video.cards.photo_picking import fits_an_editorial_card
from agents.video.wikimedia_client import (
    GENERIC_PHOTO_RESULTS,
    CommonsFile,
    DownloadedFile,
    WikimediaClient,
    WikimediaUnavailableError,
)
from core.costs import add_cost

__all__ = [
    "EXA_PHOTO_SEARCH_USD",
    "ExaFirstPhotoLibrary",
    "ExaPhotoPages",
    "PhotoPages",
    "PhotoPagesUnavailableError",
    "commons_file_title",
]

logger = logging.getLogger(__name__)

COMMONS_HOST = "commons.wikimedia.org"
FILE_PAGE_PATH = "/wiki/File:"
# 25 results cost $0.022 (live-checked 2026-12-17); about 16 of them are photo pages.
EXA_RESULTS = 25
EXA_PHOTO_SEARCH_USD = 0.025  # the most one search should cost, for the video's cost limit
EXA_TIMEOUT_SECONDS = 20.0


class PhotoPagesUnavailableError(Exception):
    """Exa didn't answer usefully. Never holds the API key."""


class PhotoPages(Protocol):
    """Finds pages about a photo's subject (tests pass a fake)."""

    def addresses_for(self, search_words: str) -> list[str]: ...


class CommonsPhotos(Protocol):
    """The ``WikimediaClient`` calls used here (tests pass a fake)."""

    def file_details(self, file_names: list[str]) -> list[CommonsFile]: ...
    def photos_of(
        self, search_words: str, limit: int = GENERIC_PHOTO_RESULTS
    ) -> list[CommonsFile]: ...
    def download_photo(self, url: str) -> DownloadedFile | None: ...


class ExaPhotoPages:
    """Exa's search, kept to Wikimedia Commons. Its cost goes on the current run's meter."""

    def __init__(self, api_key: str) -> None:
        self._client = Exa(api_key=api_key, timeout=EXA_TIMEOUT_SECONDS)

    def addresses_for(self, search_words: str) -> list[str]:
        """The pages found, the closest first. Raises ``PhotoPagesUnavailableError``."""
        try:
            response = self._client.search(
                f"photo of {search_words}",
                type="auto",
                num_results=EXA_RESULTS,
                include_domains=[COMMONS_HOST],
                contents=False,  # only the addresses are needed; the text would cost more
                timeout=EXA_TIMEOUT_SECONDS,
            )
        except (ExaTimeoutError, requests.exceptions.RequestException, ValueError) as error:
            # Only the kind of error: its text could hold the request.
            raise PhotoPagesUnavailableError(type(error).__name__) from None
        cost = response.cost_dollars
        add_cost("exa", cost.total if cost is not None else EXA_PHOTO_SEARCH_USD)
        return [result.url for result in response.results]


class ExaFirstPhotoLibrary:
    """The photos a card may choose from (``CardPhotoLibrary``): found by Exa, else by Commons'
    own search; details and downloads always come from Commons."""

    def __init__(self, commons: CommonsPhotos | WikimediaClient, pages: PhotoPages) -> None:
        self._commons = commons
        self._pages = pages

    def photos_of(self, search_words: str, limit: int = GENERIC_PHOTO_RESULTS) -> list[CommonsFile]:
        """The photos found, the closest first. When Exa answered but found nothing that fits, a
        busy Commons search counts as finding nothing too, so the card moves on. Raises
        ``WikimediaUnavailableError`` when neither search answered, or Commons didn't give the
        photos' details."""
        exa_answered = True
        try:
            addresses = self._pages.addresses_for(search_words)
        except PhotoPagesUnavailableError as error:
            logger.warning("Exa didn't answer (%s); using Commons' own search", error)
            addresses = []
            exa_answered = False
        titles = [title for title in map(commons_file_title, addresses) if title is not None]
        found = self._commons.file_details(list(dict.fromkeys(titles))[:limit]) if titles else []
        if any(fits_an_editorial_card(file) for file in found):
            return found
        try:
            return self._commons.photos_of(search_words, limit)
        except WikimediaUnavailableError:
            if not exa_answered:
                raise
            logger.warning("Commons was too busy to be the backup search; nothing found")
            return []

    def download_photo(self, url: str) -> DownloadedFile | None:
        return self._commons.download_photo(url)


def commons_file_title(address: str) -> str | None:
    """The title a Commons photo page is about ("File:Mrs Ples.jpg"), or ``None`` when the
    address is another kind of page."""
    parts = urlsplit(address)
    if parts.hostname != COMMONS_HOST or not parts.path.startswith(FILE_PAGE_PATH):
        return None
    return unquote(parts.path.removeprefix("/wiki/")).replace("_", " ")
