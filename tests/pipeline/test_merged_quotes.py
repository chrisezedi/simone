"""Check merged quotes: every non-canonical quote of a merged claim must back the claim alone."""

from dataclasses import dataclass, field

import pytest

from simone.pipeline.cross_check import Contradiction, CrossCheckResult, MergedClaim
from simone.pipeline.jev import JevError
from simone.pipeline.merged_quotes import check_merged_quotes
from simone.pipeline.schemas import Quote


@dataclass
class FakeJev:
    """Answers by passage text; records every call."""

    nouls: dict[str, float] = field(default_factory=dict)
    error: JevError | None = None
    calls: list[tuple[str, list[str]]] = field(default_factory=list)

    def support(self, claim: str, passages: list[str]) -> list[float]:
        self.calls.append((claim, passages))
        if self.error is not None:
            raise self.error
        return [self.nouls.get(p, 0.9) for p in passages]


def merged(cid: str, *source_ids: str, disputed: bool = False) -> MergedClaim:
    return MergedClaim(
        id=cid,
        text=f"Fact {cid}.",
        quotes=[Quote(source_id=s, text=f"{cid} quote from {s}") for s in source_ids],
        source_ids=list(source_ids),
        support="corroborated" if len(set(source_ids)) >= 2 else "single_source",
        disputed=disputed,
    )


ORIGINS = {"S1": "a.com", "S2": "b.com", "S3": "c.com", "S4": "a.com"}


def result(*claims: MergedClaim) -> CrossCheckResult:
    return CrossCheckResult(
        list(claims), ORIGINS, [Contradiction(["C1", "C2"], "x")], claim_group_count=2
    )


def test_only_claims_with_two_or_more_quotes_are_checked_and_never_the_canonical_quote() -> None:
    jev = FakeJev()
    check = check_merged_quotes(result(merged("C1", "S1", "S2", "S3"), merged("C2", "S1")), jev)
    assert jev.calls == [("Fact C1.", ["C1 quote from S2", "C1 quote from S3"])]
    assert check.checked == ["C1"]
    assert check.removed == [] and check.not_sure == []
    assert check.cross.claims == result(merged("C1", "S1", "S2", "S3"), merged("C2", "S1")).claims


def test_quote_below_the_threshold_is_removed_and_support_recomputed() -> None:
    jev = FakeJev({"C1 quote from S2": 0.12})
    check = check_merged_quotes(result(merged("C1", "S1", "S2", "S3")), jev)
    [claim] = check.cross.claims
    assert [q.source_id for q in claim.quotes] == ["S1", "S3"]
    assert claim.source_ids == ["S1", "S3"]
    assert claim.support == "corroborated"
    assert [(r.claim_id, r.source_id, r.noul) for r in check.removed] == [("C1", "S2", 0.12)]


def test_removal_leaving_only_the_canonical_quote_is_single_source() -> None:
    jev = FakeJev({"C1 quote from S2": 0.01})
    [claim] = check_merged_quotes(result(merged("C1", "S1", "S2")), jev).cross.claims
    assert claim.quotes == [Quote(source_id="S1", text="C1 quote from S1")]
    assert (claim.source_ids, claim.support) == (["S1"], "single_source")


def test_support_counts_origins_not_sources() -> None:
    # S4 shares S1's origin: with S2 gone, S1 + S4 are one voice.
    jev = FakeJev({"C1 quote from S2": 0.2})
    [claim] = check_merged_quotes(result(merged("C1", "S1", "S2", "S4")), jev).cross.claims
    assert (claim.source_ids, claim.support) == (["S1", "S4"], "single_source")


@pytest.mark.parametrize("noul", [0.3, 0.5, 0.7])
def test_not_sure_band_keeps_the_quote_and_records_it(noul: float) -> None:
    jev = FakeJev({"C1 quote from S2": noul})
    check = check_merged_quotes(result(merged("C1", "S1", "S2")), jev)
    assert check.cross.claims[0].source_ids == ["S1", "S2"]
    assert check.removed == []
    assert [(u.claim_id, u.source_id, u.noul) for u in check.not_sure] == [("C1", "S2", noul)]


def test_sure_answer_is_not_recorded_as_not_sure() -> None:
    jev = FakeJev({"C1 quote from S2": 0.71})
    assert check_merged_quotes(result(merged("C1", "S1", "S2")), jev).not_sure == []


def test_everything_else_is_kept() -> None:
    jev = FakeJev({"C1 quote from S2": 0.0})
    before = result(merged("C1", "S1", "S2", disputed=True), merged("C2", "S3"))
    after = check_merged_quotes(before, jev).cross
    assert after.claims[0].disputed is True
    assert (after.claims[0].id, after.claims[0].text) == ("C1", "Fact C1.")
    assert after.claims[1] == before.claims[1]
    assert (after.origin_of, after.contradictions) == (before.origin_of, before.contradictions)
    assert after.claim_group_count == before.claim_group_count


def test_jev_failure_propagates() -> None:
    jev = FakeJev(error=JevError("http 500"))
    with pytest.raises(JevError):
        check_merged_quotes(result(merged("C1", "S1", "S2")), jev)


def test_wrong_number_of_answers_is_a_jev_error() -> None:
    @dataclass
    class ShortJev:
        def support(self, claim: str, passages: list[str]) -> list[float]:
            del claim, passages
            return []

    with pytest.raises(JevError) as caught:
        check_merged_quotes(result(merged("C1", "S1", "S2")), ShortJev())
    assert caught.value.error_detail() == "jev: malformed response"
