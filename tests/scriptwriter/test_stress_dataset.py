"""Tests for gating one stress topic's brief and building its scriptwriter/stress-test item.

The gate itself is faked: these tests check what the builder does with each ending, not the
judges (``tests/pipeline/test_gate.py`` covers those). Postgres is faked too.
"""

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime

import pytest
from pydantic import JsonValue

from agents.research.pipeline.gate import (
    INVALID_BRIEF,
    Ending,
    FactResult,
    GateResult,
    remove_facts,
)
from agents.research.pipeline.schemas import Brief, GatedBrief
from agents.scriptwriter.brief_to_model_input import build_model_input_from_brief
from agents.scriptwriter.stress_dataset import (
    STRESS_SCRIPTWRITER_ITEM_ID_PREFIX,
    StressTopicInRun,
    gate_stress_topic,
    sort_brief_for_gate,
)
from core.db.briefs_repo import BriefRecord, Status
from tests.scriptwriter.test_brief_to_model_input import airplane_mode_brief

AIRPLANE_MODE_BRIEF_ID = "b_airplane"
AIRPLANE_MODE_TRACE_ID = "trace-airplane"
SIMONE_RUN_NAME = "simone-stress-test-round-1 - 2026-12-02T10:00:00.000Z"
AIRPLANE_MODE_PAGES = {"S1": "page one text", "S2": "page two text"}


# --- building briefs, records and gate results ----------------------------------------------------


def make_topic_in_run(trace_id: str | None = AIRPLANE_MODE_TRACE_ID) -> StressTopicInRun:
    return StressTopicInRun(
        dataset_item_id="stress-r1-does-airplane-mode-turn-off",
        topic="Does airplane mode turn off Bluetooth?",
        kind="technical_jargon",
        round_number=1,
        trace_id=trace_id,
    )


def make_brief_record(
    *,
    status: Status = "complete",
    passed: bool | None = True,
    brief: JsonValue | None = None,
) -> BriefRecord:
    brief_json = airplane_mode_brief() if brief is None else brief
    created_at = datetime(2026, 12, 2, 10, 0, tzinfo=UTC)
    return BriefRecord(
        id=AIRPLANE_MODE_BRIEF_ID,
        topic="Does airplane mode turn off Bluetooth?",
        origin="experiment",
        topic_type="evergreen",
        status=status,
        passed=passed,
        error_detail=None if status == "complete" else "Simone stopped",
        schema_version=1,
        rulebook_version=1,
        created_at=created_at,
        updated_at=created_at,
        pins=None,
        brief=GatedBrief.model_validate(brief_json) if status == "complete" else None,
    )


def make_gate_result(
    brief: Brief,
    *,
    ending: Ending,
    removed_fact_ids: frozenset[str] = frozenset(),
    unsure_fact_ids: frozenset[str] = frozenset(),
    kept_fact_count: int | None = None,
) -> GateResult:
    """A gate result as ``run_gate`` would return it, with the facts' outcomes set by hand."""
    fact_results: list[FactResult] = []
    for claim in brief.claims:
        if claim.id in removed_fact_ids:
            fact_results.append(FactResult(claim, None, None, "removed", "the check failed it"))
        elif claim.id in unsure_fact_ids:
            fact_results.append(FactResult(claim, None, None, "unsure", None))
        else:
            fact_results.append(FactResult(claim, None, None, "kept", None))
    if kept_fact_count is not None:
        # For an insufficient ending: every fact past the first ``kept_fact_count`` is removed.
        fact_results = [
            fact_result
            if position < kept_fact_count
            else FactResult(fact_result.claim, None, None, "removed", "the check failed it")
            for position, fact_result in enumerate(fact_results)
        ]
    if ending == "passed":
        gated_brief = remove_facts(brief, set(removed_fact_ids))
        return GateResult("passed", fact_results, gated_brief, [], None, {})
    if ending == "insufficient":
        return GateResult("insufficient", fact_results, None, [], None, {})
    return GateResult("error", fact_results, None, [], "fact check could not run: Exa 503", {})


