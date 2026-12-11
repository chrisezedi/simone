"""The experiment runner against fakes: each item creates a brief, runs it, returns it."""

import asyncio
import contextvars
import threading
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime

import pytest
import sqlalchemy as sa
from langfuse.api import DatasetItem, NotFoundError
from langfuse.experiment import TaskFunction
from sqlmodel import Session

from agents.research.evals.experiment import (
    DatasetUnavailableError,
    ExperimentDeps,
    ItemOutcome,
    experiment_deps,
    run_experiment,
)
from agents.research.pipeline.schemas import GatedBrief
from core.config import PINS
from core.db.briefs_repo import BriefRecord, Status, finish_brief, get_brief
from core.db.connection import session_factory
from tests.pipeline.test_schemas import make_brief

# Set by the fake experiment runner around each task call, as Langfuse's item span would be.
CURRENT_ITEM: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "current_item", default=None
)


def dataset_item(topic_input: object, item_id: str = "item-1") -> DatasetItem:
    return DatasetItem.model_validate(
        {
            "id": item_id,
            "status": "ACTIVE",
            "input": topic_input,
            "expected_output": None,
            "metadata": None,
            "dataset_id": "ds-1",
            "dataset_name": "simone/v1/dev",
            "created_at": "2026-11-24T12:00:00Z",
            "updated_at": "2026-11-24T12:00:00Z",
            "media_references": [],
        }
    )


@dataclass
class FakeResult:
    run_name: str
    experiment_url: str | None


@dataclass
class FakeDataset:
    items: list[DatasetItem]
    calls: list[dict[str, object]] = field(default_factory=list)
    outputs: list[object] = field(default_factory=list)

    def run_experiment(
        self,
        *,
        name: str,
        run_name: str | None,
        description: str | None,
        task: TaskFunction,
        max_concurrency: int,
        metadata: dict[str, str] | None,
    ) -> FakeResult:
        self.calls.append(
            {
                "name": name,
                "run_name": run_name,
                "description": description,
                "max_concurrency": max_concurrency,
                "metadata": metadata,
            }
        )

        async def one(item: DatasetItem, limit: asyncio.Semaphore) -> object:
            async with limit:
                token = CURRENT_ITEM.set(item.id)
                try:
                    result = task(item=item)
                    if asyncio.iscoroutine(result):
                        result = await result
                    output: object = result
                    return output
                finally:
                    CURRENT_ITEM.reset(token)

        async def everything() -> list[object]:
            limit = asyncio.Semaphore(max_concurrency)
            return list(await asyncio.gather(*(one(item, limit) for item in self.items)))

        self.outputs = asyncio.run(everything())
        return FakeResult(run_name=f"{name} - 2026-11-25T14:30:00Z", experiment_url="https://lf/x")


@dataclass
class FakeLangfuse:
    datasets: dict[str, FakeDataset]
    error: Exception | None = None
    asked: list[str] = field(default_factory=list)

    def get_dataset(self, name: str) -> FakeDataset:
        self.asked.append(name)
        if self.error is not None:
            raise self.error
        return self.datasets[name]


def record(brief_id: str, topic: str, status: Status, error_detail: str | None) -> BriefRecord:
    now = datetime(2026, 11, 25, 14, 30, tzinfo=UTC)
    return BriefRecord(
        id=brief_id,
        topic=topic,
        origin="experiment",
        topic_type=None,
        status=status,
        passed=True if status == "complete" else None,
        error_detail=error_detail,
        schema_version=1,
        rulebook_version=None,
        created_at=now,
        updated_at=now,
        pins=None,
        brief=GatedBrief.model_validate(make_brief().model_dump())
        if status == "complete"
        else None,
    )


@dataclass
class FakeBriefs:
    """Creates, runs and reads back briefs; topics in ``fail`` end as error, like run_pipeline."""

    fail: Sequence[str] = ()
    lock: threading.Lock = field(default_factory=threading.Lock)
    created: list[str] = field(default_factory=list)
    ran: list[tuple[str, str]] = field(default_factory=list)
    seen_item: list[str | None] = field(default_factory=list)
    run_threads: set[int] = field(default_factory=set)
    saved: dict[str, BriefRecord] = field(default_factory=dict)

    def create(self, topic: str) -> str:
        with self.lock:
            brief_id = f"B{len(self.created) + 1}"
            self.created.append(topic)
        return brief_id

    def run(self, brief_id: str, topic: str) -> None:
        with self.lock:
            self.ran.append((brief_id, topic))
            self.seen_item.append(CURRENT_ITEM.get())
            self.run_threads.add(threading.get_ident())
            if topic in self.fail:
                self.saved[brief_id] = record(brief_id, topic, "error", "search failed")
            else:
                self.saved[brief_id] = record(brief_id, topic, "complete", None)

    def read(self, brief_id: str) -> BriefRecord | None:
        with self.lock:
            return self.saved.get(brief_id)

    def deps(self) -> ExperimentDeps:
        return ExperimentDeps(create_brief=self.create, run_pipeline=self.run, read_brief=self.read)


