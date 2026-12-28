"""Put a scriptwriter run's scripts in a Langfuse annotation queue, for the owner to grade.

    uv run --env-file .env python -m scripts.create_scriptwriter_grading_queue --run NAME
    uv run --env-file .env python -m scripts.create_scriptwriter_grading_queue --run NAME --apply

    --run NAME     the run's full name, or its label (the newest run with that label wins)
    --scores LIST  the score configs the queue asks for, by name, comma-separated
                   (default: human-easy-to-understand,human-script-grounding)
    --apply        create the queue (or reuse it) and add the scripts' traces

The owner grades the stress-test scripts in the queue, with the review page open beside it, so
the scripts are listed with the review page's numbers (``agents.scriptwriter.run_scripts``).

Without --apply it only reads: the scripts to grade, in order, the failed ones it leaves out,
and which of them the queue (if it exists) doesn't hold yet. The score configs are looked up
either way, so a missing one is caught before --apply.

Either way it first reads which scripts' traces already have each --scores score (from anyone:
another model's grades, or an earlier queue). A script that already has every one of them is
left out and listed ("Already graded, left out"), so the owner can't grade it twice. A script
that has only some of them is still added, with a warning naming the ones it already has.

With --apply it refuses if a score config doesn't exist (archived ones don't count), creates
the queue ``<run label>-grading`` with those configs or reuses the queue with that name,
and adds each script's trace that isn't in the queue yet, in script order. Running it again
adds nothing. Scripts that failed (no script, or no trace) are left out and listed.

The queue is named after the run's label (its name without Langfuse's timestamp), because the
owner reads it in the Langfuse UI. A later run with the same label would reuse that queue, and
its scripts would be added beside the earlier run's; labels aren't reused for graded runs.

Exit codes: 0 done, 1 bad arguments, 2 couldn't start (settings, Langfuse, no such run, or a
missing score config) or couldn't finish adding (running it again is safe).
"""

import argparse
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Protocol

from langfuse import Langfuse
from langfuse.api import (
    AnnotationQueue,
    AnnotationQueueItem,
    AnnotationQueueObjectType,
    PaginatedAnnotationQueueItems,
    PaginatedAnnotationQueues,
    ScoreConfig,
    ScoreConfigs,
)

from agents.scriptwriter.existing_scores import LangfuseScoresApi, find_trace_ids_with_the_score
from agents.scriptwriter.review_page_data import (
    LANGFUSE_PAGE_SIZE,
    LangfuseApiWithExperiments,
    ReviewPageLangfuseClient,
    ScriptwriterRunNotFoundError,
    remove_langfuse_timestamp,
)
from agents.scriptwriter.run_scripts import NumberedScript, ScriptwriterRunScripts, read_run_scripts
from core.config import (
    ConfigError,
    load_settings_from_env,
    require_langfuse_keys,
)

DEFAULT_SCORE_CONFIG_NAMES = ("human-easy-to-understand", "human-script-grounding")
QUEUE_NAME_SUFFIX = "-grading"
LANGFUSE_TIMEOUT_SECONDS = 30
# Built by calling the enum, not as ``AnnotationQueueObjectType.TRACE``: the SDK's enum base is
# picked by Python version, and mypy then reads its members as plain ``str``.
TRACE_OBJECT_TYPE = AnnotationQueueObjectType("TRACE")
# Langfuse numbers its pages of queues, queue items and score configs from 1.
FIRST_PAGE = 1


# --- the parts of the Langfuse client this command uses -------------------------------------------


class LangfuseAnnotationQueuesApi(Protocol):
    """The calls of Langfuse's ``api.annotation_queues`` used here."""

    def list_queues(self, *, page: int | None, limit: int | None) -> PaginatedAnnotationQueues: ...

    def create_queue(
        self, *, name: str, score_config_ids: Sequence[str], description: str | None
    ) -> AnnotationQueue: ...

    def list_queue_items(
        self, queue_id: str, *, page: int | None, limit: int | None
    ) -> PaginatedAnnotationQueueItems: ...

    def create_queue_item(
        self, queue_id: str, *, object_id: str, object_type: AnnotationQueueObjectType
    ) -> AnnotationQueueItem: ...


class LangfuseScoreConfigsApi(Protocol):
    """Langfuse's ``api.score_configs``: only ``get``, which lists them a page at a time."""

    def get(self, *, page: int | None, limit: int | None) -> ScoreConfigs: ...


