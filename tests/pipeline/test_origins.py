"""Publisher seam and origin grouping (union-find over publishers and LLM source groups)."""

import pytest

from agents.research.pipeline.origins import origin_map, origin_seed, publisher_of


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://www.Nature.com/articles/x", "nature.com"),
        ("https://nature.com/a", "nature.com"),
        ("  https://blog.example.org:8080/p?q=1  ", "example.org"),
        ("http://WWW.APA.ORG", "apa.org"),
        ("not a url", ""),
    ],
)
def test_publisher_of(url: str, expected: str) -> None:
    assert publisher_of(url) == expected


def test_same_publisher_same_origin() -> None:
    origins = origin_map({"S1": "a.com", "S2": "a.com", "S3": "b.com"}, [])
    assert origins["S1"] == origins["S2"] == "a.com"
    assert origins["S3"] == "b.com"
    assert origins["S1"] != origins["S3"]


def test_source_groups_join_different_publishers() -> None:
    origins = origin_map({"S1": "b.com", "S2": "a.com", "S3": "c.com"}, [["S1", "S2"]])
    assert origins["S1"] == origins["S2"] == "a.com"  # lexicographically smallest publisher
    assert origins["S3"] == "c.com"


def test_transitive_grouping_and_shared_publisher_pull() -> None:
    publishers = {"S1": "d.com", "S2": "c.com", "S3": "b.com", "S4": "a.com", "S5": "d.com"}
    origins = origin_map(publishers, [["S1", "S2"], ["S2", "S3"]])
    assert {origins[s] for s in ("S1", "S2", "S3", "S5")} == {"b.com"}  # S5 shares S1's publisher
    assert origins["S4"] == "a.com"


def test_unknown_ids_in_groups_are_ignored() -> None:
    origins = origin_map({"S1": "a.com", "S2": "b.com"}, [["S1", "S99"]])
    assert origins == {"S1": "a.com", "S2": "b.com"}


# Live finding 2026-11-24: two different papers on doi.org counted as one voice, which blocked
# real corroboration between research papers. Paper hosts are not publishers.
@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://doi.org/10.1037/0033-2909.133.1.65", "doi.org/10.1037/0033-2909.133.1.65"),
        ("https://pubmed.ncbi.nlm.nih.gov/17201571/", "pubmed.ncbi.nlm.nih.gov/17201571"),
        (
            "https://pmc.ncbi.nlm.nih.gov/articles/PMC10049005/",
            "pmc.ncbi.nlm.nih.gov/articles/PMC10049005",
        ),
        (
            "https://www.researchgate.net/publication/123_x?q=1",
            "researchgate.net/publication/123_x",
        ),
        ("https://www.apa.org/articles/x", "apa.org"),
    ],
)
def test_origin_seed_splits_paper_hosts_per_paper(url: str, expected: str) -> None:
    assert origin_seed(url) == expected


def test_two_papers_on_doi_org_are_independent_unless_grouped() -> None:
    seeds = {
        "S1": origin_seed("https://doi.org/10.1/a"),
        "S2": origin_seed("https://doi.org/10.1/b"),
        "S3": origin_seed("https://pubmed.ncbi.nlm.nih.gov/999/"),
    }
    origins = origin_map(seeds, [])
    assert len({origins["S1"], origins["S2"], origins["S3"]}) == 3
    grouped = origin_map(seeds, [["S1", "S3"]])  # same paper on doi.org and PubMed
    assert grouped["S1"] == grouped["S3"] != grouped["S2"]


@pytest.mark.parametrize(
    "host",
    [
        "sciencedirect.com",
        "link.springer.com",
        "nature.com",
        "academic.oup.com",
        "onlinelibrary.wiley.com",
        "wires.onlinelibrary.wiley.com",
        "frontiersin.org",
        "journals.plos.org",
        "mdpi.com",
        "jamanetwork.com",
        "bmj.com",
        "thelancet.com",
        "cell.com",
        "tandfonline.com",
        "journals.sagepub.com",
        "ahajournals.org",
        "nejm.org",
        "pnas.org",
        "science.org",
    ],
)
def test_journal_hosts_are_paper_hosts(host: str) -> None:
    assert origin_seed(f"https://www.{host}/paper/1/") == f"{host}/paper/1"


def test_two_papers_on_sciencedirect_are_independent_origins() -> None:
    seeds = {
        "S1": origin_seed("https://www.sciencedirect.com/science/article/pii/S001"),
        "S2": origin_seed("https://www.sciencedirect.com/science/article/pii/S002"),
    }
    origins = origin_map(seeds, [])
    assert origins["S1"] != origins["S2"]


# Live finding 2026-11-24: newsroom.heart.org and heart.org (both the American Heart
# Association) counted as two origins, so a single-publisher fact shipped as a corroborated
# hook. Publisher = registrable domain (built-in suffix list until tldextract is installed).
@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://newsroom.heart.org/news/x", "heart.org"),
        ("https://www.heart.org/en/y", "heart.org"),
        ("https://news.bbc.co.uk/a", "bbc.co.uk"),
        ("https://www.bbc.co.uk/b", "bbc.co.uk"),
        ("https://www.abc.net.au/news/c", "abc.net.au"),
        ("https://www.nhs.uk/conditions/d", "nhs.uk"),
        ("https://health.harvard.edu/e", "harvard.edu"),
        ("https://localhost/x", "localhost"),
        # paper hosts keep their full name (they are not one publisher)
        ("https://pmc.ncbi.nlm.nih.gov/articles/PMC1/", "pmc.ncbi.nlm.nih.gov"),
        ("https://pubmed.ncbi.nlm.nih.gov/123/", "pubmed.ncbi.nlm.nih.gov"),
    ],
)
def test_publisher_is_the_registrable_domain(url: str, expected: str) -> None:
    assert publisher_of(url) == expected


def test_subdomains_of_one_publisher_are_one_origin() -> None:
    seeds = {
        "S1": origin_seed("https://newsroom.heart.org/news/x"),
        "S2": origin_seed("https://www.heart.org/en/y"),
    }
    origins = origin_map(seeds, [])
    assert origins["S1"] == origins["S2"] == "heart.org"


def test_papers_on_ncbi_hosts_stay_independent() -> None:
    seeds = {
        "S1": origin_seed("https://pmc.ncbi.nlm.nih.gov/articles/PMC1/"),
        "S2": origin_seed("https://pubmed.ncbi.nlm.nih.gov/999/"),
    }
    assert len(set(origin_map(seeds, []).values())) == 2
