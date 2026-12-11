"""ExaSearch unit tests. No network: a fake transport stands in for the exa-py SDK call."""

from dataclasses import dataclass, field
from datetime import date, datetime

import pytest
from exa_py import ExaTimeoutError

from agents.research.search.exa_search import (
    ExaSearch,
    RawResult,
    RawSearchResponse,
    SearchError,
    SearchHit,
)
from core.config import PINS

API_KEY = "exa-test-SECRET-456"


@dataclass
class Call:
    query: str
    search_type: str
    num_results: int
    max_characters: int
    start_published_date: str | None
    timeout: float


Outcome = RawSearchResponse | Exception


@dataclass
class FakeTransport:
    outcomes: list[Outcome]
    calls: list[Call] = field(default_factory=list)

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
        self.calls.append(
            Call(query, search_type, num_results, max_characters, start_published_date, timeout)
        )
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


def sdk_error(status: int, body: str = "boom") -> ValueError:
    return ValueError(f"Request failed with status code {status}: {body}")


def good(cost: float | None = 0.007) -> RawSearchResponse:
    return RawSearchResponse(
        results=[
            RawResult(
                url="https://a.example/1",
                title="One",
                author="Ann",
                published_date="2024-05-01T00:00:00.000Z",
                text="text one",
            ),
            RawResult(
                url="https://b.example/2", title=None, author=None, published_date=None, text=None
            ),
        ],
        cost_total=cost,
    )


def make(outcomes: list[Outcome]) -> tuple[ExaSearch, FakeTransport, list[float]]:
    transport = FakeTransport(outcomes)
    sleeps: list[float] = []
    return ExaSearch(API_KEY, PINS, transport=transport, sleep=sleeps.append), transport, sleeps


def test_request_uses_pinned_settings_and_explicit_timeout() -> None:
    search, transport, _ = make([good()])
    search.search("why we procrastinate")
    assert transport.calls == [Call("why we procrastinate", "auto", 5, 20000, None, 30.0)]


def test_published_after_maps_to_start_published_date() -> None:
    search, transport, _ = make([good()])
    search.search("q", published_after=datetime(2026, 1, 2, 3, 4, 5))
    assert transport.calls[0].start_published_date == "2026-01-02T03:04:05"


def test_maps_results_and_cost_with_nullable_fields() -> None:
    search, _, _ = make([good()])
    response = search.search("q")
    assert response.cost_dollars == 0.007
    assert response.hits == [
        SearchHit(
            url="https://a.example/1",
            title="One",
            author="Ann",
            published_date=date(2024, 5, 1),
            text="text one",
            rank=1,
        ),
        SearchHit(
            url="https://b.example/2",
            title=None,
            author=None,
            published_date=None,
            text=None,
            rank=2,
        ),
    ]


def test_missing_cost_is_none() -> None:
    search, _, _ = make([good(cost=None)])
    assert search.search("q").cost_dollars is None


def test_unparseable_date_is_none() -> None:
    raw = RawSearchResponse(
        results=[
            RawResult(
                url="https://a.example", title="t", author=None, published_date="garbage", text="x"
            )
        ],
        cost_total=None,
    )
    search, _, _ = make([raw])
    assert search.search("q").hits[0].published_date is None


@pytest.mark.parametrize("status", [429, 500, 503, 504])
def test_retries_transient_statuses_then_succeeds(status: int) -> None:
    search, transport, sleeps = make([sdk_error(status), sdk_error(status), good()])
    assert len(search.search("q").hits) == 2
    assert len(transport.calls) == 3
    assert sleeps == [1.0, 4.0]


def test_retries_timeouts() -> None:
    search, transport, sleeps = make([ExaTimeoutError("slow"), good()])
    assert len(search.search("q").hits) == 2
    assert len(transport.calls) == 2
    assert sleeps == [1.0]


def test_exhausted_timeouts_raise_timeout_error() -> None:
    search, transport, sleeps = make([ExaTimeoutError("slow")] * 3)
    with pytest.raises(SearchError) as caught:
        search.search("q")
    assert caught.value.error_detail() == "exa: timeout (no status)"
    assert len(transport.calls) == 3
    assert sleeps == [1.0, 4.0]


def test_exhausted_503_raises_http_error() -> None:
    search, transport, sleeps = make([sdk_error(503)] * 3)
    with pytest.raises(SearchError) as caught:
        search.search("q")
    assert caught.value.error_detail() == "exa: http (503)"
    assert (len(transport.calls), sleeps) == (3, [1.0, 4.0])


@pytest.mark.parametrize(
    ("status", "detail"),
    [
        (400, "exa: bad_request (400)"),
        (401, "exa: auth (401)"),
        (402, "exa: credits (402)"),
        (403, "exa: auth (403)"),
    ],
)
def test_never_retries_client_errors(status: int, detail: str) -> None:
    search, transport, sleeps = make([sdk_error(status)])
    with pytest.raises(SearchError) as caught:
        search.search("q")
    assert caught.value.error_detail() == detail
    assert caught.value.status == status
    assert len(transport.calls) == 1
    assert sleeps == []


def test_unparseable_value_error_is_not_retried() -> None:
    search, transport, _ = make([ValueError("something else")])
    with pytest.raises(SearchError) as caught:
        search.search("q")
    assert caught.value.error_detail() == "exa: http (no status)"
    assert len(transport.calls) == 1


def test_api_key_never_appears_in_errors() -> None:
    search, _, _ = make([sdk_error(401, f"bad key {API_KEY}")])
    with pytest.raises(SearchError) as caught:
        search.search("q")
    assert API_KEY not in str(caught.value)
    assert API_KEY not in caught.value.detail
    assert API_KEY not in caught.value.error_detail()
