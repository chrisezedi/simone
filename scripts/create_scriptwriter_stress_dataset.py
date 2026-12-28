"""Gate the briefs of one Simone stress run and write the passed ones to scriptwriter/stress-test
(ADR 0026).

    uv run --env-file .env python -m scripts.create_scriptwriter_stress_dataset --run NAME
    uv run --env-file .env python -m scripts.create_scriptwriter_stress_dataset --run NAME --apply

    --run NAME   the Simone run on simone/scriptwriter-stress-test: its label (the newest run
                 with that label is used) or its full name
    --apply      run the gate (paid) and write the passed briefs

Without --apply (free) it reads the run's items from Langfuse, finds each topic's brief in
Postgres by the item's trace ID, and lists every topic by kind with Simone's status. No gate call
is made and nothing is written.

With --apply it runs the real gate (``run_gate``, with the judges production builds and the
locked judge prompt version) on each brief that is ready for it, using the pages Simone saved in
that run, and prints each topic's result by kind. Then it creates the dataset if needed and
writes one item per passed brief under a fixed ID ("scriptwriter-stress-<brief id>"), so running
it again updates the same items instead of adding copies. Items are written oldest first, so
Langfuse lists them in topic-file order. The gate's result is never written to Postgres.

Exit codes: 0 done, 1 bad arguments, 2 couldn't start (settings, Langfuse, Postgres, the judge
prompt, a run not found, or a run on another dataset) or couldn't finish writing, 3 a gate
error on some brief (the others are still written, and running it again is safe).
"""

import argparse
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Protocol

import sqlalchemy as sa
from langfuse import Langfuse
from langfuse.api import DatasetItem, Experiment, ExperimentItem, NotFoundError
from sqlalchemy.exc import SQLAlchemyError

from agents.research.evals.datasets import STRESS_TEST_DATASET_NAME as SIMONE_STRESS_DATASET_NAME
from agents.research.evals.judges.factual_accuracy import JUDGE_TRUE_PROMPT
from agents.research.pipeline.gate import GateJudges, GateResult, run_gate
from agents.research.pipeline.schemas import Brief
from agents.scriptwriter.review_page_data import (
    LANGFUSE_PAGE_SIZE,
    ReviewPageLangfuseClient,
    is_run_named,
    list_experiment_items,
    read_dataset_item_id,
    read_metadata,
)
from agents.scriptwriter.run_on_dataset import SCRIPTWRITER_STRESS_TEST_DATASET_NAME
from agents.scriptwriter.stress_dataset import (
    GateRunner,
    SimoneBriefPages,
    StressDatasetItem,
    StressTopicInRun,
    StressTopicOutcome,
    describe_topic_before_gate,
    gate_stress_topic,
    sort_brief_for_gate,
)
from core.api.app import build_gate_factory
from core.config import (
    JUDGE_TRUE_PROMPT_VERSION,
    PINS,
    ConfigError,
    load_settings_from_env,
    require_langfuse_keys,
)
from core.db.briefs_repo import BriefRecord, get_brief_by_langfuse_trace_id, get_source_pages
from core.db.connection import SessionFactory, make_engine, session_factory
from core.llm.client import LLMClient
from core.prompt_store import LangfusePromptSource, PromptUnavailableError

STRESS_SCRIPTWRITER_DATASET_DESCRIPTION = (
    "Simone's briefs on the hard stress-test topics that passed the gate, for testing the "
    "scriptwriter and its judges on real failures (ADR 0026)."
)
LANGFUSE_TIMEOUT_SECONDS = 30
# Langfuse needs a lower bound on start time when listing runs; the stress topics were first
# uploaded on 2026-12-02, so no stress run started before 2026-12-01.
EARLIEST_STRESS_RUN_START = datetime(2026, 12, 1, tzinfo=UTC)
TOPIC_COLUMN_WIDTH = 64


# --- what this command connects to ----------------------------------------------------------------


class DatasetWithIdAndItems(Protocol):
    @property
    def id(self) -> str: ...
    @property
    def items(self) -> Sequence[DatasetItem]: ...


