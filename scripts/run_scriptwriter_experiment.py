"""Push the scriptwriter prompt, write a script for each test brief, and build the review page.

    uv run --env-file .env python -m scripts.run_scriptwriter_experiment --name scriptwriter-v2
    uv run --env-file .env python -m scripts.run_scriptwriter_experiment --name trial --limit 1
    uv run --env-file .env python -m scripts.run_scriptwriter_experiment --name stress \\
        --dataset stress-test

    --name     a label for the run (required); Langfuse adds a timestamp to it
    --limit    write scripts for only the first N briefs, for a cheap trial (default: all)
    --dataset  v2-dev (default, ``scriptwriter/v2/dev``) or stress-test
               (``scriptwriter/stress-test``); the review page finds the run on either

One command for the three steps of trying a scriptwriter prompt change. Each step reuses the
command that does it on its own:
1. push the scriptwriter's prompt files to Langfuse (``scripts.push_prompts``). Only the
   scriptwriter's prompts are read and pushed, never Simone's; an unchanged prompt is left as
   it is. A failed push stops everything before any paid model call;
2. write a script for each brief as a Langfuse experiment (``scripts.run_scriptwriter``), with
   all of its startup checks;
3. build the review page of that exact run (``scripts.build_scriptwriter_review_page``).
   Langfuse takes in a run's briefs a little after the run ends, so this step first waits
   (up to 90 s, checking every 5 s) until Langfuse has every brief the run wrote. If some are
   still missing after that, the page is built with the briefs found and a warning says so.

Each step starts with a header line, and every line starts with the time it was printed.
Exit codes: 0 every step finished (a brief that failed is a result, not a failure), 1 bad
arguments, 2 couldn't start or a step failed (the message names the step).
"""

import argparse
import sys
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime

from agents.scriptwriter.code_check_evaluators import describe_check_tallies
from agents.scriptwriter.review_page_data import (
    ReviewedBrief,
    ScriptwriterRun,
    ScriptwriterRunNotFoundError,
)
from agents.scriptwriter.run_on_dataset import ScriptwriterRunSummary
from agents.scriptwriter.startup_checks import ScriptwriterStartupError
from core.config import ConfigError, load_settings_from_env
from core.prompt_sync import (
    SCRIPTWRITER_AGENT_NAME,
    PromptSyncClient,
    PushResult,
    push,
    read_agent_prompt_files,
)
from scripts.build_scriptwriter_review_page import (
    ReviewPageConnections,
    ReviewPageLangfuseClientWithProjects,
    default_page_path,
    describe_unexpected_error,
    make_langfuse_trace_url_builder,
    read_project_id,
    read_run_and_briefs,
    write_review_page,
)
from scripts.push_prompts import PROMPTS_FOLDER, describe_push_failure, git_commit_message
from scripts.run_scriptwriter import (
    DATASET_NAME_BY_DATASET_CHOICE,
    ArgumentsStopTheRunError,
    CommandLineArguments,
    RunOptions,
    ScriptwriterConnections,
    add_dataset_argument,
    build_scriptwriter_connections,
    build_scriptwriter_llm_client,
    check_run_options,
    check_then_run,
    describe_unexpected_startup_error,
)

# How long step 3 waits for Langfuse to take in every brief of the run, and how often it looks.
# Langfuse takes traces in a few seconds after they are sent; 90 s leaves plenty of room, and
# a page built too early can always be built again with build_scriptwriter_review_page.
SECONDS_TO_WAIT_FOR_LANGFUSE = 90
SECONDS_BETWEEN_LANGFUSE_CHECKS = 5

STEP_COUNT = 3
PUSH_STEP_NAME = "pushing the scriptwriter prompt"
WRITE_STEP_NAME = "writing scripts"
REVIEW_PAGE_STEP_NAME = "building the review page"

# Lines printed under a step header are indented by this much, so the headers stand out.
DETAIL_INDENT = "      "
# Between the parts of a line that sums something up, e.g. "2 ok, 0 failed · Run: …".
SUMMARY_SEPARATOR = " · "