@dataclass
class FakeSimoneBriefReader:
    """Postgres, read only: the saved page texts of each brief."""

    page_texts_by_brief_id: dict[str, dict[str, str]] = field(
        default_factory=lambda: {AIRPLANE_MODE_BRIEF_ID: dict(AIRPLANE_MODE_PAGES)}
    )
    page_reads: list[str] = field(default_factory=list)
    read_error: Exception | None = None

    def read_page_texts_by_source_id(self, brief_id: str) -> dict[str, str]:
        self.page_reads.append(brief_id)
        if self.read_error is not None:
            raise self.read_error
        return self.page_texts_by_brief_id.get(brief_id, {})


@dataclass(frozen=True)
class GateCall:
    brief: Brief
    topic: str
    pages: Mapping[str, str]


@dataclass
class FakeGate:
    """Records each call and returns a result made from the brief it was given."""

    ending: Ending = "passed"
    removed_fact_ids: frozenset[str] = frozenset()
    unsure_fact_ids: frozenset[str] = frozenset()
    kept_fact_count: int | None = None
    error_to_raise: Exception | None = None
    calls: list[GateCall] = field(default_factory=list)

    def __call__(self, brief: Brief, *, topic: str, pages: Mapping[str, str]) -> GateResult:
        self.calls.append(GateCall(brief, topic, pages))
        if self.error_to_raise is not None:
            raise self.error_to_raise
        return make_gate_result(
            brief,
            ending=self.ending,
            removed_fact_ids=self.removed_fact_ids,
            unsure_fact_ids=self.unsure_fact_ids,
            kept_fact_count=self.kept_fact_count,
        )


# --- sorting a brief before the gate --------------------------------------------------------------


@pytest.mark.parametrize("status", ["error", "insufficient"])
def test_a_brief_simone_did_not_complete_is_not_complete(status: Status) -> None:
    assert sort_brief_for_gate(make_brief_record(status=status, passed=None)) == "not complete"


def test_a_complete_brief_that_failed_the_format_check_is_sorted_as_such() -> None:
    assert sort_brief_for_gate(make_brief_record(passed=False)) == "failed format check"


def test_a_complete_brief_that_passed_the_format_check_is_ready_for_the_gate() -> None:
    assert sort_brief_for_gate(make_brief_record()) == "ready for the gate"


def test_a_topic_with_no_brief_found_is_sorted_as_such() -> None:
    assert sort_brief_for_gate(None) == "no brief found"


# --- topics that never reach the gate -------------------------------------------------------------


@pytest.mark.parametrize("status", ["error", "insufficient"])
def test_a_brief_simone_did_not_complete_is_never_gated(status: Status) -> None:
    fake_gate = FakeGate()

    outcome = gate_stress_topic(
        make_topic_in_run(),
        make_brief_record(status=status, passed=None),
        brief_reader=FakeSimoneBriefReader(),
        run_gate_on_brief=fake_gate,
        simone_run_name=SIMONE_RUN_NAME,
    )

    assert fake_gate.calls == []
    assert outcome.simone_status == status
    assert outcome.gate_ending == "not gated"
    assert outcome.readiness == "not complete"
    assert outcome.dataset_item is None
    assert outcome.problem is None


def test_a_brief_that_failed_the_format_check_is_never_gated() -> None:
    fake_gate = FakeGate()

    outcome = gate_stress_topic(
        make_topic_in_run(),
        make_brief_record(passed=False),
        brief_reader=FakeSimoneBriefReader(),
        run_gate_on_brief=fake_gate,
        simone_run_name=SIMONE_RUN_NAME,
    )

    assert fake_gate.calls == []
    assert outcome.gate_ending == "not gated"
    assert outcome.readiness == "failed format check"
    assert outcome.dataset_item is None


def test_a_topic_with_no_brief_is_never_gated() -> None:
    fake_gate = FakeGate()

    outcome = gate_stress_topic(
        make_topic_in_run(),
        None,
        brief_reader=FakeSimoneBriefReader(),
        run_gate_on_brief=fake_gate,
        simone_run_name=SIMONE_RUN_NAME,
    )

    assert fake_gate.calls == []
    assert outcome.simone_status == "no brief found"
    assert outcome.gate_ending == "not gated"


