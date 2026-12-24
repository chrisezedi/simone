"""Tests for the brief document models (schema v1)."""

from datetime import UTC, date, datetime

import pytest
from pydantic import ValidationError

from agents.research.pipeline.schemas import (
    GATED_QUESTION_SCHEMA_VERSION,
    GATED_SCHEMA_VERSION,
    QUESTION_SCHEMA_VERSION,
    Brief,
    Cited,
    Claim,
    GatedBrief,
    KeyPoint,
    Quote,
    Source,
)


def make_claim(n: int) -> Claim:
    return Claim(
        id=f"C{n}",
        text=f"claim {n}",
        quotes=[Quote(source_id="S1", text="a quote that is long enough to count")],
        source_ids=["S1"],
        support="single_source",
        disputed=False,
        hook_potential=False,
    )


def make_key_point(n: int) -> KeyPoint:
    return KeyPoint(id=f"K{n}", text=f"point {n}", claim_ids=["C1"])


def make_brief(claims: int = 8, key_points: int = 5) -> Brief:
    return Brief(
        topic="why we procrastinate",
        topic_type="evergreen",
        researched_at=datetime(2026, 11, 24, 12, 0, tzinfo=UTC),
        summary=Cited(text="summary", claim_ids=["C1"]),
        angle=Cited(text="angle", claim_ids=["C2"]),
        claims=[make_claim(n) for n in range(1, claims + 1)],
        key_points=[make_key_point(n) for n in range(1, key_points + 1)],
        caveats=[Cited(text="caveat", claim_ids=["C3"])],
        sources=[
            Source(
                id="S1",
                title="A source",
                url="https://example.com/a",
                publisher="example.com",
                author=None,
                published_date=None,
            )
        ],
    )


def test_brief_round_trips_json() -> None:
    brief = make_brief()

    restored = Brief.model_validate_json(brief.model_dump_json())

    assert restored == brief


def test_brief_round_trips_through_json_mode_dict() -> None:
    brief = make_brief()
    brief.sources[0].published_date = date(2025, 1, 2)
    brief.sources[0].author = "A. Writer"

    restored = Brief.model_validate(brief.model_dump(mode="json"))

    assert restored == brief
    assert restored.sources[0].published_date == date(2025, 1, 2)


@pytest.mark.parametrize("count", [7, 16])
def test_rejects_claim_counts_outside_8_to_15(count: int) -> None:
    with pytest.raises(ValidationError):
        make_brief(claims=count)


@pytest.mark.parametrize("count", [8, 15])
def test_accepts_claim_count_bounds(count: int) -> None:
    assert len(make_brief(claims=count).claims) == count


@pytest.mark.parametrize("count", [4, 9])
def test_rejects_key_point_counts_outside_5_to_8(count: int) -> None:
    with pytest.raises(ValidationError):
        make_brief(key_points=count)


@pytest.mark.parametrize("count", [5, 8])
def test_accepts_key_point_count_bounds(count: int) -> None:
    assert len(make_brief(key_points=count).key_points) == count


def test_cited_requires_a_claim_id() -> None:
    with pytest.raises(ValidationError):
        Cited(text="x", claim_ids=[])


def test_key_point_requires_a_claim_id() -> None:
    with pytest.raises(ValidationError):
        KeyPoint(id="K1", text="x", claim_ids=[])


def test_claim_requires_quotes_and_source_ids() -> None:
    quote = Quote(source_id="S1", text="q")
    with pytest.raises(ValidationError):
        Claim(
            id="C1", text="x", quotes=[], source_ids=["S1"],
            support="single_source", disputed=False, hook_potential=False,
        )  # fmt: skip
    with pytest.raises(ValidationError):
        Claim(
            id="C1", text="x", quotes=[quote], source_ids=[],
            support="single_source", disputed=False, hook_potential=False,
        )  # fmt: skip


def test_brief_requires_at_least_one_source() -> None:
    data = make_brief().model_dump(mode="json")
    data["sources"] = []
    with pytest.raises(ValidationError):
        Brief.model_validate(data)


def test_author_and_published_date_are_nullable() -> None:
    source = Source(
        id="S1", title="t", url="https://e.com", publisher="e.com",
        author=None, published_date=None,
    )  # fmt: skip

    assert source.author is None
    assert source.published_date is None


# --- schema v2: the gated brief ---------------------------------------------------------------


def test_gated_schema_version_is_2() -> None:
    assert GATED_SCHEMA_VERSION == 2


def test_every_v1_document_is_a_valid_gated_brief() -> None:
    document = make_brief().model_dump(mode="json")
    assert GatedBrief.model_validate(document).model_dump(mode="json") == document


