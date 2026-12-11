"""Tests for the command that uploads the stress topics to Langfuse, against a fake Langfuse."""

import json
from dataclasses import dataclass, field
from pathlib import Path

import pytest
from langfuse.api import DatasetItem, NotFoundError

from agents.research.evals.datasets import (
    STRESS_TEST_DATASET_NAME as SIMONE_STRESS_TEST_DATASET_NAME,
)
from scripts.upload_scriptwriter_stress_topics import main

REAL_STRESS_TOPICS_FILE = (
    Path(__file__).resolve().parents[2]
    / "docs"
    / "dataset"
    / "scriptwriter-stress-test-topics.json"
)
TITANIC_ITEM_ID = "stress-r1-why-did-the-titanic-sink"
FIRST_ITEM_ID_IN_FILE = "stress-r1-how-do-mrna-vaccines-teach-your"
LAST_ITEM_ID_IN_FILE = "stress-r1-how-fast-are-electric-car-sales"


def make_listed_item(item_id: str) -> DatasetItem:
    return DatasetItem.model_validate(
        {
            "id": item_id,
            "status": "ACTIVE",
            "input": None,
            "expected_output": None,
            "metadata": {},
            "dataset_id": "stress-dataset-id",
            "dataset_name": SIMONE_STRESS_TEST_DATASET_NAME,
            "created_at": "2026-12-02T12:00:00Z",
            "updated_at": "2026-12-02T12:00:00Z",
            "media_references": [],
        }
    )


@dataclass
class FakeDataset:
    items: list[DatasetItem]


@dataclass(frozen=True)
class WrittenItem:
    dataset_name: str
    item_id: str
    input: object
    metadata: object


@dataclass
class FakeLangfuse:
    datasets_by_name: dict[str, FakeDataset] = field(default_factory=dict)
    created_dataset_names: list[str] = field(default_factory=list)
    written_items: list[WrittenItem] = field(default_factory=list)
    write_error: Exception | None = None

    def get_dataset(self, name: str) -> FakeDataset:
        if name not in self.datasets_by_name:
            raise NotFoundError(body="not found")
        return self.datasets_by_name[name]

    def create_dataset(self, *, name: str, description: str | None) -> object:
        self.created_dataset_names.append(name)
        self.datasets_by_name[name] = FakeDataset(items=[])
        return None

    def create_dataset_item(
        self, *, dataset_name: str, input: object, metadata: object, id: str | None
    ) -> object:
        assert id is not None
        if self.write_error is not None:
            raise self.write_error
        self.written_items.append(WrittenItem(dataset_name, id, input, metadata))
        # Like Langfuse: a new item is listed first (newest first); an existing ID is updated
        # where it is, keeping its place.
        dataset_items = self.datasets_by_name[dataset_name].items
        if all(dataset_item.id != id for dataset_item in dataset_items):
            dataset_items.insert(0, make_listed_item(id))
        return None


def run_command(argv: list[str], langfuse_client: FakeLangfuse) -> int:
    return main(argv, connect=lambda: langfuse_client)


def connect_must_not_be_called() -> FakeLangfuse:
    raise AssertionError("connected to Langfuse")


def written_item_with_id(langfuse_client: FakeLangfuse, item_id: str) -> WrittenItem:
    matching_items = [item for item in langfuse_client.written_items if item.item_id == item_id]
    assert len(matching_items) == 1
    return matching_items[0]