# --- the gate on a ready brief --------------------------------------------------------------------


def test_the_gate_gets_the_full_brief_its_topic_and_the_pages_simone_saved() -> None:
    fake_gate = FakeGate()
    brief_reader = FakeSimoneBriefReader({AIRPLANE_MODE_BRIEF_ID: dict(AIRPLANE_MODE_PAGES)})

    gate_stress_topic(
        make_topic_in_run(),
        make_brief_record(),
        brief_reader=brief_reader,
        run_gate_on_brief=fake_gate,
        simone_run_name=SIMONE_RUN_NAME,
    )

    assert len(fake_gate.calls) == 1
    gate_call = fake_gate.calls[0]
    assert gate_call.brief == Brief.model_validate(airplane_mode_brief())
    assert gate_call.topic == "Does airplane mode turn off Bluetooth?"
    assert dict(gate_call.pages) == AIRPLANE_MODE_PAGES
    assert brief_reader.page_reads == [AIRPLANE_MODE_BRIEF_ID]


def test_a_passed_brief_becomes_an_item_with_its_fixed_id_gated_brief_and_metadata() -> None:
    fake_gate = FakeGate(removed_fact_ids=frozenset({"C16"}), unsure_fact_ids=frozenset({"C18"}))

    outcome = gate_stress_topic(
        make_topic_in_run(),
        make_brief_record(),
        brief_reader=FakeSimoneBriefReader(),
        run_gate_on_brief=fake_gate,
        simone_run_name=SIMONE_RUN_NAME,
    )

    assert outcome.gate_ending == "passed"
    assert outcome.facts_kept == 11
    assert outcome.facts_removed == 1
    assert outcome.facts_judged == 13
    assert outcome.problem is None
    dataset_item = outcome.dataset_item
    assert dataset_item is not None
    assert dataset_item.item_id == "scriptwriter-stress-b_airplane"
    assert dataset_item.item_id.startswith(STRESS_SCRIPTWRITER_ITEM_ID_PREFIX)
    gated_brief = GatedBrief.model_validate(dataset_item.brief)
    assert "C16" not in {fact.id for fact in gated_brief.claims}
    assert "C18" in {fact.id for fact in gated_brief.claims}
    assert dataset_item.metadata == {
        "origin": "experiment",
        "round": 1,
        "kind": "technical_jargon",
        "simone_run": SIMONE_RUN_NAME,
        "facts_removed_by_judges": ["C16"],
        "facts_unsure_by_judges": ["C18"],
    }


def test_a_passed_brief_item_can_be_read_by_the_scriptwriters_input_builder() -> None:
    outcome = gate_stress_topic(
        make_topic_in_run(),
        make_brief_record(),
        brief_reader=FakeSimoneBriefReader(),
        run_gate_on_brief=FakeGate(),
        simone_run_name=SIMONE_RUN_NAME,
    )

    assert outcome.dataset_item is not None
    assert "airplane mode" in build_model_input_from_brief(outcome.dataset_item.brief)


def test_an_insufficient_gate_ending_writes_no_item_and_counts_the_facts_kept() -> None:
    outcome = gate_stress_topic(
        make_topic_in_run(),
        make_brief_record(),
        brief_reader=FakeSimoneBriefReader(),
        run_gate_on_brief=FakeGate(ending="insufficient", kept_fact_count=5),
        simone_run_name=SIMONE_RUN_NAME,
    )

    assert outcome.gate_ending == "insufficient"
    assert outcome.facts_kept == 5
    assert outcome.facts_removed == 8
    assert outcome.facts_judged == 13
    assert outcome.dataset_item is None
    assert outcome.problem is None


def test_a_gate_error_writes_no_item_and_says_what_went_wrong() -> None:
    outcome = gate_stress_topic(
        make_topic_in_run(),
        make_brief_record(),
        brief_reader=FakeSimoneBriefReader(),
        run_gate_on_brief=FakeGate(ending="error"),
        simone_run_name=SIMONE_RUN_NAME,
    )

    assert outcome.gate_ending == "error"
    assert outcome.dataset_item is None
    assert outcome.problem == "fact check could not run: Exa 503"


