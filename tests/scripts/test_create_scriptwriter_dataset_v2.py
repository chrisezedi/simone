"""Tests for the command that builds scriptwriter/v2/dev from v1, against a fake Langfuse."""

from dataclasses import dataclass, field

import pytest
from langfuse.api import DatasetItem, NotFoundError
from pydantic import JsonValue

from scripts.create_scriptwriter_dataset_v2 import main
from tests.scriptwriter.test_brief_to_model_input import airplane_mode_brief, weathernext_brief

V1_NAME = "scriptwriter/v1/dev"
V2_NAME = "scriptwriter/v2/dev"
AIRPLANE_MODE_V1_ID = "scriptwriter-v1-b_airplane"
WEATHERNEXT_V1_ID = "scriptwriter-v1-b_weathernext"


def make_v1_item(item_id: str, brief: JsonValue, metadata: dict[str, JsonValue]) -> DatasetItem:
    return DatasetItem.model_validate(
        {
            "id": item_id,
            "status": "ACTIVE",
            "input": brief,
            "expected_output": None,
            "metadata": metadata,
            "dataset_id": "v1-dataset-id",
            "dataset_name": V1_NAME,
            "created_at": "2026-11-30T12:03:01Z",
            "updated_at": "2026-11-30T12:03:01Z",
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
    brief: object
    metadata: object


@dataclass
class FakeLangfuse:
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
            dataset_items.insert(0, make_v1_item(id, None, {}))
        return None


def langfuse_with_v1(v1_items: list[DatasetItem]) -> FakeLangfuse:
    return FakeLangfuse(datasets_by_name={V1_NAME: FakeDataset(items=v1_items)})


def two_v1_items() -> list[DatasetItem]:
    """As Langfuse lists them (newest first): airplane mode, then WeatherNext."""
    return [
        make_v1_item(
            AIRPLANE_MODE_V1_ID,
            airplane_mode_brief(),
            {"facts_graded_false_by_owner": '["C16","C18"]'},
        ),
        make_v1_item(WEATHERNEXT_V1_ID, weathernext_brief(), {}),
    ]


def run_command(argv: list[str], langfuse_client: FakeLangfuse) -> int:
    return main(argv, connect=lambda: langfuse_client)


def test_a_dry_run_prints_what_would_be_removed_and_writes_nothing(
    capsys: pytest.CaptureFixture[str],
) -> None:
    langfuse_client = langfuse_with_v1(two_v1_items())

    assert run_command([], langfuse_client) == 0

    printed = capsys.readouterr().out
    assert "Read 2 briefs from scriptwriter/v1/dev" in printed
    assert "removes facts C16, C18; the summary; key points K3" in printed
    assert "1 other brief: nothing to remove" in printed
    assert "Dry run: nothing was written. Run again with --apply" in printed
    assert langfuse_client.created_dataset_names == []
    assert langfuse_client.written_items == []


def test_apply_creates_v2_and_writes_every_item_with_its_v2_id(
    capsys: pytest.CaptureFixture[str],
) -> None:
    langfuse_client = langfuse_with_v1(two_v1_items())

    assert run_command(["--apply"], langfuse_client) == 0

    assert langfuse_client.created_dataset_names == [V2_NAME]
    written_ids = {written.item_id for written in langfuse_client.written_items}
    assert written_ids == {"scriptwriter-v2-b_airplane", "scriptwriter-v2-b_weathernext"}
    assert all(written.dataset_name == V2_NAME for written in langfuse_client.written_items)
    assert "Wrote 2 items to scriptwriter/v2/dev" in capsys.readouterr().out


def test_items_are_written_oldest_first_so_langfuse_lists_them_in_v1s_order() -> None:
    # Langfuse lists a dataset's newest items first, so writing in reverse keeps v1's order.
    langfuse_client = langfuse_with_v1(two_v1_items())

    run_command(["--apply"], langfuse_client)

    assert [written.item_id for written in langfuse_client.written_items] == [
        "scriptwriter-v2-b_weathernext",
        "scriptwriter-v2-b_airplane",
    ]


def test_an_existing_v2_dataset_is_not_created_again() -> None:
    langfuse_client = langfuse_with_v1(two_v1_items())
    langfuse_client.datasets_by_name[V2_NAME] = FakeDataset(items=[])

    assert run_command(["--apply"], langfuse_client) == 0

    assert langfuse_client.created_dataset_names == []
    assert len(langfuse_client.written_items) == 2


def test_a_brief_that_cant_be_built_stops_everything_before_anything_is_written(
    capsys: pytest.CaptureFixture[str],
) -> None:
    broken_item = make_v1_item("scriptwriter-v1-b_broken", {"not": "a brief"}, {})
    langfuse_client = langfuse_with_v1([*two_v1_items(), broken_item])

    assert run_command(["--apply"], langfuse_client) == 2

    printed = capsys.readouterr().out
    assert "scriptwriter-v1-b_broken" in printed
    assert langfuse_client.created_dataset_names == []
    assert langfuse_client.written_items == []


def test_a_missing_v1_dataset_exits_2(capsys: pytest.CaptureFixture[str]) -> None:
    assert run_command([], FakeLangfuse(datasets_by_name={})) == 2

    assert "scriptwriter/v1/dev not found in Langfuse" in capsys.readouterr().out


def test_an_unknown_argument_exits_1_without_connecting() -> None:
    def connect_must_not_be_called() -> FakeLangfuse:
        raise AssertionError("connected to Langfuse")

    assert main(["--nope"], connect=connect_must_not_be_called) == 1


def test_help_exits_0() -> None:
    assert main(["--help"], connect=lambda: langfuse_with_v1([])) == 0


def test_after_writing_v2_its_order_is_checked_against_v1(
    capsys: pytest.CaptureFixture[str],
) -> None:
    langfuse_client = langfuse_with_v1(two_v1_items())

    assert run_command(["--apply"], langfuse_client) == 0

    assert "v2 lists its briefs in the same order as v1" in capsys.readouterr().out


def test_a_different_order_in_v2_is_reported_and_exits_2(
    capsys: pytest.CaptureFixture[str],
) -> None:
    langfuse_client = langfuse_with_v1(two_v1_items())
    # v2 already holds the items in the opposite order, so updating them by ID keeps that order.
    langfuse_client.datasets_by_name[V2_NAME] = FakeDataset(
        items=[
            make_v1_item("scriptwriter-v2-b_weathernext", None, {}),
            make_v1_item("scriptwriter-v2-b_airplane", None, {}),
        ]
    )

    assert run_command(["--apply"], langfuse_client) == 2

    assert "v2's brief order differs from v1's" in capsys.readouterr().out


def test_a_langfuse_error_while_writing_exits_2_and_says_a_rerun_is_safe(
    capsys: pytest.CaptureFixture[str],
) -> None:
    langfuse_client = langfuse_with_v1(two_v1_items())
    langfuse_client.write_error = RuntimeError("secret response body")

    assert run_command(["--apply"], langfuse_client) == 2

    printed = capsys.readouterr().out
    assert "secret response body" not in printed
    assert "running it again is safe" in printed
