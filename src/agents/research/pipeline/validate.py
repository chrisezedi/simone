"""Stage 8, Validate: pure code checks of the final brief (M1 format).

Whether each quote is really on its page is no longer checked here: that is the independent M2
eval (owner, 2026-11-26).
"""

from collections import Counter
from dataclasses import dataclass

from agents.research.pipeline.cross_check import MergedClaim
from agents.research.pipeline.quotes import normalise
from agents.research.pipeline.schemas import Brief, Claim, GatedBrief

MIN_CLAIMS, MAX_CLAIMS = 8, 15
MIN_KEY_POINTS, MAX_KEY_POINTS = 5, 8


@dataclass(frozen=True)
class ValidationResult:
    m1_passed: bool
    problems: list[str]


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


def cited_elements(brief: Brief | GatedBrief) -> list[tuple[str, list[str]]]:
    """Every element that cites claims, by name ("summary", "angle", "answer", key point id,
    "caveat n"), with the claim ids it cites. A missing summary, angle or answer is left out."""
    cited: list[tuple[str, list[str]]] = []
    if brief.summary is not None:
        cited.append(("summary", brief.summary.claim_ids))
    if brief.angle is not None:
        cited.append(("angle", brief.angle.claim_ids))
    if brief.answer is not None:
        cited.append(("answer", brief.answer.claim_ids))
    cited += [(k.id, k.claim_ids) for k in brief.key_points]
    cited += [(f"caveat {n}", c.claim_ids) for n, c in enumerate(brief.caveats, start=1)]
    return cited


def reference_problems(brief: Brief | GatedBrief) -> list[str]:
    """Every citation points to an existing claim and every claim's sources exist (part of M1;
    the judges gate reruns it on the brief it reduced)."""
    claim_ids = {c.id for c in brief.claims}
    source_ids = {s.id for s in brief.sources}
    cited = cited_elements(brief)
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
    duplicated = _duplicates(claim.source_ids)
    if duplicated:
        problems.append(f"{claim.id} lists source {', '.join(duplicated)} more than once")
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


def _matches_cross_checked(claim: Claim, merged: MergedClaim | None) -> list[str]:
    if merged is None:
        return [f"{claim.id} is not a cross-checked claim"]
    problems: list[str] = []
    if claim.disputed:
        if not _contains_verbatim(claim.text, merged.text):
            problems.append(f"{claim.id} text does not contain the cross-checked claim")
    elif claim.text != merged.text:
        problems.append(f"{claim.id} text differs from the cross-checked claim")
    if claim.disputed != merged.disputed:
        problems.append(f"{claim.id} disputed differs from the cross-checked claim")
    if claim.source_ids != merged.source_ids:
        problems.append(f"{claim.id} source_ids differ from the cross-checked claim")
    if claim.quotes != merged.quotes:
        problems.append(f"{claim.id} quotes differ from the cross-checked claim")
    return problems


def _support_problems(claim: Claim, origin_of: dict[str, str]) -> list[str]:
    """``corroborated`` holds exactly when the sources span 2 or more distinct origins."""
    origins = {origin_of.get(sid, sid) for sid in claim.source_ids}
    expected = "corroborated" if len(origins) >= 2 else "single_source"
    if claim.support == expected:
        return []
    return [f"{claim.id} is {claim.support} but its sources span {len(origins)} origin(s)"]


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


def validate_brief(
    brief: Brief,
    *,
    merged: list[MergedClaim],
    origin_of: dict[str, str],
) -> ValidationResult:
    """Check the final brief's format (M1) against the cross-checked claims."""
    cross_checked = {c.id: c for c in merged}
    problems = [
        *_unique_ids(brief),
        *reference_problems(brief),
        *_uncited_sources(brief),
        *_count_problems(brief),
    ]
    for claim in brief.claims:
        problems += _quote_matches(claim)
        problems += _matches_cross_checked(claim, cross_checked.get(claim.id))
        problems += _support_problems(claim, origin_of)
        problems += _hook_problems(claim)
    return ValidationResult(m1_passed=not problems, problems=problems)
