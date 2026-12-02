"""Tests for the command that writes a judge's fixed test set, against a fake Langfuse."""

import json
from dataclasses import dataclass, field
from datetime import date, datetime

import pytest
from langfuse.api import (
    ExperimentItem,
    ExperimentItemsResponse,
    GetScoresV3Response,
    NotFoundError,
    PaginatedDatasets,
)
from langfuse.api.core.pydantic_utilities import parse_obj_as
from pydantic import JsonValue

from scripts.build_scriptwriter_judge_test_set import main

HOOK_SCORE_NAME = "human-hook-grabs-attention"
HOOK_SET_PREFIX = "scriptwriter/judges/hook_grabs_attention/set-"
STRESS_DATASET_NAME = "scriptwriter/stress-test"
STRESS_DATASET_ID = "stress-dataset-id"
STRESS_RUN_NAME = "stress-test - 2026-12-02T09:00:00Z"
TODAY = date(2026, 12, 2)
SECRET_ERROR_TEXT = "secret-key-sk-lf-123"


# --- what Langfuse returns ------------------------------------------------------------------------


def make_score(
    trace_id: str,
    *,
    grade: str,
    comment: str | None = None,
    metadata: dict[str, JsonValue] | None = None,
    source: str = "API",
    timestamp: str = "2026-12-02T10:00:00Z",
    score_id: str | None = None,
) -> dict[str, JsonValue]:
    """One score as Langfuse's v3 scores API returns it with fields "details,subject"."""
    return {
        "id": score_id or f"{trace_id}-hook",
        "projectId": "project",
        "name": HOOK_SCORE_NAME,
        "dataType": "CATEGORICAL",
        "value": grade,
        "source": source,
        "timestamp": timestamp,
        "environment": "default",
        "createdAt": timestamp,
        "updatedAt": timestamp,
        "comment": comment,
        "metadata": metadata if metadata is not None else {"graded_by": "gemini"},
        "subject": {"kind": "trace", "id": trace_id},
    }


def make_frame(frame_name: str) -> dict[str, JsonValue]:
    return {
        "title": f"{frame_name} title",
        "duration_seconds": 4.0,
        "scene": f"{frame_name} scene",
        "voiceover": f"{frame_name} voiceover",
        "on_screen_text": f"{frame_name} on-screen text",
        "facts": ["C1"],
    }


def saved_script_output_text() -> str:
    return json.dumps(
        {
            "status": "ok",
            "script": {
                "message": "the message",
                "arc": "the arc",
                "frames": [make_frame("first"), make_frame("second")],
            },
            "storyboard_markdown": "# storyboard",
        }
    )


FAILED_SCRIPT_OUTPUT_TEXT = json.dumps({"status": "error", "error_detail": "out of credits"})


def make_experiment_item(trace_id: str, output_text: str) -> ExperimentItem:
    return ExperimentItem.model_validate(
        {
            "id": f"observation-{trace_id}",
            "trace_id": trace_id,
            "start_time": "2026-12-02T09:00:00Z",
            "level": "DEFAULT",
            "environment": "sdk-experiment",
            "experiment_id": "stress-run-id",
            "experiment_name": STRESS_RUN_NAME,
            "experiment_item_id": f"stress-item-{trace_id}",
            "input": json.dumps({"topic": f"topic of {trace_id}"}),
            "output": output_text,
        }
    )


def make_dataset(name: str, dataset_id: str) -> dict[str, JsonValue]:
    return {
        "id": dataset_id,
        "name": name,
        "description": None,
        "metadata": None,
        "projectId": "project",
        "createdAt": "2026-12-01T10:00:00Z",
        "updatedAt": "2026-12-01T10:00:00Z",
    }


# --- fakes ----------------------------------------------------------------------------------------


@dataclass
class FakeScoresApi:
    scores: list[dict[str, JsonValue]]
    error: Exception | None = None

    def get_many(
        self,
        *,
        limit: int | None = None,
        cursor: str | None = None,
        fields: str | None = None,
        name: str | None = None,
        trace_id: str | None = None,
    ) -> GetScoresV3Response:
        if self.error is not None:
            raise self.error
        matching_scores = [score for score in self.scores if score["name"] == name]
        return parse_obj_as(
            GetScoresV3Response, {"data": matching_scores, "meta": {"limit": 100, "cursor": None}}
        )