def langfuse_with(
    *items: DatasetItem, dataset_name: str = "simone/v1/dev"
) -> tuple[FakeLangfuse, FakeDataset]:
    dataset = FakeDataset(items=list(items))
    return FakeLangfuse(datasets={dataset_name: dataset}), dataset


def test_each_item_creates_a_brief_runs_the_pipeline_and_returns_the_brief_json() -> None:
    langfuse, dataset = langfuse_with(dataset_item({"topic": "why we procrastinate"}))
    briefs = FakeBriefs()

    run = run_experiment(
        "simone/v1/dev", name="baseline", deps=briefs.deps(), langfuse=langfuse, max_concurrency=2
    )

    assert langfuse.asked == ["simone/v1/dev"]
    assert briefs.created == ["why we procrastinate"]
    assert briefs.ran == [("B1", "why we procrastinate")]
    assert dataset.outputs == [make_brief().model_dump(mode="json")]
    assert run.dataset_name == "simone/v1/dev"
    assert run.run_name == "baseline - 2026-11-25T14:30:00Z"
    assert run.url == "https://lf/x"
    assert run.items == [
        ItemOutcome(topic="why we procrastinate", brief_id="B1", status="complete")
    ]


def test_the_experiment_is_named_with_no_evaluators_and_the_given_concurrency() -> None:
    langfuse, dataset = langfuse_with(
        dataset_item({"topic": "t"}), dataset_name="simone/v1/validation"
    )
    run_experiment(
        "simone/v1/validation",
        name="after fix",
        deps=FakeBriefs().deps(),
        langfuse=langfuse,
        max_concurrency=3,
    )
    call = dataset.calls[0]
    assert call["name"] == "after fix"
    assert call["run_name"] is None  # a reused label never merges into an earlier run
    assert call["max_concurrency"] == 3
    assert call["metadata"] == {"dataset": "simone/v1/validation"}


def test_the_experiment_runs_on_the_dataset_it_is_given_by_full_name() -> None:
    langfuse, dataset = langfuse_with(
        dataset_item({"topic": "t"}), dataset_name="simone/scriptwriter-stress-test"
    )

    run = run_experiment(
        "simone/scriptwriter-stress-test",
        name="stress",
        deps=FakeBriefs().deps(),
        langfuse=langfuse,
        max_concurrency=2,
    )

    assert langfuse.asked == ["simone/scriptwriter-stress-test"]
    assert run.dataset_name == "simone/scriptwriter-stress-test"
    call = dataset.calls[0]
    assert call["description"] == "Simone outputs on simone/scriptwriter-stress-test"
    assert call["metadata"] == {"dataset": "simone/scriptwriter-stress-test"}


def test_a_failing_topic_returns_its_status_and_the_run_carries_on() -> None:
    langfuse, dataset = langfuse_with(
        dataset_item({"topic": "bad topic"}, "i1"),
        dataset_item({"topic": "good topic"}, "i2"),
    )
    briefs = FakeBriefs(fail=["bad topic"])

    run = run_experiment(
        "simone/v1/dev", name="x", deps=briefs.deps(), langfuse=langfuse, max_concurrency=2
    )

    outputs = dict(zip(["bad topic", "good topic"], dataset.outputs, strict=True))
    assert outputs["bad topic"] == {"status": "error", "error_detail": "search failed"}
    assert outputs["good topic"] == make_brief().model_dump(mode="json")
    assert sorted((o.topic, o.status) for o in run.items) == [
        ("bad topic", "error"),
        ("good topic", "complete"),
    ]


@pytest.mark.parametrize("bad_input", [{"topic": 3}, {"other": "x"}, "just a string", None])
def test_an_item_without_a_string_topic_returns_an_error_and_creates_nothing(
    bad_input: object,
) -> None:
    langfuse, dataset = langfuse_with(dataset_item(bad_input))
    briefs = FakeBriefs()

    run = run_experiment(
        "simone/v1/dev", name="x", deps=briefs.deps(), langfuse=langfuse, max_concurrency=2
    )

    assert briefs.created == []
    assert dataset.outputs == [{"status": "error", "error_detail": "item input has no topic"}]
    assert len(run.items) == 1
    assert run.items[0].brief_id is None
    assert run.items[0].status == "error"


