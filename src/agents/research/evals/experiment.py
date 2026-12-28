"""Run Simone on a test-topic dataset as a Langfuse experiment, for reviewing its outputs.

Each dataset item creates a ``running`` brief with ``origin = experiment``, runs the same pipeline
the API runs, and returns the saved brief as the item's output (the full brief when complete,
else its status and ``error_detail``). No evaluators, scores or summaries: outputs only.

Trace nesting: Langfuse opens an item span, then calls the task. The task is ``async`` and runs
the blocking pipeline with ``asyncio.to_thread``, which copies the current context (and with it
the OpenTelemetry span) into the worker thread, so the pipeline's root observation, started with
``start_as_current_observation`` on the same Langfuse client, nests under the item.
"""

import asyncio
import logging
import threading
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Protocol

from langfuse.api import DatasetItem, NotFoundError
from langfuse.experiment import TaskFunction

from agents.research.evals.datasets import JsonValue
from agents.research.pipeline.run import PipelineRunner
from core.db.briefs_repo import BriefRecord, create_running_brief, get_brief
from core.db.connection import SessionFactory

logger = logging.getLogger(__name__)

NO_TOPIC = "item input has no topic"


class ExperimentResultView(Protocol):
    """The slice of langfuse's ``ExperimentResult`` used here."""

    @property
    def run_name(self) -> str: ...
    @property
    def experiment_url(self) -> str | None: ...


class ExperimentDataset(Protocol):
    """The slice of langfuse's ``DatasetClient`` used here."""

    @property
    def items(self) -> Sequence[object]: ...
    def run_experiment(
        self,
        *,
        name: str,
        run_name: str | None,
        description: str | None,
        task: TaskFunction,
        max_concurrency: int,
        metadata: dict[str, str] | None,
    ) -> ExperimentResultView: ...


class ExperimentClient(Protocol):
    """The slice of the Langfuse client used here; it must be the pipeline's own client."""

    def get_dataset(self, name: str) -> ExperimentDataset: ...


@dataclass(frozen=True)
class ExperimentDeps:
    create_brief: Callable[[str], str]  # topic -> id of a new running experiment brief
    run_pipeline: PipelineRunner  # never raises; records the brief's final status
    read_brief: Callable[[str], BriefRecord | None]


@dataclass(frozen=True)
class ItemOutcome:
    topic: str
    brief_id: str | None  # None when no brief was created
    status: str


@dataclass(frozen=True)
class ExperimentRun:
    dataset_name: str
    run_name: str
    url: str | None
    items: list[ItemOutcome]


class DatasetUnavailableError(Exception):
    """The dataset could not be fetched (missing, empty, or Langfuse unreachable)."""


def experiment_deps(sessions: SessionFactory, run_pipeline: PipelineRunner) -> ExperimentDeps:
    """The real brief store: each brief is saved with ``origin = experiment``."""

    def create(topic: str) -> str:
        with sessions() as session:
            return create_running_brief(session, topic=topic, origin="experiment", forced=False)

    def read(brief_id: str) -> BriefRecord | None:
        with sessions() as session:
            return get_brief(session, brief_id)

    return ExperimentDeps(create_brief=create, run_pipeline=run_pipeline, read_brief=read)


def _topic(item: object) -> str | None:
    """The item's ``input["topic"]`` when it is a string, else None."""
    raw: object = item.input if isinstance(item, DatasetItem) else None
    if isinstance(item, Mapping):
        raw = item.get("input")
    if not isinstance(raw, Mapping):
        return None
    topic: object = raw.get("topic")
    return topic if isinstance(topic, str) else None


def _output(record: BriefRecord) -> JsonValue:
    if record.status == "complete" and record.brief is not None:
        brief: JsonValue = record.brief.model_dump(mode="json")
        return brief
    return {"status": record.status, "error_detail": record.error_detail}


def _fetch(langfuse: ExperimentClient, name: str) -> ExperimentDataset:
    try:
        dataset = langfuse.get_dataset(name)
    except NotFoundError:
        raise DatasetUnavailableError(f"dataset {name} not found in Langfuse") from None
    except Exception as error:
        raise DatasetUnavailableError(
            f"could not fetch dataset {name} from Langfuse ({type(error).__name__})"
        ) from error
    if not dataset.items:
        raise DatasetUnavailableError(f"dataset {name} has no items")
    return dataset


def run_experiment(
    dataset_name: str,
    *,
    name: str,
    deps: ExperimentDeps,
    langfuse: ExperimentClient,
    max_concurrency: int,
    on_item: Callable[[ItemOutcome], None] | None = None,
    extra_run_metadata: Mapping[str, str] | None = None,
) -> ExperimentRun:
    """Run every item of the dataset ``dataset_name``; a failing topic is a result, not a crash.

    ``dataset_name`` is the full Langfuse name: ``simone/v1/<split>`` for a split, or
    ``STRESS_TEST_DATASET_NAME`` for the scriptwriter stress-test topics.

    ``name`` labels the run; Langfuse appends a timestamp, so a reused label never merges into
    an earlier run. ``on_item`` is called once per finished item. ``extra_run_metadata`` is
    added to the run's Langfuse metadata.
    """
    dataset = _fetch(langfuse, dataset_name)
    lock = threading.Lock()
    outcomes: list[ItemOutcome] = []

    def finish(outcome: ItemOutcome, output: JsonValue) -> JsonValue:
        with lock:
            outcomes.append(outcome)
            if on_item is not None:
                on_item(outcome)
        return output

    async def task(*, item: object, **kwargs: object) -> JsonValue:
        del kwargs
        topic = _topic(item)
        if topic is None:
            return finish(
                ItemOutcome(topic="(no topic)", brief_id=None, status="error"),
                {"status": "error", "error_detail": NO_TOPIC},
            )
        brief_id: str | None = None
        try:
            brief_id = await asyncio.to_thread(deps.create_brief, topic)
            await asyncio.to_thread(deps.run_pipeline, brief_id, topic)
            record = await asyncio.to_thread(deps.read_brief, brief_id)
        except Exception as error:
            logger.exception("experiment item %r failed", topic)
            return finish(
                ItemOutcome(topic=topic, brief_id=brief_id, status="error"),
                {
                    "status": "error",
                    "error_detail": f"experiment task failed: {type(error).__name__}",
                },
            )
        if record is None:
            return finish(
                ItemOutcome(topic=topic, brief_id=brief_id, status="error"),
                {"status": "error", "error_detail": "brief not found after the run"},
            )
        return finish(
            ItemOutcome(topic=topic, brief_id=brief_id, status=record.status), _output(record)
        )

    result = dataset.run_experiment(
        name=name,
        run_name=None,
        description=f"Simone outputs on {dataset_name}",
        task=task,
        max_concurrency=max_concurrency,
        metadata={"dataset": dataset_name, **(extra_run_metadata or {})},
    )
    with lock:
        items = list(outcomes)
    return ExperimentRun(
        dataset_name=dataset_name, run_name=result.run_name, url=result.experiment_url, items=items
    )