def test_a_dry_run_lists_the_topics_by_kind_and_writes_nothing(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert main([], connect=connect_must_not_be_called) == 0

    printed = capsys.readouterr().out
    assert "famous_topic" in printed
    assert "Why did the Titanic sink?" in printed
    assert TITANIC_ITEM_ID in printed
    assert "14 topics" in printed
    assert "Dry run: nothing was written. Run again with --apply" in printed


def test_apply_creates_the_dataset_and_writes_one_item_per_topic(
    capsys: pytest.CaptureFixture[str],
) -> None:
    langfuse_client = FakeLangfuse()

    assert run_command(["--apply"], langfuse_client) == 0

    assert langfuse_client.created_dataset_names == [SIMONE_STRESS_TEST_DATASET_NAME]
    assert len(langfuse_client.written_items) == 14
    assert all(
        written.dataset_name == SIMONE_STRESS_TEST_DATASET_NAME
        for written in langfuse_client.written_items
    )
    titanic_item = written_item_with_id(langfuse_client, TITANIC_ITEM_ID)
    assert titanic_item.input == {"topic": "Why did the Titanic sink?"}
    assert titanic_item.metadata == {
        "kind": "famous_topic",
        "round": 1,
        "topic_type": "evergreen",
    }
    assert f"Wrote 14 items to {SIMONE_STRESS_TEST_DATASET_NAME}" in capsys.readouterr().out


def test_items_are_written_oldest_first_so_langfuse_lists_them_in_file_order() -> None:
    # Langfuse lists a dataset's newest items first, so writing in reverse keeps the file order.
    langfuse_client = FakeLangfuse()

    run_command(["--apply"], langfuse_client)

    written_ids = [written.item_id for written in langfuse_client.written_items]
    assert written_ids[0] == LAST_ITEM_ID_IN_FILE
    assert written_ids[-1] == FIRST_ITEM_ID_IN_FILE
    listed_ids = [
        item.id for item in langfuse_client.datasets_by_name[SIMONE_STRESS_TEST_DATASET_NAME].items
    ]
    assert listed_ids[0] == FIRST_ITEM_ID_IN_FILE


def test_an_existing_dataset_is_not_created_again() -> None:
    langfuse_client = FakeLangfuse()
    langfuse_client.datasets_by_name[SIMONE_STRESS_TEST_DATASET_NAME] = FakeDataset(items=[])

    assert run_command(["--apply"], langfuse_client) == 0

    assert langfuse_client.created_dataset_names == []
    assert len(langfuse_client.written_items) == 14


def test_running_it_again_updates_the_same_items_instead_of_adding_copies() -> None:
    langfuse_client = FakeLangfuse()

    assert run_command(["--apply"], langfuse_client) == 0
    assert run_command(["--apply"], langfuse_client) == 0

    listed_items = langfuse_client.datasets_by_name[SIMONE_STRESS_TEST_DATASET_NAME].items
    assert len(listed_items) == 14
    assert langfuse_client.created_dataset_names == [SIMONE_STRESS_TEST_DATASET_NAME]


def test_after_writing_the_order_is_checked_against_the_file(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert run_command(["--apply"], FakeLangfuse()) == 0

    assert "lists the topics in the same order as the file" in capsys.readouterr().out


def test_a_different_order_in_langfuse_is_reported_and_exits_2(
    capsys: pytest.CaptureFixture[str],
) -> None:
    langfuse_client = FakeLangfuse()
    # The dataset already holds the first topic, so updating it by ID keeps it where it is,
    # listed after every topic written now: last instead of first.
    langfuse_client.datasets_by_name[SIMONE_STRESS_TEST_DATASET_NAME] = FakeDataset(
        items=[make_listed_item(FIRST_ITEM_ID_IN_FILE)]
    )

    assert run_command(["--apply"], langfuse_client) == 2

    assert "order differs from the file" in capsys.readouterr().out


def test_a_missing_topics_file_exits_2_with_the_loaders_message(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    missing_file = tmp_path / "missing.json"

    assert main(["--file", str(missing_file)], connect=connect_must_not_be_called) == 2

    assert f"could not read {missing_file}: no such file" in capsys.readouterr().out


def test_a_duplicate_topic_exits_2_before_anything_is_written(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    real_file_content = json.loads(REAL_STRESS_TOPICS_FILE.read_text(encoding="utf-8"))
    real_file_content["topics"].append(real_file_content["topics"][0])
    duplicate_file = tmp_path / "duplicate.json"
    duplicate_file.write_text(json.dumps(real_file_content), encoding="utf-8")
    langfuse_client = FakeLangfuse()

    assert run_command(["--apply", "--file", str(duplicate_file)], langfuse_client) == 2

    assert "duplicate topic" in capsys.readouterr().out
    assert langfuse_client.created_dataset_names == []
    assert langfuse_client.written_items == []


def test_an_unknown_argument_exits_1_without_connecting() -> None:
    assert main(["--nope"], connect=connect_must_not_be_called) == 1


def test_help_exits_0() -> None:
    assert main(["--help"], connect=connect_must_not_be_called) == 0


def test_a_langfuse_error_while_writing_exits_2_and_says_a_rerun_is_safe(
    capsys: pytest.CaptureFixture[str],
) -> None:
    langfuse_client = FakeLangfuse()
    langfuse_client.write_error = RuntimeError("secret response body")

    assert run_command(["--apply"], langfuse_client) == 2

    printed = capsys.readouterr().out
    assert "secret response body" not in printed
    assert "running it again is safe" in printed


def test_a_langfuse_error_while_connecting_exits_2_without_leaking_it(
    capsys: pytest.CaptureFixture[str],
) -> None:
    def connect_fails() -> FakeLangfuse:
        raise RuntimeError("secret key in message")

    assert main(["--apply"], connect=connect_fails) == 2

    printed = capsys.readouterr().out
    assert "secret key in message" not in printed
    assert "Couldn't start" in printed
