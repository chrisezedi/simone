"""validate_brief: each M1 invariant failing on its own, plus the per-claim M3 quote check."""

from dataclasses import replace
from datetime import UTC, date, datetime

import pytest

from simone.pipeline.cross_check import MergedClaim
from simone.pipeline.schemas import Brief, Cited, Claim, KeyPoint, Quote, Source
from simone.pipeline.search_stage import SourceDoc
from simone.pipeline.validate import ValidationResult, validate_brief

NOW = datetime(2026, 11, 24, 9, 30, tzinfo=UTC)


def quote_text(n: int) -> str:
    return f"alpha{n} beta{n} gamma{n} delta{n} epsilon{n} zeta{n} eta{n} theta{n}"


def source_doc(source_id: str, claim_numbers: list[int]) -> SourceDoc:
    body = ". ".join(f"Sentence {quote_text(n)}" for n in claim_numbers)
    return SourceDoc(
        id=source_id,
        title=f"Title {source_id}",
        url=f"https://{source_id.lower()}.example.com/a",
        publisher=f"{source_id.lower()}.example.com",
        author=None,
        published_date=date(2026, 1, 1),
        text=f"Intro. {body}. Outro.",
    )


def source_of(n: int) -> str:
    return "S1" if n % 2 else "S2"


class World:
    """A fully valid brief with its verified candidates and source pages."""

    def __init__(self, claims: int = 8) -> None:
        numbers = list(range(1, claims + 1))
        self.origin_of = {"S1": "s1.example.com", "S2": "s2.example.com"}
        self.merged = [
            MergedClaim(
                id=f"C{n}",
                text=f"Fact number {n} is true.",
                quotes=[Quote(source_id=source_of(n), text=quote_text(n))],
                source_ids=[source_of(n)],
                support="single_source",
                disputed=False,
            )
            for n in numbers
        ]
        self.sources = [
            source_doc("S1", [n for n in numbers if source_of(n) == "S1"]),
            source_doc("S2", [n for n in numbers if source_of(n) == "S2"]),
        ]
        self.brief = Brief(
            topic="t",
            topic_type="evergreen",
            researched_at=NOW,
            summary=Cited(text="S.", claim_ids=["C1"]),
            angle=Cited(text="A.", claim_ids=["C2"]),
            claims=[
                Claim(
                    id=c.id,
                    text=c.text,
                    quotes=c.quotes,
                    source_ids=c.source_ids,
                    support=c.support,
                    disputed=c.disputed,
                    hook_potential=False,
                )
                for c in self.merged
            ],
            key_points=[KeyPoint(id=f"K{i}", text="K.", claim_ids=["C3"]) for i in range(1, 6)],
            caveats=[Cited(text="Caveat.", claim_ids=["C4"])],
            sources=[
                Source(id=s.id, title=s.title, url=s.url, publisher=s.publisher)
                for s in self.sources
            ],
        )

    def validate(self, brief: Brief | None = None) -> ValidationResult:
        return validate_brief(
            brief if brief is not None else self.brief,
            merged=self.merged,
            origin_of=self.origin_of,
            sources=self.sources,
        )


def corroborate(world: "World", claim_id: str = "C1") -> Brief:
    """C1 backed by S1 and S2: its S2 quote is C2's sentence, which S2's page contains."""
    quotes = [Quote(source_id="S1", text=quote_text(1)), Quote(source_id="S2", text=quote_text(2))]
    index = next(i for i, c in enumerate(world.merged) if c.id == claim_id)
    world.merged[index] = replace(
        world.merged[index], quotes=quotes, source_ids=["S1", "S2"], support="corroborated"
    )
    return replace_claim(
        world.brief, claim_id, quotes=quotes, source_ids=["S1", "S2"], support="corroborated"
    )


def replace_claim(brief: Brief, claim_id: str, **changes: object) -> Brief:
    claims = [c.model_copy(update=changes) if c.id == claim_id else c for c in brief.claims]
    return brief.model_copy(update={"claims": claims})


def test_valid_brief_passes() -> None:
    result = World().validate()
    assert result.m1_passed is True
    assert result.problems == []
    assert [v.claim_id for v in result.m3] == [f"C{n}" for n in range(1, 9)]
    assert all(v.passed and v.reason is None for v in result.m3)