class StressDatasetLangfuseClient(ReviewPageLangfuseClient, Protocol):
    """The part of the ``Langfuse`` client used here: reading runs (as the review page does)
    and writing a dataset (tests pass a fake)."""

    def create_dataset(self, *, name: str, description: str | None) -> object: ...

    def create_dataset_item(
        self, *, dataset_name: str, input: object, metadata: object, id: str | None
    ) -> object: ...


class SimoneBriefReader(SimoneBriefPages, Protocol):
    """Postgres, read only: a brief by its run's trace ID, and the pages it saved."""

    def find_brief_by_langfuse_trace_id(self, trace_id: str) -> BriefRecord | None: ...


@dataclass(frozen=True)
class StressDatasetConnections:
    """Everything the command reads from and writes to. The gate runner is built only with
    --apply, so a dry run can't spend money."""

    langfuse_client: StressDatasetLangfuseClient
    brief_reader: SimoneBriefReader
    build_gate_runner: Callable[[], GateRunner]


class PostgresSimoneBriefReader:
    """Reads Simone's briefs and saved pages. It has no write method: the gate's result is never
    saved to Postgres."""

    def __init__(self, sessions: SessionFactory) -> None:
        self._sessions = sessions

    def find_brief_by_langfuse_trace_id(self, trace_id: str) -> BriefRecord | None:
        with self._sessions() as session:
            return get_brief_by_langfuse_trace_id(session, trace_id)

    def read_page_texts_by_source_id(self, brief_id: str) -> dict[str, str]:
        with self._sessions() as session:
            saved_pages = get_source_pages(session, brief_id)
        return {source_id: saved_page.text for source_id, saved_page in saved_pages.items()}


class ProductionGateRunner:
    """``run_gate`` with the judges production builds (``build_gate_factory``)."""

    def __init__(self, judges: GateJudges) -> None:
        self._judges = judges

    def __call__(self, brief: Brief, *, topic: str, pages: Mapping[str, str]) -> GateResult:
        return run_gate(brief, topic=topic, pages=pages, judges=self._judges)


class CouldNotStartError(Exception):
    """Something stops the command before anything is gated or written; safe to print."""


class ArgumentsStopTheCommandError(Exception):
    """--help was printed, or the arguments were bad: the command ends with ``exit_code``."""

    def __init__(self, exit_code: int) -> None:
        super().__init__(exit_code)
        self.exit_code = exit_code


@dataclass(frozen=True)
class CommandLineArguments:
    simone_run_name_or_label: str  # --run
    should_gate_and_write: bool  # --apply


def connect_for_real() -> StressDatasetConnections:
    """Read the settings, check Postgres answers, and build the Langfuse client. The gate's
    clients are built only when ``build_gate_runner`` is called."""
    settings = load_settings_from_env()  # every key the gate needs, or ConfigError
    keys = require_langfuse_keys(settings)
    sessions = session_factory(make_engine(settings.database_url))
    try:
        with sessions() as session:
            session.execute(sa.text("SELECT 1"))
    except SQLAlchemyError as error:
        raise CouldNotStartError(f"Postgres unreachable ({type(error).__name__})") from None
    langfuse_client = Langfuse(
        public_key=keys.public_key,
        secret_key=keys.secret_key,
        base_url=keys.base_url,
        # Runs and datasets are read and written through the API, which works without tracing.
        tracing_enabled=False,
        timeout=LANGFUSE_TIMEOUT_SECONDS,
    )

    def build_gate_runner() -> GateRunner:
        # The judge prompt is fetched first, at the version production locks, so a missing
        # prompt stops the command before any paid call (PromptUnavailableError).
        judge_prompt = LangfusePromptSource(langfuse_client).get_version(
            JUDGE_TRUE_PROMPT, JUDGE_TRUE_PROMPT_VERSION
        )
        llm = LLMClient(settings, PINS, tracing_enabled=False)
        return ProductionGateRunner(build_gate_factory(settings, llm)(judge_prompt))

    return StressDatasetConnections(
        langfuse_client=langfuse_client,
        brief_reader=PostgresSimoneBriefReader(sessions),
        build_gate_runner=build_gate_runner,
    )


