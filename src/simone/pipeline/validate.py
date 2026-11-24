"""Stage 8, Validate: pure code checks of the final brief (M1 format, M3 quote grounding)."""

from collections import Counter
from dataclasses import dataclass

from simone.pipeline.extract import IdentifiedCandidate
from simone.pipeline.quotes import normalise, verify_quote
from simone.pipeline.schemas import Brief, Claim, Quote
from simone.pipeline.search_stage import SourceDoc

MIN_CLAIMS, MAX_CLAIMS = 8, 15
MIN_KEY_POINTS, MAX_KEY_POINTS = 5, 8


@dataclass(frozen=True)
class ClaimQuoteVerdict:
    claim_id: str
    passed: bool
    reason: str | None


@dataclass(frozen=True)
class ValidationResult:
    m1_passed: bool
    problems: list[str]
    m3: list[ClaimQuoteVerdict]


def _duplicates(ids: list[str]) -> list[str]:
    return [item for item, count in Counter(ids).items() if count > 1]


def _unique_ids(brief: Brief) -> list[str]:
    problems: list[str] = []
    problems += [
        f"claim id {i} is used more than once" for i in _duplicates([c.id for c in brief.claims])
    ]
    problems += [
        f"key point id {i} is used more than once"
        for i in _duplicates([k.id for k in brief.key_points])
    ]
    problems += [
        f"source id {i} is used more than once" for i in _duplicates([s.id for s in brief.sources])
    ]
    return problems


def _references(brief: Brief) -> list[str]:
    claim_ids = {c.id for c in brief.claims}
    source_ids = {s.id for s in brief.sources}
    cited: list[tuple[str, list[str]]] = [
        ("summary", brief.summary.claim_ids),
        ("angle", brief.angle.claim_ids),
        *[(k.id, k.claim_ids) for k in brief.key_points],
        *[(f"caveat {n}", c.claim_ids) for n, c in enumerate(brief.caveats, start=1)],
    ]
    problems = [
        f"{where} cites {claim_id}, which does not exist"
        for where, ids in cited
        for claim_id in ids
        if claim_id not in claim_ids
    ]
    problems += [
        f"{claim.id} cites source {source_id}, which does not exist"
        for claim in brief.claims
        for source_id in claim.source_ids
        if source_id not in source_ids
    ]
    return problems


def _uncited_sources(brief: Brief) -> list[str]:
    cited = {sid for claim in brief.claims for sid in claim.source_ids}
    return [f"source {s.id} is not cited by any claim" for s in brief.sources if s.id not in cited]


def _quote_matches(claim: Claim) -> list[str]:
    problems: list[str] = []
    if len(claim.quotes) != len(claim.source_ids):
        problems.append(
            f"{claim.id} has {len(claim.quotes)} quotes for {len(claim.source_ids)} source ids"
        )
        return problems
    for source_id, quote in zip(claim.source_ids, claim.quotes, strict=True):
        if quote.source_id != source_id:
            problems.append(f"{claim.id} quotes source {quote.source_id} but cites {source_id}")
    return problems


def _contains_verbatim(claim_text: str, verified_text: str) -> bool:
    """``normalise`` lowercases the first letter, so also try the other case of it, as
    ``verify_quote`` does."""
    needle = normalise(verified_text)
    haystack = normalise(claim_text)
    return needle in haystack or needle[:1].upper() + needle[1:] in haystack


def _matches_verified(claim: Claim, candidate: IdentifiedCandidate | None) -> list[str]:
    if candidate is None:
        return [f"{claim.id} is not a verified claim"]
    problems: list[str] = []
    if claim.disputed:
        if not _contains_verbatim(claim.text, candidate.text):
            problems.append(f"{claim.id} text does not contain the verified claim")
    elif claim.text != candidate.text:
        problems.append(f"{claim.id} text differs from the verified claim")
    if claim.source_ids != [candidate.source_id]:
        problems.append(f"{claim.id} source_ids differ from the verified claim")
    if claim.quotes != [Quote(source_id=candidate.source_id, text=candidate.quote)]:
        problems.append(f"{claim.id} quotes differ from the verified claim")
    return problems


def _hook_problems(claim: Claim) -> list[str]:
    if not claim.hook_potential:
        return []
    problems: list[str] = []
    if claim.support != "corroborated":
        problems.append(f"{claim.id} has hook_potential but is not corroborated")
    if claim.disputed:
        problems.append(f"{claim.id} has hook_potential but is disputed")
    return problems


def _count_problems(brief: Brief) -> list[str]:
    problems: list[str] = []
    if not MIN_CLAIMS <= len(brief.claims) <= MAX_CLAIMS:
        problems.append(f"{len(brief.claims)} claims (needs {MIN_CLAIMS} to {MAX_CLAIMS})")
    if not MIN_KEY_POINTS <= len(brief.key_points) <= MAX_KEY_POINTS:
        problems.append(
            f"{len(brief.key_points)} key points (needs {MIN_KEY_POINTS} to {MAX_KEY_POINTS})"
        )
    return problems


def _reverify(claim: Claim, pages: dict[str, SourceDoc]) -> tuple[ClaimQuoteVerdict, list[str]]:
    reasons: list[str] = []
    problems: list[str] = []
    for quote in claim.quotes:
        page = pages.get(quote.source_id)
        reason = "source_missing" if page is None else _quote_reason(quote, page)
        if reason is not None:
            reasons.append(reason)
            problems.append(
                f"{claim.id} quote from {quote.source_id} failed verification: {reason}"
            )
    if not reasons:
        return ClaimQuoteVerdict(claim.id, True, None), problems
    return ClaimQuoteVerdict(claim.id, False, "; ".join(reasons)), problems


def _quote_reason(quote: Quote, page: SourceDoc) -> str | None:
    check = verify_quote(quote.text, page.text)
    return None if check.ok else check.reason


def validate_brief(
    brief: Brief, *, verified: list[IdentifiedCandidate], sources: list[SourceDoc]
) -> ValidationResult:
    """Check the final brief; M3 is the per-claim quote re-verification against the pages."""
    candidates = {c.id: c for c in verified}
    pages = {s.id: s for s in sources}
    problems = [
        *_unique_ids(brief),
        *_references(brief),
        *_uncited_sources(brief),
        *_count_problems(brief),
    ]
    m3: list[ClaimQuoteVerdict] = []
    for claim in brief.claims:
        problems += _quote_matches(claim)
        problems += _matches_verified(claim, candidates.get(claim.id))
        problems += _hook_problems(claim)
        verdict, quote_problems = _reverify(claim, pages)
        m3.append(verdict)
        problems += quote_problems
    return ValidationResult(m1_passed=not problems, problems=problems, m3=m3)