class TestUniqueIds:
    def test_duplicate_claim_id(self) -> None:
        world = World()
        duplicate = world.merged[0]
        world.merged[1] = duplicate  # same id, text and quote as C1
        claims = [world.brief.claims[0], world.brief.claims[0].model_copy()]
        claims += world.brief.claims[2:]
        angle = Cited(text="A.", claim_ids=["C1"])  # C2 no longer exists
        brief = world.brief.model_copy(update={"claims": claims, "angle": angle})
        result = world.validate(brief)
        assert result.m1_passed is False
        assert result.problems == ["claim id C1 is used more than once"]

    def test_duplicate_key_point_id(self) -> None:
        world = World()
        points = list(world.brief.key_points)
        points[1] = points[1].model_copy(update={"id": "K1"})
        result = world.validate(world.brief.model_copy(update={"key_points": points}))
        assert result.m1_passed is False
        assert result.problems == ["key point id K1 is used more than once"]

    def test_duplicate_source_id(self) -> None:
        world = World()
        sources = [*world.brief.sources, world.brief.sources[0].model_copy()]
        result = world.validate(world.brief.model_copy(update={"sources": sources}))
        assert result.m1_passed is False
        assert result.problems == ["source id S1 is used more than once"]


class TestReferencesResolve:
    def test_key_point_cites_unknown_claim(self) -> None:
        world = World()
        points = list(world.brief.key_points)
        points[2] = points[2].model_copy(update={"claim_ids": ["C99"]})
        result = world.validate(world.brief.model_copy(update={"key_points": points}))
        assert result.problems == ["K3 cites C99, which does not exist"]
        assert result.m1_passed is False

    def test_summary_cites_unknown_claim(self) -> None:
        world = World()
        summary = Cited(text="S.", claim_ids=["C1", "C98"])
        result = world.validate(world.brief.model_copy(update={"summary": summary}))
        assert result.problems == ["summary cites C98, which does not exist"]

    def test_angle_cites_unknown_claim(self) -> None:
        world = World()
        angle = Cited(text="A.", claim_ids=["C97"])
        result = world.validate(world.brief.model_copy(update={"angle": angle}))
        assert result.problems == ["angle cites C97, which does not exist"]

    def test_caveat_cites_unknown_claim(self) -> None:
        world = World()
        caveats = [Cited(text="c", claim_ids=["C4"]), Cited(text="d", claim_ids=["C96"])]
        result = world.validate(world.brief.model_copy(update={"caveats": caveats}))
        assert result.problems == ["caveat 2 cites C96, which does not exist"]

    def test_claim_cites_unknown_source(self) -> None:
        # The dangling id also breaks the quotes/source_ids and verified-claim checks, so this
        # test only asserts that the reference problem is reported.
        world = World()
        brief = replace_claim(world.brief, "C1", source_ids=["S9"])
        result = world.validate(brief)
        assert result.m1_passed is False
        assert "C1 cites source S9, which does not exist" in result.problems


class TestEverySourceCited:
    def test_uncited_source(self) -> None:
        world = World()
        extra = Source(id="S3", title="x", url="https://x.example.com", publisher="x")
        brief = world.brief.model_copy(update={"sources": [*world.brief.sources, extra]})
        result = world.validate(brief)
        assert result.m1_passed is False
        assert result.problems == ["source S3 is not cited by any claim"]


class TestQuotesMatchSourceIds:
    def test_extra_quote(self) -> None:
        # The extra quote also differs from the verified candidate, so the verified-claim check
        # reports too; this test asserts the quotes/source_ids problem is among the problems.
        world = World()
        claim = world.brief.claims[0]
        quotes = [*claim.quotes, Quote(source_id="S2", text=quote_text(2))]
        result = world.validate(replace_claim(world.brief, "C1", quotes=quotes))
        assert result.m1_passed is False
        assert "C1 has 2 quotes for 1 source ids" in result.problems

    def test_quote_for_wrong_source(self) -> None:
        world = World()
        quotes = [Quote(source_id="S2", text=quote_text(1))]
        result = world.validate(replace_claim(world.brief, "C1", quotes=quotes))
        assert result.m1_passed is False
        assert "C1 quotes source S2 but cites S1" in result.problems