def main(
    argv: Sequence[str] | None = None,
    *,
    connect: Callable[[], StressDatasetConnections] = connect_for_real,
) -> int:
    """Run the command and return its exit code (see the module docstring)."""
    try:
        command_line_arguments = parse_command_line(argv)
    except ArgumentsStopTheCommandError as arguments_stop:
        return arguments_stop.exit_code
    try:
        connections = connect()
        stress_dataset = read_simone_stress_dataset(connections.langfuse_client)
        simone_run = find_simone_stress_run(
            connections.langfuse_client,
            command_line_arguments.simone_run_name_or_label,
            stress_dataset.id,
        )
        topics_in_run = read_topics_in_run(
            connections.langfuse_client, simone_run, stress_dataset.items
        )
        brief_records = [
            find_brief_of_topic(connections.brief_reader, topic_in_run)
            for topic_in_run in topics_in_run
        ]
    except (ConfigError, CouldNotStartError, PromptUnavailableError) as known_error:
        # These messages are ours and hold no key or response body.
        print(f"Couldn't start: {known_error}")
        return 2
    except SQLAlchemyError as database_error:
        print(f"Couldn't start: Postgres error ({type(database_error).__name__})")
        return 2
    except Exception as error:
        print(f"Couldn't start: Langfuse or unexpected error ({type(error).__name__})")
        return 2

    print(f"Simone run: {simone_run.name}")
    if not command_line_arguments.should_gate_and_write:
        print_simone_statuses_by_kind(topics_in_run, brief_records)
        print(
            "Dry run: nothing was gated or written. Run again with --apply to gate the ready "
            f"briefs (paid) and write {SCRIPTWRITER_STRESS_TEST_DATASET_NAME}."
        )
        return 0

    try:
        run_gate_on_brief = connections.build_gate_runner()
    except (ConfigError, PromptUnavailableError) as known_error:
        print(f"Couldn't start the gate: {known_error}")
        return 2
    except Exception as error:
        print(f"Couldn't start the gate: unexpected error ({type(error).__name__})")
        return 2
    outcomes = gate_every_topic(
        topics_in_run, brief_records, connections.brief_reader, run_gate_on_brief, simone_run.name
    )
    return print_results_then_write_dataset(connections.langfuse_client, outcomes)


def gate_every_topic(
    topics_in_run: Sequence[StressTopicInRun],
    brief_records: Sequence[BriefRecord | None],
    brief_reader: SimoneBriefReader,
    run_gate_on_brief: GateRunner,
    simone_run_name: str,
) -> list[StressTopicOutcome]:
    """Gate each topic's brief, showing progress for the briefs that are ready for the gate."""
    ready_count = sum(
        1
        for brief_record in brief_records
        if sort_brief_for_gate(brief_record) == "ready for the gate"
    )
    gated_count = 0
    outcomes: list[StressTopicOutcome] = []
    for topic_in_run, brief_record in zip(topics_in_run, brief_records, strict=True):
        if sort_brief_for_gate(brief_record) == "ready for the gate":
            # One brief takes a while (every fact is judged twice), so progress is shown.
            gated_count += 1
            print(f"Gating {gated_count} of {ready_count}: {topic_in_run.topic}", flush=True)
        outcomes.append(
            gate_stress_topic(
                topic_in_run,
                brief_record,
                brief_reader=brief_reader,
                run_gate_on_brief=run_gate_on_brief,
                simone_run_name=simone_run_name,
            )
        )
    return outcomes


