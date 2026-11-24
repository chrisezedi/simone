"""Stage 2, Search: run every planned query, dedupe, drop empty pages, pick up to 8 sources."""

from dataclasses import dataclass
from datetime import date
from typing import Protocol
from urllib.parse import urlsplit

from simone.search.exa_search import SearchHit, SearchResponse

MAX_SOURCES = 8


class SearchProvider(Protocol):
    def search(self, query: str) -> SearchResponse: ...


@dataclass(frozen=True)
class SourceDoc:
    """A selected source: the brief's Source fields plus the page text (internal only)."""

    id: str
    title: str
    url: str
    publisher: str
    author: str | None
    published_date: date | None
    text: str


@dataclass(frozen=True)
class SearchStageResult:
    """``sources`` is empty when nothing usable came back (the run ends insufficient)."""

    sources: list[SourceDoc]
    cost_dollars: float | None


def _normalise_url(url: str) -> str:
    parts = urlsplit(url.strip())
    path = parts.path.rstrip("/")
    query = f"?{parts.query}" if parts.query else ""
    return f"{parts.scheme.lower()}://{parts.netloc.lower()}{path}{query}"


def _normalise_title(title: str) -> str:
    return " ".join(title.casefold().split())


def _publisher(url: str) -> str:
    host = (urlsplit(url.strip()).hostname or "").lower()
    return host.removeprefix("www.")


def _interleave(per_query: list[list[SearchHit]]) -> list[SearchHit]:
    """Rank 1 of every query, then rank 2 of every query, and so on."""
    ordered: list[SearchHit] = []
    for rank in range(1, max((len(hits) for hits in per_query), default=0) + 1):
        for hits in per_query:
            if rank <= len(hits):
                ordered.append(hits[rank - 1])
    return ordered


def run_search(queries: list[str], search: SearchProvider) -> SearchStageResult:
    responses = [search.search(query) for query in queries]
    costs = [r.cost_dollars for r in responses if r.cost_dollars is not None]
    total_cost = sum(costs) if costs else None

    usable = [
        [h for h in sorted(r.hits, key=lambda h: h.rank) if h.text is not None and h.text.strip()]
        for r in responses
    ]
    seen_urls: set[str] = set()
    seen_titles: set[str] = set()
    sources: list[SourceDoc] = []
    for hit in _interleave(usable):
        url_key = _normalise_url(hit.url)
        title_key = _normalise_title(hit.title) if hit.title and hit.title.strip() else None
        if url_key in seen_urls or (title_key is not None and title_key in seen_titles):
            continue
        seen_urls.add(url_key)
        if title_key is not None:
            seen_titles.add(title_key)
        # usable hits always have text (filtered above); the guard narrows the type
        text = hit.text or ""
        sources.append(
            SourceDoc(
                id=f"S{len(sources) + 1}",
                title=hit.title if hit.title and hit.title.strip() else hit.url,
                url=hit.url,
                publisher=_publisher(hit.url),
                author=hit.author,
                published_date=hit.published_date,
                text=text,
            )
        )
        if len(sources) == MAX_SOURCES:
            break
    return SearchStageResult(sources, total_cost)