class TestQuotesReverified:
    def test_quote_missing_from_original_page_fails_m1_and_m3(self) -> None:
        world = World()
        world.sources[1] = source_doc("S2", [])  # S2's page no longer holds its quotes
        result = world.validate()
        assert result.m1_passed is False
        failed = {v.claim_id: v.reason for v in result.m3 if not v.passed}
        assert failed == {f"C{n}": "not_found" for n in (2, 4, 6, 8)}
        assert result.problems == [
            f"C{n} quote from S2 failed verification: not_found" for n in (2, 4, 6, 8)
        ]
        assert all(v.passed for v in result.m3 if v.claim_id in {"C1", "C3", "C5", "C7"})

    def test_quote_too_short_fails(self) -> None:
        world = World()
        short = "alpha1 beta1 gamma1"
        quotes = [Quote(source_id="S1", text=short)]
        world.merged[0] = replace(world.merged[0], quotes=quotes)
        result = world.validate(replace_claim(world.brief, "C1", quotes=quotes))
        assert result.m1_passed is False
        assert [(v.claim_id, v.reason) for v in result.m3 if not v.passed] == [("C1", "too_short")]


class TestClaimMatchesVerifiedCandidate:
    def test_text_changed(self) -> None:
        world = World()
        result = world.validate(replace_claim(world.brief, "C1", text="Something else."))
        assert result.m1_passed is False
        assert result.problems == ["C1 text differs from the cross-checked claim"]

    def test_unknown_claim_id(self) -> None:
        world = World()
        world.merged[0] = replace(world.merged[0], id="C50")
        result = world.validate()
        assert result.problems == ["C1 is not a cross-checked claim"]

    def test_quote_text_changed(self) -> None:
        world = World()
        altered = Quote(source_id="S1", text=quote_text(3))  # real, but not C1's quote
        result = world.validate(replace_claim(world.brief, "C1", quotes=[altered]))
        assert result.problems == ["C1 quotes differ from the cross-checked claim"]

    def test_source_ids_changed(self) -> None:
        world = World()
        # C1 quotes S1 but now claims to cite S2: only the verified-claim check objects.
        quotes = [Quote(source_id="S2", text=quote_text(1))]
        brief = replace_claim(world.brief, "C1", source_ids=["S2"], quotes=quotes)
        result = world.validate(brief)
        assert result.m1_passed is False
        assert "C1 source_ids differ from the cross-checked claim" in result.problems

    def test_disputed_text_may_wrap_the_verified_text(self) -> None:
        world = World()
        world.merged[0] = replace(world.merged[0], text="MRI shows it is true.", disputed=True)
        text = "According to Nature, MRI shows it is true."
        result = world.validate(replace_claim(world.brief, "C1", text=text, disputed=True))
        assert result.m1_passed is True
        assert result.problems == []

    def test_disputed_first_letter_case_is_ignored(self) -> None:
        world = World()
        world.merged[0] = replace(world.merged[0], text="Sleep helps memory.", disputed=True)
        text = "According to Dr X, sleep helps memory."
        result = world.validate(replace_claim(world.brief, "C1", text=text, disputed=True))
        assert result.problems == []

    def test_disputed_text_without_the_verified_text_fails(self) -> None:
        world = World()
        world.merged[0] = replace(world.merged[0], disputed=True)
        result = world.validate(
            replace_claim(world.brief, "C1", text="According to X, nothing.", disputed=True)
        )
        assert result.problems == ["C1 text does not contain the cross-checked claim"]

    def test_undisputed_text_must_be_exact(self) -> None:
        world = World()
        text = "According to X, fact number 1 is true."
        result = world.validate(replace_claim(world.brief, "C1", text=text))
        assert result.problems == ["C1 text differs from the cross-checked claim"]


class TestHookPotential:
    def test_hook_requires_corroborated(self) -> None:
        world = World()
        result = world.validate(replace_claim(world.brief, "C1", hook_potential=True))
        assert result.m1_passed is False
        assert result.problems == ["C1 has hook_potential but is not corroborated"]

    def test_hook_must_not_be_disputed(self) -> None:
        world = World()
        brief = replace_claim(corroborate(world), "C1", hook_potential=True, disputed=True)
        world.merged[0] = replace(world.merged[0], disputed=True)
        result = world.validate(brief)
        assert result.problems == ["C1 has hook_potential but is disputed"]

    def test_corroborated_undisputed_hook_is_fine(self) -> None:
        world = World()
        brief = replace_claim(corroborate(world), "C1", hook_potential=True)
        assert world.validate(brief).m1_passed is True


