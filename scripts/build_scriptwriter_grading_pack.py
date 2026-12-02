"""Build the ending grading page of one scriptwriter run, for the owner to hand to Gemini.

    uv run --env-file .env python -m scripts.build_scriptwriter_grading_pack --run NAME

    --run NAME   the run's full name, or its label (the newest run with that label wins)

Where it sits in the flow: scriptwriter run → **ending grading page** → Gemini's JSON answer →
``scripts.save_scriptwriter_grades``. It only reads from Langfuse and calls no model, so it
costs nothing to run.

Steps: read the settings; find the run and number its scripts as the review page does
(``scriptwriter.run_scripts``); write the page (``scriptwriter.grading_pack``) to
``reviews/<run start date>-<run label>-ending-grading-pack.html``.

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

from scripts.build_scriptwriter_review_page import REVIEWS_FOLDER, safe_file_name
from scriptwriter.grading_pack import render_ending_grading_pack
from scriptwriter.review_page_data import (
    ReviewPageLangfuseClient,
    ScriptwriterRun,
    ScriptwriterRunNotFoundError,
)
from scriptwriter.run_scripts import ScriptwriterRunScripts, read_run_scripts
from simone.config import ConfigError, load_settings_from_env

GRADING_PACK_FILE_SUFFIX = "-ending-grading-pack.html"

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


def connect_to_langfuse() -> ReviewPageLangfuseClient:
    """Read the settings and build the Langfuse client. Makes no network call."""
    settings = load_settings_from_env()
    return Langfuse(
        public_key=settings.langfuse_public_key,
        secret_key=settings.langfuse_secret_key,
        base_url=settings.langfuse_base_url,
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
    page_path = grading_pack_page_path(run_scripts.run)
    write_grading_pack(page_path, run_scripts)
    print_what_was_written(page_path, run_scripts)
    return 0


def describe_unexpected_error(error: Exception) -> str:
    """Name an unexpected error by its type only: its message could hold a response body."""
    return f"Langfuse or unexpected error ({type(error).__name__})"


def parse_command_line(argv: Sequence[str] | None) -> CommandLineArguments:
    """Read --run. Raises ``ArgumentsStopTheCommandError`` after --help or for bad arguments."""
    parser = argparse.ArgumentParser(
        description="Build the ending grading page of a scriptwriter run, for Gemini."
    )
    parser.add_argument(
        "--run", required=True, help="the run's full name, or its label (the newest run wins)"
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
    if not run_name_or_label.strip():
        print("the run name or label must not be blank")
        raise ArgumentsStopTheCommandError(1)
    return CommandLineArguments(run_name_or_label=run_name_or_label.strip())


def grading_pack_page_path(run: ScriptwriterRun) -> Path:
    """``reviews/<run start date>-<run label>-ending-grading-pack.html``.

    The date is the UTC date, as on the review page's file name.
    """
    run_date = run.details.started_at.astimezone(UTC).date().isoformat()
    run_label = safe_file_name(run.details.run_name)
    return REVIEWS_FOLDER / f"{run_date}-{run_label}{GRADING_PACK_FILE_SUFFIX}"


def write_grading_pack(page_path: Path, run_scripts: ScriptwriterRunScripts) -> None:
    """Write the page (making its folder when needed)."""
    page_html = render_ending_grading_pack(run_scripts.run.details, run_scripts.scripts)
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
