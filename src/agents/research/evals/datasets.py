"""Upload the three splits to Langfuse as ``simone/v{version}/{dev,validation,heldout}``.

Refuses to overwrite: all three datasets are fetched before anything is written. An existing
dataset whose items match the computed ones is skipped. One that holds only some of them, each
unchanged, is the remains of an interrupted run and is finished ("resumed"). Any other difference
(a changed or extra item) refuses the whole upload, and nothing is written to any dataset.

``client`` is the slice of the Langfuse SDK used here, so tests can pass a fake.
"""

import hashlib
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Literal, Protocol

from langfuse.api import NotFoundError

from agents.research.evals.topics import SplitName, TopicRow

type JsonValue = str | int | float | bool | list[JsonValue] | dict[str, JsonValue] | None

SPLIT_NAMES: tuple[SplitName, ...] = ("dev", "validation", "heldout")
# The hard topics the scriptwriter is stress-tested on; Simone runs on them like any other set.
STRESS_TEST_DATASET_NAME = "simone/scriptwriter-stress-test"
DESCRIPTIONS: dict[SplitName, str] = {
    "dev": "Simone test topics: development set (iterate on prompts against these).",
    "validation": "Simone test topics: validation set (check changes before accepting them).",
    "heldout": "Simone test topics: held-out set (final check only, on explicit request).",
}
Outcome = Literal["created", "skipped", "resumed", "refused"]


class DatasetItemView(Protocol):
    @property
    def id(self) -> str: ...
    @property
    def status(self) -> str: ...
    @property
    def input(self) -> object: ...
    @property
    def expected_output(self) -> object: ...
    @property
    def metadata(self) -> object: ...


class DatasetView(Protocol):
    @property
    def items(self) -> Sequence[DatasetItemView]: ...


class DatasetsClient(Protocol):
    def get_dataset(self, name: str) -> DatasetView: ...
    def create_dataset(
        self, *, name: str, description: str | None, metadata: JsonValue
    ) -> object: ...
    def create_dataset_item(
        self,
        *,
        dataset_name: str,
        input: JsonValue,
        expected_output: JsonValue,
        metadata: JsonValue,
        id: str,
    ) -> object: ...


@dataclass(frozen=True)
class DatasetResult:
    name: str
    outcome: Outcome
    items: int  # items the dataset should hold
    reason: str | None = None


@dataclass(frozen=True)
class UploadReport:
    datasets: list[DatasetResult]

    @property
    def refused(self) -> bool:
        return any(result.outcome == "refused" for result in self.datasets)


@dataclass(frozen=True)
class _Item:
    input: JsonValue
    expected_output: JsonValue
    metadata: JsonValue


def dataset_name(version: int, split_name: SplitName) -> str:
    return f"simone/v{version}/{split_name}"


def _normalise(topic: str) -> str:
    return " ".join(re.sub(r"[^\w\s]", "", topic.lower()).split())


def item_id(version: int, topic: str) -> str:
    """A fixed, globally unique item id, so writing the same topic again updates in place."""
    digest = hashlib.sha256(_normalise(topic).encode("utf-8")).hexdigest()
    return f"simone-v{version}-{digest[:16]}"


def _item(row: TopicRow) -> _Item:
    """Owner decision (2026-11-24): an item is its input only, no expected output or metadata."""
    return _Item(input={"topic": row.topic}, expected_output=None, metadata=None)


def _existing(client: DatasetsClient, name: str) -> dict[str, _Item] | None:
    """The dataset's active items by id, or None when the dataset does not exist."""
    try:
        dataset = client.get_dataset(name)
    except NotFoundError:
        return None
    return {
        item.id: _Item(
            input=_json(item.input),
            expected_output=_json(item.expected_output),
            metadata=_json(item.metadata),
        )
        for item in dataset.items
        if item.status == "ACTIVE"
    }


