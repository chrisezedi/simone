"""Publishers and origins: which sources count as one independent voice.

All publisher logic goes through ``publisher_of``. An *origin* is a group of sources that are
the same publisher or that the cross-check judged to be the same work (mirrors, syndication).
"""

from urllib.parse import urlsplit

# Two-label public suffixes (a built-in subset of the Public Suffix List). Used until the
# owner installs tldextract (approved, S4); then registrable_domain() switches to it.
_MULTI_PART_SUFFIXES = frozenset(
    {
        *(
            f"{second}.uk"
            for second in (
                "co",
                "org",
                "ac",
                "gov",
                "nhs",
                "ltd",
                "plc",
                "me",
                "net",
                "sch",
                "police",
            )
        ),
        *(f"{second}.au" for second in ("com", "net", "org", "edu", "gov", "asn", "id")),
        *(f"{second}.nz" for second in ("co", "org", "ac", "govt", "net", "school")),
        *(f"{second}.za" for second in ("co", "org", "ac", "gov", "net")),
        *(f"{second}.in" for second in ("co", "org", "ac", "gov", "net", "res", "nic")),
        *(f"{second}.jp" for second in ("co", "or", "ac", "go", "ne")),
        *(f"{second}.kr" for second in ("co", "or", "ac", "go", "re")),
        *(f"{second}.br" for second in ("com", "org", "gov", "edu", "net")),
        *(f"{second}.cn" for second in ("com", "org", "gov", "edu", "net", "ac")),
        *(f"{second}.ng" for second in ("com", "org", "gov", "edu", "net")),
        *(f"{second}.ke" for second in ("co", "or", "ac", "go", "ne")),
        *(f"{second}.sg" for second in ("com", "org", "gov", "edu", "net")),
        *(f"{second}.hk" for second in ("com", "org", "gov", "edu", "net")),
        *(f"{second}.mx" for second in ("com", "org", "gob", "edu", "net")),
        *(f"{second}.tr" for second in ("com", "org", "gov", "edu", "net")),
        "com.my",
        "gov.my",
        "edu.my",
        "org.my",
    }
)


def hostname_of(url: str) -> str:
    """The URL's hostname, lowercased, without a leading ``www.``."""
    try:
        host = urlsplit(url.strip()).hostname or ""
    except ValueError:
        return ""
    return host.lower().removeprefix("www.")


def registrable_domain(host: str) -> str:
    """The part of a hostname an organisation registers: ``news.bbc.co.uk`` -> ``bbc.co.uk``."""
    labels = [label for label in host.split(".") if label]
    if len(labels) <= 2:
        return ".".join(labels)
    suffix_len = 2 if ".".join(labels[-2:]) in _MULTI_PART_SUFFIXES else 1
    return ".".join(labels[-(suffix_len + 1) :])


def publisher_of(url: str) -> str:
    """Who publishes this page: its registrable domain, or the full host for a paper host."""
    host = hostname_of(url)
    return host if host in PAPER_HOSTS else registrable_domain(host)


# Sites that host many independent works (papers) rather than publishing one voice.
# Each paper on these hosts is its own origin; the cross-check groups true copies.
PAPER_HOSTS = frozenset(
    {
        "doi.org",
        "dx.doi.org",
        "pubmed.ncbi.nlm.nih.gov",
        "pmc.ncbi.nlm.nih.gov",
        "ncbi.nlm.nih.gov",
        "europepmc.org",
        "researchgate.net",
        "semanticscholar.org",
        "arxiv.org",
        "osf.io",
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
    }
)


def origin_seed(url: str) -> str:
    """Starting origin key for one source: its publisher, or publisher + path on a paper host."""
    publisher = publisher_of(url)
    if hostname_of(url) not in PAPER_HOSTS:
        return publisher
    try:
        path = urlsplit(url.strip()).path.rstrip("/")
    except ValueError:
        return publisher
    return f"{publisher}{path}"


def origin_map(publishers: dict[str, str], source_groups: list[list[str]]) -> dict[str, str]:
    """Map every source id to an origin key.

    Sources with the same publisher share an origin, and each source group joins its members'
    origins (union-find, so grouping is transitive). The key is the lexicographically smallest
    publisher in the group, so it does not depend on the order of the input. Ids in a group
    that are not in ``publishers`` are ignored.
    """
    parent: dict[str, str] = {publisher: publisher for publisher in publishers.values()}

    def find(item: str) -> str:
        while parent[item] != item:
            parent[item] = parent[parent[item]]
            item = parent[item]
        return item

    def union(a: str, b: str) -> None:
        root_a, root_b = find(a), find(b)
        if root_a == root_b:
            return
        keep, other = sorted((root_a, root_b))
        parent[other] = keep

    for group in source_groups:
        known = [publishers[sid] for sid in group if sid in publishers]
        for other in known[1:]:
            union(known[0], other)
    return {sid: find(publisher) for sid, publisher in publishers.items()}