class LangfuseApiForGradingQueue(LangfuseApiWithExperiments, Protocol):
    """The client's ``api``: ``experiments`` for the run, plus queues, score configs and the
    scores already given."""

    @property
    def annotation_queues(self) -> LangfuseAnnotationQueuesApi: ...

    @property
    def score_configs(self) -> LangfuseScoreConfigsApi: ...

    @property
    def scores(self) -> LangfuseScoresApi: ...


class GradingQueueLangfuseClient(ReviewPageLangfuseClient, Protocol):
    """The part of the ``Langfuse`` client used here (tests pass a fake)."""

    @property
    def api(self) -> LangfuseApiForGradingQueue: ...


class CouldNotStartError(Exception):
    """Something stops the command before anything is written; the message is safe to print."""


class ArgumentsStopTheCommandError(Exception):
    """--help was printed, or the arguments were bad: the command ends with ``exit_code``."""

    def __init__(self, exit_code: int) -> None:
        super().__init__(exit_code)
        self.exit_code = exit_code


@dataclass(frozen=True)
class CommandLineArguments:
    run_name_or_label: str
    score_config_names: tuple[str, ...]
    should_write: bool  # --apply


@dataclass(frozen=True)
class FoundScoreConfig:
    name: str
    config_id: str


@dataclass(frozen=True)
class ScriptWithSomeScores:
    """A script to add whose trace already has some (not all) of the --scores scores."""

    script: NumberedScript
    score_names_it_already_has: list[str]


@dataclass(frozen=True)
class ScriptsToQueue:
    """The gradable scripts split by the scores they already have, in script order."""

    scripts_to_add: list[NumberedScript]
    scripts_with_some_scores: list[ScriptWithSomeScores]
    scripts_already_graded: list[NumberedScript]


@dataclass(frozen=True)
class QueueAdditions:
    """What --apply did to the queue, for the summary line."""

    added_scripts: list[NumberedScript]
    scripts_already_in_queue: list[NumberedScript]


def connect_to_langfuse() -> GradingQueueLangfuseClient:
    """Read the settings and build the Langfuse client. Makes no network call."""
    keys = require_langfuse_keys(load_settings_from_env())
    return Langfuse(
        public_key=keys.public_key,
        secret_key=keys.secret_key,
        base_url=keys.base_url,
        # Queues are written through the API, which works without tracing.
        tracing_enabled=False,
        timeout=LANGFUSE_TIMEOUT_SECONDS,
    )


def main(
    argv: Sequence[str] | None = None,
    *,
    connect: Callable[[], GradingQueueLangfuseClient] = connect_to_langfuse,
) -> int:
    """Run the command and return its exit code (see the module docstring)."""
    try:
        command_line_arguments = parse_command_line(argv)
    except ArgumentsStopTheCommandError as arguments_stop:
        return arguments_stop.exit_code
    try:
        langfuse_client = connect()
        run_scripts = read_run_scripts(langfuse_client, command_line_arguments.run_name_or_label)
        score_configs = find_score_configs(
            langfuse_client, command_line_arguments.score_config_names
        )
        scripts_to_queue = sort_scripts_by_scores_they_already_have(
            langfuse_client, run_scripts, command_line_arguments.score_config_names
        )
    except (ConfigError, CouldNotStartError, ScriptwriterRunNotFoundError) as known_error:
        # These messages are ours and hold no key or response body.
        print(f"Couldn't start: {known_error}")
        return 2
    except Exception as error:
        print(f"Couldn't start: {describe_unexpected_error(error)}")
        return 2
    queue_name = make_queue_name(run_scripts)
    print_scripts(run_scripts, scripts_to_queue, queue_name, score_configs)
    print_scripts_already_graded(scripts_to_queue, command_line_arguments.score_config_names)
    if not command_line_arguments.should_write:
        try:
            print_what_would_be_added(langfuse_client, queue_name, scripts_to_queue.scripts_to_add)
        except Exception as error:
            print(f"Couldn't read {queue_name}: {describe_unexpected_error(error)}")
            return 2
        print(f"Dry run: nothing was written. Run again with --apply to fill {queue_name}.")
        return 0
    try:
        queue = find_or_create_queue(langfuse_client, queue_name, run_scripts, score_configs)
        queue_additions = add_scripts_not_in_queue(
            langfuse_client, queue, scripts_to_queue.scripts_to_add
        )
    except Exception as error:
        print(
            f"Couldn't finish filling {queue_name}: {describe_unexpected_error(error)}. "
            "Scripts already in the queue are never added twice, so running it again is safe."
        )
        return 2
    print_summary(queue_name, queue_additions)
    return 0


def describe_unexpected_error(error: Exception) -> str:
    """Name an unexpected error by its type only: its message could hold a response body."""
    return f"Langfuse or unexpected error ({type(error).__name__})"


