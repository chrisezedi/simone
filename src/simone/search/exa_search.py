"""ExaSearch: every Exa call goes through here (spec "Call wrappers and retries", Exa row).

One ``Exa.search`` with ``type`` "auto", 5 results and ``contents={"text": {"max_characters":
20000}}`` (omitting ``contents`` silently caps text at 10,000 characters). exa-py has no retry and
raises a plain ``ValueError("Request failed with status code <n>: <body>")`` for every HTTP error,
so the status is parsed from that message. The SDK exposes no response headers on errors, so a
``Retry-After`` header cannot be honoured: 429 uses the same backoff as the other retries.

Retry table (3 attempts in total, backoff 1 s then 4 s):
    429, 500, 503, 504, timeouts (``ExaTimeoutError``), connection errors -> retried
    400, 401, 402, 403, any other failure                                  -> never retried
"""

import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime
from typing import Literal, Protocol

import requests
from exa_py import Exa, ExaTimeoutError

from simone.db.briefs_repo import Pins

__all__ = [
    "ExaSdkTransport",
    "ExaSearch",
    "ExaTransport",
    "RawResult",
    "RawSearchResponse",
    "SearchError",
    "SearchHit",
    "SearchResponse",
]

TIMEOUT_SECONDS = 30.0
MAX_ATTEMPTS = 3
BACKOFF_SECONDS = (1.0, 4.0)
RETRYABLE_STATUSES = frozenset({429, 500, 503, 504})
DETAIL_LIMIT = 500
_STATUS_PATTERN = re.compile(r"status code (\d{3})")

SearchErrorKind = Literal["http", "timeout", "credits", "auth", "bad_request"]


class SearchError(Exception):
    """A failed Exa call after the wrapper's retries. Never contains the API key."""

    def __init__(self, kind: SearchErrorKind, detail: str, status: int | None = None) -> None:
        self.kind = kind
        self.status = status
        self.detail = detail
        super().__init__(self.error_detail())

    def error_detail(self) -> str:
        """The ``briefs.error_detail`` string: ``exa: <kind> (<status>)``."""
        status = "no status" if self.status is None else str(self.status)
        return f"exa: {self.kind} ({status})"


@dataclass(frozen=True)
class SearchHit:
    """One result. Everything Exa sends can be missing, so every external field is nullable."""

    url: str
    title: str | None
    author: str | None
    published_date: date | None
    text: str | None
    rank: int  # 1-based position in Exa's response (results arrive in relevance order)


@dataclass(frozen=True)
class SearchResponse:
    hits: list[SearchHit]
    cost_dollars: float | None  # cost_dollars.total


@dataclass(frozen=True)
class RawResult:
    """A result as the SDK returned it (dates are still strings)."""

    url: str
    title: str | None
    author: str | None
    published_date: str | None
    text: str | None


@dataclass(frozen=True)
class RawSearchResponse:
    results: list[RawResult]
    cost_total: float | None


class ExaTransport(Protocol):
    """The seam over ``Exa.search``. Raises the SDK's exceptions unchanged."""

    def search(
        self,
        query: str,
        *,
        search_type: str,
        num_results: int,
        max_characters: int,
        start_published_date: str | None,
        timeout: float,
    ) -> RawSearchResponse: ...


class ExaSdkTransport:
    """Typed adapter over the real exa-py client (the SDK's own typing has gaps)."""

    def __init__(self, api_key: str) -> None:
        self._client = Exa(api_key=api_key, timeout=TIMEOUT_SECONDS)

    def search(
        self,
        query: str,
        *,
        search_type: str,
        num_results: int,
        max_characters: int,
        start_published_date: str | None,
        timeout: float,
    ) -> RawSearchResponse:
        response = self._client.search(
            query,
            type=search_type,
            num_results=num_results,
            contents={"text": {"max_characters": max_characters}},
            start_published_date=start_published_date,
            timeout=timeout,
        )
        cost = response.cost_dollars
        return RawSearchResponse(
            results=[
                RawResult(
                    url=item.url,
                    title=item.title,
                    author=item.author,
                    published_date=item.published_date,
                    text=item.text,
                )
                for item in response.results
            ],
            cost_total=cost.total if cost is not None else None,
        )


def _pin_str(pins: Pins, name: str) -> str:
    value = pins.exa.get(name)
    if not isinstance(value, str):
        raise ValueError(f"pins.exa.{name} must be a string")
    return value


def _pin_int(pins: Pins, name: str) -> int:
    value = pins.exa.get(name)
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"pins.exa.{name} must be an integer")
    return value


def _parse_date(raw: str | None) -> date | None:
    if raw is None:
        return None
    try:
        return datetime.fromisoformat(raw).date()
    except ValueError:
        pass
    try:
        return date.fromisoformat(raw[:10])
    except ValueError:
        return None


def _status_of(error: ValueError) -> int | None:
    match = _STATUS_PATTERN.search(str(error))
    return int(match.group(1)) if match else None


def _classify(status: int | None, detail: str) -> SearchError:
    kinds: dict[int, SearchErrorKind] = {
        400: "bad_request",
        401: "auth",
        402: "credits",
        403: "auth",
    }
    kind = "http" if status is None else kinds.get(status, "http")
    return SearchError(kind, detail, status)


class ExaSearch:
    """Search with the spec's retry behaviour. Pinned settings come from ``pins.exa``."""

    def __init__(
        self,
        api_key: str,
        pins: Pins,
        *,
        transport: ExaTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._api_key = api_key
        self._search_type = _pin_str(pins, "type")
        self._num_results = _pin_int(pins, "num_results")
        self._max_characters = _pin_int(pins, "max_characters")
        self._transport: ExaTransport = transport or ExaSdkTransport(api_key)
        self._sleep = sleep

    def search(self, query: str, *, published_after: datetime | None = None) -> SearchResponse:
        start = published_after.isoformat() if published_after is not None else None
        attempt = 0
        while True:
            attempt += 1
            try:
                raw = self._transport.search(
                    query,
                    search_type=self._search_type,
                    num_results=self._num_results,
                    max_characters=self._max_characters,
                    start_published_date=start,
                    timeout=TIMEOUT_SECONDS,
                )
            except ExaTimeoutError:
                failure = SearchError("timeout", "request timed out")
                retryable = True
            except requests.exceptions.ConnectionError as exc:
                failure = SearchError("http", self._scrub(f"connection error: {exc}"))
                retryable = True
            except ValueError as exc:
                status = _status_of(exc)
                failure = _classify(status, self._scrub(str(exc)))
                retryable = status in RETRYABLE_STATUSES
            else:
                return self._map(raw)
            if retryable and attempt < MAX_ATTEMPTS:
                self._sleep(BACKOFF_SECONDS[attempt - 1])
                continue
            raise failure

    def _map(self, raw: RawSearchResponse) -> SearchResponse:
        hits = [
            SearchHit(
                url=item.url,
                title=item.title,
                author=item.author,
                published_date=_parse_date(item.published_date),
                text=item.text,
                rank=rank,
            )
            for rank, item in enumerate(raw.results, start=1)
        ]
        return SearchResponse(hits=hits, cost_dollars=raw.cost_total)

    def _scrub(self, text: str) -> str:
        return text.replace(self._api_key, "[redacted]")[:DETAIL_LIMIT]
