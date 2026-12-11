"""Tests for the command that gates Simone's stress briefs and writes scriptwriter/stress-test,
against a fake Langfuse, a fake Postgres and a fake gate. Nothing here touches the network."""

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime

import pytest
from langfuse.api import (
    DatasetItem,
    Experiment,
    ExperimentItem,
    ExperimentItemsResponse,
    ExperimentsResponse,
    NotFoundError,
)
from pydantic import JsonValue

from agents.research.pipeline.gate import GateResult
from agents.research.pipeline.schemas import Brief, GatedBrief
from core.db.briefs_repo import BriefRecord, Status
from core.prompt_store import PromptUnavailableError
from scripts.create_scriptwriter_stress_dataset import StressDatasetConnections, main
from tests.scriptwriter.test_brief_to_model_input import airplane_mode_brief
from tests.scriptwriter.test_stress_dataset import make_gate_result

SIMONE_STRESS_DATASET_NAME = "simone/scriptwriter-stress-test"
SIMONE_STRESS_DATASET_ID = "simone-stress-dataset-id"
OTHER_DATASET_ID = "simone-v1-dev-dataset-id"
SCRIPTWRITER_STRESS_DATASET_NAME = "scriptwriter/stress-test"
RUN_LABEL = "simone-stress-test-round-1"
RUN_NAME = f"{RUN_LABEL} - 2026-12-02T10:00:00.000Z"
RUN_ID = "simone-stress-run-id"

FASTING_TOPIC = "Does intermittent fasting help you live longer?"
PLANTS_TOPIC = "Can playing music to plants help them grow?"
TITANIC_TOPIC = "Why did the Titanic sink?"
APOLLO_TOPIC = "How did the Apollo 11 astronauts get to the Moon and back?"


@dataclass(frozen=True)
class StressTopicSetup:
    """One stress topic: its dataset item, and what Simone and the gate did with it."""

    topic: str
    kind: str
    brief_status: Status
    passed_format_check: bool | None


# In topic-file order: fasting, plants (weak_evidence), Titanic, Apollo (famous_topic).
STRESS_TOPICS = [
    StressTopicSetup(FASTING_TOPIC, "weak_evidence", "complete", True),
    StressTopicSetup(PLANTS_TOPIC, "weak_evidence", "complete", True),
    StressTopicSetup(TITANIC_TOPIC, "famous_topic", "insufficient", None),
    StressTopicSetup(APOLLO_TOPIC, "famous_topic", "complete", False),
]


def dataset_item_id_of(topic: str) -> str:
    return "stress-r1-" + "-".join(topic.lower().rstrip("?").split()[:6])


def brief_id_of(topic: str) -> str:
    return "b_" + dataset_item_id_of(topic).removeprefix("stress-r1-")


def trace_id_of(topic: str) -> str:
    return "trace-" + brief_id_of(topic)


# --- building Langfuse objects --------------------------------------------------------------------


def make_stress_dataset_item(stress_topic: StressTopicSetup) -> DatasetItem:
    return DatasetItem.model_validate(
        {
            "id": dataset_item_id_of(stress_topic.topic),
            "status": "ACTIVE",
            "input": {"topic": stress_topic.topic},
            "expected_output": None,
            "metadata": {"kind": stress_topic.kind, "round": 1, "topic_type": "evergreen"},
            "dataset_id": SIMONE_STRESS_DATASET_ID,
            "dataset_name": SIMONE_STRESS_DATASET_NAME,
            "created_at": "2026-12-02T09:00:00Z",
            "updated_at": "2026-12-02T09:00:00Z",
            "media_references": [],
        }
    )


def make_empty_dataset_item(item_id: str, dataset_name: str) -> DatasetItem:
    return DatasetItem.model_validate(
        {
            "id": item_id,
            "status": "ACTIVE",
            "input": None,
            "expected_output": None,
            "metadata": None,
            "dataset_id": "written-dataset-id",
            "dataset_name": dataset_name,
            "created_at": "2026-12-02T12:00:00Z",
            "updated_at": "2026-12-02T12:00:00Z",
            "media_references": [],
        }
    )


def make_experiment(
    name: str, *, dataset_id: str = SIMONE_STRESS_DATASET_ID, experiment_id: str = RUN_ID
) -> Experiment:
    return Experiment.model_validate(
        {
            "id": experiment_id,
            "name": name,
            "start_time": "2026-12-02T10:00:00Z",
            "end_time": "2026-12-02T11:00:00Z",
            "item_count": 4,
            "dataset_id": dataset_id,
            "metadata": None,
        }
    )


