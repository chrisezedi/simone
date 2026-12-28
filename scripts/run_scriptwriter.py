"""Run the scriptwriter over the test briefs as a Langfuse experiment, to read its scripts.

    uv run --env-file .env python -m scripts.run_scriptwriter [--name baseline] [--limit 1]
        [--dataset stress-test]

    --name     a label for the run (default: the date and time); Langfuse adds a timestamp
    --limit    write scripts for only the first N briefs, for a cheap trial (default: all)
    --dataset  v2-dev (default, ``scriptwriter/v2/dev``) or stress-test
               (``scriptwriter/stress-test``)

Where it sits in the flow: brief → model input → script → storyboard markdown → **Langfuse**.
Each brief in the chosen dataset gets a script, saved as its dataset item's output with the
STORYBOARD.md text written from it (see ``agents.scriptwriter.run_on_dataset``).

Before anything runs it checks, in this order: the settings; that
every file in ``prompts/scriptwriter/`` matches Langfuse ``production`` (if not, it says what to
do); it fetches that prompt once; and that the dataset exists and isn't empty (see
``agents.scriptwriter.startup_checks``). With ``SIMONE_USE_LOCAL_PROMPTS=true`` it writes with the
files as they are on this branch instead, and the run's metadata says so. It never uploads.

Prints one line per finished brief (ok or error, its topic, and the reason if it failed), then
the Langfuse experiment link, the full run name, how many scripts were written or failed, and
how each of the four code checks went (see ``agents.scriptwriter.code_check_evaluators``).
Exit codes: 0 the run finished (failed briefs are results), 1 bad arguments, 2 couldn't start.
"""

import argparse
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from agents.scriptwriter.code_check_evaluators import describe_check_tallies
from agents.scriptwriter.run_on_dataset import (
    SCRIPTWRITER_RUN_DATASET_NAME,
    SCRIPTWRITER_STRESS_TEST_DATASET_NAME,
    BriefOutcome,
    ScriptwriterLangfuseClient,
    ScriptwriterRunSummary,
    run_scriptwriter_on_dataset,
)
from agents.scriptwriter.startup_checks import (
    ScriptwriterStartupError,
    check_scriptwriter_prompt_matches_production,
    fetch_dataset_items_to_run,
    fetch_script_prompt_parts_for_run,
    fetch_script_prompt_parts_from_files,
)
from agents.scriptwriter.write_script import ScriptwriterLLMClient
from core.config import (
    SCRIPTWRITER_PINS,
    ConfigError,
    Settings,
    load_settings_from_env,
    require_langfuse_keys,
)
from core.llm.client import LLMClient
from core.prompt_store import PromptFetcher
from core.prompt_sync import SCRIPTWRITER_AGENT_NAME, read_agent_prompt_files
from scripts.local_prompt_run_record import (
    build_local_prompt_run_metadata,
    local_prompts_notice,
)
from scripts.push_prompts import PROMPTS_FOLDER, describe_current_git_commit

# What --dataset accepts, and the Langfuse dataset each choice runs on.
DATASET_NAME_BY_DATASET_CHOICE = {
    "v2-dev": SCRIPTWRITER_RUN_DATASET_NAME,
    "stress-test": SCRIPTWRITER_STRESS_TEST_DATASET_NAME,
}
DEFAULT_DATASET_CHOICE = "v2-dev"


@dataclass(frozen=True)
class ScriptwriterConnections:
    """Every service the run talks to. Tests build this from fakes.

    In a real run, ``langfuse_client`` and ``prompt_fetcher`` are both ``llm_client.langfuse``:
    the one Langfuse client, used both to run the experiment and to fetch prompts. Using the
    LLM client's own Langfuse client makes each model call nest under its dataset item's trace.
    """

    llm_client: ScriptwriterLLMClient
    langfuse_client: ScriptwriterLangfuseClient
    prompt_fetcher: PromptFetcher
    # The Langfuse client sends traces in the background; this sends any still waiting.
    send_pending_traces_to_langfuse: Callable[[], None]
    use_local_prompts: bool = False  # run on the prompt files; no comparison with Langfuse


class ArgumentsStopTheRunError(Exception):
    """Raised while reading the arguments: stop with this exit code (0 after --help, 1 for
    bad arguments) before anything is connected to."""

    def __init__(self, exit_code: int) -> None:
        super().__init__(f"stop with exit code {exit_code}")
        self.exit_code = exit_code


@dataclass(frozen=True)
class CommandLineArguments:
    """The arguments as typed, before they are checked; ``None`` when one is left out."""

    run_name: str | None  # --name
    max_briefs_to_write: int | None  # --limit
    dataset_name: str  # the Langfuse dataset --dataset names (argparse refuses any other value)


@dataclass(frozen=True)
class RunOptions:
    """The checked options for one run.

    ``run_name`` is the name we give Langfuse (``--name`` or the date and time); Langfuse adds
    a timestamp to it. ``max_briefs_to_write`` is ``--limit``; ``None`` runs every brief.
    ``dataset_name`` is the Langfuse dataset the briefs come from (``--dataset``).
    """

    run_name: str
    max_briefs_to_write: int | None
    dataset_name: str