def test_a_crash_in_the_task_is_an_error_output_not_a_dropped_item() -> None:
    langfuse, dataset = langfuse_with(dataset_item({"topic": "t"}))

    def broken_create(topic: str) -> str:
        raise RuntimeError("database went away")

    briefs = FakeBriefs()
    deps = ExperimentDeps(
        create_brief=broken_create, run_pipeline=briefs.run, read_brief=briefs.read
    )

    run = run_experiment("simone/v1/dev", name="x", deps=deps, langfuse=langfuse, max_concurrency=2)

    assert dataset.outputs == [
        {"status": "error", "error_detail": "experiment task failed: RuntimeError"}
    ]
    assert run.items == [ItemOutcome(topic="t", brief_id=None, status="error")]


def test_a_brief_that_cannot_be_read_back_is_an_error_output() -> None:
    langfuse, dataset = langfuse_with(dataset_item({"topic": "t"}))
    briefs = FakeBriefs()
    deps = ExperimentDeps(
        create_brief=briefs.create, run_pipeline=briefs.run, read_brief=lambda brief_id: None
    )

    run = run_experiment("simone/v1/dev", name="x", deps=deps, langfuse=langfuse, max_concurrency=2)

    assert dataset.outputs == [{"status": "error", "error_detail": "brief not found after the run"}]
    assert run.items == [ItemOutcome(topic="t", brief_id="B1", status="error")]


def test_the_pipeline_runs_in_a_worker_thread_that_keeps_the_items_context() -> None:
    """The trace nesting relies on this: the item span's context must reach the pipeline."""
    langfuse, _ = langfuse_with(
        dataset_item({"topic": "a"}, "i1"), dataset_item({"topic": "b"}, "i2")
    )
    briefs = FakeBriefs()

    run_experiment(
        "simone/v1/dev", name="x", deps=briefs.deps(), langfuse=langfuse, max_concurrency=2
    )

    assert sorted(item for item in briefs.seen_item if item is not None) == ["i1", "i2"]
    assert threading.get_ident() not in briefs.run_threads


def test_each_finished_item_is_reported_as_it_finishes() -> None:
    langfuse, _ = langfuse_with(
        dataset_item({"topic": "a"}, "i1"), dataset_item({"topic": "b"}, "i2")
    )
    seen: list[ItemOutcome] = []

    run_experiment(
        "simone/v1/dev",
        name="x",
        deps=FakeBriefs().deps(),
        langfuse=langfuse,
        max_concurrency=1,
        on_item=seen.append,
    )

    assert [o.topic for o in seen] == ["a", "b"]


def test_a_missing_dataset_is_reported_as_unavailable() -> None:
    langfuse = FakeLangfuse(datasets={}, error=NotFoundError(body="no such dataset"))
    with pytest.raises(DatasetUnavailableError, match="simone/v1/heldout"):
        run_experiment(
            "simone/v1/heldout",
            name="x",
            deps=FakeBriefs().deps(),
            langfuse=langfuse,
            max_concurrency=2,
        )


def test_an_unreachable_langfuse_is_reported_as_unavailable() -> None:
    langfuse = FakeLangfuse(datasets={}, error=ConnectionError("refused"))
    with pytest.raises(DatasetUnavailableError, match="ConnectionError"):
        run_experiment(
            "simone/v1/dev",
            name="x",
            deps=FakeBriefs().deps(),
            langfuse=langfuse,
            max_concurrency=2,
        )


def test_an_empty_dataset_is_reported_as_unavailable() -> None:
    langfuse, _ = langfuse_with()
    with pytest.raises(DatasetUnavailableError, match="no items"):
        run_experiment(
            "simone/v1/dev",
            name="x",
            deps=FakeBriefs().deps(),
            langfuse=langfuse,
            max_concurrency=2,
        )


def test_experiment_deps_save_briefs_with_the_experiment_origin(
    session: Session, migrated_engine: sa.Engine
) -> None:
    deps = experiment_deps(session_factory(migrated_engine), lambda brief_id, topic: None)

    brief_id = deps.create_brief("why we procrastinate")
    created = get_brief(session, brief_id)
    assert created is not None
    assert (created.origin, created.status) == ("experiment", "running")

    with Session(migrated_engine) as other:
        finish_brief(
            other,
            brief_id,
            status="error",
            passed=None,
            brief=None,
            error_detail="search failed",
            rulebook_version=None,
            pins=PINS,
        )
    read_back = deps.read_brief(brief_id)
    assert read_back is not None
    assert (read_back.status, read_back.error_detail) == ("error", "search failed")