def print_results_then_write_dataset(
    langfuse_client: StressDatasetLangfuseClient, outcomes: list[StressTopicOutcome]
) -> int:
    """Print the gate results, write the passed briefs to the dataset, and return the exit
    code (0 all fine, 2 the write failed, 3 some briefs had problems)."""
    print_gate_results_by_kind(outcomes)
    try:
        written_count = write_stress_dataset(langfuse_client, outcomes)
    except Exception as error:
        print(
            f"Couldn't finish writing {SCRIPTWRITER_STRESS_TEST_DATASET_NAME}: Langfuse or "
            f"unexpected error ({type(error).__name__}). Items have fixed IDs, so running it "
            "again is safe."
        )
        return 2
    passed_count = sum(1 for outcome in outcomes if outcome.gate_ending == "passed")
    has_problems = any(
        outcome.problem is not None or outcome.gate_ending == "error" for outcome in outcomes
    )
    if has_problems:
        print(
            "Some briefs couldn't be gated or written (see above). The others were written; "
            "items have fixed IDs, so running it again is safe."
        )
    print(
        f"{passed_count} of {len(outcomes)} topics passed the gate; {written_count} items written"
    )
    return 3 if has_problems else 0


def parse_command_line(argv: Sequence[str] | None) -> CommandLineArguments:
    """Read --run and --apply. Raises ``ArgumentsStopTheCommandError`` after --help or for bad
    arguments."""
    parser = argparse.ArgumentParser(
        description=(
            f"Gate one Simone run's briefs on {SIMONE_STRESS_DATASET_NAME} and write the passed "
            f"ones to {SCRIPTWRITER_STRESS_TEST_DATASET_NAME} (dry run unless --apply)."
        )
    )
    parser.add_argument("--run", required=True, help="the Simone stress run's label or full name")
    parser.add_argument(
        "--apply", action="store_true", help="run the gate (paid) and write the passed briefs"
    )
    try:
        parsed_arguments = parser.parse_args(argv)
    except SystemExit as argparse_stop:
        # argparse ends the program itself (0 after --help, 2 for a bad argument); catching it
        # lets main return its own exit code, and lets tests call main.
        if argparse_stop.code == 0:
            raise ArgumentsStopTheCommandError(0) from None
        raise ArgumentsStopTheCommandError(1) from None
    simone_run_name_or_label: str = parsed_arguments.run
    should_gate_and_write: bool = parsed_arguments.apply
    return CommandLineArguments(
        simone_run_name_or_label=simone_run_name_or_label,
        should_gate_and_write=should_gate_and_write,
    )


# --- reading the Simone run -----------------------------------------------------------------------


def read_simone_stress_dataset(
    langfuse_client: StressDatasetLangfuseClient,
) -> DatasetWithIdAndItems:
    """The stress topics dataset: its ID (to check the run is on it) and its items, which
    Langfuse lists in topic-file order (the upload writes them oldest first)."""
    try:
        return langfuse_client.get_dataset(SIMONE_STRESS_DATASET_NAME)
    except NotFoundError:
        raise CouldNotStartError(
            f"dataset {SIMONE_STRESS_DATASET_NAME} not found in Langfuse"
        ) from None


def find_simone_stress_run(
    langfuse_client: StressDatasetLangfuseClient, run_name_or_label: str, stress_dataset_id: str
) -> Experiment:
    """The newest run with this name or label on the stress dataset.

    Every run is searched, not only the stress dataset's, so a run on another dataset is named
    as such instead of being reported missing.
    """
    runs_with_this_name = [
        experiment
        for experiment in list_every_experiment(langfuse_client)
        if is_run_named(experiment.name, run_name_or_label)
    ]
    if not runs_with_this_name:
        raise CouldNotStartError(f"no Simone run named {run_name_or_label!r} in Langfuse")
    runs_on_stress_dataset = [
        experiment
        for experiment in runs_with_this_name
        if experiment.dataset_id == stress_dataset_id
    ]
    if not runs_on_stress_dataset:
        raise CouldNotStartError(
            f"the run named {run_name_or_label!r} is not on {SIMONE_STRESS_DATASET_NAME}; "
            "this command only gates stress runs"
        )
    return max(runs_on_stress_dataset, key=lambda experiment: experiment.start_time)