BUILD_REVIEW_PAGE_COMMAND = (
    "uv run --env-file .env python -m scripts.build_scriptwriter_review_page"
)


# --- what the command talks to --------------------------------------------------------------------


@dataclass(frozen=True)
class ExperimentConnections:
    """Every service the three steps talk to. Tests build this from fakes.

    In a real run all three hold the same Langfuse client, the one inside the LLM client; see
    ``connect_to_services``.
    """

    prompt_sync_client: PromptSyncClient  # step 1
    scriptwriter_connections: ScriptwriterConnections  # step 2
    review_page_connections: ReviewPageConnections  # step 3


@dataclass(frozen=True)
class Clock:
    """The time, and a way to wait. Tests pass a fake whose ``sleep`` returns at once.

    ``now`` is the wall clock, for the times printed on each line. ``read_monotonic_seconds``
    only ever goes forward (unlike the wall clock, which can jump when the computer's time is
    set), so it measures how long the wait and the whole command took.
    """

    now: Callable[[], datetime]
    read_monotonic_seconds: Callable[[], float]
    sleep: Callable[[float], None]


REAL_CLOCK = Clock(now=datetime.now, read_monotonic_seconds=time.monotonic, sleep=time.sleep)


class StepFailedError(Exception):
    """One of the three steps couldn't finish; the message is safe to print."""

    def __init__(self, step_number: int, step_name: str, reason: str) -> None:
        super().__init__(f"Stopped at step {step_number} of {STEP_COUNT} ({step_name}): {reason}")


def connect_to_services() -> ExperimentConnections:
    """Read the settings and build the clients. Makes no network call.

    One Langfuse client serves all three steps: the LLM client's own, which the run needs so
    each model call nests under its brief's trace. A second client would not help: the Langfuse
    SDK keeps one set of connection settings per public key, and the first client's win.
    """
    settings = load_settings_from_env()
    llm_client = build_scriptwriter_llm_client(settings)
    langfuse_client = llm_client.langfuse
    return ExperimentConnections(
        prompt_sync_client=langfuse_client,
        scriptwriter_connections=build_scriptwriter_connections(llm_client),
        review_page_connections=ReviewPageConnections(
            langfuse_client=langfuse_client, langfuse_base_url=settings.langfuse_base_url
        ),
    )


# --- the command ----------------------------------------------------------------------------------


def main(
    argv: Sequence[str] | None = None,
    *,
    connect: Callable[[], ExperimentConnections] = connect_to_services,
    clock: Clock = REAL_CLOCK,
    commit_message: Callable[[], str] = git_commit_message,
) -> int:
    """Run the three steps and return the exit code (see the module docstring)."""
    try:
        run_options = read_run_options(argv)
    except ArgumentsStopTheRunError as stop:
        return stop.exit_code
    started_at_seconds = clock.read_monotonic_seconds()
    try:
        connections = connect()
    except ConfigError as config_error:
        print(f"Couldn't start: {config_error}")
        return 2
    except Exception as error:
        print(f"Couldn't start: {describe_unexpected_startup_error(error)}")
        return 2
    try:
        run_the_three_steps(connections, run_options, clock, commit_message)
    except StepFailedError as step_failure:
        print_log_line(clock, str(step_failure))
        return 2
    finally:
        # Whatever happened, send the traces still waiting, so no brief's trace is lost.
        connections.scriptwriter_connections.send_pending_traces_to_langfuse()
    seconds_taken = clock.read_monotonic_seconds() - started_at_seconds
    print_log_line(clock, f"Done in {describe_duration(seconds_taken)}")
    return 0


def run_the_three_steps(
    connections: ExperimentConnections,
    run_options: RunOptions,
    clock: Clock,
    commit_message: Callable[[], str],
) -> None:
    """Push the prompt, write the scripts, build the page. Raises ``StepFailedError``."""
    print_step_header(clock, 1, "Pushing the scriptwriter prompt …")
    push_scriptwriter_prompt(connections.prompt_sync_client, clock, commit_message)

    print_step_header(clock, 2, "Running the scriptwriter experiment …")
    run_summary = write_scripts(connections.scriptwriter_connections, run_options, clock)

    print_step_header(clock, 3, "Building the review page …")
    build_review_page_once_langfuse_has_the_run(
        connections.review_page_connections, run_summary, clock
    )


