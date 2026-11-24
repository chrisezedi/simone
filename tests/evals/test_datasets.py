"""Uploading the three splits to Langfuse: create, skip identical, refuse on difference, resume."""

from dataclasses import dataclass, field
from pathlib import Path

import pytest
from langfuse.api import NotFoundError
from langfuse.api.core.api_error import ApiError

from simone.evals.datasets import (
    JsonValue,
    UploadReport,
    dataset_name,
    item_id,
    upload,
)
from simone.evals.topics import SEED, SplitName, TopicRow, load_topics, split

REAL_FILE = Path(__file__).resolve().parents[2] / "docs" / "dataset" / "simone-v1-topics.json"
NAMES = ("simone/v1/dev", "simone/v1/validation", "simone/v1/heldout")


@dataclass(frozen=True)
class FakeItem:
    id: str
    input: object
    expected_output: object
    metadata: object
    status: str = "ACTIVE"


@dataclass
class FakeDataset:
    description: str | None
    metadata: object
    items: list[FakeItem] = field(default_factory=list)


@dataclass
class FakeClient:
    datasets: dict[str, FakeDataset] = field(default_factory=dict)
    writes: list[tuple[str, str]] = field(default_factory=list)
    get_error: Exception | None = None

    def get_dataset(self, name: str) -> FakeDataset:
        if self.get_error is not None:
            raise self.get_error
        if name not in self.datasets:
            raise NotFoundError(body={"message": "Dataset not found"})
        return self.datasets[name]

    def create_dataset(
        self, *, name: str, description: str | None, metadata: JsonValue
    ) -> FakeDataset:
        self.writes.append(("create_dataset", name))
        self.datasets[name] = FakeDataset(description=description, metadata=metadata)
        return self.datasets[name]

    def create_dataset_item(
        self,
        *,
        dataset_name: str,
        input: JsonValue,
        expected_output: JsonValue,
        metadata: JsonValue,
        id: str,
    ) -> FakeItem:
        self.writes.append(("create_dataset_item", id))
        item = FakeItem(id=id, input=input, expected_output=expected_output, metadata=metadata)
        dataset = self.datasets[dataset_name]
        dataset.items = [old for old in dataset.items if old.id != id] + [item]
        return item


def real_splits() -> dict[SplitName, list[TopicRow]]:
    topics_file, problems = load_topics(REAL_FILE)
    assert problems == []
    assert topics_file is not None
    return split(topics_file.rows)


def run(client: FakeClient, splits: dict[SplitName, list[TopicRow]] | None = None) -> UploadReport:
    return upload(
        real_splits() if splits is None else splits,
        client,
        version=1,
        test_name="Writing Test",
        source_file="docs/dataset/simone-v1-topics.json",
        seed=SEED,
    )


def outcomes(report: UploadReport) -> dict[str, str]:
    return {result.name: result.outcome for result in report.datasets}


def uploaded() -> FakeClient:
    client = FakeClient()
    run(client)
    client.writes.clear()
    return client


# --- names and ids ---------------------------------------------------------------------------


def test_dataset_names_are_versioned_folders() -> None:
    assert dataset_name(1, "dev") == "simone/v1/dev"
    assert dataset_name(2, "heldout") == "simone/v2/heldout"


def test_item_id_is_fixed_and_ignores_case_punctuation_and_spacing() -> None:
    first = item_id(1, "Why do we dream?")
    assert first == item_id(1, "  why do   WE dream ")
    assert first.startswith("simone-v1-")
    assert len(first) == len("simone-v1-") + 16
    assert item_id(2, "Why do we dream?") != first
    assert item_id(1, "Why do we laugh?") != first


# --- create ----------------------------------------------------------------------------------


def test_first_upload_creates_all_three_datasets() -> None:
    client = FakeClient()
    report = run(client)
    assert outcomes(report) == dict.fromkeys(NAMES, "created")
    assert not report.refused
    sizes = {name: len(client.datasets[name].items) for name in NAMES}
    assert sizes == {"simone/v1/dev": 16, "simone/v1/validation": 7, "simone/v1/heldout": 7}


def test_dataset_metadata_and_description() -> None:
    client = FakeClient()
    run(client)
    dev = client.datasets["simone/v1/dev"]
    assert dev.metadata == {
        "version": 1,
        "seed": SEED,
        "test_name": "Writing Test",
        "source_file": "docs/dataset/simone-v1-topics.json",
    }
    assert dev.description