def test_an_unexpected_gate_failure_is_that_topics_error_without_its_message() -> None:
    outcome = gate_stress_topic(
        make_topic_in_run(),
        make_brief_record(),
        brief_reader=FakeSimoneBriefReader(),
        run_gate_on_brief=FakeGate(error_to_raise=RuntimeError("secret response body")),
        simone_run_name=SIMONE_RUN_NAME,
    )

    assert outcome.gate_ending == "error"
    assert outcome.dataset_item is None
    assert outcome.problem is not None
    assert "RuntimeError" in outcome.problem
    assert "secret response body" not in outcome.problem


def test_a_saved_brief_that_is_not_a_full_brief_is_that_topics_error_and_is_not_gated() -> None:
    # A brief with no summary is a valid gated brief but not a brief the gate can take.
    brief_without_summary = airplane_mode_brief()
    brief_without_summary["summary"] = None
    fake_gate = FakeGate()

    outcome = gate_stress_topic(
        make_topic_in_run(),
        make_brief_record(brief=brief_without_summary),
        brief_reader=FakeSimoneBriefReader(),
        run_gate_on_brief=fake_gate,
        simone_run_name=SIMONE_RUN_NAME,
    )

    assert fake_gate.calls == []
    assert outcome.gate_ending == "error"
    assert outcome.problem is not None
    assert "b_airplane" in outcome.problem


def test_a_passed_brief_the_scriptwriter_cant_read_is_that_topics_error() -> None:
    # The gate's invalid-brief check makes this rare; it would be a gate bug, so it is reported,
    # not written.
    def gate_returning_an_unreadable_brief(
        brief: Brief, *, topic: str, pages: Mapping[str, str]
    ) -> GateResult:
        passed_result = make_gate_result(brief, ending="passed")
        assert passed_result.brief is not None
        # Only the first source is left, so quotes citing the others point nowhere.
        first_source_only = passed_result.brief.sources[:1]
        unreadable_brief = passed_result.brief.model_copy(update={"sources": first_source_only})
        return GateResult("passed", passed_result.facts, unreadable_brief, [], None, {})

    outcome = gate_stress_topic(
        make_topic_in_run(),
        make_brief_record(),
        brief_reader=FakeSimoneBriefReader(),
        run_gate_on_brief=gate_returning_an_unreadable_brief,
        simone_run_name=SIMONE_RUN_NAME,
    )

    assert outcome.gate_ending == "passed"
    assert outcome.dataset_item is None
    assert outcome.problem is not None
    assert "scriptwriter couldn't read" in outcome.problem
    assert INVALID_BRIEF not in outcome.problem


def test_a_brief_whose_pages_cant_be_read_is_that_topics_error_and_is_not_gated() -> None:
    fake_gate = FakeGate()
    brief_reader = FakeSimoneBriefReader(read_error=RuntimeError("password=secret"))

    outcome = gate_stress_topic(
        make_topic_in_run(),
        make_brief_record(),
        brief_reader=brief_reader,
        run_gate_on_brief=fake_gate,
        simone_run_name=SIMONE_RUN_NAME,
    )

    assert fake_gate.calls == []
    assert outcome.gate_ending == "error"
    assert outcome.problem is not None
    assert "RuntimeError" in outcome.problem
    assert "secret" not in outcome.problem


def test_a_brief_with_no_saved_pages_is_not_gated_so_no_money_is_spent_on_it() -> None:
    fake_gate = FakeGate()

    outcome = gate_stress_topic(
        make_topic_in_run(),
        make_brief_record(),
        brief_reader=FakeSimoneBriefReader(page_texts_by_brief_id={}),
        run_gate_on_brief=fake_gate,
        simone_run_name=SIMONE_RUN_NAME,
    )

    assert fake_gate.calls == []
    assert outcome.gate_ending == "error"
    assert outcome.problem is not None
    assert "no pages" in outcome.problem