# --- the arguments --------------------------------------------------------------------------------


def parse_command_line(argv: Sequence[str] | None) -> CommandLineArguments:
    """Read --run, --scores and --apply. Raises ``ArgumentsStopTheCommandError`` after --help or
    for bad arguments."""
    parser = argparse.ArgumentParser(
        description="Put a scriptwriter run's scripts in a Langfuse annotation queue "
        "(dry run unless --apply)."
    )
    parser.add_argument("--run", required=True, help="the run's full name, or its label")
    parser.add_argument(
        "--scores",
        default=",".join(DEFAULT_SCORE_CONFIG_NAMES),
        help="score config names, comma-separated (default: %(default)s)",
    )
    parser.add_argument("--apply", action="store_true", help="create the queue and add scripts")
    try:
        parsed_arguments = parser.parse_args(argv)
    except SystemExit as argparse_stop:
        # argparse ends the program itself (0 after --help, 2 for a bad argument); catching it
        # lets main return its own exit code, and lets tests call main.
        if argparse_stop.code == 0:
            raise ArgumentsStopTheCommandError(0) from None
        raise ArgumentsStopTheCommandError(1) from None
    run_name_or_label: str = parsed_arguments.run
    scores_argument: str = parsed_arguments.scores
    should_write: bool = parsed_arguments.apply
    if not run_name_or_label.strip():
        print("--run must not be blank")
        raise ArgumentsStopTheCommandError(1)
    return CommandLineArguments(
        run_name_or_label=run_name_or_label.strip(),
        score_config_names=read_score_config_names(scores_argument),
        should_write=should_write,
    )


def read_score_config_names(scores_argument: str) -> tuple[str, ...]:
    """The names in --scores, in order. A blank name (as in "a,,b") is refused, not skipped,
    because it is most likely a typo."""
    score_config_names: list[str] = []
    for score_config_name in scores_argument.split(","):
        if not score_config_name.strip():
            print("--scores must be score config names separated by commas, with none blank")
            raise ArgumentsStopTheCommandError(1)
        score_config_names.append(score_config_name.strip())
    return tuple(score_config_names)


# --- reading from Langfuse ------------------------------------------------------------------------


def find_score_configs(
    langfuse_client: GradingQueueLangfuseClient, score_config_names: tuple[str, ...]
) -> list[FoundScoreConfig]:
    """The ID of each named score config, in the order named. Archived configs don't count.
    Raises ``CouldNotStartError`` naming every one that is missing."""
    config_id_by_name: dict[str, str] = {}
    for score_config in list_score_configs(langfuse_client):
        if not score_config.is_archived:
            config_id_by_name.setdefault(score_config.name, score_config.id)
    missing_names = [name for name in score_config_names if name not in config_id_by_name]
    if missing_names:
        raise CouldNotStartError(
            f"no score config named {', '.join(missing_names)} in Langfuse "
            "(archived ones don't count); create it in Langfuse first"
        )
    return [
        FoundScoreConfig(name=name, config_id=config_id_by_name[name])
        for name in score_config_names
    ]


def list_score_configs(langfuse_client: GradingQueueLangfuseClient) -> list[ScoreConfig]:
    """Every score config, from every page Langfuse returns."""
    score_configs: list[ScoreConfig] = []
    page = FIRST_PAGE
    while True:
        response_page = langfuse_client.api.score_configs.get(page=page, limit=LANGFUSE_PAGE_SIZE)
        score_configs.extend(response_page.data)
        if page >= response_page.meta.total_pages or not response_page.data:
            return score_configs
        page += 1


def list_queues(langfuse_client: GradingQueueLangfuseClient) -> list[AnnotationQueue]:
    """Every annotation queue, from every page Langfuse returns."""
    queues: list[AnnotationQueue] = []
    page = FIRST_PAGE
    while True:
        response_page = langfuse_client.api.annotation_queues.list_queues(
            page=page, limit=LANGFUSE_PAGE_SIZE
        )
        queues.extend(response_page.data)
        if page >= response_page.meta.total_pages or not response_page.data:
            return queues
        page += 1


def list_trace_ids_in_queue(langfuse_client: GradingQueueLangfuseClient, queue_id: str) -> set[str]:
    """The IDs of the traces already in the queue, from every page Langfuse returns."""
    trace_ids: set[str] = set()
    page = FIRST_PAGE
    while True:
        response_page = langfuse_client.api.annotation_queues.list_queue_items(
            queue_id, page=page, limit=LANGFUSE_PAGE_SIZE
        )
        for queue_item in response_page.data:
            if queue_item.object_type == TRACE_OBJECT_TYPE:
                trace_ids.add(queue_item.object_id)
        if page >= response_page.meta.total_pages or not response_page.data:
            return trace_ids
        page += 1