def test_evergreen_item_fields() -> None:
    client = FakeClient()
    splits = real_splits()
    run(client, splits)
    row = next(r for rows in splits.values() for r in rows if r.position == 1)
    items = [item for name in NAMES for item in client.datasets[name].items]
    item = next(i for i in items if i.id == item_id(1, row.topic))
    assert item.input == {"topic": row.topic}
    assert item.metadata == {
        "category": "evergreen_well_covered",
        "topic_type": "evergreen",
        "expected_status": "complete",
        "notes": row.notes,
        "written_on": None,
    }
    assert item.expected_output == {
        "reference_facts": [{"fact": f.fact, "source": f.source} for f in row.reference_facts]
    }


def test_current_item_has_no_expected_output_and_an_iso_date() -> None:
    client = FakeClient()
    splits = real_splits()
    run(client, splits)
    row = next(r for rows in splits.values() for r in rows if r.position == 20)
    items = [item for name in NAMES for item in client.datasets[name].items]
    item = next(i for i in items if i.id == item_id(1, row.topic))
    assert item.expected_output is None
    assert isinstance(item.metadata, dict)
    assert item.metadata["written_on"] == "2026-11-24"
    assert item.metadata["topic_type"] == "current"


# --- skip ------------------------------------------------------------------------------------


def test_second_upload_skips_all_and_writes_nothing() -> None:
    client = uploaded()
    report = run(client)
    assert outcomes(report) == dict.fromkeys(NAMES, "skipped")
    assert client.writes == []


def test_archived_items_are_ignored() -> None:
    client = uploaded()
    stray = FakeItem(id="old", input={"topic": "x"}, expected_output=None, metadata={})
    client.datasets["simone/v1/dev"].items.append(
        FakeItem(stray.id, stray.input, stray.expected_output, stray.metadata, status="ARCHIVED")
    )
    assert outcomes(run(client)) == dict.fromkeys(NAMES, "skipped")


# --- refuse ----------------------------------------------------------------------------------


def changed_splits() -> dict[SplitName, list[TopicRow]]:
    splits = real_splits()
    first = splits["dev"][0]
    splits["dev"][0] = first.model_copy(update={"notes": first.notes + " (edited)"})
    return splits


def test_changed_item_is_refused_and_nothing_is_written_anywhere() -> None:
    client = uploaded()
    del client.datasets["simone/v1/heldout"]  # would otherwise be created
    report = run(client, changed_splits())
    assert report.refused
    assert outcomes(report)["simone/v1/dev"] == "refused"
    assert client.writes == []
    assert "simone/v1/heldout" not in client.datasets
    reason = next(r.reason for r in report.datasets if r.name == "simone/v1/dev")
    assert reason is not None
    assert "1 changed" in reason


def test_extra_item_is_refused() -> None:
    client = uploaded()
    client.datasets["simone/v1/validation"].items.append(
        FakeItem(id="someone-else", input={"topic": "x"}, expected_output=None, metadata={})
    )
    report = run(client)
    assert outcomes(report)["simone/v1/validation"] == "refused"
    assert client.writes == []


# --- resume ----------------------------------------------------------------------------------


def test_partial_dataset_is_resumed_by_writing_only_the_missing_items() -> None:
    client = uploaded()
    dev = client.datasets["simone/v1/dev"]
    kept = dev.items[:5]
    missing = {item.id for item in dev.items[5:]}
    dev.items = list(kept)
    del client.datasets["simone/v1/heldout"]
    report = run(client)
    assert outcomes(report) == {
        "simone/v1/dev": "resumed",
        "simone/v1/validation": "skipped",
        "simone/v1/heldout": "created",
    }
    dev_writes = {item for kind, item in client.writes if kind == "create_dataset_item"} & (
        missing | {i.id for i in kept}
    )
    assert dev_writes == missing
    assert ("create_dataset", "simone/v1/dev") not in client.writes
    assert len(client.datasets["simone/v1/dev"].items) == 16


def test_empty_existing_dataset_is_resumed() -> None:
    client = uploaded()
    client.datasets["simone/v1/heldout"].items = []
    report = run(client)
    assert outcomes(report)["simone/v1/heldout"] == "resumed"
    assert len(client.datasets["simone/v1/heldout"].items) == 7


# --- errors ----------------------------------------------------------------------------------


def test_other_langfuse_errors_propagate_and_nothing_is_written() -> None:
    client = FakeClient(get_error=ApiError(status_code=500, body="boom"))
    with pytest.raises(ApiError):
        run(client)
    assert client.writes == []