# --- the arguments --------------------------------------------------------------------------------


def read_run_options(argv: Sequence[str] | None) -> RunOptions:
    """The run's name, how many briefs to write, and the dataset they come from.

    Raises ``ArgumentsStopTheRunError`` after --help or for bad arguments, including a missing
    or blank --name.
    """
    command_line_arguments = parse_command_line(argv)
    # The same checks as run_scriptwriter: a blank --name or a --limit under 1 is refused.
    check_run_options(command_line_arguments)
    run_name = command_line_arguments.run_name
    if run_name is None:  # argparse already refuses a missing --name; this tells mypy so
        raise ArgumentsStopTheRunError(1)
    return RunOptions(
        run_name=run_name.strip(),
        max_briefs_to_write=command_line_arguments.max_briefs_to_write,
        dataset_name=command_line_arguments.dataset_name,
    )


def parse_command_line(argv: Sequence[str] | None) -> CommandLineArguments:
    """Read --name, --limit and --dataset as typed. Raises ``ArgumentsStopTheRunError`` after
    --help or for an argument argparse can't read, such as an unknown --dataset."""
    parser = argparse.ArgumentParser(
        description="Push the scriptwriter prompt, run it on the test briefs, build the page."
    )
    # Required, unlike run_scriptwriter's: the page's file name is made from it.
    parser.add_argument("--name", required=True, help="label for the run")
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
    run_name: str = parsed_arguments.name
    max_briefs_to_write: int | None = parsed_arguments.limit
    dataset_choice: str = parsed_arguments.dataset
    return CommandLineArguments(
        run_name=run_name,
        max_briefs_to_write=max_briefs_to_write,
        dataset_name=DATASET_NAME_BY_DATASET_CHOICE[dataset_choice],
    )


# --- step 1: pushing the scriptwriter prompt ------------------------------------------------------


def push_scriptwriter_prompt(
    prompt_sync_client: PromptSyncClient, clock: Clock, commit_message: Callable[[], str]
) -> None:
    """Push each scriptwriter prompt file whose text differs from Langfuse ``production``.

    Only ``prompts/scriptwriter/`` is read: an unfinished edit to one of Simone's prompts must
    never be pushed by a scriptwriter run. Raises ``StepFailedError`` when anything fails.
    """

    def print_push_result(push_result: PushResult) -> None:
        print_detail_line(
            clock, f"{push_result.name}: {push_result.outcome} v{push_result.version}"
        )

    try:
        scriptwriter_prompt_texts_by_name = read_agent_prompt_files(
            PROMPTS_FOLDER, SCRIPTWRITER_AGENT_NAME
        )
        push(
            scriptwriter_prompt_texts_by_name,
            prompt_sync_client,
            commit_message=commit_message(),
            on_result=print_push_result,
        )
    except Exception as error:  # any settings, Langfuse or network failure stops the command
        raise StepFailedError(1, PUSH_STEP_NAME, describe_push_failure(error)) from None


# --- step 2: writing the scripts ------------------------------------------------------------------


def write_scripts(
    scriptwriter_connections: ScriptwriterConnections, run_options: RunOptions, clock: Clock
) -> ScriptwriterRunSummary:
    """Make run_scriptwriter's startup checks, then write each brief's script, printing one
    line per brief, a summary line, and the code checks' results. Raises ``StepFailedError``
    when the run can't start or stops part way."""

    def print_run_line(line: str) -> None:
        print_detail_line(clock, line)

    try:
        run_summary = check_then_run(
            scriptwriter_connections, run_options, PROMPTS_FOLDER, print_line=print_run_line
        )
        # Send the run's traces now rather than at the end, so step 3 isn't waiting for briefs
        # that are still queued on this computer.
        scriptwriter_connections.send_pending_traces_to_langfuse()
    except ScriptwriterStartupError as startup_error:
        raise StepFailedError(2, WRITE_STEP_NAME, f"couldn't start: {startup_error}") from None
    except Exception as error:
        # Its message could hold a key or a response body, so only its type is printed.
        reason = describe_unexpected_startup_error(error)
        raise StepFailedError(2, WRITE_STEP_NAME, reason) from None
    print_detail_line(clock, describe_run_summary(run_summary))
    for check_line in describe_check_tallies(run_summary.code_check_tallies):
        print_detail_line(clock, check_line)
    return run_summary


