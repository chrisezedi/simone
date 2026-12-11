"""Tests for building a scriptwriter/v2/dev item from a v1 item (spec 2026-12-01, ADR 0023).

The airplane mode brief is the real one: the owner graded C16 and C18 false. Its summary cites
C18 and key point K3 cites C16 and C18, so the gate's rule removes those too.
"""

import json

import pytest
from langfuse.api import DatasetItem
from pydantic import JsonValue

from agents.research.pipeline.schemas import Cited, GatedBrief
from agents.scriptwriter.brief_to_model_input import validate_brief
from agents.scriptwriter.dataset_v2 import (
    DatasetV2BuildError,
    build_dataset_v2_item,
    remove_facts_from_gated_brief,
)
from tests.scriptwriter.test_brief_to_model_input import airplane_mode_brief

V1_ITEM_ID = "scriptwriter-v1-b_01M89GWFSM1CHD0ZMXS6Y4FNPW"


def make_v1_item(brief: JsonValue, metadata: dict[str, JsonValue]) -> DatasetItem:
    return DatasetItem.model_validate(
        {
            "id": V1_ITEM_ID,
            "status": "ACTIVE",
            "input": brief,
            "expected_output": None,
            "metadata": metadata,
            "dataset_id": "v1-dataset-id",
            "dataset_name": "scriptwriter/v1/dev",
            "created_at": "2026-11-30T12:03:01Z",
            "updated_at": "2026-11-30T12:03:01Z",
            "media_references": [],
        }
    )


def airplane_mode_v1_item() -> DatasetItem:
    return make_v1_item(
        airplane_mode_brief(),
        {
            "source": "experiment",
            "facts_graded_false_by_owner": '["C16","C18"]',
            "facts_removed_by_judges": "[]",
        },
    )


# --- removing facts by the gate's rule ------------------------------------------------------------


def test_removing_facts_drops_them_and_everything_that_cited_them() -> None:
    brief = validate_brief(airplane_mode_brief())

    new_brief, removed_parts = remove_facts_from_gated_brief(brief, {"C16", "C18"})

    remaining_fact_ids = [fact.id for fact in new_brief.claims]
    assert "C16" not in remaining_fact_ids
    assert "C18" not in remaining_fact_ids
    assert len(remaining_fact_ids) == 11
    assert new_brief.summary is None  # it cited C18
    assert "K3" not in [key_point.id for key_point in new_brief.key_points]
    assert new_brief.caveats == brief.caveats  # no caveat cites C16 or C18
    assert removed_parts.fact_ids == ("C16", "C18")
    assert removed_parts.was_summary_removed
    assert not removed_parts.was_angle_removed
    assert removed_parts.key_point_ids == ("K3",)
    assert removed_parts.caveat_texts == ()
    assert removed_parts.source_ids == ()


def test_a_caveat_citing_a_removed_fact_is_dropped_whole_and_reported() -> None:
    # Never "fixed" by taking the ID out: its wording may carry the fact (the gate's rule).
    brief = validate_brief(airplane_mode_brief())

    new_brief, removed_parts = remove_facts_from_gated_brief(brief, {"C21"})

    assert all("C21" not in caveat.claim_ids for caveat in new_brief.caveats)
    assert len(removed_parts.caveat_texts) == 1


def test_a_source_no_remaining_fact_cites_is_dropped_and_reported() -> None:
    brief = validate_brief(airplane_mode_brief())
    source_ids_cited_only_by_c21: set[str] = set()
    for fact in brief.claims:
        if fact.id == "C21":
            source_ids_cited_only_by_c21 |= set(fact.source_ids)
    for fact in brief.claims:
        if fact.id != "C21":
            source_ids_cited_only_by_c21 -= set(fact.source_ids)

    new_brief, removed_parts = remove_facts_from_gated_brief(brief, {"C21"})

    assert set(removed_parts.source_ids) == source_ids_cited_only_by_c21
    remaining_source_ids = {source.id for source in new_brief.sources}
    assert not remaining_source_ids & source_ids_cited_only_by_c21


def test_removing_nothing_changes_nothing() -> None:
    brief = validate_brief(airplane_mode_brief())

    new_brief, removed_parts = remove_facts_from_gated_brief(brief, set())

    assert new_brief == brief
    assert removed_parts.is_empty


# --- building the v2 item -------------------------------------------------------------------------


def test_the_v2_item_has_a_v2_id_the_cleaned_brief_and_the_owner_note() -> None:
    v2_item = build_dataset_v2_item(airplane_mode_v1_item())

    assert v2_item.item_id == "scriptwriter-v2-b_01M89GWFSM1CHD0ZMXS6Y4FNPW"
    new_brief = validate_brief(v2_item.brief)
    assert "C16" not in [fact.id for fact in new_brief.claims]
    assert v2_item.metadata["facts_removed_by_owner"] == ["C16", "C18"]
    assert "facts_graded_false_by_owner" not in v2_item.metadata
    # Everything else in v1's metadata is kept.
    assert v2_item.metadata["source"] == "experiment"
    assert v2_item.metadata["facts_removed_by_judges"] == "[]"


def test_an_owner_false_fact_not_in_the_brief_is_not_reported_as_removed() -> None:
    # WeatherNext's C9 was graded false by the owner, but the judges had already removed it.
    v1_item = make_v1_item(airplane_mode_brief(), {"facts_graded_false_by_owner": '["C99"]'})

    v2_item = build_dataset_v2_item(v1_item)

    assert v2_item.metadata["facts_removed_by_owner"] == []
    assert v2_item.removed_parts.is_empty


def test_a_brief_left_unreadable_for_the_scriptwriter_stops_the_build() -> None:
    # Removing all but a few facts leaves fewer than the 8 a gated brief needs.
    all_fact_ids = [fact.id for fact in validate_brief(airplane_mode_brief()).claims]
    v1_item = make_v1_item(
        airplane_mode_brief(), {"facts_graded_false_by_owner": json.dumps(all_fact_ids[:10])}
    )

    with pytest.raises(DatasetV2BuildError, match=V1_ITEM_ID):
        build_dataset_v2_item(v1_item)


def test_an_unreadable_v1_brief_stops_the_build() -> None:
    with pytest.raises(DatasetV2BuildError, match=V1_ITEM_ID):
        build_dataset_v2_item(make_v1_item({"not": "a brief"}, {}))


# --- briefs that answer a question ----------------------------------------------------------------


def airplane_mode_brief_with_answer(answer_fact_ids: list[str]) -> GatedBrief:
    brief = validate_brief(airplane_mode_brief())
    return brief.model_copy(
        update={
            "angle": None,
            "angle_question": "What does airplane mode turn off?",
            "angle_source": "simone",
            "answer": Cited(text="Mostly the cellular radio.", claim_ids=answer_fact_ids),
        }
    )


def test_an_answer_citing_a_removed_fact_is_dropped_and_the_question_is_kept() -> None:
    brief = airplane_mode_brief_with_answer(["C9", "C16"])

    new_brief, removed_parts = remove_facts_from_gated_brief(brief, {"C16", "C18"})

    assert new_brief.answer is None
    assert removed_parts.was_answer_removed
    assert new_brief.angle_question == "What does airplane mode turn off?"
    assert new_brief.angle_source == "simone"


def test_an_answer_citing_kept_facts_stays() -> None:
    brief = airplane_mode_brief_with_answer(["C9"])

    new_brief, removed_parts = remove_facts_from_gated_brief(brief, {"C16", "C18"})

    assert new_brief.answer == brief.answer
    assert not removed_parts.was_answer_removed