def make_experiment_item(topic: str, *, experiment_id: str = RUN_ID) -> ExperimentItem:
    return ExperimentItem.model_validate(
        {
            "id": f"observation-{brief_id_of(topic)}",
            "trace_id": trace_id_of(topic),
            "start_time": "2026-12-02T10:00:00Z",
            "level": "DEFAULT",
            "environment": "default",
            "experiment_id": experiment_id,
            "experiment_name": RUN_NAME,
            "experiment_item_id": dataset_item_id_of(topic),
        }
    )


# --- fakes ----------------------------------------------------------------------------------------


@dataclass
class FakeDataset:
    id: str
    items: list[DatasetItem]


@dataclass
class FakeExperimentsApi:
    experiments: list[Experiment]
    experiment_items: list[ExperimentItem]

    def list(
        self,
        *,
        from_start_time: datetime,
        fields: str | None,
        limit: int | None,
        cursor: str | None,
        dataset_id: str | None,
    ) -> ExperimentsResponse:
        matching_experiments = [
            experiment
            for experiment in self.experiments
            if dataset_id is None or experiment.dataset_id == dataset_id
        ]
        return ExperimentsResponse.model_validate(
            {"data": matching_experiments, "meta": {"cursor": None}}
        )

    def list_items(
        self,
        *,
        from_start_time: datetime,
        fields: str | None,
        limit: int | None,
        cursor: str | None,
        experiment_id: str | None,
    ) -> ExperimentItemsResponse:
        matching_items = [
            experiment_item
            for experiment_item in self.experiment_items
            if experiment_item.experiment_id == experiment_id
        ]
        return ExperimentItemsResponse.model_validate(
            {"data": matching_items, "meta": {"cursor": None}}
        )


@dataclass
class FakeLangfuseApi:
    experiments: FakeExperimentsApi


@dataclass(frozen=True)
class WrittenItem:
    dataset_name: str
    item_id: str
    brief: object
    metadata: object


@dataclass
class FakeLangfuse:
    api: FakeLangfuseApi
    datasets_by_name: dict[str, FakeDataset]
    created_dataset_names: list[str] = field(default_factory=list)
    written_items: list[WrittenItem] = field(default_factory=list)
    write_error: Exception | None = None

    def get_dataset(self, name: str) -> FakeDataset:
        if name not in self.datasets_by_name:
            raise NotFoundError(body="not found")
        return self.datasets_by_name[name]

    def create_dataset(self, *, name: str, description: str | None) -> object:
        self.created_dataset_names.append(name)
        self.datasets_by_name[name] = FakeDataset(id="written-dataset-id", items=[])
        return None

    def create_dataset_item(
        self, *, dataset_name: str, input: object, metadata: object, id: str | None
    ) -> object:
        assert id is not None
        if self.write_error is not None:
            raise self.write_error
        self.written_items.append(WrittenItem(dataset_name, id, input, metadata))
        # Like Langfuse: a new item is listed first; an existing ID keeps its place.
        dataset_items = self.datasets_by_name[dataset_name].items
        if all(dataset_item.id != id for dataset_item in dataset_items):
            dataset_items.insert(0, make_empty_dataset_item(id, dataset_name))
        return None


def make_brief_record(stress_topic: StressTopicSetup) -> BriefRecord:
    created_at = datetime(2026, 12, 2, 10, 0, tzinfo=UTC)
    is_complete = stress_topic.brief_status == "complete"
    brief_json: JsonValue = airplane_mode_brief()
    return BriefRecord(
        id=brief_id_of(stress_topic.topic),
        topic=stress_topic.topic,
        origin="experiment",
        topic_type="evergreen",
        status=stress_topic.brief_status,
        passed=stress_topic.passed_format_check,
        error_detail=None if is_complete else "not enough facts",
        schema_version=1,
        rulebook_version=1,
        created_at=created_at,
        updated_at=created_at,
        pins=None,
        brief=GatedBrief.model_validate(brief_json) if is_complete else None,
    )


@dataclass
class FakeSimoneBriefReader:
    brief_records_by_trace_id: dict[str, BriefRecord]

    def find_brief_by_langfuse_trace_id(self, trace_id: str) -> BriefRecord | None:
        return self.brief_records_by_trace_id.get(trace_id)

    def read_page_texts_by_source_id(self, brief_id: str) -> dict[str, str]:
        return {"S1": f"pages of {brief_id}"}


