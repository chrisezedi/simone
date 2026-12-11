"""Build the review page of one scriptwriter run: every script beside the brief it came from.

    uv run --env-file .env python -m scripts.build_scriptwriter_review_page scriptwriter-baseline
    uv run --env-file .env python -m scripts.build_scriptwriter_review_page "baseline - 2026-…Z"

    <run name or label>  the full run name, or the label given to --name (the newest run wins)
    --out PATH           where to write the page (default: reviews/<run date>-<run label>.html)

Where it sits in the flow: brief → model input → script → storyboard markdown → Langfuse →
**review page**. It only reads from Langfuse and calls no model, so it costs nothing to run.

Steps: read the settings; ask Langfuse for the project ID (for the trace links); find the run
(``agents.scriptwriter.review_page_data``); read its briefs; arrange them
(``agents.scriptwriter.review_page_layout``); write the HTML
(``agents.scriptwriter.review_page_html``).

Prints the page's path and "Found N of M briefs" (M is how many briefs the dataset has), with a
warning when N is lower: Langfuse may still be taking in a run that has just finished.
Exit codes: 0 the page was written, 1 bad arguments, 2 couldn't start (settings, Langfuse, or
no such run).
"""

import argparse
import re
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC
from pathlib import Path
from typing import Protocol

from langfuse import Langfuse
from langfuse.api import Projects

from agents.scriptwriter.review_page_data import (
    LangfuseApiWithExperiments,
    ReviewedBrief,
    ReviewPageLangfuseClient,
    ScriptwriterRun,
    ScriptwriterRunNotFoundError,
    find_scriptwriter_run,
    read_reviewed_briefs,
    remove_langfuse_timestamp,
)
from agents.scriptwriter.review_page_html import LangfuseTraceUrlBuilder, render_review_page
from agents.scriptwriter.review_page_layout import add_up_run_totals, lay_out_reviewed_briefs
from core.config import ConfigError, load_settings_from_env

REVIEWS_FOLDER = Path("reviews")

# Anything but letters, digits, dots, underscores and hyphens is unsafe in a file name on some
# system (":" on Windows and macOS Finder, "/" everywhere, spaces in shells).
UNSAFE_FILE_NAME_CHARACTERS = re.compile(r"[^A-Za-z0-9._-]+")
# A run of hyphens left by the replacement, as in "odd - name", becomes one hyphen.
REPEATED_HYPHENS = re.compile(r"-{2,}")
# Used when nothing safe is left of the run's label, e.g. a label of "::".
FALLBACK_FILE_NAME = "run"

# How long one Langfuse call may take before it counts as failed.
LANGFUSE_TIMEOUT_SECONDS = 30


# --- the parts of Langfuse used here --------------------------------------------------------------


class LangfuseProjectsApi(Protocol):
    """Langfuse's ``api.projects``: only ``get``, which names the project the keys belong to."""

    def get(self) -> Projects: ...


class LangfuseApiWithExperimentsAndProjects(LangfuseApiWithExperiments, Protocol):
    """The Langfuse client's ``api``: ``experiments`` for the run, ``projects`` for the links."""

    @property
    def projects(self) -> LangfuseProjectsApi: ...


class ReviewPageLangfuseClientWithProjects(ReviewPageLangfuseClient, Protocol):
    """``ReviewPageLangfuseClient`` plus ``api.projects``, which gives the project ID that every
    trace link needs."""

    @property
    def api(self) -> LangfuseApiWithExperimentsAndProjects: ...


@dataclass(frozen=True)
class ReviewPageConnections:
    """The Langfuse client and the base URL the trace links start with. Tests build a fake."""

    langfuse_client: ReviewPageLangfuseClientWithProjects
    langfuse_base_url: str


class CouldNotStartError(Exception):
    """Something the page needs couldn't be read; the message is safe to print."""


class ArgumentsStopTheCommandError(Exception):
    """Raised while reading the arguments: stop with this exit code (0 after --help, 1 for
    bad arguments) before anything is connected to."""

    def __init__(self, exit_code: int) -> None:
        super().__init__(f"stop with exit code {exit_code}")
        self.exit_code = exit_code


@dataclass(frozen=True)
class CommandLineArguments:
    run_name_or_label: str
    page_path: Path | None  # --out; None means the default path under reviews/


def connect_to_langfuse() -> ReviewPageConnections:
    """Read the settings and build the Langfuse client. Makes no network call."""
    settings = load_settings_from_env()
    langfuse_client = Langfuse(
        public_key=settings.langfuse_public_key,
        secret_key=settings.langfuse_secret_key,
        base_url=settings.langfuse_base_url,
        # The page only reads, so nothing is traced.
        tracing_enabled=False,
        timeout=LANGFUSE_TIMEOUT_SECONDS,
    )
    return ReviewPageConnections(
        langfuse_client=langfuse_client, langfuse_base_url=settings.langfuse_base_url
    )


def main(
    argv: Sequence[str] | None = None,
    *,
    connect: Callable[[], ReviewPageConnections] = connect_to_langfuse,
) -> int:
    """Run the command and return its exit code (see the module docstring)."""
    try:
        command_line_arguments = parse_command_line(argv)
    except ArgumentsStopTheCommandError as arguments_stop:
        return arguments_stop.exit_code
    try:
        connections = connect()
        project_id = read_project_id(connections.langfuse_client)
        run, reviewed_briefs = read_run_and_briefs(
            connections.langfuse_client, command_line_arguments.run_name_or_label
        )
    except (ConfigError, CouldNotStartError, ScriptwriterRunNotFoundError) as known_error:
        # These messages are ours and hold no key or response body.
        print(f"Couldn't start: {known_error}")
        return 2
    except Exception as error:
        print(f"Couldn't start: {describe_unexpected_error(error)}")
        return 2
    page_path = command_line_arguments.page_path or default_page_path(run)
    langfuse_trace_url_for = make_langfuse_trace_url_builder(connections, project_id)
    write_review_page(page_path, run, reviewed_briefs, langfuse_trace_url_for)
    print_what_was_written(page_path, run, reviewed_briefs)
    return 0


