"""Search stage tests: dedup, filtering, round-robin selection, ids, publisher, cost."""

from dataclasses import dataclass

import pytest

from agents.research.pipeline.search_stage import SearchStageResult, run_search
from agents.research.search.exa_search import SearchHit, SearchResponse


def hit(url: str, rank: int, *, title: str | None = None, text: str | None = "body") -> SearchHit:
    return SearchHit(
        url=url,
        title=title if title is not None else f"Title {url}",
        author=None,
        published_date=None,
        text=text,
        rank=rank,
    )


@dataclass
class FakeSearch:
    by_query: dict[str, SearchResponse]
    asked: list[str]

    def search(self, query: str) -> SearchResponse:
        self.asked.append(query)
        return self.by_query[query]


def fake(by_query: dict[str, list[SearchHit]], cost: float | None = 0.01) -> FakeSearch:
    return FakeSearch({q: SearchResponse(hits, cost) for q, hits in by_query.items()}, [])


def urls(result: SearchStageResult) -> list[str]:
    return [s.url for s in result.sources]


def test_runs_every_query_and_sums_cost() -> None:
    search = fake({"a": [hit("https://x.com/1", 1)], "b": [hit("https://y.com/1", 1)]})
    result = run_search(["a", "b"], search)
    assert search.asked == ["a", "b"]
    assert result.cost_dollars == pytest.approx(0.02)


def test_cost_is_none_when_no_query_reports_cost() -> None:
    search = fake({"a": [hit("https://x.com/1", 1)]}, cost=None)
    assert run_search(["a"], search).cost_dollars is None


def test_interleaves_by_rank_across_queries() -> None:
    search = fake(
        {
            "a": [hit("https://a.com/1", 1), hit("https://a.com/2", 2)],
            "b": [hit("https://b.com/1", 1), hit("https://b.com/2", 2)],
        }
    )
    result = run_search(["a", "b"], search)
    assert urls(result) == [
        "https://a.com/1",
        "https://b.com/1",
        "https://a.com/2",
        "https://b.com/2",
    ]
    assert [s.id for s in result.sources] == ["S1", "S2", "S3", "S4"]


def test_caps_at_eight() -> None:
    search = fake(
        {
            "a": [hit(f"https://a.com/{i}", i) for i in range(1, 6)],
            "b": [hit(f"https://b.com/{i}", i) for i in range(1, 6)],
        }
    )
    result = run_search(["a", "b"], search)
    assert len(result.sources) == 8
    assert result.sources[-1].id == "S8"
    assert urls(result)[:4] == [
        "https://a.com/1",
        "https://b.com/1",
        "https://a.com/2",
        "https://b.com/2",
    ]


def test_url_dedup_is_normalised_and_keeps_first() -> None:
    search = fake(
        {
            "a": [hit("HTTPS://Example.COM/page/", 1)],
            "b": [hit("https://example.com/page#section", 1)],
        }
    )
    result = run_search(["a", "b"], search)
    assert urls(result) == ["HTTPS://Example.COM/page/"]


def test_title_dedup_casefolds_and_collapses_whitespace() -> None:
    search = fake(
        {
            "a": [hit("https://a.com/1", 1, title="Why  We Procrastinate")],
            "b": [hit("https://b.com/1", 1, title="why we\tprocrastinate ")],
        }
    )
    assert urls(run_search(["a", "b"], search)) == ["https://a.com/1"]


def test_missing_titles_are_not_deduplicated_against_each_other() -> None:
    blank = SearchHit(
        url="https://c.com/1", title=None, author=None, published_date=None, text="t", rank=1
    )
    blank2 = SearchHit(
        url="https://c.com/2", title=None, author=None, published_date=None, text="t", rank=2
    )
    search = FakeSearch({"a": SearchResponse([blank, blank2], None)}, [])
    result = run_search(["a"], search)
    assert len(result.sources) == 2
    assert result.sources[0].title == "https://c.com/1"


@pytest.mark.parametrize("text", [None, "", "   \n"])
def test_drops_hits_without_usable_text(text: str | None) -> None:
    search = fake({"a": [hit("https://a.com/1", 1, text=text), hit("https://a.com/2", 2)]})
    assert urls(run_search(["a"], search)) == ["https://a.com/2"]


def test_dropped_hits_do_not_block_duplicates_of_usable_ones() -> None:
    search = fake({"a": [hit("https://a.com/1", 1, text=None)], "b": [hit("https://a.com/1", 1)]})
    assert urls(run_search(["a", "b"], search)) == ["https://a.com/1"]


def test_publisher_is_the_registrable_domain() -> None:
    # Was hostname-without-www; feature 2 makes it the registrable domain (spec, S4).
    search = fake({"a": [hit("https://www.bbc.com/news/1", 1), hit("https://news.bbc.co.uk/x", 2)]})
    result = run_search(["a"], search)
    assert [s.publisher for s in result.sources] == ["bbc.com", "bbc.co.uk"]


def test_source_carries_metadata_and_text() -> None:
    search = fake({"a": [hit("https://a.com/1", 1, title="T", text="full text")]})
    source = run_search(["a"], search).sources[0]
    assert (source.id, source.title, source.url, source.text) == (
        "S1",
        "T",
        "https://a.com/1",
        "full text",
    )
    assert source.author is None
    assert source.published_date is None


def test_zero_usable_sources_is_an_empty_result() -> None:
    search = fake({"a": [hit("https://a.com/1", 1, text=None)]})
    result = run_search(["a"], search)
    assert result.sources == []


def test_fewer_than_five_is_fine() -> None:
    search = fake({"a": [hit("https://a.com/1", 1)]})
    assert len(run_search(["a"], search).sources) == 1


def test_source_numbers_can_continue_after_an_earlier_round() -> None:
    search = fake({"a": [hit("https://a.com/1", 1), hit("https://a.com/2", 2)]})
    result = run_search(["a"], search, first_source_number=9)
    assert [s.id for s in result.sources] == ["S9", "S10"]


def test_pages_already_read_are_skipped_by_address() -> None:
    already_read = [hit("https://a.com/1", 1)]
    search = fake(
        {"a": [hit("https://a.com/1/", 1), hit("https://A.com/2", 2), hit("https://a.com/3", 3)]}
    )
    first_research = run_search(["a"], fake({"a": already_read}))
    result = run_search(["a"], search, first_source_number=2, already_read=first_research.sources)
    assert urls(result) == ["https://A.com/2", "https://a.com/3"]
    assert [s.id for s in result.sources] == ["S2", "S3"]


def test_pages_already_read_are_skipped_by_title_too() -> None:
    first_research = run_search(
        ["a"], fake({"a": [hit("https://a.com/1", 1, title="The  Pyramids")]})
    )
    search = fake({"a": [hit("https://mirror.com/x", 1, title="the pyramids")]})
    result = run_search(["a"], search, already_read=first_research.sources)
    assert result.sources == []


def test_the_cap_of_eight_does_not_count_pages_already_read() -> None:
    first_research = run_search(["a"], fake({"a": [hit("https://a.com/0", 1)]}))
    search = fake({"a": [hit(f"https://a.com/{n}", n + 1) for n in range(1, 12)]})
    result = run_search(["a"], search, already_read=first_research.sources)
    assert len(result.sources) == 8
