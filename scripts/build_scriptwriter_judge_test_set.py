"""Write one judge's next fixed test set from the answer key (ADR 0029).

    uv run --env-file .env python -m scripts.build_scriptwriter_judge_test_set \\
        --judge hook_grabs_attention            (dry run)
    uv run --env-file .env python -m scripts.build_scriptwriter_judge_test_set \\
        --judge hook_grabs_attention --apply    (writes)

    --judge   which judge's set to build (its answer key score is human-<judge, with hyphens>)
    --apply   write the set

It reads every answer key score for the judge (the latest per trace, as
``show_scriptwriter_answer_key`` reads them), finds each graded trace's script in the
scriptwriter runs on the scriptwriter datasets, and builds one item per script with the text
the judge reads (``agents.scriptwriter.judge_test_set``). Scripts that can't become items are listed
with the reason and left out.

Without --apply it prints what would go in: the set name, every script, what was left out,
the grades by grader and "N scripts, F fails". Nothing is written.

With --apply it writes ``scriptwriter/judges/<judge>/set-<n>``, where n is one more than the
highest set the judge has. An existing set is never changed: a rebuild is always the next
number. After writing, it reads the set back and checks every item is there.

Exit codes: 0 done, 1 bad arguments, 2 couldn't start (settings, Langfuse), nothing to write,
or couldn't finish writing.
"""

import argparse
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Protocol

from langfuse import Langfuse
from langfuse.api import ExperimentItemsResponse, NotFoundError, PaginatedDatasets

from agents.scriptwriter.answer_key import (
    AnswerKeyScoresApi,
    find_answer_key_score_name,
    keep_latest_score_per_trace,
    read_every_score,
)
from agents.scriptwriter.brief_to_model_input import read_topic_or_placeholder
from agents.scriptwriter.judge_test_set import (
    GradedScriptSource,
    JudgeTestSet,
    build_judge_test_set,
    build_judge_test_set_name,
    find_highest_set_number,
)
from agents.scriptwriter.review_page_data import (
    EARLIEST_SCRIPTWRITER_RUN_START,
    SCRIPTWRITER_DATASET_NAMES_TO_SEARCH,
)
from agents.scriptwriter.script_judges import ALL_SCRIPT_JUDGE_NAMES, ScriptJudgeName
from core.config import (
    ConfigError,
    load_settings_from_env,
    require_langfuse_keys,
)

LANGFUSE_TIMEOUT_SECONDS = 30
LANGFUSE_PAGE_SIZE = 100
# What to fetch of each experiment item: its trace, run name and input (core and io).
EXPERIMENT_ITEM_FIELDS_TO_FETCH = "core,io"


# --- the parts of the Langfuse client this command uses -------------------------------------------


class DatasetsApi(Protocol):
    """Langfuse's ``api.datasets``: only ``list``, which lists datasets a page at a time."""

    def list(self, *, page: int | None = None, limit: int | None = None) -> PaginatedDatasets: ...


class ExperimentsApi(Protocol):
    """Langfuse's ``api.experiments``: only ``list_items``, a page at a time."""

    def list_items(
        self,
        *,
        from_start_time: datetime,
        fields: str | None = None,
        limit: int | None = None,
        cursor: str | None = None,
        dataset_id: str | None = None,
    ) -> ExperimentItemsResponse: ...


class JudgeTestSetApi(Protocol):
    @property
    def scores(self) -> AnswerKeyScoresApi: ...
    @property
    def datasets(self) -> DatasetsApi: ...
    @property
    def experiments(self) -> ExperimentsApi: ...


class WrittenDataset(Protocol):
    @property
    def items(self) -> Sequence[object]: ...


class JudgeTestSetLangfuseClient(Protocol):
    """The part of the ``Langfuse`` client used here (tests pass a fake)."""

    @property
    def api(self) -> JudgeTestSetApi: ...

    def get_dataset(self, name: str) -> WrittenDataset: ...

    def create_dataset(self, *, name: str, description: str | None) -> object: ...

    def create_dataset_item(
        self,
        *,
        dataset_name: str,
        input: object,
        expected_output: object,
        metadata: object,
        source_trace_id: str | None,
        id: str | None,
    ) -> object: ...