def default_run_name(now: datetime) -> str:
    """The date and time, in the same form as Simone's ``run_experiment`` runs.

    Not imported from there: that would load Simone's whole pipeline and database code.
    """
    return now.strftime("%Y-%m-%d %H:%M")


def connect_to_services() -> ScriptwriterConnections:
    """Read the settings and build the clients. Makes no network call."""
    settings = load_settings_from_env()
    require_langfuse_keys(settings)  # the dataset and the prompts are both in Langfuse
    return build_scriptwriter_connections(
        build_scriptwriter_llm_client(settings), use_local_prompts=settings.use_local_prompts
    )


def build_scriptwriter_llm_client(settings: Settings) -> LLMClient:
    """The model client the scriptwriter writes with; it holds the run's one Langfuse client."""
    # Tracing stays on, unlike calibrate_judge, so each model call shows under its dataset item.
    return LLMClient(settings, SCRIPTWRITER_PINS, tracing_enabled=True)


def build_scriptwriter_connections(
    llm_client: LLMClient, *, use_local_prompts: bool
) -> ScriptwriterConnections:
    """Every service the run talks to, all reached through the one LLM client."""
    return ScriptwriterConnections(
        llm_client=llm_client,
        langfuse_client=llm_client.langfuse,
        prompt_fetcher=llm_client.langfuse,
        send_pending_traces_to_langfuse=llm_client.flush,
        use_local_prompts=use_local_prompts,
    )


def main(
    argv: Sequence[str] | None = None,
    *,
    connect: Callable[[], ScriptwriterConnections] = connect_to_services,
    now: Callable[[], datetime] = datetime.now,
    describe_git_commit: Callable[[], str] = describe_current_git_commit,
) -> int:
    """Run the command and return its exit code.

    0: the run finished (a brief that failed is a result, not a failure), or --help was shown.
    1: bad arguments; nothing was connected to.
    2: couldn't start: missing settings, a failed startup check, or any unexpected error before
       the first script is written. No model call has been made.
    """
    try:
        run_options = read_run_options(argv, now)
    except ArgumentsStopTheRunError as stop:
        return stop.exit_code
    try:
        connections = connect()
    except ConfigError as config_error:
        print(f"Couldn't start: {config_error}")
        return 2
    except Exception as error:
        print(f"Couldn't start: {describe_unexpected_startup_error(error)}")
        return 2
    try:
        run_summary = check_then_run(
            connections, run_options, PROMPTS_FOLDER, describe_git_commit=describe_git_commit
        )
    except ScriptwriterStartupError as startup_error:
        print(f"Couldn't start: {startup_error}")
        return 2
    finally:
        connections.send_pending_traces_to_langfuse()  # after the run, so its traces are sent
    print_run_summary(run_summary)
    return 0


def describe_unexpected_startup_error(error: Exception) -> str:
    """Name an error no startup check expected, by its type only.

    Its message could hold a key or a response body, so it isn't printed; the other startup
    messages name an unexpected error the same way.
    """
    return f"unexpected error ({type(error).__name__})"


# --- the arguments --------------------------------------------------------------------------------


def read_run_options(argv: Sequence[str] | None, now: Callable[[], datetime]) -> RunOptions:
    """The run's name, how many briefs to write, and the dataset they come from.

    Raises ``ArgumentsStopTheRunError`` after --help or for bad arguments.
    """
    command_line_arguments = parse_command_line(argv)
    check_run_options(command_line_arguments)
    run_name = command_line_arguments.run_name
    if run_name is None:
        run_name = default_run_name(now())
    return RunOptions(
        run_name=run_name.strip(),
        max_briefs_to_write=command_line_arguments.max_briefs_to_write,
        dataset_name=command_line_arguments.dataset_name,
    )


def parse_command_line(argv: Sequence[str] | None) -> CommandLineArguments:
    """Read --name, --limit and --dataset as typed. Raises ``ArgumentsStopTheRunError`` after
    --help or for an argument argparse can't read, such as an unknown --dataset."""
    parser = argparse.ArgumentParser(description="Run the scriptwriter on the test briefs.")
    parser.add_argument("--name", help="label for the run (default: the date and time)")
    parser.add_argument("--limit", type=int, help="only the first N briefs (default: all)")
    add_dataset_argument(parser)
    try:
        parsed_arguments = parser.parse_args(argv)
    except SystemExit as argparse_stop:
        # argparse ends the program itself (0 after printing --help, 2 for a bad argument).
        # Catching it lets main return its own exit code instead, and lets tests call main.
        if argparse_stop.code == 0:
            raise ArgumentsStopTheRunError(0) from None
        raise ArgumentsStopTheRunError(1) from None
    run_name: str | None = parsed_arguments.name
    max_briefs_to_write: int | None = parsed_arguments.limit
    dataset_choice: str = parsed_arguments.dataset
    return CommandLineArguments(
        run_name=run_name,
        max_briefs_to_write=max_briefs_to_write,
        dataset_name=DATASET_NAME_BY_DATASET_CHOICE[dataset_choice],
    )