@dataclass
class FakeGate:
    """Ends each topic's gate as set in ``ending_by_topic`` (passed when not set)."""

    ending_by_topic: dict[str, str] = field(default_factory=dict)
    gated_topics: list[str] = field(default_factory=list)

    def __call__(self, brief: Brief, *, topic: str, pages: Mapping[str, str]) -> GateResult:
        self.gated_topics.append(topic)
        ending = self.ending_by_topic.get(topic, "passed")
        if ending == "insufficient":
            return make_gate_result(brief, ending="insufficient", kept_fact_count=5)
        if ending == "error":
            return make_gate_result(brief, ending="error")
        return make_gate_result(brief, ending="passed", removed_fact_ids=frozenset({"C16", "C18"}))


@dataclass
class World:
    """Everything the command connects to, faked."""

    langfuse: FakeLangfuse
    brief_reader: FakeSimoneBriefReader
    gate: FakeGate
    gate_runner_builds: int = 0
    gate_runner_error: Exception | None = None

    def connect(self) -> StressDatasetConnections:
        def build_gate_runner() -> FakeGate:
            self.gate_runner_builds += 1
            if self.gate_runner_error is not None:
                raise self.gate_runner_error
            return self.gate

        return StressDatasetConnections(
            langfuse_client=self.langfuse,
            brief_reader=self.brief_reader,
            build_gate_runner=build_gate_runner,
        )


def make_world(
    *,
    experiments: list[Experiment] | None = None,
    stress_topics: list[StressTopicSetup] | None = None,
) -> World:
    topics = STRESS_TOPICS if stress_topics is None else stress_topics
    experiments_api = FakeExperimentsApi(
        experiments=[make_experiment(RUN_NAME)] if experiments is None else experiments,
        experiment_items=[make_experiment_item(stress_topic.topic) for stress_topic in topics],
    )
    langfuse = FakeLangfuse(
        api=FakeLangfuseApi(experiments=experiments_api),
        datasets_by_name={
            SIMONE_STRESS_DATASET_NAME: FakeDataset(
                id=SIMONE_STRESS_DATASET_ID,
                items=[make_stress_dataset_item(stress_topic) for stress_topic in topics],
            )
        },
    )
    brief_reader = FakeSimoneBriefReader(
        {
            trace_id_of(stress_topic.topic): make_brief_record(stress_topic)
            for stress_topic in topics
        }
    )
    return World(langfuse=langfuse, brief_reader=brief_reader, gate=FakeGate())


def run_command(argv: list[str], world: World) -> int:
    return main(argv, connect=world.connect)


def lines_of(printed: str) -> list[str]:
    return [line.rstrip() for line in printed.splitlines()]


# --- the dry run ----------------------------------------------------------------------------------


def test_a_dry_run_lists_every_topic_by_kind_with_simones_status_and_gates_nothing(
    capsys: pytest.CaptureFixture[str],
) -> None:
    world = make_world()

    assert run_command(["--run", RUN_LABEL], world) == 0

    printed = capsys.readouterr().out
    assert world.gate_runner_builds == 0
    assert world.gate.gated_topics == []
    assert world.langfuse.created_dataset_names == []
    assert world.langfuse.written_items == []
    printed_lines = lines_of(printed)
    weak_evidence_line = printed_lines.index("weak_evidence")
    famous_topic_line = printed_lines.index("famous_topic")
    assert weak_evidence_line < famous_topic_line
    assert FASTING_TOPIC in printed_lines[weak_evidence_line + 1]
    assert "ready for the gate" in printed_lines[weak_evidence_line + 1]
    assert TITANIC_TOPIC in printed_lines[famous_topic_line + 1]
    assert "insufficient" in printed_lines[famous_topic_line + 1]
    assert APOLLO_TOPIC in printed_lines[famous_topic_line + 2]
    assert "failed format check" in printed_lines[famous_topic_line + 2]
    assert RUN_NAME in printed
    assert "Dry run: nothing was gated or written" in printed


def test_a_topic_whose_trace_has_no_brief_is_shown_in_the_dry_run(
    capsys: pytest.CaptureFixture[str],
) -> None:
    world = make_world()
    del world.brief_reader.brief_records_by_trace_id[trace_id_of(PLANTS_TOPIC)]

    assert run_command(["--run", RUN_LABEL], world) == 0

    plants_line = next(line for line in lines_of(capsys.readouterr().out) if PLANTS_TOPIC in line)
    assert "no brief found" in plants_line