def sort_scripts_by_scores_they_already_have(
    langfuse_client: GradingQueueLangfuseClient,
    run_scripts: ScriptwriterRunScripts,
    score_names: tuple[str, ...],
) -> ScriptsToQueue:
    """Read which gradable scripts' traces already have each score, and split the scripts into
    the ones to add (with or without some of the scores) and the ones that have them all."""
    gradable_scripts = [script for script in run_scripts.scripts if script.can_be_graded]
    trace_ids = [script.trace_id for script in gradable_scripts if script.trace_id is not None]
    trace_ids_by_score_name = {
        score_name: find_trace_ids_with_the_score(langfuse_client.api.scores, score_name, trace_ids)
        for score_name in score_names
    }
    scripts_to_add: list[NumberedScript] = []
    scripts_with_some_scores: list[ScriptWithSomeScores] = []
    scripts_already_graded: list[NumberedScript] = []
    for numbered_script in gradable_scripts:
        score_names_it_already_has = [
            score_name
            for score_name in score_names
            if numbered_script.trace_id in trace_ids_by_score_name[score_name]
        ]
        if len(score_names_it_already_has) == len(score_names):
            scripts_already_graded.append(numbered_script)
            continue
        scripts_to_add.append(numbered_script)
        if score_names_it_already_has:
            scripts_with_some_scores.append(
                ScriptWithSomeScores(numbered_script, score_names_it_already_has)
            )
    return ScriptsToQueue(
        scripts_to_add=scripts_to_add,
        scripts_with_some_scores=scripts_with_some_scores,
        scripts_already_graded=scripts_already_graded,
    )


# --- writing --------------------------------------------------------------------------------------


def make_queue_name(run_scripts: ScriptwriterRunScripts) -> str:
    """``<run label>-grading``; see the module docstring for why the label."""
    run_label = remove_langfuse_timestamp(run_scripts.run.details.run_name)
    return f"{run_label}{QUEUE_NAME_SUFFIX}"


def find_or_create_queue(
    langfuse_client: GradingQueueLangfuseClient,
    queue_name: str,
    run_scripts: ScriptwriterRunScripts,
    score_configs: list[FoundScoreConfig],
) -> AnnotationQueue:
    """The queue with this name, or a new one asking for these score configs."""
    existing_queue = find_existing_queue(langfuse_client, queue_name)
    if existing_queue is not None:
        print(f"Using the existing queue {queue_name}")
        warn_if_score_configs_differ(existing_queue, score_configs)
        return existing_queue
    created_queue = langfuse_client.api.annotation_queues.create_queue(
        name=queue_name,
        score_config_ids=[score_config.config_id for score_config in score_configs],
        description=(
            f"Grade the scripts of scriptwriter run {run_scripts.run.details.run_name}, "
            "with its review page open beside it."
        ),
    )
    print(f"Created queue {queue_name}")
    return created_queue


def find_existing_queue(
    langfuse_client: GradingQueueLangfuseClient, queue_name: str
) -> AnnotationQueue | None:
    """The queue with exactly this name, or None when there is none yet."""
    for queue in list_queues(langfuse_client):
        if queue.name == queue_name:
            return queue
    return None


def warn_if_score_configs_differ(
    queue: AnnotationQueue, score_configs: list[FoundScoreConfig]
) -> None:
    """An existing queue keeps its own score configs; say so when they aren't the ones asked
    for, so the owner can change them in Langfuse."""
    wanted_config_ids = {score_config.config_id for score_config in score_configs}
    if set(queue.score_config_ids) != wanted_config_ids:
        print(
            "Warning: the existing queue asks for other score configs than --scores; "
            "it keeps its own (change them in Langfuse if needed)"
        )