def describe_unexpected_error(error: Exception) -> str:
    """Name an unexpected error by its type only: its message could hold a response body."""
    return f"Langfuse or unexpected error ({type(error).__name__})"


# --- the arguments --------------------------------------------------------------------------------


def parse_command_line(argv: Sequence[str] | None) -> CommandLineArguments:
    """Read the run name or label and --out. Raises ``ArgumentsStopTheCommandError`` after
    --help or for bad arguments."""
    parser = argparse.ArgumentParser(description="Build the review page of a scriptwriter run.")
    parser.add_argument("run_name_or_label", help="the full run name, or its label")
    parser.add_argument("--out", help="where to write the page (default: under reviews/)")
    try:
        parsed_arguments = parser.parse_args(argv)
    except SystemExit as argparse_stop:
        # argparse ends the program itself (0 after printing --help, 2 for a bad argument).
        # Catching it lets main return its own exit code instead, and lets tests call main.
        if argparse_stop.code == 0:
            raise ArgumentsStopTheCommandError(0) from None
        raise ArgumentsStopTheCommandError(1) from None
    run_name_or_label: str = parsed_arguments.run_name_or_label
    out_argument: str | None = parsed_arguments.out
    if not run_name_or_label.strip():
        print("the run name or label must not be blank")
        raise ArgumentsStopTheCommandError(1)
    page_path: Path | None = None
    if out_argument is not None:
        page_path = Path(out_argument)
    return CommandLineArguments(run_name_or_label=run_name_or_label.strip(), page_path=page_path)


# --- reading from Langfuse ------------------------------------------------------------------------


def read_project_id(langfuse_client: ReviewPageLangfuseClientWithProjects) -> str:
    """The ID of the project the Langfuse keys belong to, which every trace link needs."""
    projects = langfuse_client.api.projects.get().data
    if not projects:
        raise CouldNotStartError("the Langfuse keys belong to no project")
    return projects[0].id


def read_run_and_briefs(
    langfuse_client: ReviewPageLangfuseClientWithProjects, run_name_or_label: str
) -> tuple[ScriptwriterRun, list[ReviewedBrief]]:
    """Find the run, then read every brief of it."""
    run = find_scriptwriter_run(langfuse_client, run_name_or_label)
    return run, read_reviewed_briefs(langfuse_client, run)


def make_langfuse_trace_url_builder(
    connections: ReviewPageConnections, project_id: str
) -> LangfuseTraceUrlBuilder:
    """A function that gives a trace's Langfuse page:
    ``{base URL}/project/{project ID}/traces/{trace ID}``."""
    base_url = connections.langfuse_base_url.rstrip("/")

    def langfuse_trace_url_for(trace_id: str) -> str:
        return f"{base_url}/project/{project_id}/traces/{trace_id}"

    return langfuse_trace_url_for


# --- writing the page -----------------------------------------------------------------------------


def default_page_path(run: ScriptwriterRun) -> Path:
    """``reviews/<run start date>-<run label>.html``, e.g. reviews/2026-11-30-baseline.html.

    The date is the UTC date, the same day as the timestamp Langfuse puts in the run's name.
    """
    run_date = run.details.started_at.astimezone(UTC).date().isoformat()
    return REVIEWS_FOLDER / f"{run_date}-{safe_file_name(run.details.run_name)}.html"


def safe_file_name(run_name: str) -> str:
    """The run's label without Langfuse's timestamp, with every unsafe character run replaced
    by one hyphen: "my run: v2 - 2026-11-30T14:51:10Z" becomes "my-run-v2"."""
    label = remove_langfuse_timestamp(run_name)
    file_name = UNSAFE_FILE_NAME_CHARACTERS.sub("-", label)
    file_name = REPEATED_HYPHENS.sub("-", file_name).strip("-.")
    return file_name or FALLBACK_FILE_NAME


def write_review_page(
    page_path: Path,
    run: ScriptwriterRun,
    reviewed_briefs: list[ReviewedBrief],
    langfuse_trace_url_for: LangfuseTraceUrlBuilder,
) -> None:
    """Arrange the briefs, write the HTML, and save it (making its folder when needed)."""
    page_html = render_review_page(
        run.details,
        lay_out_reviewed_briefs(reviewed_briefs),
        add_up_run_totals(reviewed_briefs),
        langfuse_trace_url_for,
    )
    page_path.parent.mkdir(parents=True, exist_ok=True)
    # UTF-8 written out, because the page has emoji and dashes in it.
    page_path.write_text(page_html, encoding="utf-8")


def print_what_was_written(
    page_path: Path, run: ScriptwriterRun, reviewed_briefs: list[ReviewedBrief]
) -> None:
    """Print where the page is, which run it shows, and how many of the dataset's briefs."""
    found_brief_count = len(reviewed_briefs)
    dataset_brief_count = len(run.dataset_item_ids_in_order)
    print(f"Wrote {page_path}")
    print(f"Run: {run.details.run_name}")
    print(f"Found {found_brief_count} of {dataset_brief_count} briefs")
    if found_brief_count < dataset_brief_count:
        print(
            "Warning: fewer briefs than the dataset has. If the run has just finished, Langfuse "
            "may still be taking it in: build the page again in a minute. A run made with "
            "--limit only has the briefs it was given."
        )


if __name__ == "__main__":
    sys.exit(main())