def describe_run_summary(run_summary: ScriptwriterRunSummary) -> str:
    """The counts, the Langfuse link and the full run name, on one line.

    When Langfuse skipped some briefs before our task ran, also says how many were reported.
    """
    experiment_link = run_summary.experiment_url or "link unavailable"
    summary_parts = [
        f"{run_summary.ok_count} ok, {run_summary.failed_count} failed",
        f"Langfuse experiment: {experiment_link}",
        f"Run: {run_summary.run_name}",
    ]
    if not run_summary.were_all_briefs_reported:
        reported_count = len(run_summary.brief_outcomes)
        summary_parts.append(
            f"{reported_count} of {run_summary.briefs_started_count} briefs reported"
        )
    return SUMMARY_SEPARATOR.join(summary_parts)


# --- step 3: building the review page -------------------------------------------------------------


@dataclass(frozen=True)
class RunAsLangfuseHasIt:
    """The run and the briefs of it Langfuse had taken in when it was last asked."""

    run: ScriptwriterRun
    reviewed_briefs: list[ReviewedBrief]


def build_review_page_once_langfuse_has_the_run(
    review_page_connections: ReviewPageConnections,
    run_summary: ScriptwriterRunSummary,
    clock: Clock,
) -> None:
    """Wait for Langfuse to take in the run, then write its review page.

    The page is for the exact run just made: its full name, with Langfuse's timestamp, so a
    run with the same label never gets in the way. Raises ``StepFailedError`` when Langfuse
    still has no such run after the wait, or anything else fails.
    """
    langfuse_client = review_page_connections.langfuse_client
    try:
        project_id = read_project_id(langfuse_client)
        run_as_langfuse_has_it = wait_for_langfuse_to_have_every_brief(
            langfuse_client, run_summary.run_name, run_summary.briefs_started_count, clock
        )
        page_path = default_page_path(run_as_langfuse_has_it.run)
        langfuse_trace_url_for = make_langfuse_trace_url_builder(
            review_page_connections, project_id
        )
        write_review_page(
            page_path,
            run_as_langfuse_has_it.run,
            run_as_langfuse_has_it.reviewed_briefs,
            langfuse_trace_url_for,
        )
    except ScriptwriterRunNotFoundError as run_not_found:
        raise StepFailedError(3, REVIEW_PAGE_STEP_NAME, str(run_not_found)) from None
    except Exception as error:
        reason = describe_unexpected_error(error)
        raise StepFailedError(3, REVIEW_PAGE_STEP_NAME, reason) from None
    found_brief_count = len(run_as_langfuse_has_it.reviewed_briefs)
    expected_brief_count = run_summary.briefs_started_count
    print_detail_line(
        clock,
        f"Wrote {page_path}{SUMMARY_SEPARATOR}"
        f"Found {found_brief_count} of {expected_brief_count} briefs",
    )
    if found_brief_count < expected_brief_count:
        print_missing_briefs_warning(
            clock, run_summary.run_name, found_brief_count, expected_brief_count
        )