def test_a_gated_brief_may_lack_summary_angle_and_key_points() -> None:
    document = make_brief().model_dump(mode="json")
    document.update(summary=None, angle=None, key_points=[])
    gated = GatedBrief.model_validate(document)
    assert (gated.summary, gated.angle, gated.key_points) == (None, None, [])
    with pytest.raises(ValidationError):
        Brief.model_validate(document)


def test_a_gated_brief_still_needs_8_to_15_claims_and_at_most_8_key_points() -> None:
    short = make_brief().model_dump(mode="json")
    short["claims"] = short["claims"][:7]
    with pytest.raises(ValidationError):
        GatedBrief.model_validate(short)
    document = make_brief().model_dump(mode="json")
    document["key_points"] = [make_key_point(n).model_dump() for n in range(1, 10)]
    with pytest.raises(ValidationError):
        GatedBrief.model_validate(document)


# --- an empty angle: new briefs answer a question instead -------------------------------------


def test_a_brief_may_have_no_angle() -> None:
    document = make_brief().model_dump(mode="json")
    document["angle"] = None
    assert Brief.model_validate(document).angle is None


# --- schema v3/v4: the question the brief answers, and its answer ------------------------------


def question_document() -> dict[str, object]:
    document = make_brief().model_dump(mode="json")
    document.update(
        angle=None,
        angle_question="Why do we put things off?",
        angle_source="simone",
        answer={"text": "Mostly to dodge bad feelings.", "claim_ids": ["C1"]},
    )
    return document


def test_question_schema_versions_are_3_ungated_and_4_gated() -> None:
    assert (QUESTION_SCHEMA_VERSION, GATED_QUESTION_SCHEMA_VERSION) == (3, 4)


def test_a_brief_and_a_gated_brief_carry_the_question_its_source_and_the_answer() -> None:
    brief = Brief.model_validate(question_document())
    gated = GatedBrief.model_validate(question_document())
    for parsed in (brief, gated):
        assert parsed.angle_question == "Why do we put things off?"
        assert parsed.angle_source == "simone"
        assert parsed.answer == Cited(text="Mostly to dodge bad feelings.", claim_ids=["C1"])


def test_an_old_brief_has_no_question_source_or_answer() -> None:
    old = make_brief().model_dump(mode="json")
    for parsed in (Brief.model_validate(old), GatedBrief.model_validate(old)):
        assert (parsed.angle_question, parsed.angle_source, parsed.answer) == (None, None, None)


def test_an_old_brief_dumps_without_question_keys_changing_its_values() -> None:
    old = make_brief().model_dump(mode="json")
    restored = GatedBrief.model_validate(old).model_dump(mode="json")
    assert {key: restored[key] for key in old} == old


@pytest.mark.parametrize("model", [Brief, GatedBrief])
def test_the_angle_source_is_the_owner_or_simone(model: type[Brief] | type[GatedBrief]) -> None:
    document = question_document()
    document["angle_source"] = "someone"
    with pytest.raises(ValidationError):
        model.model_validate(document)


@pytest.mark.parametrize("model", [Brief, GatedBrief])
def test_unknown_fields_are_still_rejected(model: type[Brief] | type[GatedBrief]) -> None:
    document = question_document()
    document["question"] = "Why?"
    with pytest.raises(ValidationError):
        model.model_validate(document)


# --- the main answer's fields (all optional, so stored briefs still read) ----------------------


@pytest.mark.parametrize("model", [Brief, GatedBrief])
def test_an_old_brief_has_no_answer_check_flag_and_its_facts_have_no_job(
    model: type[Brief] | type[GatedBrief],
) -> None:
    parsed = model.model_validate(make_brief().model_dump(mode="json"))
    assert parsed.answer_is_checked is False
    assert all(claim.job is None for claim in parsed.claims)


@pytest.mark.parametrize("job", ["explains", "proves", "enriches", "challenges"])
def test_a_fact_may_have_one_of_the_four_jobs(job: str) -> None:
    document = make_claim(1).model_dump(mode="json")
    document["job"] = job
    assert Claim.model_validate(document).job == job


def test_a_fact_job_must_be_one_of_the_four() -> None:
    document = make_claim(1).model_dump(mode="json")
    document["job"] = "decorates"
    with pytest.raises(ValidationError):
        Claim.model_validate(document)


@pytest.mark.parametrize("model", [Brief, GatedBrief])
def test_a_brief_can_say_its_answer_was_checked(model: type[Brief] | type[GatedBrief]) -> None:
    document = question_document()
    document["answer_is_checked"] = True
    assert model.model_validate(document).answer_is_checked is True