class CouldNotWriteError(Exception):
    """The set can't be written; the message is ours and safe to print."""


class ArgumentsStopTheCommandError(Exception):
    """--help was printed, or the arguments were bad: the command ends with ``exit_code``."""

    def __init__(self, exit_code: int) -> None:
        super().__init__(exit_code)
        self.exit_code = exit_code


@dataclass(frozen=True)
class CommandLineArguments:
    judge_name: ScriptJudgeName  # --judge
    should_write: bool  # --apply


def connect_to_langfuse() -> JudgeTestSetLangfuseClient:
    """Read the settings and build the Langfuse client. Makes no network call."""
    keys = require_langfuse_keys(load_settings_from_env())
    return Langfuse(
        public_key=keys.public_key,
        secret_key=keys.secret_key,
        base_url=keys.base_url,
        # Scores, runs and datasets are read and written through the API, which works without
        # tracing.
        tracing_enabled=False,
        timeout=LANGFUSE_TIMEOUT_SECONDS,
    )


def find_today() -> date:
    return datetime.now(UTC).date()


def main(
    argv: Sequence[str] | None = None,
    *,
    connect: Callable[[], JudgeTestSetLangfuseClient] = connect_to_langfuse,
    today: date | None = None,
) -> int:
    """Run the command and return its exit code (see the module docstring)."""
    try:
        command_line_arguments = parse_command_line(argv)
    except ArgumentsStopTheCommandError as arguments_stop:
        return arguments_stop.exit_code
    judge_name = command_line_arguments.judge_name
    try:
        langfuse_client = connect()
        judge_test_set = read_and_build_next_set(langfuse_client, judge_name)
    except ConfigError as config_error:
        # Our own message: it names the variable, never its value.
        print(f"Couldn't start: {config_error}")
        return 2
    except Exception as error:
        print(f"Couldn't start: Langfuse or unexpected error ({type(error).__name__})")
        return 2
    print_what_would_go_in(judge_name, judge_test_set)
    if not command_line_arguments.should_write:
        print(
            f"Dry run: nothing was written. Run again with --apply to write "
            f"{judge_test_set.set_name}."
        )
        return 0
    if not judge_test_set.items:
        print("There is nothing to write: no graded script could become an item of the set.")
        return 2
    try:
        check_the_set_does_not_exist_yet(langfuse_client, judge_test_set.set_name)
    except CouldNotWriteError as could_not_write:
        print(f"Couldn't write {judge_test_set.set_name}: {could_not_write}")
        return 2
    except Exception as error:
        print(
            f"Couldn't check whether {judge_test_set.set_name} exists: Langfuse or unexpected "
            f"error ({type(error).__name__}). Nothing was written."
        )
        return 2
    try:
        write_judge_test_set(
            langfuse_client, judge_name, judge_test_set, today=today or find_today()
        )
    except CouldNotWriteError as could_not_write:
        print(f"Couldn't write {judge_test_set.set_name}: {could_not_write}")
        return 2
    except Exception as error:
        print(
            f"Couldn't finish writing {judge_test_set.set_name}: Langfuse or unexpected error "
            f"({type(error).__name__}). It may be incomplete; delete it in Langfuse before "
            "the judge test uses it, since running this again writes the next set number."
        )
        return 2
    print(f"Wrote {judge_test_set.set_name}: {describe_script_and_fail_counts(judge_test_set)}")
    return 0