class TestSupport:
    def test_corroborated_across_two_origins_passes(self) -> None:
        world = World()
        result = world.validate(corroborate(world))
        assert result.m1_passed is True
        assert all(v.passed for v in result.m3)

    def test_two_sources_from_one_origin_cannot_be_corroborated(self) -> None:
        world = World()
        brief = corroborate(world)
        world.origin_of = {"S1": "same-work", "S2": "same-work"}
        result = world.validate(brief)
        assert result.m1_passed is False
        assert result.problems == ["C1 is corroborated but its sources span 1 origin(s)"]

    def test_two_independent_origins_cannot_be_single_source(self) -> None:
        world = World()
        brief = replace_claim(corroborate(world), "C1", support="single_source")
        result = world.validate(brief)
        assert result.problems == ["C1 is single_source but its sources span 2 origin(s)"]

    def test_one_source_cannot_be_corroborated(self) -> None:
        world = World()
        result = world.validate(replace_claim(world.brief, "C1", support="corroborated"))
        assert result.problems == ["C1 is corroborated but its sources span 1 origin(s)"]

    def test_source_missing_from_origin_map_counts_as_its_own_origin(self) -> None:
        world = World()
        brief = corroborate(world)
        world.origin_of = {}
        assert world.validate(brief).m1_passed is True

    def test_disputed_flag_must_match_cross_check(self) -> None:
        world = World()
        world.merged[0] = replace(world.merged[0], disputed=True)
        result = world.validate()
        assert "C1 disputed differs from the cross-checked claim" in result.problems


class TestOneQuotePerSource:
    def test_quote_of_a_corroborated_claim_is_checked_against_its_own_source(self) -> None:
        world = World()
        brief = corroborate(world)
        # C3's sentence is only on S1's page, so a quote of it "from S2" must fail.
        wrong = [
            Quote(source_id="S1", text=quote_text(1)),
            Quote(source_id="S2", text=quote_text(3)),
        ]
        world.merged[0] = replace(world.merged[0], quotes=wrong)
        result = world.validate(replace_claim(brief, "C1", quotes=wrong))
        assert result.m1_passed is False
        assert [(v.claim_id, v.reason) for v in result.m3 if not v.passed] == [("C1", "not_found")]
        assert result.problems == ["C1 quote from S2 failed verification: not_found"]

    def test_missing_quote_for_a_source(self) -> None:
        world = World()
        brief = corroborate(world)
        one = [brief.claims[0].quotes[0]]
        result = world.validate(replace_claim(brief, "C1", quotes=one))
        assert "C1 has 1 quotes for 2 source ids" in result.problems

    def test_source_listed_twice(self) -> None:
        world = World()
        brief = replace_claim(world.brief, "C1", source_ids=["S1", "S1"])
        result = world.validate(brief)
        assert "C1 lists source S1 more than once" in result.problems


class TestCounts:
    # The Brief model enforces these ranges, so they are reachable only through model_copy
    # (no validation), which is how a bug elsewhere could still produce such a brief.
    def test_too_few_claims(self) -> None:
        world = World()
        brief = world.brief.model_copy(update={"claims": world.brief.claims[:7]})
        result = world.validate(brief)
        assert result.m1_passed is False
        assert result.problems == ["7 claims (needs 8 to 15)"]

    def test_too_many_claims(self) -> None:
        world = World(claims=15)
        extra = replace(world.merged[0], id="C16", text="Fact 16.")
        world.merged.append(extra)
        claim = world.brief.claims[0].model_copy(update={"id": "C16", "text": "Fact 16."})
        brief = world.brief.model_copy(update={"claims": [*world.brief.claims, claim]})
        result = world.validate(brief)
        assert result.problems == ["16 claims (needs 8 to 15)"]

    def test_too_few_key_points(self) -> None:
        world = World()
        brief = world.brief.model_copy(update={"key_points": world.brief.key_points[:4]})
        assert world.validate(brief).problems == ["4 key points (needs 5 to 8)"]

    def test_too_many_key_points(self) -> None:
        world = World()
        points = [KeyPoint(id=f"K{i}", text="K.", claim_ids=["C3"]) for i in range(1, 10)]
        brief = world.brief.model_copy(update={"key_points": points})
        assert world.validate(brief).problems == ["9 key points (needs 5 to 8)"]


@pytest.mark.parametrize("claims", [8, 15])
def test_boundary_counts_are_valid(claims: int) -> None:
    assert World(claims=claims).validate().m1_passed is True
