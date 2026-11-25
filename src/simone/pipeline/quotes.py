"""Stage 4, Verify quotes: pure code. A quote must appear in its source after normalisation."""

import re
import unicodedata
from dataclasses import dataclass, field, replace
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


def _strip_markup(text: str) -> str:
    """The R12 character and markup rules, without joining whitespace or changing case."""
    text = unicodedata.normalize("NFKC", text).translate(_CHAR_MAP)
    text = _ESCAPE.sub(r"\1", text)
    text = _LINK.sub(r"\1", text)
    text = _FOOTNOTE.sub("", text)
    return _EMPHASIS.sub("", text)


def normalise(text: str) -> str:
    """Apply the R12 rules; used identically on the quote and the source."""
    # split() also turns NBSP and other Unicode spaces into one space.
    text = " ".join(_strip_markup(text).split())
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


# --- widening a verified quote to the whole sentence(s) that contain it ---------------------

MAX_WIDENED_CHARS = 600
_SENTENCE_END = ".!?"
_CLOSERS = "\"')]"
# Tokens ending in "." that do not end a sentence (compared lowercased).
_ABBREVIATIONS = frozenset(
    {"e.g.", "i.e.", "dr.", "mr.", "mrs.", "ms.", "st.", "vs.", "etc.", "u.s.", "fig.", "no."}
)
_LINE_MARKER = re.compile(r"(?:#{1,6}|[-+>\u2022])\s+")


def sentence_blocks(source_text: str) -> list[str]:
    """The source's lines, each normalised like ``normalise`` but keeping its case.

    Lines are hard sentence boundaries (headings, list items, paragraphs). Joined with one
    space they normalise to the same text as the whole source.
    """
    blocks = (" ".join(_strip_markup(line).split()) for line in source_text.splitlines())
    return [block for block in blocks if block]


def _is_abbreviation(block: str, dot: int) -> bool:
    token = block[block.rfind(" ", 0, dot) + 1 : dot + 1].lstrip("\"'(").lower()
    return token in _ABBREVIATIONS


def _sentence_ends(block: str) -> list[int]:
    """Positions just after each sentence's end (its punctuation and any closing quote)."""
    ends: list[int] = []
    for i, char in enumerate(block):
        if char not in _SENTENCE_END:
            continue
        j = i + 1
        while j < len(block) and block[j] in _CLOSERS:
            j += 1
        if j < len(block) and block[j] != " ":
            continue  # "0.1", "U.S" mid-token, "..." before its last dot
        if char == "." and _is_abbreviation(block, i):
            continue
        ends.append(j)
    return ends


def _find(normalised_quote: str, block: str) -> tuple[int, int] | None:
    first = normalised_quote[:1]
    for variant in (normalised_quote, first.upper() + normalised_quote[1:]):
        start = block.find(variant)
        if start >= 0:
            return start, start + len(variant)
    return None


def _widen(
    quote: str, blocks: list[str], normalised_source: str, cap: int = MAX_WIDENED_CHARS
) -> str:
    normalised_quote = normalise(quote)
    for block in blocks:
        found = _find(normalised_quote, block)
        if found is None:
            continue
        start, end = found
        ends = _sentence_ends(block)
        sentence_start = max((e for e in ends if e <= start), default=0)
        sentence_end = min((e for e in ends if e >= end), default=len(block))
        lead = sentence_start
        while lead < start and block[lead] == " ":
            lead += 1
        marker = _LINE_MARKER.match(block, lead) if sentence_start == 0 else None
        if marker is not None and marker.end() <= start:
            lead = marker.end()  # a heading or list marker is not part of the sentence
        tail = block[end:sentence_end]
        if lead == start and all(char in _SENTENCE_END + _CLOSERS for char in tail):
            return quote  # already the whole sentence, give or take its final punctuation
        sentence = block[lead:sentence_end]
        if len(sentence) > cap or not _check(normalise(sentence), normalised_source).ok:
            return quote
        return sentence
    return quote


def widen_quote(quote: str, source_text: str, *, cap: int = MAX_WIDENED_CHARS) -> str:
    """The whole sentence(s) of ``source_text`` containing ``quote``, normalised but with the
    source's capitalisation; ``quote`` itself when it is already whole, not found within one
    line, or the sentence is longer than ``cap``."""
    return _widen(quote, sentence_blocks(source_text), normalise(source_text), cap)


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
    # Ids of kept claims whose quote was widened to its whole sentence(s).
    widened: list[str] = field(default_factory=list)


def verify_all(claims: list[IdentifiedCandidate], sources: list[SourceDoc]) -> QuoteStageResult:
    normalised = {source.id: normalise(source.text) for source in sources}  # once per source
    blocks = {source.id: sentence_blocks(source.text) for source in sources}
    kept: list[IdentifiedCandidate] = []
    dropped: list[DroppedClaim] = []
    widened: list[str] = []
    for claim in claims:
        source_text = normalised.get(claim.source_id)
        if source_text is None:
            dropped.append(DroppedClaim(claim.id, claim.source_id, "not_found", claim.quote))
            continue
        check = _check(normalise(claim.quote), source_text)
        if check.ok:
            quote = _widen(claim.quote, blocks[claim.source_id], source_text)
            if quote != claim.quote:
                widened.append(claim.id)
                claim = replace(claim, quote=quote)
            kept.append(claim)
        else:
            dropped.append(DroppedClaim(claim.id, claim.source_id, check.reason, claim.quote))
    rates: dict[str, float | None] = {}
    for source in sources:
        extracted = sum(1 for c in claims if c.source_id == source.id)
        lost = sum(1 for d in dropped if d.source_id == source.id)
        rates[source.id] = lost / extracted if extracted else None
    return QuoteStageResult(kept, dropped, rates, widened)
