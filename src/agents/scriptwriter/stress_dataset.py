"""Gate one stress topic's brief and build its ``scriptwriter/stress-test`` item (ADR 0026).

Why the gate runs here: Simone's experiment runs skip the gate, which only gates API briefs. The
stress briefs are experiment briefs, so this builder puts each one through the same ``run_gate``
and judges production uses, with the web pages Simone saved in that run. Without the gate,
Simone's own mistakes would end up in the scriptwriter's briefs and look like the scriptwriter's.

Each topic is sorted first, so no money is spent on a brief that can't pass:
- ``not complete``: Simone ended the brief as ``error`` or ``insufficient``;
- ``failed format check``: Simone completed it, but ``passed`` (the M1 format check) is false;
- ``ready for the gate``: the gate runs on it.

A passed brief becomes one dataset item under a fixed ID ("scriptwriter-stress-<brief id>"),
after the scriptwriter's own input builder has read it. The gate's result is never written back
to Postgres: these briefs stay experiment briefs, and the dataset item is the record.

This module only gates and builds; ``scripts.create_scriptwriter_stress_dataset`` reads the
Simone run, prints the results and writes the dataset.
"""

from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import Literal, Protocol

from pydantic import JsonValue, ValidationError

from agents.research.pipeline.gate import GateResult
from agents.research.pipeline.schemas import Brief
from agents.scriptwriter.brief_to_model_input import InvalidBriefError, build_model_input_from_brief
from agents.scriptwriter.review_page_data import (
    FACTS_REMOVED_BY_JUDGES_KEY,
    FACTS_UNSURE_BY_JUDGES_KEY,
)
from core.db.briefs_repo import BriefRecord

STRESS_SCRIPTWRITER_ITEM_ID_PREFIX = "scriptwriter-stress-"
# Every stress brief comes from a Simone experiment run, never from the API.
EXPERIMENT_ORIGIN = "experiment"

# Simone's status when there is no brief to read: the topic isn't in the run, or the run's trace
# matches no saved brief.
NOT_IN_RUN = "not in this run"
NO_BRIEF_FOUND = "no brief found"

ReadinessForGate = Literal[
    "no brief found", "not complete", "failed format check", "ready for the gate"
]
GateEndingForTopic = Literal["passed", "insufficient", "error", "not gated"]


class SimoneBriefPages(Protocol):
    """Reads the pages Simone saved for a brief (Postgres, read only; tests pass a fake)."""

    def read_page_texts_by_source_id(self, brief_id: str) -> dict[str, str]: ...


class GateRunner(Protocol):
    """``run_gate`` with the production judges already chosen (tests pass a fake)."""

    def __call__(self, brief: Brief, *, topic: str, pages: Mapping[str, str]) -> GateResult: ...


@dataclass(frozen=True)
class StressTopicInRun:
    """One topic of ``simone/scriptwriter-stress-test`` and the trace of its item in the run."""

    dataset_item_id: str  # "stress-r1-<slug>"
    topic: str
    kind: str
    round_number: int
    trace_id: str | None  # None when the run has no item for this topic


@dataclass(frozen=True)
class StressDatasetItem:
    """One item of scriptwriter/stress-test, ready to be written to Langfuse."""

    item_id: str  # "scriptwriter-stress-<simone brief id>"
    brief: JsonValue  # the gated brief, as JSON
    metadata: dict[str, JsonValue]


@dataclass(frozen=True)
class StressTopicOutcome:
    """What happened to one topic: Simone's status, the gate's ending, and the item to write."""

    topic: str
    kind: str
    simone_status: str  # the brief's status, NOT_IN_RUN or NO_BRIEF_FOUND
    readiness: ReadinessForGate
    gate_ending: GateEndingForTopic
    facts_kept: int  # facts that passed both judges (unsure ones don't count, as in the gate)
    facts_removed: int
    facts_judged: int
    problem: str | None  # why a gated brief has no item; safe to print
    dataset_item: StressDatasetItem | None  # only for a passed brief the scriptwriter can read


def sort_brief_for_gate(brief_record: BriefRecord | None) -> ReadinessForGate:
    """Whether the gate should run on this brief, and if not, why."""
    if brief_record is None:
        return "no brief found"
    if brief_record.status != "complete" or brief_record.brief is None:
        return "not complete"
    if brief_record.passed is not True:
        return "failed format check"
    return "ready for the gate"


def read_simone_status(topic_in_run: StressTopicInRun, brief_record: BriefRecord | None) -> str:
    """The brief's status in Postgres, or why there is none."""
    if brief_record is not None:
        return brief_record.status
    if topic_in_run.trace_id is None:
        return NOT_IN_RUN
    return NO_BRIEF_FOUND