def parse_command_line(argv: Sequence[str] | None) -> CommandLineArguments:
    """Read --judge and --apply. Raises ``ArgumentsStopTheCommandError`` after --help or for bad
    arguments."""
    parser = argparse.ArgumentParser(
        description="Write a judge's next fixed test set from the answer key (dry run unless "
        "--apply)."
    )
    parser.add_argument("--judge", required=True, choices=ALL_SCRIPT_JUDGE_NAMES, help="the judge")
    parser.add_argument("--apply", action="store_true", help="write the set")
    try:
        parsed_arguments = parser.parse_args(argv)
    except SystemExit as argparse_stop:
        # argparse ends the program itself (0 after --help, 2 for a bad argument); catching it
        # lets main return its own exit code, and lets tests call main.
        if argparse_stop.code == 0:
            raise ArgumentsStopTheCommandError(0) from None
        raise ArgumentsStopTheCommandError(1) from None
    judge_name = find_judge_name(parsed_arguments.judge)
    should_write: bool = parsed_arguments.apply
    return CommandLineArguments(judge_name=judge_name, should_write=should_write)


def find_judge_name(judge_text: str) -> ScriptJudgeName:
    """The judge name argparse already checked, typed as a ``ScriptJudgeName``."""
    for judge_name in ALL_SCRIPT_JUDGE_NAMES:
        if judge_name == judge_text:
            return judge_name
    raise ArgumentsStopTheCommandError(1)


# --- reading and building -------------------------------------------------------------------------


def read_and_build_next_set(
    langfuse_client: JudgeTestSetLangfuseClient, judge_name: ScriptJudgeName
) -> JudgeTestSet:
    """The set that --apply would write: the next set number, with every graded script."""
    score_name = find_answer_key_score_name(judge_name)
    latest_scores = keep_latest_score_per_trace(
        score_name, read_every_score(langfuse_client.api.scores, score_name)
    )
    dataset_id_by_name = read_every_dataset_id_by_name(langfuse_client)
    next_set_number = find_highest_set_number(judge_name, dataset_id_by_name) + 1
    scriptwriter_dataset_ids = [
        dataset_id_by_name[dataset_name]
        for dataset_name in SCRIPTWRITER_DATASET_NAMES_TO_SEARCH
        if dataset_name in dataset_id_by_name
    ]
    graded_script_source_by_trace_id = read_graded_script_sources(
        langfuse_client, scriptwriter_dataset_ids
    )
    return build_judge_test_set(
        judge_name,
        build_judge_test_set_name(judge_name, next_set_number),
        latest_scores,
        graded_script_source_by_trace_id,
    )


def read_every_dataset_id_by_name(langfuse_client: JudgeTestSetLangfuseClient) -> dict[str, str]:
    """Every dataset in the project, from every page: name to ID."""
    dataset_id_by_name: dict[str, str] = {}
    page_number = 1
    while True:
        datasets_page = langfuse_client.api.datasets.list(
            page=page_number, limit=LANGFUSE_PAGE_SIZE
        )
        for dataset in datasets_page.data:
            dataset_id_by_name[dataset.name] = dataset.id
        if page_number >= datasets_page.meta.total_pages or not datasets_page.data:
            return dataset_id_by_name
        page_number += 1


def read_graded_script_sources(
    langfuse_client: JudgeTestSetLangfuseClient, scriptwriter_dataset_ids: list[str]
) -> dict[str, GradedScriptSource]:
    """Every scriptwriter run's experiment items, from every page, by trace ID: the run name,
    the brief's topic and the saved output.

    Langfuse can't look experiment items up by trace, so every item of the scriptwriter
    datasets is read and the graded traces are picked from them.
    """
    graded_script_source_by_trace_id: dict[str, GradedScriptSource] = {}
    if not scriptwriter_dataset_ids:
        return graded_script_source_by_trace_id
    cursor: str | None = None
    while True:
        response_page = langfuse_client.api.experiments.list_items(
            from_start_time=EARLIEST_SCRIPTWRITER_RUN_START,
            fields=EXPERIMENT_ITEM_FIELDS_TO_FETCH,
            limit=LANGFUSE_PAGE_SIZE,
            cursor=cursor,
            dataset_id=",".join(scriptwriter_dataset_ids),
        )
        for experiment_item in response_page.data:
            graded_script_source_by_trace_id[experiment_item.trace_id] = GradedScriptSource(
                trace_id=experiment_item.trace_id,
                source_run=experiment_item.experiment_name,
                topic=read_topic_or_placeholder(experiment_item.input),
                unvalidated_output=experiment_item.output,
            )
        cursor = response_page.meta.cursor
        if cursor is None or not response_page.data:
            return graded_script_source_by_trace_id


