"""M2 eval: quotes found on the page Simone read, passages judged by Jev, at-least-half rule."""

from dataclasses import dataclass, field

import pytest

from agents.research.evals.judges.grounding import (
    GroundingResult,
    QuoteResult,
    QuoteStatus,
    ground_claim,
    passage_for,
    verdict_for,
)
from agents.research.pipeline.jev import JevError
from agents.research.pipeline.schemas import Claim, Quote

FACT = "Honey bees can see ultraviolet light."
Q1 = "Honey bees can see ultraviolet light patterns on many flowers that humans cannot see"
Q2 = "Bees are able to perceive ultraviolet wavelengths that are invisible to people"


@dataclass
class FakeJev:
    nouls: list[float]
    calls: list[tuple[str, list[str]]] = field(default_factory=list)
    error: JevError | None = None

    def support(self, claim: str, passages: list[str]) -> list[float]:
        self.calls.append((claim, passages))
        if self.error is not None:
            raise self.error
        return self.nouls[: len(passages)]


def claim(*quotes: tuple[str, str]) -> Claim:
    return Claim(
        id="C1",
        text=FACT,
        quotes=[Quote(source_id=s, text=q) for s, q in quotes],
        source_ids=[s for s, _ in quotes],
        support="corroborated" if len(quotes) > 1 else "single_source",
        disputed=False,
        hook_potential=False,
    )


@pytest.mark.parametrize(
    ("statuses", "verdict"),
    [
        (["backs"], "pass"),
        (["doesnt"], "fail"),
        (["unsure"], "unsure"),
        (["backs", "doesnt"], "pass"),  # 1 of 2 is half: enough
        (["doesnt", "not_found"], "fail"),
        (["backs", "doesnt", "doesnt"], "fail"),  # 1 of 3 is under half
        (["backs", "backs", "doesnt"], "pass"),
        (["backs", "unsure", "unsure"], "unsure"),  # the unsure ones could tip it
        (["backs", "doesnt", "doesnt", "unsure"], "unsure"),
        (["backs", "backs", "doesnt", "doesnt"], "pass"),
        (["backs", "backs", "backs", "doesnt", "doesnt"], "pass"),
        (["backs", "backs", "doesnt", "doesnt", "doesnt"], "fail"),
    ],
)
def test_at_least_half_of_the_quotes_must_clearly_back_the_fact(
    statuses: list[QuoteStatus], verdict: str
) -> None:
    assert verdict_for(statuses) == verdict


def test_the_passage_is_the_quotes_paragraph() -> None:
    page = f"Intro paragraph.\n\nIn lab tests, {Q1}. That was surprising.\n\nAnother paragraph."
    assert passage_for(Q1, page) == f"in lab tests, {Q1}. That was surprising."


def test_a_long_paragraph_is_cut_to_whole_sentences_around_the_quote() -> None:
    before = " ".join(f"Earlier sentence {n} about something else." for n in range(60))
    after = " ".join(f"Later sentence {n} about other things." for n in range(60))
    page = f"{before} In lab tests, {Q1}. {after}"
    passage = passage_for(Q1, page, size=400)
    assert passage is not None
    assert Q1 in passage
    assert "In lab tests" in passage  # the qualifier just before the quote is kept
    assert len(passage) <= 400
    assert passage.endswith(".")


def test_a_quote_not_on_the_page_has_no_passage() -> None:
    assert passage_for(Q1, "A page about something else entirely.") is None


def test_case_whitespace_and_curly_quotes_are_ignored() -> None:
    page = "BEES\u2019 eyes:   " + Q1.replace("see", "see\n", 1)
    assert passage_for(Q1.lower(), page) is not None


def test_one_jev_request_for_the_found_quotes_and_the_count_in_the_comment() -> None:
    pages = {"S1": f"Intro.\n\n{Q1}.", "S2": f"{Q2}.", "S3": "Nothing relevant."}
    jev = FakeJev([0.95, 0.1])
    result = ground_claim(
        claim(("S1", Q1), ("S2", Q2), ("S3", "Bees love flowers a lot today")), pages, jev
    )
    assert [(q.source_id, q.status) for q in result.quotes] == [
        ("S1", "backs"),
        ("S2", "doesnt"),
        ("S3", "not_found"),
    ]
    assert result.verdict == "fail"  # 1 of 3
    [(fact, passages)] = jev.calls
    assert fact == FACT
    assert len(passages) == 2
    comment = result.comment({"S1": "a.org", "S2": "b.org", "S3": "c.org"})
    assert comment.split("\n") == [
        "1 of 3 quotes back it",
        "S2 (b.org): doesn't back it (0.10)",
        "S3 (c.org): not found on the page",
    ]


def test_no_jev_call_when_no_quote_is_found() -> None:
    jev = FakeJev([])
    result = ground_claim(claim(("S1", Q1)), {"S1": "Unrelated."}, jev)
    assert (result.verdict, jev.calls) == ("fail", [])


def test_a_missing_page_never_fails_the_fact() -> None:
    jev = FakeJev([0.1])
    result = ground_claim(claim(("S1", Q1), ("S2", Q2)), {"S1": Q1}, jev)
    assert [q.status for q in result.quotes] == ["doesnt", "no_page"]
    assert result.verdict == "unsure"


def test_jev_failure_is_raised_for_the_caller() -> None:
    jev = FakeJev([], error=JevError("http 503"))
    with pytest.raises(JevError):
        ground_claim(claim(("S1", Q1)), {"S1": Q1}, jev)


def test_backing_counts_only_clear_quotes() -> None:
    result = GroundingResult(
        "C1",
        "unsure",
        [QuoteResult("S1", "backs", 0.9), QuoteResult("S2", "unsure", 0.5)],
    )
    assert result.backing == 1
    assert result.comment({"S1": "a", "S2": "b"}) == "1 of 2 quotes back it\nS2 (b): unsure (0.50)"
