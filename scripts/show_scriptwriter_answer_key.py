"""Print the scriptwriter answer key's totals: pass and fail per rubric, split by grader.

    uv run --env-file .env python -m scripts.show_scriptwriter_answer_key

Read-only. For each of the four ``human-*`` score names it reads every score in Langfuse (on any
trace) and counts the passes and fails. Each grade is put under its grader (gemini, owner or
unknown), read the way ``agents.scriptwriter.answer_key`` reads every grade.

If one trace has more than one score of the same name, only the latest counts, and a warning
names the trace. Then, for each rubric, it says whether it has at least SCRIPT_JUDGE_MIN_FAILS
fails, the fewest a judge's test set needs (ADR 0027).

Exit codes: 0 done, 1 bad arguments, 2 couldn't read (settings or Langfuse).
"""

import argparse
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Protocol

from langfuse import Langfuse

from agents.scriptwriter.answer_key import (
    ANSWER_KEY_SCORE_NAMES,
    FAIL_GRADE,
    GRADER_ORDER,
    PASS_GRADE,
    AnswerKeyScore,
    AnswerKeyScoresApi,
    find_grader,
    keep_latest_score_per_trace,
    read_every_score,
)
from core.config import (
    SCRIPT_JUDGE_MIN_FAILS,
    ConfigError,
    load_settings_from_env,
    require_langfuse_keys,
)

LANGFUSE_TIMEOUT_SECONDS = 30


# --- the parts of the Langfuse client this command uses -------------------------------------------


class ApiWithScores(Protocol):
    @property
    def scores(self) -> AnswerKeyScoresApi: ...


class AnswerKeyLangfuseClient(Protocol):
    """The part of the ``Langfuse`` client used here (tests pass a fake)."""

    @property
    def api(self) -> ApiWithScores: ...


class ArgumentsStopTheCommandError(Exception):
    """--help was printed, or the arguments were bad: the command ends with ``exit_code``."""

    def __init__(self, exit_code: int) -> None:
        super().__init__(exit_code)
        self.exit_code = exit_code


@dataclass
class PassAndFailCounts:
    pass_count: int = 0
    fail_count: int = 0


@dataclass
class RubricTotals:
    score_name: str
    counts_by_grader: dict[str, PassAndFailCounts] = field(default_factory=dict)

    @property
    def pass_count(self) -> int:
        return sum(counts.pass_count for counts in self.counts_by_grader.values())

    @property
    def fail_count(self) -> int:
        return sum(counts.fail_count for counts in self.counts_by_grader.values())


def connect_to_langfuse() -> AnswerKeyLangfuseClient:
    """Read the settings and build the Langfuse client. Makes no network call."""
    keys = require_langfuse_keys(load_settings_from_env())
    return Langfuse(
        public_key=keys.public_key,
        secret_key=keys.secret_key,
        base_url=keys.base_url,
        # Scores are read through the API, which works without tracing.
        tracing_enabled=False,
        timeout=LANGFUSE_TIMEOUT_SECONDS,
    )


def main(
    argv: Sequence[str] | None = None,
    *,
    connect: Callable[[], AnswerKeyLangfuseClient] = connect_to_langfuse,
) -> int:
    """Run the command and return its exit code (see the module docstring)."""
    try:
        parse_command_line(argv)
    except ArgumentsStopTheCommandError as arguments_stop:
        return arguments_stop.exit_code
    try:
        langfuse_client = connect()
        every_rubric_totals = [
            count_rubric(score_name, read_every_score(langfuse_client.api.scores, score_name))
            for score_name in ANSWER_KEY_SCORE_NAMES
        ]
    except ConfigError as config_error:
        # Our own message: it names the variable, never its value.
        print(f"Couldn't read the answer key: {config_error}")
        return 2
    except Exception as error:
        error_name = type(error).__name__
        print(f"Couldn't read the answer key: Langfuse or unexpected error ({error_name})")
        return 2
    print_totals_table(every_rubric_totals)
    print_whether_each_rubric_has_enough_fails(every_rubric_totals)
    return 0


def parse_command_line(argv: Sequence[str] | None) -> None:
    """No options besides --help. Raises ``ArgumentsStopTheCommandError`` after --help or for bad
    arguments."""
    parser = argparse.ArgumentParser(
        description="Print the scriptwriter answer key's pass and fail totals (read-only)."
    )
    try:
        parser.parse_args(argv)
    except SystemExit as argparse_stop:
        # argparse ends the program itself (0 after --help, 2 for a bad argument); catching it
        # lets main return its own exit code, and lets tests call main.
        if argparse_stop.code == 0:
            raise ArgumentsStopTheCommandError(0) from None
        raise ArgumentsStopTheCommandError(1) from None


# --- counting -------------------------------------------------------------------------------------


def count_rubric(score_name: str, every_score: list[AnswerKeyScore]) -> RubricTotals:
    """Pass and fail per grader, counting one score per trace (the latest)."""
    rubric_totals = RubricTotals(score_name=score_name)
    for score in keep_latest_score_per_trace(score_name, every_score):
        grade = score.grade
        if grade not in (PASS_GRADE, FAIL_GRADE):
            print(
                f"Warning: {score_name} on trace {score.trace_id} has the value {score.value!r}, "
                "not pass or fail; it is not counted"
            )
            continue
        grader = find_grader(score)
        counts = rubric_totals.counts_by_grader.setdefault(grader, PassAndFailCounts())
        if grade == PASS_GRADE:
            counts.pass_count += 1
        else:
            counts.fail_count += 1
    return rubric_totals


# --- what is printed ------------------------------------------------------------------------------


def print_totals_table(every_rubric_totals: list[RubricTotals]) -> None:
    """rubric | pass | fail | by grader."""
    name_width = max(len(score_name) for score_name in ANSWER_KEY_SCORE_NAMES)
    print(f"{'rubric'.ljust(name_width)} | pass | fail | by grader")
    for rubric_totals in every_rubric_totals:
        print(
            f"{rubric_totals.score_name.ljust(name_width)} | {rubric_totals.pass_count:>4} | "
            f"{rubric_totals.fail_count:>4} | {describe_counts_by_grader(rubric_totals)}"
        )


def describe_counts_by_grader(rubric_totals: RubricTotals) -> str:
    """For example "gemini: 9 pass, 2 fail; owner: 1 pass, 0 fail", or "none"."""
    descriptions = [
        f"{grader}: {counts.pass_count} pass, {counts.fail_count} fail"
        for grader in GRADER_ORDER
        if (counts := rubric_totals.counts_by_grader.get(grader)) is not None
    ]
    return "; ".join(descriptions) if descriptions else "none"


def print_whether_each_rubric_has_enough_fails(every_rubric_totals: list[RubricTotals]) -> None:
    print()
    for rubric_totals in every_rubric_totals:
        fails_out_of_minimum = f"{rubric_totals.fail_count} of {SCRIPT_JUDGE_MIN_FAILS}"
        if rubric_totals.fail_count >= SCRIPT_JUDGE_MIN_FAILS:
            verdict = f"enough fails to test a judge ({fails_out_of_minimum})"
        else:
            verdict = f"needs more fails ({fails_out_of_minimum})"
        print(f"{rubric_totals.score_name}: {verdict}")


if __name__ == "__main__":
    sys.exit(main())
