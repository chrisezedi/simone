"""M2 eval, grounded: is each fact backed by its quotes, on the pages Simone actually read?

For every quote of a fact (owner decisions, 2026-11-26):

1. Code finds the quote on its own source's page text, ignoring case of the first letter,
   whitespace, curly quotes and markup (the same normalisation Simone uses). Not found: the
   quote is ``not_found`` and counts as not backing the fact.
2. Code takes the quote's passage: its paragraph (blank-line delimited), or, when that is longer
   than ``passage_chars``, the quote plus whole sentences either side up to about that size.
3. Jev judges whether the passage confirms the fact's main point at the same strength: over 0.7
   backs it, under 0.3 doesn't, otherwise unsure.

The fact passes when at least half its quotes clearly back it; it fails when that is out of
reach even counting every unsure quote as backing; otherwise it is unsure.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from math import ceil
from typing import Literal

from agents.research.pipeline.jev import PassageSupport
from agents.research.pipeline.quotes import normalise
from agents.research.pipeline.schemas import Brief, Claim, Quote

PASSAGE_CHARS = 1500
JEV_REQUEST_LIMIT = 30_000  # Jev runs slower and less accurately above ~32,000 characters
BACKS_ABOVE = 0.7
DOESNT_BELOW = 0.3

Verdict = Literal["pass", "fail", "unsure"]
QuoteStatus = Literal["backs", "doesnt", "unsure", "not_found", "no_page"]


@dataclass(frozen=True)
class QuoteResult:
    source_id: str
    status: QuoteStatus
    noul: float | None  # Jev's answer; None when the quote was not checked by Jev


@dataclass(frozen=True)
class GroundingResult:
    claim_id: str
    verdict: Verdict
    quotes: list[QuoteResult]

    @property
    def backing(self) -> int:
        return sum(1 for q in self.quotes if q.status == "backs")

    def comment(self, publishers: Mapping[str, str]) -> str:
        """``k of n quotes back it``, then each quote that doesn't, by source."""
        lines = [f"{self.backing} of {len(self.quotes)} quotes back it"]
        words: dict[QuoteStatus, str] = {
            "doesnt": "doesn't back it",
            "unsure": "unsure",
            "not_found": "not found on the page",
            "no_page": "page text unavailable",
        }
        for q in self.quotes:
            if q.status == "backs":
                continue
            where = f"{q.source_id} ({publishers.get(q.source_id, '?')})"
            score = f" ({q.noul:.2f})" if q.noul is not None else ""
            lines.append(f"{where}: {words[q.status]}{score}")
        return "\n".join(lines)


def _find(quote: str, text: str) -> int:
    """Where the normalised quote starts in normalised ``text``, or -1 (first letter either case,
    as Simone's own quote check does)."""
    needle = normalise(quote)
    for variant in (needle, needle[:1].upper() + needle[1:]):
        at = text.find(variant)
        if at >= 0:
            return at
    return -1


def _window(text: str, at: int, length: int, size: int) -> str:
    """About ``size`` characters of ``text`` around ``text[at:at+length]``, trimmed to whole
    sentences where that doesn't cut into the quote."""
    if len(text) <= size:
        return text
    spare = max(size - length, 0)
    start = max(0, at - spare // 2)
    end = min(len(text), start + max(size, length))
    start = max(0, end - max(size, length))
    if start > 0:
        boundary = text.find(". ", start, at)
        if boundary >= 0:
            start = boundary + 2
    if end < len(text):
        boundary = text.rfind(". ", at + length, end)
        if boundary >= 0:
            end = boundary + 1
    return text[start:end].strip()


def passage_for(quote: str, page: str, size: int = PASSAGE_CHARS) -> str | None:
    """The quote's paragraph (or a window of it), normalised; ``None`` when not on the page."""
    for paragraph in page.split("\n\n"):
        text = normalise(paragraph)
        at = _find(quote, text)
        if at >= 0:
            return _window(text, at, len(normalise(quote)), size)
    whole = normalise(page)  # the quote spans paragraphs: take a window of the whole page
    at = _find(quote, whole)
    return None if at < 0 else _window(whole, at, len(normalise(quote)), size)


def _status(noul: float) -> QuoteStatus:
    if noul > BACKS_ABOVE:
        return "backs"
    if noul < DOESNT_BELOW:
        return "doesnt"
    return "unsure"


def verdict_for(statuses: list[QuoteStatus]) -> Verdict:
    """At least half must clearly back the fact; unsure quotes decide nothing on their own."""
    need = ceil(len(statuses) / 2)
    backs = sum(1 for s in statuses if s == "backs")
    unsure = sum(1 for s in statuses if s == "unsure")
    if backs >= need:
        return "pass"
    if backs + unsure < need:
        return "fail"
    return "unsure"


def ground_fact(
    claim_id: str,
    fact: str,
    quotes: Sequence[Quote],
    pages: Mapping[str, str | None],
    jev: PassageSupport,
    *,
    passage_chars: int = PASSAGE_CHARS,
) -> GroundingResult:
    """Check every quote of a fact against its page; one Jev request for the found ones.

    A page given as ``None`` (or absent) counts as unavailable. Raises ``JevError`` when Jev fails
    after its retry (the caller records the fact as errored).
    """
    found: list[tuple[int, str]] = []  # (quote index, passage)
    results: list[QuoteResult | None] = []
    for index, quote in enumerate(quotes):
        page = pages.get(quote.source_id)
        if page is None:
            results.append(QuoteResult(quote.source_id, "no_page", None))
            continue
        passage = passage_for(quote.text, page, passage_chars)
        if passage is None:
            results.append(QuoteResult(quote.source_id, "not_found", None))
            continue
        results.append(None)
        found.append((index, passage))
    budget = JEV_REQUEST_LIMIT - len(fact)
    per_passage = budget // max(len(found), 1)
    nouls = jev.support(fact, [p[:per_passage] for _, p in found]) if found else []
    for (index, _), noul in zip(found, nouls, strict=True):
        results[index] = QuoteResult(quotes[index].source_id, _status(noul), noul)
    quote_results = [r for r in results if r is not None]
    statuses = [r.status for r in quote_results]
    if any(s == "no_page" for s in statuses):
        # A missing page is nobody's fault; it can't count against the fact.
        checked: list[QuoteStatus] = [s for s in statuses if s != "no_page"]
        verdict: Verdict = verdict_for(checked) if checked else "unsure"
        if verdict == "fail":
            verdict = "unsure"
    else:
        verdict = verdict_for(statuses)
    return GroundingResult(claim_id, verdict, quote_results)


def ground_claim(
    claim: Claim,
    pages: Mapping[str, str | None],
    jev: PassageSupport,
    *,
    passage_chars: int = PASSAGE_CHARS,
) -> GroundingResult:
    """``ground_fact`` for one claim of a brief."""
    return ground_fact(claim.id, claim.text, claim.quotes, pages, jev, passage_chars=passage_chars)


def ground_brief(
    brief: Brief, pages: dict[str, str], jev: PassageSupport, *, passage_chars: int = PASSAGE_CHARS
) -> list[GroundingResult]:
    return [ground_claim(c, pages, jev, passage_chars=passage_chars) for c in brief.claims]
