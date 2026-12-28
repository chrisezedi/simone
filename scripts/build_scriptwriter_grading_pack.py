"""Build the grading page of one scriptwriter run for one rubric, for the owner to hand to Gemini.

    uv run --env-file .env python -m scripts.build_scriptwriter_grading_pack --run NAME \\
        [--rubric ending_pays_off_hook | easy_to_understand]

    --run NAME      the run's full name, or its label (the newest run with that label wins)
    --rubric NAME   the rubric to grade on (default ending_pays_off_hook); each rubric's
                    page, task and answer shape are in
                    ``agents.scriptwriter.grading_pack.GRADING_RUBRICS``

Where it sits in the flow: scriptwriter run → **grading page** → Gemini's JSON answer →
``scripts.save_scriptwriter_grades``. It only reads from Langfuse and calls no model, so it
costs nothing to run.

Steps: read the settings; find the run and number its scripts as the review page does
(``agents.scriptwriter.run_scripts``); write the page (``agents.scriptwriter.grading_pack``) to
``reviews/<run start date>-<run label>-<rubric>-grading-pack.html``, where <rubric> is
``ending`` or ``easy-to-understand``.

Prints the page's path, the run, how many scripts are on the page and how many were left out
(failed, or with no trace to put a grade on).
Exit codes: 0 the page was written, 1 bad arguments, 2 couldn't start (settings, Langfuse, or
no such run).
"""

import argparse
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC
from pathlib import Path

from langfuse import Langfuse

from agents.scriptwriter.grading_pack import GRADING_RUBRICS, GradingRubric, render_grading_pack
from agents.scriptwriter.review_page_data import (
    ReviewPageLangfuseClient,
    ScriptwriterRun,
    ScriptwriterRunNotFoundError,
)
from agents.scriptwriter.run_scripts import ScriptwriterRunScripts, read_run_scripts
from core.config import (
    ConfigError,
    load_settings_from_env,
    require_langfuse_keys,
)
from scripts.build_scriptwriter_review_page import REVIEWS_FOLDER, safe_file_name

GRADING_PACK_FILE_SUFFIX = "-grading-pack.html"
DEFAULT_RUBRIC_NAME = "ending_pays_off_hook"

# How long one Langfuse call may take before it counts as failed.
LANGFUSE_TIMEOUT_SECONDS = 30


class ArgumentsStopTheCommandError(Exception):
    """Raised while reading the arguments: stop with this exit code (0 after --help, 1 for
    bad arguments) before anything is connected to."""

    def __init__(self, exit_code: int) -> None:
        super().__init__(f"stop with exit code {exit_code}")
        self.exit_code = exit_code


@dataclass(frozen=True)
class CommandLineArguments:
    run_name_or_label: str
    grading_rubric: GradingRubric


def connect_to_langfuse() -> ReviewPageLangfuseClient:
    """Read the settings and build the Langfuse client. Makes no network call."""
    keys = require_langfuse_keys(load_settings_from_env())
    return Langfuse(
        public_key=keys.public_key,
        secret_key=keys.secret_key,
        base_url=keys.base_url,
        # The page only reads, so nothing is traced.
        tracing_enabled=False,
        timeout=LANGFUSE_TIMEOUT_SECONDS,
    )


def main(
    argv: Sequence[str] | None = None,
    *,
    connect: Callable[[], ReviewPageLangfuseClient] = connect_to_langfuse,
) -> int:
    """Run the command and return its exit code (see the module docstring)."""
    try:
        command_line_arguments = parse_command_line(argv)
    except ArgumentsStopTheCommandError as arguments_stop:
        return arguments_stop.exit_code
    try:
        langfuse_client = connect()
        run_scripts = read_run_scripts(langfuse_client, command_line_arguments.run_name_or_label)
    except (ConfigError, ScriptwriterRunNotFoundError) as known_error:
        # These messages are ours and hold no key or response body.
        print(f"Couldn't start: {known_error}")
        return 2
    except Exception as error:
        print(f"Couldn't start: {describe_unexpected_error(error)}")
        return 2
    grading_rubric = command_line_arguments.grading_rubric
    page_path = grading_pack_page_path(run_scripts.run, grading_rubric)
    write_grading_pack(page_path, run_scripts, grading_rubric)
    print_what_was_written(page_path, run_scripts)
    return 0


def describe_unexpected_error(error: Exception) -> str:
    """Name an unexpected error by its type only: its message could hold a response body."""
    return f"Langfuse or unexpected error ({type(error).__name__})"


def parse_command_line(argv: Sequence[str] | None) -> CommandLineArguments:
    """Read --run and --rubric. Raises ``ArgumentsStopTheCommandError`` after --help or for
    bad arguments (an unknown rubric among them)."""
    parser = argparse.ArgumentParser(
        description="Build the grading page of a scriptwriter run for one rubric, for Gemini."
    )
    parser.add_argument(
        "--run", required=True, help="the run's full name, or its label (the newest run wins)"
    )
    parser.add_argument(
        "--rubric",
        choices=list(GRADING_RUBRICS),
        default=DEFAULT_RUBRIC_NAME,
        help=f"the rubric to grade on (default {DEFAULT_RUBRIC_NAME})",
    )
    try:
        parsed_arguments = parser.parse_args(argv)
    except SystemExit as argparse_stop:
        # argparse ends the program itself (0 after printing --help, 2 for a bad argument).
        # Catching it lets main return its own exit code instead, and lets tests call main.
        if argparse_stop.code == 0:
            raise ArgumentsStopTheCommandError(0) from None
        raise ArgumentsStopTheCommandError(1) from None
    run_name_or_label: str = parsed_arguments.run
    rubric_name: str = parsed_arguments.rubric
    if not run_name_or_label.strip():
        print("the run name or label must not be blank")
        raise ArgumentsStopTheCommandError(1)
    return CommandLineArguments(
        run_name_or_label=run_name_or_label.strip(), grading_rubric=GRADING_RUBRICS[rubric_name]
    )


def grading_pack_page_path(run: ScriptwriterRun, grading_rubric: GradingRubric) -> Path:
    """``reviews/<run start date>-<run label>-<rubric>-grading-pack.html``, e.g.
    ``...-ending-grading-pack.html`` or ``...-easy-to-understand-grading-pack.html``.

    The date is the UTC date, as on the review page's file name.
    """
    run_date = run.details.started_at.astimezone(UTC).date().isoformat()
    run_label = safe_file_name(run.details.run_name)
    rubric_part = grading_rubric.file_name_part
    return REVIEWS_FOLDER / f"{run_date}-{run_label}-{rubric_part}{GRADING_PACK_FILE_SUFFIX}"


def write_grading_pack(
    page_path: Path, run_scripts: ScriptwriterRunScripts, grading_rubric: GradingRubric
) -> None:
    """Write the page (making its folder when needed)."""
    page_html = render_grading_pack(grading_rubric, run_scripts.run.details, run_scripts.scripts)
    page_path.parent.mkdir(parents=True, exist_ok=True)
    page_path.write_text(page_html, encoding="utf-8")


def print_what_was_written(page_path: Path, run_scripts: ScriptwriterRunScripts) -> None:
    """Print where the page is, which run it shows, and how many scripts are on it."""
    gradable_count = sum(1 for script in run_scripts.scripts if script.can_be_graded)
    left_out_count = len(run_scripts.scripts) - gradable_count
    print(f"Wrote {page_path}")
    print(f"Run: {run_scripts.run.details.run_name}")
    print(f"Scripts to grade: {gradable_count}")
    print(f"Left out: {left_out_count} (listed at the end of the page)")


if __name__ == "__main__":
    sys.exit(main())