def test_a_topic_missing_from_the_run_is_shown_in_the_dry_run(
    capsys: pytest.CaptureFixture[str],
) -> None:
    world = make_world()
    world.langfuse.api.experiments.experiment_items = [
        experiment_item
        for experiment_item in world.langfuse.api.experiments.experiment_items
        if experiment_item.trace_id != trace_id_of(PLANTS_TOPIC)
    ]

    assert run_command(["--run", RUN_LABEL], world) == 0

    plants_line = next(line for line in lines_of(capsys.readouterr().out) if PLANTS_TOPIC in line)
    assert "not in this run" in plants_line


# --- --apply --------------------------------------------------------------------------------------


def test_apply_gates_only_ready_briefs_and_prints_each_result_by_kind(
    capsys: pytest.CaptureFixture[str],
) -> None:
    world = make_world()
    world.gate.ending_by_topic[PLANTS_TOPIC] = "insufficient"

    assert run_command(["--run", RUN_LABEL, "--apply"], world) == 0

    assert world.gate.gated_topics == [FASTING_TOPIC, PLANTS_TOPIC]
    printed_lines = lines_of(capsys.readouterr().out)
    weak_evidence_line = printed_lines.index("weak_evidence")
    assert FASTING_TOPIC in printed_lines[weak_evidence_line + 1]
    assert "passed (11 facts kept, 2 removed)" in printed_lines[weak_evidence_line + 1]
    assert PLANTS_TOPIC in printed_lines[weak_evidence_line + 2]
    assert "insufficient (5 of 13 facts kept)" in printed_lines[weak_evidence_line + 2]
    famous_topic_line = printed_lines.index("famous_topic")
    assert "not gated" in printed_lines[famous_topic_line + 1]
    assert "not gated" in printed_lines[famous_topic_line + 2]
    assert printed_lines[-1] == "1 of 4 topics passed the gate; 1 items written"


def test_apply_writes_one_item_per_passed_brief_and_creates_the_dataset(
    capsys: pytest.CaptureFixture[str],
) -> None:
    world = make_world()

    assert run_command(["--run", RUN_LABEL, "--apply"], world) == 0

    assert world.langfuse.created_dataset_names == [SCRIPTWRITER_STRESS_DATASET_NAME]
    written_items = world.langfuse.written_items
    assert {written.item_id for written in written_items} == {
        f"scriptwriter-stress-{brief_id_of(FASTING_TOPIC)}",
        f"scriptwriter-stress-{brief_id_of(PLANTS_TOPIC)}",
    }
    assert all(
        written.dataset_name == SCRIPTWRITER_STRESS_DATASET_NAME for written in written_items
    )
    fasting_item_id = f"scriptwriter-stress-{brief_id_of(FASTING_TOPIC)}"
    fasting_item = next(written for written in written_items if written.item_id == fasting_item_id)
    assert fasting_item.metadata == {
        "origin": "experiment",
        "round": 1,
        "kind": "weak_evidence",
        "simone_run": RUN_NAME,
        "facts_removed_by_judges": ["C16", "C18"],
        "facts_unsure_by_judges": [],
    }
    assert capsys.readouterr().out.splitlines()[-1] == (
        "2 of 4 topics passed the gate; 2 items written"
    )


def test_items_are_written_oldest_first_so_langfuse_lists_them_in_topic_file_order() -> None:
    world = make_world()

    run_command(["--run", RUN_LABEL, "--apply"], world)

    assert [written.item_id for written in world.langfuse.written_items] == [
        f"scriptwriter-stress-{brief_id_of(PLANTS_TOPIC)}",
        f"scriptwriter-stress-{brief_id_of(FASTING_TOPIC)}",
    ]
    listed_ids = [
        dataset_item.id
        for dataset_item in world.langfuse.datasets_by_name[SCRIPTWRITER_STRESS_DATASET_NAME].items
    ]
    assert listed_ids == [
        f"scriptwriter-stress-{brief_id_of(FASTING_TOPIC)}",
        f"scriptwriter-stress-{brief_id_of(PLANTS_TOPIC)}",
    ]


def test_running_apply_again_updates_the_same_items_instead_of_adding_copies() -> None:
    world = make_world()

    run_command(["--run", RUN_LABEL, "--apply"], world)
    assert run_command(["--run", RUN_LABEL, "--apply"], world) == 0

    assert world.langfuse.created_dataset_names == [SCRIPTWRITER_STRESS_DATASET_NAME]
    listed_items = world.langfuse.datasets_by_name[SCRIPTWRITER_STRESS_DATASET_NAME].items
    assert len(listed_items) == 2