def list_every_experiment(langfuse_client: StressDatasetLangfuseClient) -> list[Experiment]:
    """Every run since the stress topics existed, on any dataset, from every response page."""
    experiments: list[Experiment] = []
    cursor: str | None = None
    while True:
        response_page = langfuse_client.api.experiments.list(
            from_start_time=EARLIEST_STRESS_RUN_START,
            fields="core",
            limit=LANGFUSE_PAGE_SIZE,
            cursor=cursor,
            dataset_id=None,
        )
        experiments.extend(response_page.data)
        cursor = response_page.meta.cursor
        if cursor is None:
            return experiments


def read_topics_in_run(
    langfuse_client: StressDatasetLangfuseClient,
    simone_run: Experiment,
    stress_dataset_items: Sequence[DatasetItem],
) -> list[StressTopicInRun]:
    """Every stress topic in topic-file order, with the trace of its item in the run (None when
    the run has no item for it)."""
    trace_id_by_dataset_item_id: dict[str, str] = {}
    for experiment_item in list_experiment_items(langfuse_client, simone_run.id):
        trace_id_by_dataset_item_id[read_dataset_item_id(experiment_item)] = read_trace_id(
            experiment_item
        )
    topics_in_run: list[StressTopicInRun] = []
    for dataset_item in stress_dataset_items:
        topics_in_run.append(
            read_topic_in_run(dataset_item, trace_id_by_dataset_item_id.get(dataset_item.id))
        )
    return topics_in_run


def read_trace_id(experiment_item: ExperimentItem) -> str:
    """The trace the item ran in. Simone's pipeline runs inside it, so its brief stores the same
    trace ID (``briefs.langfuse_trace_id``)."""
    return experiment_item.trace_id


def read_topic_in_run(dataset_item: DatasetItem, trace_id: str | None) -> StressTopicInRun:
    """One stress topic from its dataset item: the topic from the input, the kind and round from
    the metadata the upload wrote."""
    item_input: object = dataset_item.input
    topic: object = item_input.get("topic") if isinstance(item_input, dict) else None
    item_metadata = read_metadata(dataset_item.metadata)
    kind = item_metadata.get("kind")
    round_number = item_metadata.get("round")
    if not isinstance(topic, str) or not isinstance(kind, str):
        raise CouldNotStartError(f"stress topic item {dataset_item.id} has no topic or kind")
    if not isinstance(round_number, int):
        raise CouldNotStartError(f"stress topic item {dataset_item.id} has no round number")
    return StressTopicInRun(
        dataset_item_id=dataset_item.id,
        topic=topic,
        kind=kind,
        round_number=round_number,
        trace_id=trace_id,
    )


def find_brief_of_topic(
    brief_reader: SimoneBriefReader, topic_in_run: StressTopicInRun
) -> BriefRecord | None:
    """The topic's brief in Postgres, found by the trace of its item in the run."""
    if topic_in_run.trace_id is None:
        return None
    return brief_reader.find_brief_by_langfuse_trace_id(topic_in_run.trace_id)


# --- what is printed ------------------------------------------------------------------------------


def print_simone_statuses_by_kind(
    topics_in_run: list[StressTopicInRun], brief_records: list[BriefRecord | None]
) -> None:
    """The dry run's list: each kind, then each of its topics with Simone's status."""
    outcomes_before_gate: list[StressTopicOutcome] = []
    for topic_in_run, brief_record in zip(topics_in_run, brief_records, strict=True):
        outcomes_before_gate.append(describe_topic_before_gate(topic_in_run, brief_record))
    print_by_kind(outcomes_before_gate, describe_simone_status)


def print_gate_results_by_kind(outcomes: list[StressTopicOutcome]) -> None:
    """--apply's list: each kind, then each of its topics with the gate's result."""
    print_by_kind(outcomes, describe_gate_result)


def print_by_kind(
    outcomes: list[StressTopicOutcome], describe: Callable[[StressTopicOutcome], str]
) -> None:
    """Each kind once, in the order its first topic appears, then its topics in file order."""
    kinds_in_file_order: list[str] = []
    for outcome in outcomes:
        if outcome.kind not in kinds_in_file_order:
            kinds_in_file_order.append(outcome.kind)
    for kind in kinds_in_file_order:
        print(kind)
        for outcome in outcomes:
            if outcome.kind == kind:
                print(f"  {outcome.topic:<{TOPIC_COLUMN_WIDTH}}  {describe(outcome)}")