def wait_for_langfuse_to_have_every_brief(
    langfuse_client: ReviewPageLangfuseClientWithProjects,
    full_run_name: str,
    expected_brief_count: int,
    clock: Clock,
) -> RunAsLangfuseHasIt:
    """Ask Langfuse for the run every few seconds until it has ``expected_brief_count`` briefs,
    or ``SECONDS_TO_WAIT_FOR_LANGFUSE`` have gone by; then return what it has.

    Langfuse may not even list the run at first, so a missing run is waited for like a missing
    brief. Raises ``ScriptwriterRunNotFoundError`` only if the run is still missing at the end.
    """
    stop_waiting_at_seconds = clock.read_monotonic_seconds() + SECONDS_TO_WAIT_FOR_LANGFUSE
    while True:
        run_as_langfuse_has_it = read_run_if_langfuse_lists_it(langfuse_client, full_run_name)
        found_brief_count = count_briefs_found(run_as_langfuse_has_it)
        has_every_brief = found_brief_count >= expected_brief_count
        is_out_of_time = clock.read_monotonic_seconds() >= stop_waiting_at_seconds
        if has_every_brief or is_out_of_time:
            break
        print_detail_line(
            clock,
            f"Waiting for Langfuse to receive all {expected_brief_count} briefs "
            f"(found {found_brief_count} so far) …",
        )
        clock.sleep(SECONDS_BETWEEN_LANGFUSE_CHECKS)
    if run_as_langfuse_has_it is None:
        # Asked once more, so the error names the run the way the review page command does.
        run, reviewed_briefs = read_run_and_briefs(langfuse_client, full_run_name)
        return RunAsLangfuseHasIt(run=run, reviewed_briefs=reviewed_briefs)
    return run_as_langfuse_has_it


def read_run_if_langfuse_lists_it(
    langfuse_client: ReviewPageLangfuseClientWithProjects, full_run_name: str
) -> RunAsLangfuseHasIt | None:
    """The run and its briefs, or ``None`` when Langfuse doesn't list the run yet."""
    try:
        run, reviewed_briefs = read_run_and_briefs(langfuse_client, full_run_name)
    except ScriptwriterRunNotFoundError:
        return None
    return RunAsLangfuseHasIt(run=run, reviewed_briefs=reviewed_briefs)


def count_briefs_found(run_as_langfuse_has_it: RunAsLangfuseHasIt | None) -> int:
    """How many of the run's briefs Langfuse has: none while it doesn't list the run."""
    if run_as_langfuse_has_it is None:
        return 0
    return len(run_as_langfuse_has_it.reviewed_briefs)


def print_missing_briefs_warning(
    clock: Clock, full_run_name: str, found_brief_count: int, expected_brief_count: int
) -> None:
    """Say the page is missing briefs, and how to build it again once Langfuse has them."""
    print_detail_line(
        clock,
        f"Warning: after {SECONDS_TO_WAIT_FOR_LANGFUSE} s Langfuse had only {found_brief_count} "
        f"of the {expected_brief_count} briefs, so the page shows only those.",
    )
    print_detail_line(
        clock, f"Build it again in a minute: {BUILD_REVIEW_PAGE_COMMAND} '{full_run_name}'"
    )


# --- the log --------------------------------------------------------------------------------------


def print_log_line(clock: Clock, text: str) -> None:
    """Print a line that starts with the time, e.g. ``14:30:59  Done in 1m 12s``.

    Flushed at once, so a long step shows each line as it happens.
    """
    print(f"{clock.now():%H:%M:%S}  {text}", flush=True)


def print_step_header(clock: Clock, step_number: int, description: str) -> None:
    """Print the line that starts a step, e.g. ``14:30:59  [1/3] Pushing the scriptwriter …``."""
    print_log_line(clock, f"[{step_number}/{STEP_COUNT}] {description}")


def print_detail_line(clock: Clock, text: str) -> None:
    """Print a line of the current step, indented under its header."""
    print_log_line(clock, f"{DETAIL_INDENT}{text}")


def describe_duration(seconds_taken: float) -> str:
    """How long something took, to the second: ``45s``, or ``1m 12s`` from a minute up."""
    whole_seconds = round(seconds_taken)
    minutes, seconds = divmod(whole_seconds, 60)
    if minutes == 0:
        return f"{seconds}s"
    return f"{minutes}m {seconds}s"


if __name__ == "__main__":
    sys.exit(main())