def add_scripts_not_in_queue(
    langfuse_client: GradingQueueLangfuseClient,
    queue: AnnotationQueue,
    scripts_to_add: list[NumberedScript],
) -> QueueAdditions:
    """Add the trace of each script to add that isn't in the queue yet, in script order."""
    trace_ids_in_queue = list_trace_ids_in_queue(langfuse_client, queue.id)
    added_scripts: list[NumberedScript] = []
    scripts_already_in_queue: list[NumberedScript] = []
    for numbered_script in scripts_to_add:
        # can_be_graded says the same, but mypy needs the trace ID checked here to narrow it.
        if not numbered_script.can_be_graded or numbered_script.trace_id is None:
            continue
        if numbered_script.trace_id in trace_ids_in_queue:
            scripts_already_in_queue.append(numbered_script)
            continue
        langfuse_client.api.annotation_queues.create_queue_item(
            queue.id,
            object_id=numbered_script.trace_id,
            object_type=TRACE_OBJECT_TYPE,
        )
        trace_ids_in_queue.add(numbered_script.trace_id)
        added_scripts.append(numbered_script)
    return QueueAdditions(
        added_scripts=added_scripts, scripts_already_in_queue=scripts_already_in_queue
    )


# --- what is printed ------------------------------------------------------------------------------


def print_scripts(
    run_scripts: ScriptwriterRunScripts,
    scripts_to_queue: ScriptsToQueue,
    queue_name: str,
    score_configs: list[FoundScoreConfig],
) -> None:
    """The run, the queue, the score configs, the scripts to grade and the failed ones left
    out. Scripts already graded are listed by ``print_scripts_already_graded``."""
    scripts_to_add = scripts_to_queue.scripts_to_add
    print(f"Run: {run_scripts.run.details.run_name}")
    print(f"Queue: {queue_name}")
    print(f"Score configs: {', '.join(score_config.name for score_config in score_configs)}")
    print(f"Scripts to grade: {len(scripts_to_add)} of {len(run_scripts.scripts)}")
    for numbered_script in scripts_to_add:
        print(f"  {numbered_script.number}. {numbered_script.topic}")
    print_scripts_left_out(run_scripts)


def print_scripts_already_graded(
    scripts_to_queue: ScriptsToQueue, score_names: tuple[str, ...]
) -> None:
    """The scripts left out because they have every score already, and a warning for each
    script added that has some of them; nothing when no script has any."""
    if scripts_to_queue.scripts_already_graded:
        script_numbers = ", ".join(
            str(script.number) for script in scripts_to_queue.scripts_already_graded
        )
        print(f"Already graded, left out: {script_numbers} ({', '.join(score_names)})")
    for script_with_some_scores in scripts_to_queue.scripts_with_some_scores:
        print(
            f"Warning: script {script_with_some_scores.script.number} already has "
            f"{', '.join(script_with_some_scores.score_names_it_already_has)}; "
            "grade only the others"
        )


def print_what_would_be_added(
    langfuse_client: GradingQueueLangfuseClient,
    queue_name: str,
    scripts_to_add: list[NumberedScript],
) -> None:
    """For the dry run: which scripts --apply would add, given what the queue already holds.
    Only reads."""
    existing_queue = find_existing_queue(langfuse_client, queue_name)
    trace_ids_in_queue: set[str] = set()
    if existing_queue is None:
        print(f"{queue_name} doesn't exist yet; --apply creates it")
    else:
        trace_ids_in_queue = list_trace_ids_in_queue(langfuse_client, existing_queue.id)
    script_numbers_to_add: list[str] = []
    already_in_queue_count = 0
    for numbered_script in scripts_to_add:
        if numbered_script.trace_id in trace_ids_in_queue:
            already_in_queue_count += 1
        else:
            script_numbers_to_add.append(str(numbered_script.number))
    print(
        f"Would add {len(script_numbers_to_add)} "
        f"({', '.join(script_numbers_to_add) or 'none'}); "
        f"{already_in_queue_count} in the queue already"
    )


def print_scripts_left_out(run_scripts: ScriptwriterRunScripts) -> None:
    """The scripts that can't be graded, each with why; nothing when there are none."""
    scripts_left_out = [script for script in run_scripts.scripts if not script.can_be_graded]
    if not scripts_left_out:
        return
    script_or_scripts = "script" if len(scripts_left_out) == 1 else "scripts"
    print(f"Left out (no script): {len(scripts_left_out)} {script_or_scripts}")
    for numbered_script in scripts_left_out:
        print(f"  {numbered_script.number}. {numbered_script.topic}: {numbered_script.problem}")


def print_summary(queue_name: str, queue_additions: QueueAdditions) -> None:
    """How many scripts were added, and how many were in the queue already."""
    for added_script in queue_additions.added_scripts:
        print(f"  added {added_script.number}. {added_script.topic}")
    added_count = len(queue_additions.added_scripts)
    script_or_scripts = "script" if added_count == 1 else "scripts"
    print(
        f"Added {added_count} {script_or_scripts} to {queue_name}; "
        f"{len(queue_additions.scripts_already_in_queue)} were in it already"
    )


if __name__ == "__main__":
    sys.exit(main())