def describe_simone_status(outcome: StressTopicOutcome) -> str:
    """For example "complete, ready for the gate" or "insufficient"."""
    if outcome.readiness in ("ready for the gate", "failed format check"):
        return f"{outcome.simone_status}, {outcome.readiness}"
    return outcome.simone_status


def describe_gate_result(outcome: StressTopicOutcome) -> str:
    """For example "passed (9 facts kept, 2 removed)" or "insufficient (5 of 13 facts kept)"."""
    if outcome.gate_ending == "not gated":
        return f"not gated: {describe_simone_status(outcome)}"
    if outcome.gate_ending == "insufficient":
        return f"insufficient ({outcome.facts_kept} of {outcome.facts_judged} facts kept)"
    if outcome.gate_ending == "error":
        return f"gate error: {outcome.problem}"
    passed_text = f"passed ({outcome.facts_kept} facts kept, {outcome.facts_removed} removed)"
    if outcome.problem is not None:
        return f"{passed_text}, not written: {outcome.problem}"
    return passed_text


# --- writing --------------------------------------------------------------------------------------


def write_stress_dataset(
    langfuse_client: StressDatasetLangfuseClient, outcomes: list[StressTopicOutcome]
) -> int:
    """Create the dataset if it doesn't exist yet, then write every passed brief's item, oldest
    first. Returns how many items were written."""
    dataset_items_to_write: list[StressDatasetItem] = []
    for outcome in outcomes:
        if outcome.dataset_item is not None:
            dataset_items_to_write.append(outcome.dataset_item)
    if not dataset_items_to_write:
        return 0
    try:
        langfuse_client.get_dataset(SCRIPTWRITER_STRESS_TEST_DATASET_NAME)
        print(
            f"{SCRIPTWRITER_STRESS_TEST_DATASET_NAME} already exists; its items are updated by ID"
        )
    except NotFoundError:
        langfuse_client.create_dataset(
            name=SCRIPTWRITER_STRESS_TEST_DATASET_NAME,
            description=STRESS_SCRIPTWRITER_DATASET_DESCRIPTION,
        )
        print(f"Created dataset {SCRIPTWRITER_STRESS_TEST_DATASET_NAME}")
    # Langfuse lists the newest item first, so the last one written is listed first.
    for dataset_item in reversed(dataset_items_to_write):
        langfuse_client.create_dataset_item(
            dataset_name=SCRIPTWRITER_STRESS_TEST_DATASET_NAME,
            input=dataset_item.brief,
            metadata=dataset_item.metadata,
            id=dataset_item.item_id,
        )
    check_written_order(langfuse_client, dataset_items_to_write)
    return len(dataset_items_to_write)


def check_written_order(
    langfuse_client: StressDatasetLangfuseClient, written_items: list[StressDatasetItem]
) -> None:
    """Read the dataset back and say whether it lists these items in topic-file order.

    Only a note: after a rerun that adds a brief that failed before, the new item is listed
    first, and the scriptwriter runs every item whatever the order.
    """
    written_item_ids = [written_item.item_id for written_item in written_items]
    listed_dataset = langfuse_client.get_dataset(SCRIPTWRITER_STRESS_TEST_DATASET_NAME)
    listed_item_ids = [
        dataset_item.id
        for dataset_item in listed_dataset.items
        if dataset_item.id in written_item_ids
    ]
    if listed_item_ids == written_item_ids:
        print(f"{SCRIPTWRITER_STRESS_TEST_DATASET_NAME} lists them in topic-file order")
        return
    print(
        f"Note: {SCRIPTWRITER_STRESS_TEST_DATASET_NAME} doesn't list them in topic-file order "
        "(items added by an earlier run keep their place)."
    )


if __name__ == "__main__":
    sys.exit(main())