@dataclass
class FakeDatasetsApi:
    datasets: list[dict[str, JsonValue]]
    page_size: int = 50
    requested_pages: list[int] = field(default_factory=list)

    def list(self, *, page: int | None = None, limit: int | None = None) -> PaginatedDatasets:
        page_number = page or 1
        self.requested_pages.append(page_number)
        start = (page_number - 1) * self.page_size
        page_datasets = self.datasets[start : start + self.page_size]
        total_pages = max(1, -(-len(self.datasets) // self.page_size))
        return parse_obj_as(
            PaginatedDatasets,
            {
                "data": page_datasets,
                "meta": {
                    "page": page_number,
                    "limit": self.page_size,
                    "totalItems": len(self.datasets),
                    "totalPages": total_pages,
                },
            },
        )


@dataclass
class FakeExperimentsApi:
    experiment_items_by_dataset_id: dict[str, list[ExperimentItem]]
    page_size: int = 100
    requested_dataset_ids: list[str | None] = field(default_factory=list)

    def list_items(
        self,
        *,
        from_start_time: datetime,
        fields: str | None = None,
        limit: int | None = None,
        cursor: str | None = None,
        dataset_id: str | None = None,
    ) -> ExperimentItemsResponse:
        self.requested_dataset_ids.append(dataset_id)
        wanted_dataset_ids = (dataset_id or "").split(",")
        matching_items = [
            experiment_item
            for wanted_dataset_id in wanted_dataset_ids
            for experiment_item in self.experiment_items_by_dataset_id.get(wanted_dataset_id, [])
        ]
        start = int(cursor) if cursor is not None else 0
        next_start = start + self.page_size
        next_cursor = str(next_start) if next_start < len(matching_items) else None
        return ExperimentItemsResponse.model_validate(
            {
                "data": matching_items[start : start + self.page_size],
                "meta": {"cursor": next_cursor},
            }
        )


@dataclass
class FakeApi:
    scores: FakeScoresApi
    datasets: FakeDatasetsApi
    experiments: FakeExperimentsApi


@dataclass(frozen=True)
class WrittenItem:
    dataset_name: str
    item_id: str | None
    input: object
    expected_output: object
    metadata: object
    source_trace_id: str | None


@dataclass
class FakeWrittenDataset:
    id: str
    items: list[WrittenItem]


@dataclass
class FakeLangfuse:
    api: FakeApi
    created_dataset_names: list[str] = field(default_factory=list)
    created_dataset_descriptions: list[str | None] = field(default_factory=list)
    written_items: list[WrittenItem] = field(default_factory=list)
    item_write_error: Exception | None = None
    item_writes_before_the_error: int = 0
    should_lose_one_written_item: bool = False

    def get_dataset(self, name: str) -> FakeWrittenDataset:
        existing_names = [str(dataset["name"]) for dataset in self.api.datasets.datasets]
        if name not in existing_names and name not in self.created_dataset_names:
            raise NotFoundError(body="not found")
        items = [item for item in self.written_items if item.dataset_name == name]
        if self.should_lose_one_written_item:
            items = items[1:]
        return FakeWrittenDataset(id=f"{name}-id", items=items)

    def create_dataset(self, *, name: str, description: str | None) -> object:
        self.created_dataset_names.append(name)
        self.created_dataset_descriptions.append(description)
        return None

    def create_dataset_item(
        self,
        *,
        dataset_name: str,
        input: object,
        expected_output: object,
        metadata: object,
        source_trace_id: str | None,
        id: str | None,
    ) -> object:
        if (
            self.item_write_error is not None
            and len(self.written_items) >= self.item_writes_before_the_error
        ):
            raise self.item_write_error
        self.written_items.append(
            WrittenItem(
                dataset_name=dataset_name,
                item_id=id,
                input=input,
                expected_output=expected_output,
                metadata=metadata,
                source_trace_id=source_trace_id,
            )
        )
        return None


def make_langfuse(
    scores: list[dict[str, JsonValue]],
    experiment_items: list[ExperimentItem],
    *,
    extra_dataset_names: list[str] | None = None,
    datasets_page_size: int = 50,
) -> FakeLangfuse:
    datasets = [make_dataset(STRESS_DATASET_NAME, STRESS_DATASET_ID)]
    datasets += [
        make_dataset(dataset_name, f"{dataset_name}-id")
        for dataset_name in extra_dataset_names or []
    ]
    return FakeLangfuse(
        api=FakeApi(
            scores=FakeScoresApi(scores=scores),
            datasets=FakeDatasetsApi(datasets=datasets, page_size=datasets_page_size),
            experiments=FakeExperimentsApi(
                experiment_items_by_dataset_id={STRESS_DATASET_ID: experiment_items}
            ),
        )
    )


def two_graded_scripts() -> FakeLangfuse:
    return make_langfuse(
        [
            make_score("t1", grade="fail", comment="Condition 1 fails: 'first voiceover'"),
            make_score("t2", grade="pass"),
        ],
        [
            make_experiment_item("t1", saved_script_output_text()),
            make_experiment_item("t2", saved_script_output_text()),
        ],
    )


def run(langfuse_client: FakeLangfuse, argv: list[str]) -> int:
    return main(argv, connect=lambda: langfuse_client, today=TODAY)


# --- tests ----------------------------------------------------------------------------------------


def test_a_dry_run_lists_the_scripts_and_writes_nothing(
    capsys: pytest.CaptureFixture[str],
) -> None:
    langfuse_client = two_graded_scripts()

    assert run(langfuse_client, ["--judge", "hook_grabs_attention"]) == 0

    printed = capsys.readouterr().out
    assert f"{HOOK_SET_PREFIX}1" in printed
    assert "2 scripts, 1 fail" in printed
    assert "gemini: 1 pass, 1 fail" in printed
    assert "topic of t1" in printed
    assert "Dry run" in printed
    assert langfuse_client.created_dataset_names == []
    assert langfuse_client.written_items == []


def test_apply_writes_set_1_when_the_judge_has_no_set(
    capsys: pytest.CaptureFixture[str],
) -> None:
    langfuse_client = two_graded_scripts()

    assert run(langfuse_client, ["--judge", "hook_grabs_attention", "--apply"]) == 0

    set_name = f"{HOOK_SET_PREFIX}1"
    assert langfuse_client.created_dataset_names == [set_name]
    [description] = langfuse_client.created_dataset_descriptions
    assert description is not None
    assert HOOK_SCORE_NAME in description
    assert "2026-12-02" in description
    written_by_trace_id = {item.source_trace_id: item for item in langfuse_client.written_items}
    failed_item = written_by_trace_id["t1"]
    assert failed_item.dataset_name == set_name
    assert failed_item.item_id == f"{set_name}-t1"
    assert failed_item.expected_output == {
        "grade": "fail",
        "reason": "Condition 1 fails: 'first voiceover'",
    }
    assert failed_item.metadata == {
        "source_trace_id": "t1",
        "source_run": STRESS_RUN_NAME,
        "graded_by": "gemini",
    }
    assert isinstance(failed_item.input, dict)
    judge_input = failed_item.input["judge_input"]
    assert "first voiceover" in judge_input
    assert "second voiceover" not in judge_input
    assert f"{set_name}: 2 scripts, 1 fail" in capsys.readouterr().out


def test_apply_writes_the_next_set_and_leaves_existing_sets_alone() -> None:
    langfuse_client = two_graded_scripts()
    langfuse_client.api.datasets.datasets += [
        make_dataset(f"{HOOK_SET_PREFIX}1", "set-1-id"),
        make_dataset(f"{HOOK_SET_PREFIX}2", "set-2-id"),
    ]

    assert run(langfuse_client, ["--judge", "hook_grabs_attention", "--apply"]) == 0

    assert langfuse_client.created_dataset_names == [f"{HOOK_SET_PREFIX}3"]
    written_dataset_names = {item.dataset_name for item in langfuse_client.written_items}
    assert written_dataset_names == {f"{HOOK_SET_PREFIX}3"}


def test_the_highest_set_is_found_on_a_later_page_of_datasets() -> None:
    langfuse_client = make_langfuse(
        [make_score("t1", grade="pass")],
        [make_experiment_item("t1", saved_script_output_text())],
        extra_dataset_names=["other/a", "other/b", "other/c", f"{HOOK_SET_PREFIX}7"],
        datasets_page_size=2,
    )

    assert run(langfuse_client, ["--judge", "hook_grabs_attention", "--apply"]) == 0

    assert langfuse_client.created_dataset_names == [f"{HOOK_SET_PREFIX}8"]
    assert langfuse_client.api.datasets.requested_pages == [1, 2, 3]


def test_only_the_scriptwriter_datasets_are_searched_for_scripts() -> None:
    langfuse_client = two_graded_scripts()
    langfuse_client.api.datasets.datasets.append(make_dataset("simone/judges/true", "simone-id"))

    assert run(langfuse_client, ["--judge", "hook_grabs_attention"]) == 0

    assert langfuse_client.api.experiments.requested_dataset_ids == [STRESS_DATASET_ID]


def test_the_latest_score_per_trace_is_used(capsys: pytest.CaptureFixture[str]) -> None:
    langfuse_client = make_langfuse(
        [
            make_score("t1", grade="fail", timestamp="2026-12-01T10:00:00Z", score_id="old"),
            make_score("t1", grade="pass", timestamp="2026-12-02T10:00:00Z", score_id="new"),
        ],
        [make_experiment_item("t1", saved_script_output_text())],
    )

    assert run(langfuse_client, ["--judge", "hook_grabs_attention", "--apply"]) == 0

    [written_item] = langfuse_client.written_items
    assert written_item.expected_output == {"grade": "pass", "reason": ""}
    assert "only the latest" in capsys.readouterr().out


def test_an_annotation_queue_grade_is_the_owners() -> None:
    langfuse_client = make_langfuse(
        [make_score("t1", grade="pass", metadata={}, source="ANNOTATION")],
        [make_experiment_item("t1", saved_script_output_text())],
    )

    assert run(langfuse_client, ["--judge", "hook_grabs_attention", "--apply"]) == 0

    [written_item] = langfuse_client.written_items
    assert isinstance(written_item.metadata, dict)
    assert written_item.metadata["graded_by"] == "owner"


def test_a_script_whose_output_cant_be_read_is_listed_and_left_out(
    capsys: pytest.CaptureFixture[str],
) -> None:
    langfuse_client = make_langfuse(
        [make_score("t1", grade="pass"), make_score("failed", grade="fail")],
        [
            make_experiment_item("t1", saved_script_output_text()),
            make_experiment_item("failed", FAILED_SCRIPT_OUTPUT_TEXT),
        ],
    )

    assert run(langfuse_client, ["--judge", "hook_grabs_attention", "--apply"]) == 0

    assert [item.source_trace_id for item in langfuse_client.written_items] == ["t1"]
    printed = capsys.readouterr().out
    assert "Left out" in printed
    assert "topic of failed" in printed
    assert "1 script, 0 fails" in printed


def test_apply_with_no_scripts_writes_nothing_and_exits_2(
    capsys: pytest.CaptureFixture[str],
) -> None:
    langfuse_client = make_langfuse([], [])

    assert run(langfuse_client, ["--judge", "hook_grabs_attention", "--apply"]) == 2

    assert langfuse_client.created_dataset_names == []
    assert "nothing to write" in capsys.readouterr().out


def test_an_unknown_judge_exits_1_without_connecting() -> None:
    def connect_must_not_be_called() -> FakeLangfuse:
        raise AssertionError("connected")

    exit_code = main(["--judge", "made_up_judge"], connect=connect_must_not_be_called, today=TODAY)

    assert exit_code == 1


def test_the_judge_is_required() -> None:
    assert run(two_graded_scripts(), []) == 1


def test_a_langfuse_error_exits_2_without_printing_its_text(
    capsys: pytest.CaptureFixture[str],
) -> None:
    langfuse_client = two_graded_scripts()
    langfuse_client.api.scores.error = RuntimeError(SECRET_ERROR_TEXT)

    assert run(langfuse_client, ["--judge", "hook_grabs_attention"]) == 2

    printed = capsys.readouterr().out
    assert SECRET_ERROR_TEXT not in printed
    assert "RuntimeError" in printed


def test_a_write_error_midway_exits_2_and_says_the_set_may_be_incomplete(
    capsys: pytest.CaptureFixture[str],
) -> None:
    langfuse_client = two_graded_scripts()
    langfuse_client.item_write_error = RuntimeError(SECRET_ERROR_TEXT)
    langfuse_client.item_writes_before_the_error = 1

    assert run(langfuse_client, ["--judge", "hook_grabs_attention", "--apply"]) == 2

    printed = capsys.readouterr().out
    assert SECRET_ERROR_TEXT not in printed
    assert f"{HOOK_SET_PREFIX}1" in printed
    assert "may be incomplete" in printed


def test_a_set_that_already_exists_is_never_written_to(
    capsys: pytest.CaptureFixture[str],
) -> None:
    langfuse_client = two_graded_scripts()
    # The set exists although the dataset list missed it.
    langfuse_client.created_dataset_names.append(f"{HOOK_SET_PREFIX}1")

    assert run(langfuse_client, ["--judge", "hook_grabs_attention", "--apply"]) == 2

    assert "already exists" in capsys.readouterr().out
    assert langfuse_client.created_dataset_names == [f"{HOOK_SET_PREFIX}1"]
    assert langfuse_client.written_items == []


def test_a_missing_item_after_writing_exits_2(capsys: pytest.CaptureFixture[str]) -> None:
    langfuse_client = two_graded_scripts()
    langfuse_client.should_lose_one_written_item = True

    assert run(langfuse_client, ["--judge", "hook_grabs_attention", "--apply"]) == 2

    assert "has 1 items after writing, not 2" in capsys.readouterr().out


def test_scripts_on_a_later_page_of_experiment_items_are_found() -> None:
    langfuse_client = make_langfuse(
        [make_score("t3", grade="fail")],
        [
            make_experiment_item(trace_id, saved_script_output_text())
            for trace_id in ("t1", "t2", "t3")
        ],
    )
    langfuse_client.api.experiments.page_size = 2

    assert run(langfuse_client, ["--judge", "hook_grabs_attention", "--apply"]) == 0

    assert [item.source_trace_id for item in langfuse_client.written_items] == ["t3"]