def _json(value: object) -> JsonValue:
    """Narrow a value read back from Langfuse to plain JSON (anything else becomes its repr)."""
    if value is None or isinstance(value, str | int | float | bool):
        return value
    if isinstance(value, list | tuple):
        return [_json(entry) for entry in value]
    if isinstance(value, Mapping):
        return {str(key): _json(entry) for key, entry in value.items()}
    return repr(value)


def _compare(existing: Mapping[str, _Item], wanted: Mapping[str, _Item]) -> str | None:
    """None when ``existing`` is an unchanged subset of ``wanted``; else why it differs."""
    changed = sum(1 for key, item in existing.items() if key in wanted and wanted[key] != item)
    extra = sum(1 for key in existing if key not in wanted)
    if not changed and not extra:
        return None
    return f"its items differ from this file ({changed} changed, {extra} not in this file)"


def upload(
    splits: Mapping[SplitName, Sequence[TopicRow]],
    client: DatasetsClient,
    *,
    version: int = 1,
    test_name: str,
    source_file: str,
    seed: int,
) -> UploadReport:
    """Upload each split as its own dataset; never overwrite or duplicate anything."""
    wanted: dict[SplitName, dict[str, _Item]] = {
        name: {item_id(version, row.topic): _item(row) for row in splits[name]}
        for name in SPLIT_NAMES
    }
    existing = {name: _existing(client, dataset_name(version, name)) for name in SPLIT_NAMES}

    plan = _plan_each_dataset(version, wanted, existing)

    if any(result.outcome == "refused" for result in plan.values()):
        return UploadReport(_refuse_every_dataset_that_would_be_written(list(plan.values())))

    metadata: JsonValue = {
        "version": version,
        "seed": seed,
        "test_name": test_name,
        "source_file": source_file,
    }
    for name in SPLIT_NAMES:
        _create_dataset_and_add_missing_items(
            client=client,
            planned=plan[name],
            items_already_in_langfuse=existing[name],
            items_wanted=wanted[name],
            name=name,
            metadata=metadata,
        )
    return UploadReport(list(plan.values()))


def _plan_each_dataset(
    version: int,
    wanted: Mapping[SplitName, Mapping[str, _Item]],
    existing: Mapping[SplitName, Mapping[str, _Item] | None],
) -> dict[SplitName, DatasetResult]:
    """Decide for each split whether it is created, skipped, resumed or refused."""
    plan: dict[SplitName, DatasetResult] = {}
    for name in SPLIT_NAMES:
        full_name, items, current = dataset_name(version, name), wanted[name], existing[name]
        if current is None:
            plan[name] = DatasetResult(full_name, "created", len(items))
        elif (reason := _compare(current, items)) is not None:
            plan[name] = DatasetResult(full_name, "refused", len(items), reason)
        elif current.keys() == items.keys():
            plan[name] = DatasetResult(full_name, "skipped", len(items))
        else:
            plan[name] = DatasetResult(full_name, "resumed", len(items))
    return plan


def _refuse_every_dataset_that_would_be_written(
    results: list[DatasetResult],
) -> list[DatasetResult]:
    """When any dataset is refused nothing is written, so datasets that would have been created
    or resumed are reported as refused too."""
    return [
        result
        if result.outcome in ("refused", "skipped")
        else DatasetResult(
            result.name, "refused", result.items, "not written: another dataset differs"
        )
        for result in results
    ]


def _create_dataset_and_add_missing_items(
    *,
    client: DatasetsClient,
    planned: DatasetResult,
    items_already_in_langfuse: Mapping[str, _Item] | None,
    items_wanted: Mapping[str, _Item],
    name: SplitName,
    metadata: JsonValue,
) -> None:
    """Create the dataset if it is new, then add the items it does not have yet."""
    if planned.outcome == "skipped":
        return
    if items_already_in_langfuse is None:
        client.create_dataset(name=planned.name, description=DESCRIPTIONS[name], metadata=metadata)
    for key, item in items_wanted.items():
        if items_already_in_langfuse is not None and key in items_already_in_langfuse:
            continue
        client.create_dataset_item(
            dataset_name=planned.name,
            input=item.input,
            expected_output=item.expected_output,
            metadata=item.metadata,
            id=key,
        )