def describe_topic_before_gate(
    topic_in_run: StressTopicInRun, brief_record: BriefRecord | None
) -> StressTopicOutcome:
    """The topic as it stands before any gate call: Simone's status and whether it is ready.
    The dry run prints this; ``gate_stress_topic`` starts from it."""
    return StressTopicOutcome(
        topic=topic_in_run.topic,
        kind=topic_in_run.kind,
        simone_status=read_simone_status(topic_in_run, brief_record),
        readiness=sort_brief_for_gate(brief_record),
        gate_ending="not gated",
        facts_kept=0,
        facts_removed=0,
        facts_judged=0,
        problem=None,
        dataset_item=None,
    )


def gate_stress_topic(
    topic_in_run: StressTopicInRun,
    brief_record: BriefRecord | None,
    *,
    brief_reader: SimoneBriefPages,
    run_gate_on_brief: GateRunner,
    simone_run_name: str,
) -> StressTopicOutcome:
    """Sort the topic's brief, run the gate on it when it is ready, and build its item.

    Never raises for one brief's problem: a gate that fails, or a passed brief the scriptwriter
    can't read, is this topic's ``problem``, so the other topics are still gated and written.
    """
    not_gated_outcome = describe_topic_before_gate(topic_in_run, brief_record)
    if (
        brief_record is None
        or brief_record.brief is None
        or not_gated_outcome.readiness != "ready for the gate"
    ):
        return not_gated_outcome

    # Simone saves a brief with the gated-brief model, but the gate takes the full brief (with a
    # summary, an angle and at least five key points), which every complete brief is.
    try:
        full_brief = Brief.model_validate(brief_record.brief.model_dump(mode="json"))
    except ValidationError:
        return replace(
            not_gated_outcome,
            gate_ending="error",
            problem=f"{brief_record.id}: its saved brief isn't a full brief the gate can take",
        )

    try:
        page_texts = brief_reader.read_page_texts_by_source_id(brief_record.id)
    except Exception as error:
        # Earlier topics may already be gated (paid), so this topic fails alone; its message may
        # hold connection details, so only its type is kept.
        return replace(
            not_gated_outcome,
            gate_ending="error",
            problem=f"{brief_record.id}: its saved pages couldn't be read ({type(error).__name__})",
        )
    if not page_texts:
        # Without pages no quote can be checked, so every fact would be removed: the gate would
        # be paid for a brief certain to end insufficient.
        return replace(
            not_gated_outcome,
            gate_ending="error",
            problem=f"{brief_record.id}: Simone saved no pages for it, so the gate can't check it",
        )
    try:
        gate_result = run_gate_on_brief(full_brief, topic=brief_record.topic, pages=page_texts)
    except Exception as error:
        # run_gate returns its own errors; anything else is unexpected, and its message may hold
        # a response body, so only its type is kept.
        return replace(
            not_gated_outcome,
            gate_ending="error",
            problem=f"the gate failed unexpectedly ({type(error).__name__})",
        )

    gated_outcome = replace(
        not_gated_outcome,
        gate_ending=gate_result.ending,
        facts_kept=count_facts_with_outcome(gate_result, "kept"),
        facts_removed=count_facts_with_outcome(gate_result, "removed"),
        facts_judged=len(gate_result.facts),
        problem=gate_result.error_detail if gate_result.ending == "error" else None,
    )
    if gate_result.ending != "passed" or gate_result.brief is None:
        return gated_outcome

    gated_brief_json: JsonValue = gate_result.brief.model_dump(mode="json")
    try:
        build_model_input_from_brief(gated_brief_json)
    except InvalidBriefError as brief_error:
        return replace(
            gated_outcome,
            problem=f"{brief_record.id}: the scriptwriter couldn't read the gated brief "
            f"({brief_error})",
        )
    return replace(
        gated_outcome,
        dataset_item=StressDatasetItem(
            item_id=STRESS_SCRIPTWRITER_ITEM_ID_PREFIX + brief_record.id,
            brief=gated_brief_json,
            metadata=build_stress_item_metadata(topic_in_run, gate_result, simone_run_name),
        ),
    )


def build_stress_item_metadata(
    topic_in_run: StressTopicInRun, gate_result: GateResult, simone_run_name: str
) -> dict[str, JsonValue]:
    """The item's metadata: where the brief came from, and which facts the judges took out or
    weren't sure of (the same keys as v1, so the review page reads them the same way)."""
    removed_fact_ids: list[JsonValue] = [
        fact_result.claim.id
        for fact_result in gate_result.facts
        if fact_result.outcome == "removed"
    ]
    unsure_fact_ids: list[JsonValue] = [
        fact_result.claim.id for fact_result in gate_result.facts if fact_result.outcome == "unsure"
    ]
    return {
        "origin": EXPERIMENT_ORIGIN,
        "round": topic_in_run.round_number,
        "kind": topic_in_run.kind,
        "simone_run": simone_run_name,
        FACTS_REMOVED_BY_JUDGES_KEY: removed_fact_ids,
        FACTS_UNSURE_BY_JUDGES_KEY: unsure_fact_ids,
    }


def count_facts_with_outcome(gate_result: GateResult, outcome: str) -> int:
    return sum(1 for fact_result in gate_result.facts if fact_result.outcome == outcome)
