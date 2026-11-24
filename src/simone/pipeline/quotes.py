"""Stage 4, Verify quotes: pure code. A quote must appear in its source after normalisation."""

import re
import unicodedata
from dataclasses import dataclass
from typing import Literal

from simone.pipeline.extract import IdentifiedCandidate
from simone.pipeline.search_stage import SourceDoc

MIN_QUOTE_WORDS = 8

QuoteReason = Literal["ok", "too_short", "not_found"]

# Code points, not literal characters: the look-alikes are the point and linters flag them.
_SINGLE_QUOTES = (0x2018, 0x2019, 0x201A, 0x201B)
_DOUBLE_QUOTES = (0x201C, 0x201D, 0x201E, 0x201F)
_DASHES = (0x2010, 0x2011, 0x2012, 0x2013, 0x2014, 0x2015, 0x2212)
_INVISIBLES = (0x00AD, 0x200B, 0x200C, 0x200D, 0xFEFF)  # soft hyphen, zero-width chars, BOM
_CHAR_MAP: dict[int, str | None] = {
    **dict.fromkeys(_SINGLE_QUOTES, "'"),
    **dict.fromkeys(_DOUBLE_QUOTES, '"'),
    **dict.fromkeys(_DASHES, "-"),
    0x2026: "...",
    **dict.fromkeys(_INVISIBLES, None),
}
_ESCAPE = re.compile(r"\\([\\`*_{}\[\]()#+\-.!|>~])")
_LINK = re.compile(r"\[([^\]]*)\]\([^)]*\)")
_FOOTNOTE = re.compile(r"\[\d+(?:\s*[,-]\s*\d+)*\]|\^\d+")
_EMPHASIS = re.compile(r"[*_`]")


def normalise(text: str) -> str:
    """Apply the R12 rules; used identically on the quote and the source."""
    text = unicodedata.normalize("NFKC", text).translate(_CHAR_MAP)
    text = _ESCAPE.sub(r"\1", text)
    text = _LINK.sub(r"\1", text)
    text = _FOOTNOTE.sub("", text)
    text = _EMPHASIS.sub("", text)
    text = " ".join(text.split())  # also turns NBSP and other Unicode spaces into one space
    # Lowercase only the first character; later words stay case-sensitive.
    return text[:1].lower() + text[1:]


@dataclass(frozen=True)
class QuoteCheck:
    ok: bool
    reason: QuoteReason


def _check(normalised_quote: str, normalised_source: str) -> QuoteCheck:
    if len(normalised_quote.split(" ")) < MIN_QUOTE_WORDS:
        return QuoteCheck(False, "too_short")
    # normalise() lowercased the quote's first letter, but a quote that starts mid-source
    # begins with whatever case the source has there, so try both cases of that one letter.
    first = normalised_quote[:1]
    variants = {normalised_quote, first.upper() + normalised_quote[1:]}
    if not any(variant in normalised_source for variant in variants):
        return QuoteCheck(False, "not_found")
    return QuoteCheck(True, "ok")


def verify_quote(quote: str, source_text: str) -> QuoteCheck:
    return _check(normalise(quote), normalise(source_text))


@dataclass(frozen=True)
class DroppedClaim:
    id: str
    source_id: str
    reason: QuoteReason
    quote: str


@dataclass(frozen=True)
class QuoteStageResult:
    claims: list[IdentifiedCandidate]
    dropped: list[DroppedClaim]
    # dropped / extracted per source; None when the source yielded no claims.
    drop_rates: dict[str, float | None]


def verify_all(claims: list[IdentifiedCandidate], sources: list[SourceDoc]) -> QuoteStageResult:
    normalised = {source.id: normalise(source.text) for source in sources}  # once per source
    kept: list[IdentifiedCandidate] = []
    dropped: list[DroppedClaim] = []
    for claim in claims:
        source_text = normalised.get(claim.source_id)
        if source_text is None:
            dropped.append(DroppedClaim(claim.id, claim.source_id, "not_found", claim.quote))
            continue
        check = _check(normalise(claim.quote), source_text)
        if check.ok:
            kept.append(claim)
        else:
            dropped.append(DroppedClaim(claim.id, claim.source_id, check.reason, claim.quote))
    rates: dict[str, float | None] = {}
    for source in sources:
        extracted = sum(1 for c in claims if c.source_id == source.id)
        lost = sum(1 for d in dropped if d.source_id == source.id)
        rates[source.id] = lost / extracted if extracted else None
    return QuoteStageResult(kept, dropped, rates)