def test_a_gate_error_on_one_brief_still_writes_the_others_and_exits_3(
    capsys: pytest.CaptureFixture[str],
) -> None:
    world = make_world()
    world.gate.ending_by_topic[FASTING_TOPIC] = "error"

    assert run_command(["--run", RUN_LABEL, "--apply"], world) == 3

    assert [written.item_id for written in world.langfuse.written_items] == [
        f"scriptwriter-stress-{brief_id_of(PLANTS_TOPIC)}"
    ]
    printed = capsys.readouterr().out
    assert any(FASTING_TOPIC in line and "gate error" in line for line in lines_of(printed))
    assert "running it again is safe" in printed
    assert lines_of(printed)[-1] == "1 of 4 topics passed the gate; 1 items written"


def test_a_judge_prompt_that_cant_be_fetched_exits_2_before_any_gate_call(
    capsys: pytest.CaptureFixture[str],
) -> None:
    world = make_world()
    world.gate_runner_error = PromptUnavailableError("simone/judge-true", "NotFoundError 404")

    assert run_command(["--run", RUN_LABEL, "--apply"], world) == 2

    assert world.gate.gated_topics == []
    assert world.langfuse.written_items == []
    assert "simone/judge-true" in capsys.readouterr().out


def test_a_langfuse_error_while_writing_exits_2_and_says_a_rerun_is_safe(
    capsys: pytest.CaptureFixture[str],
) -> None:
    world = make_world()
    world.langfuse.write_error = RuntimeError("secret response body")

    assert run_command(["--run", RUN_LABEL, "--apply"], world) == 2

    printed = capsys.readouterr().out
    assert "secret response body" not in printed
    assert "running it" in printed and "again is safe" in printed


# --- couldn't start -------------------------------------------------------------------------------


def test_a_run_on_another_dataset_exits_2(capsys: pytest.CaptureFixture[str]) -> None:
    world = make_world(experiments=[make_experiment(RUN_NAME, dataset_id=OTHER_DATASET_ID)])

    assert run_command(["--run", RUN_LABEL, "--apply"], world) == 2

    printed = capsys.readouterr().out
    assert "not on simone/scriptwriter-stress-test" in printed
    assert world.gate.gated_topics == []
    assert world.langfuse.written_items == []


def test_a_run_that_doesnt_exist_exits_2(capsys: pytest.CaptureFixture[str]) -> None:
    world = make_world(experiments=[])

    assert run_command(["--run", RUN_LABEL], world) == 2

    assert f"no Simone run named '{RUN_LABEL}'" in capsys.readouterr().out


def test_the_run_can_be_named_in_full(capsys: pytest.CaptureFixture[str]) -> None:
    assert run_command(["--run", RUN_NAME], make_world()) == 0


def test_a_missing_simone_stress_dataset_exits_2(capsys: pytest.CaptureFixture[str]) -> None:
    world = make_world()
    del world.langfuse.datasets_by_name[SIMONE_STRESS_DATASET_NAME]

    assert run_command(["--run", RUN_LABEL], world) == 2

    assert "simone/scriptwriter-stress-test not found in Langfuse" in capsys.readouterr().out


def test_an_unexpected_error_while_starting_exits_2_without_its_message(
    capsys: pytest.CaptureFixture[str],
) -> None:
    def connect_that_fails() -> StressDatasetConnections:
        raise RuntimeError("secret response body")

    assert main(["--run", RUN_LABEL], connect=connect_that_fails) == 2

    printed = capsys.readouterr().out
    assert "secret response body" not in printed
    assert "RuntimeError" in printed


# --- arguments ------------------------------------------------------------------------------------


def test_an_unknown_argument_exits_1_without_connecting() -> None:
    def connect_must_not_be_called() -> StressDatasetConnections:
        raise AssertionError("connected")

    assert main(["--run", RUN_LABEL, "--nope"], connect=connect_must_not_be_called) == 1


def test_a_missing_run_argument_exits_1_without_connecting() -> None:
    def connect_must_not_be_called() -> StressDatasetConnections:
        raise AssertionError("connected")

    assert main([], connect=connect_must_not_be_called) == 1


def test_help_exits_0() -> None:
    assert main(["--help"], connect=make_world().connect) == 0
