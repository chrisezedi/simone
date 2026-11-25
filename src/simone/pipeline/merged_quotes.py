"""Stage 5b, Check merged quotes: each quote a merge added must back the claim on its own.

Cross-check can merge a claim about a different fact into a group (error analysis 2026-11-25,
theme E). For every merged claim with 2 or more quotes, Jev judges each non-canonical quote
against the claim text. The canonical member's own quote is never checked or removed: the claim
text came from it. Code then rebuilds the claim's source ids and support so M1 still holds.
"""

from dataclasses import dataclass, replace

from simone.pipeline.cross_check import CrossCheckResult, MergedClaim
from simone.pipeline.jev import JevError, PassageSupport

REMOVE_BELOW = 0.3  # a noul below this: the quote does not back the claim
SURE_FROM = 0.7  # 0.3 to 0.7 is "not sure": the quote is kept, and recorded


@dataclass(frozen=True)
class QuoteJudgement:
    claim_id: str
    source_id: str
    noul: float


@dataclass(frozen=True)
class MergedQuoteCheck:
    cross: CrossCheckResult
    checked: list[str]  # ids of the claims Jev was asked about
    removed: list[QuoteJudgement]
    not_sure: list[QuoteJudgement]


def check_merged_quotes(cross: CrossCheckResult, jev: PassageSupport) -> MergedQuoteCheck:
    """One Jev request per merged claim; a ``JevError`` propagates and ends the run."""
    claims: list[MergedClaim] = []
    checked: list[str] = []
    removed: list[QuoteJudgement] = []
    not_sure: list[QuoteJudgement] = []
    for claim in cross.claims:
        if len(claim.quotes) < 2:
            claims.append(claim)
            continue
        canonical, *others = claim.quotes  # the canonical member's quote is always first
        nouls = jev.support(claim.text, [quote.text for quote in others])
        if len(nouls) != len(others):
            raise JevError("malformed response")
        checked.append(claim.id)
        kept = [canonical]
        for quote, noul in zip(others, nouls, strict=True):
            judgement = QuoteJudgement(claim.id, quote.source_id, noul)
            if noul < REMOVE_BELOW:
                removed.append(judgement)
                continue
            if noul <= SURE_FROM:
                not_sure.append(judgement)
            kept.append(quote)
        source_ids = [quote.source_id for quote in kept]
        origins = {cross.origin_of.get(sid, sid) for sid in source_ids}
        claims.append(
            replace(
                claim,
                quotes=kept,
                source_ids=source_ids,
                support="corroborated" if len(origins) >= 2 else "single_source",
            )
        )
    return MergedQuoteCheck(replace(cross, claims=claims), checked, removed, not_sure)