def add_dataset_argument(parser: argparse.ArgumentParser) -> None:
    """Add --dataset; argparse itself refuses a value that isn't one of the choices."""
    parser.add_argument(
        "--dataset",
        choices=list(DATASET_NAME_BY_DATASET_CHOICE),
        default=DEFAULT_DATASET_CHOICE,
        help=f"the briefs to write scripts for (default: {DEFAULT_DATASET_CHOICE})",
    )


def check_run_options(command_line_arguments: CommandLineArguments) -> None:
    """Refuse a blank --name or a --limit under 1, saying why."""
    run_name = command_line_arguments.run_name
    max_briefs_to_write = command_line_arguments.max_briefs_to_write
    if run_name is not None and not run_name.strip():
        print("--name must not be blank")
        raise ArgumentsStopTheRunError(1)
    if max_briefs_to_write is not None and max_briefs_to_write < 1:
        print("--limit must be 1 or more")
        raise ArgumentsStopTheRunError(1)


# --- the run --------------------------------------------------------------------------------------


def print_now(line: str) -> None:
    """Print a line straight away, so each brief shows as soon as it finishes."""
    print(line, flush=True)


def check_then_run(
    connections: ScriptwriterConnections,
    run_options: RunOptions,
    prompts_folder: Path,
    print_line: Callable[[str], None] = print_now,
    describe_git_commit: Callable[[], str] = describe_current_git_commit,
) -> ScriptwriterRunSummary:
    """Make the startup checks, then write every brief's script as one Langfuse experiment.

    ``prompts_folder`` holds the prompt files checked against Langfuse. ``print_line`` prints
    the line saying the run has started and one line per finished brief; another command can
    pass its own to lay those lines out its way.

    Raises ``ScriptwriterStartupError`` when a check fails or anything unexpected goes wrong
    during the checks. An error during the run itself is not turned into one: by then the run
    has started.
    """
    try:
        # The checks cost nothing and are the likeliest to fail, so they all come before any
        # paid model call, and the prompt comes before the dataset, so a stale prompt never
        # starts a paid run.
        local_prompt_run_metadata: dict[str, str] | None = None
        if connections.use_local_prompts:
            prompt_parts = fetch_script_prompt_parts_from_files(prompts_folder)
            git_commit = describe_git_commit()
            local_prompt_run_metadata = build_local_prompt_run_metadata(
                read_agent_prompt_files(prompts_folder, SCRIPTWRITER_AGENT_NAME), git_commit
            )
            print_line(local_prompts_notice(git_commit))
        else:
            check_scriptwriter_prompt_matches_production(prompts_folder, connections.prompt_fetcher)
            prompt_parts = fetch_script_prompt_parts_for_run(connections.prompt_fetcher)
        dataset_items = fetch_dataset_items_to_run(
            connections.langfuse_client, run_options.dataset_name, run_options.max_briefs_to_write
        )
    except ScriptwriterStartupError:
        raise
    except Exception as error:
        raise ScriptwriterStartupError(describe_unexpected_startup_error(error)) from None
    print_line(
        f"Writing {len(dataset_items.items)} scripts as '{run_options.run_name}' "
        f"with {prompt_parts.describe_versions()} on {run_options.dataset_name}"
    )

    def print_brief_outcome(brief_outcome: BriefOutcome) -> None:
        print_line(describe_brief_outcome(brief_outcome))

    return run_scriptwriter_on_dataset(
        run_name=run_options.run_name,
        dataset_name=run_options.dataset_name,
        dataset_items_to_run=dataset_items.items,
        dataset_brief_count=dataset_items.dataset_brief_count,
        langfuse_client=connections.langfuse_client,
        llm_client=connections.llm_client,
        prompt_parts=prompt_parts,
        on_brief_finished=print_brief_outcome,
        extra_run_metadata=local_prompt_run_metadata,
    )


# --- what is printed ------------------------------------------------------------------------------


def describe_brief_outcome(brief_outcome: BriefOutcome) -> str:
    """One finished brief: ``ok`` or ``error``, its topic, and the reason if it failed."""
    if brief_outcome.error_detail is None:
        return f"{brief_outcome.status:<5}  {brief_outcome.topic}"
    return f"{brief_outcome.status:<5}  {brief_outcome.topic}  ({brief_outcome.error_detail})"


def print_run_summary(run_summary: ScriptwriterRunSummary) -> None:
    """Print the experiment link, the full run name, the counts, and the code checks' results.

    When Langfuse skipped some briefs before our task ran, also say how many were reported.
    """
    experiment_link = run_summary.experiment_url or "link unavailable"
    print(f"Langfuse experiment: {experiment_link}")
    print(f"Run name: {run_summary.run_name}")
    print(f"{run_summary.ok_count} ok, {run_summary.failed_count} failed")
    if not run_summary.were_all_briefs_reported:
        reported_count = len(run_summary.brief_outcomes)
        print(f"{reported_count} of {run_summary.briefs_started_count} briefs reported")
    for check_line in describe_check_tallies(run_summary.code_check_tallies):
        print(check_line)


if __name__ == "__main__":
    sys.exit(main())