# --- what is printed ------------------------------------------------------------------------------


def print_what_would_go_in(judge_name: ScriptJudgeName, judge_test_set: JudgeTestSet) -> None:
    """The set name, one line per script, what was left out, and the totals."""
    print(f"{judge_test_set.set_name} (from the {find_answer_key_score_name(judge_name)} grades)")
    for item_number, item in enumerate(judge_test_set.items, start=1):
        print(
            f"  {item_number}. {item.grade} | {item.graded_by} | {item.topic} | "
            f"trace {item.source_trace_id} | {item.source_run}"
        )
    if judge_test_set.left_out_scripts:
        print(f"Left out ({len(judge_test_set.left_out_scripts)}):")
        for left_out_script in judge_test_set.left_out_scripts:
            print(
                f"  {left_out_script.topic} | trace {left_out_script.trace_id}: "
                f"{left_out_script.reason}"
            )
    print(f"By grader: {judge_test_set.describe_grades_by_grader()}")
    print(describe_script_and_fail_counts(judge_test_set))


def describe_script_and_fail_counts(judge_test_set: JudgeTestSet) -> str:
    """For example "21 scripts, 8 fails"."""
    script_count = len(judge_test_set.items)
    fail_count = judge_test_set.fail_count
    script_or_scripts = "script" if script_count == 1 else "scripts"
    fail_or_fails = "fail" if fail_count == 1 else "fails"
    return f"{script_count} {script_or_scripts}, {fail_count} {fail_or_fails}"


# --- writing --------------------------------------------------------------------------------------


def check_the_set_does_not_exist_yet(
    langfuse_client: JudgeTestSetLangfuseClient, set_name: str
) -> None:
    """Raises ``CouldNotWriteError`` when a dataset with the set's name already exists, so an
    existing set is never changed (Langfuse would otherwise update items with the same IDs)."""
    try:
        langfuse_client.get_dataset(set_name)
    except NotFoundError:
        return
    raise CouldNotWriteError("it already exists, and a set is never changed")


def write_judge_test_set(
    langfuse_client: JudgeTestSetLangfuseClient,
    judge_name: ScriptJudgeName,
    judge_test_set: JudgeTestSet,
    *,
    today: date,
) -> None:
    """Create the set, write every item, then read it back and check every item is there."""
    set_name = judge_test_set.set_name
    langfuse_client.create_dataset(
        name=set_name, description=describe_set(judge_name, judge_test_set, today)
    )
    for item in judge_test_set.items:
        langfuse_client.create_dataset_item(
            dataset_name=set_name,
            input=item.input,
            expected_output=item.expected_output,
            metadata=item.metadata,
            source_trace_id=item.source_trace_id,
            id=item.item_id,
        )
    written_item_count = len(langfuse_client.get_dataset(set_name).items)
    if written_item_count != len(judge_test_set.items):
        raise CouldNotWriteError(
            f"it has {written_item_count} items after writing, not {len(judge_test_set.items)}"
        )


def describe_set(judge_name: ScriptJudgeName, judge_test_set: JudgeTestSet, today: date) -> str:
    script_and_fail_counts = describe_script_and_fail_counts(judge_test_set)
    return (
        f"Fixed test set for the {judge_name} judge: every script with a "
        f"{find_answer_key_score_name(judge_name)} grade (the latest per trace), as the judge "
        f"reads it. Built {today.isoformat()} with {script_and_fail_counts}. Never changed; a "
        "rebuild is the next set number (ADR 0029)."
    )


if __name__ == "__main__":
    sys.exit(main())
