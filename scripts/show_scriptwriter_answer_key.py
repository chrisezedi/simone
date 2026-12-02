"""Print the scriptwriter answer key's totals: pass and fail per rubric, split by grader.

    uv run --env-file .env python -m scripts.show_scriptwriter_answer_key

Read-only. For each of the four ``human-*`` score names it reads every score in Langfuse (on any
trace) and counts the passes and fails. Each grade is put under its grader:

- ``graded_by`` in the score's metadata, where present. Gemini's grades say "gemini"; the first
  answer key says "another model, adopted by the owner as the answer key", which was also Gemini,
  so both count as "gemini".
- a score made in an annotation queue (source ANNOTATION) counts as "owner".
- anything else counts as "unknown".

If one trace has more than one score of the same name, only the latest counts, and a warning
names the trace. Then, for each rubric, it says whether it has at least SCRIPT_JUDGE_MIN_FAILS
fails, the fewest a judge's test set needs (ADR 0027).

Exit codes: 0 done, 1 bad arguments, 2 couldn't read (settings or Langfuse).
"""

import argparse
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Protocol

from langfuse import Langfuse
from langfuse.api import GetScoresV3Response
from pydantic import BaseModel, ConfigDict, Field, JsonValue

from simone.config import SCRIPT_JUDGE_MIN_FAILS, ConfigError, load_settings_from_env

ANSWER_KEY_SCORE_NAMES = (
    "human-easy-to-understand",
    "human-hook-grabs-attention",
    "human-ending-pays-off-hook",
    "human-script-grounding",
)
# "details" brings back comment and metadata (empty without it); "subject" brings back the trace.
SCORE_FIELD_GROUPS = "details,subject"
SCORES_PAGE_SIZE = 100
LANGFUSE_TIMEOUT_SECONDS = 30

GEMINI_GRADER = "gemini"
OWNER_GRADER = "owner"
UNKNOWN_GRADER = "unknown"
GRADER_ORDER = (GEMINI_GRADER, OWNER_GRADER, UNKNOWN_GRADER)
ANNOTATION_QUEUE_SOURCE = "ANNOTATION"
PASS_GRADE = "pass"
FAIL_GRADE = "fail"


# --- the parts of the Langfuse client this command uses -------------------------------------------


class ScoresApi(Protocol):
    def get_many(
        self,
        *,
        limit: int | None = None,
        cursor: str | None = None,
        fields: str | None = None,
        name: str | None = None,
    ) -> GetScoresV3Response: ...


class ApiWithScores(Protocol):
    @property
    def scores(self) -> ScoresApi: ...


class AnswerKeyLangfuseClient(Protocol):
    """The part of the ``Langfuse`` client used here (tests pass a fake)."""

    @property
    def api(self) -> ApiWithScores: ...


class ArgumentsStopTheCommandError(Exception):
    """--help was printed, or the arguments were bad: the command ends with ``exit_code``."""

    def __init__(self, exit_code: int) -> None:
        super().__init__(exit_code)
        self.exit_code = exit_code


# --- one score, as this command reads it ----------------------------------------------------------


class ScoreSubject(BaseModel):
    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    kind: str
    id: str
    trace_id: str | None = Field(default=None, alias="traceId")


class AnswerKeyScore(BaseModel):
    """The fields of a Langfuse score this command needs."""

    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    id: str
    name: str
    value: str | bool | float
    source: str
    timestamp: datetime
    metadata: dict[str, JsonValue] | None = None
    subject: ScoreSubject | None = None

    @property
    def trace_id(self) -> str:
        """The trace the score is on; a score with no trace stands alone under its own ID."""
        if self.subject is None:
            return self.id
        if self.subject.kind == "trace":
            return self.subject.id
        return self.subject.trace_id or self.id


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
    settings = load_settings_from_env()
    return Langfuse(
        public_key=settings.langfuse_public_key,
        secret_key=settings.langfuse_secret_key,
        base_url=settings.langfuse_base_url,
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
            count_rubric(score_name, read_every_score(langfuse_client, score_name))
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


# --- reading --------------------------------------------------------------------------------------


def read_every_score(
    langfuse_client: AnswerKeyLangfuseClient, score_name: str
) -> list[AnswerKeyScore]:
    """Every score with this name, page by page."""
    every_score: list[AnswerKeyScore] = []
    cursor: str | None = None
    while True:
        scores_page = langfuse_client.api.scores.get_many(
            name=score_name, fields=SCORE_FIELD_GROUPS, limit=SCORES_PAGE_SIZE, cursor=cursor
        )
        every_score += [
            AnswerKeyScore.model_validate_json(langfuse_score.json())
            for langfuse_score in scores_page.data
        ]
        cursor = scores_page.meta.cursor
        if not cursor or not scores_page.data:
            return every_score


# --- counting -------------------------------------------------------------------------------------


def count_rubric(score_name: str, every_score: list[AnswerKeyScore]) -> RubricTotals:
    """Pass and fail per grader, counting one score per trace (the latest)."""
    rubric_totals = RubricTotals(score_name=score_name)
    for score in keep_latest_score_per_trace(score_name, every_score):
        grade = str(score.value).strip().lower()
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


def keep_latest_score_per_trace(
    score_name: str, every_score: list[AnswerKeyScore]
) -> list[AnswerKeyScore]:
    """One score per trace: the latest. Warns once for each trace that has more than one."""
    scores_by_trace_id: dict[str, list[AnswerKeyScore]] = {}
    for score in every_score:
        scores_by_trace_id.setdefault(score.trace_id, []).append(score)
    latest_scores: list[AnswerKeyScore] = []
    for trace_id, trace_scores in scores_by_trace_id.items():
        if len(trace_scores) > 1:
            print(
                f"Warning: trace {trace_id} has {len(trace_scores)} {score_name} scores; "
                "only the latest is counted"
            )
        latest_scores.append(max(trace_scores, key=lambda score: score.timestamp))
    return latest_scores


def find_grader(score: AnswerKeyScore) -> str:
    """The grader: gemini, owner or unknown (see the module docstring)."""
    graded_by = (score.metadata or {}).get("graded_by")
    if isinstance(graded_by, str):
        graded_by_lowercase = graded_by.lower()
        if GEMINI_GRADER in graded_by_lowercase or "another model" in graded_by_lowercase:
            return GEMINI_GRADER
        if OWNER_GRADER in graded_by_lowercase:
            return OWNER_GRADER
    if score.source.upper() == ANNOTATION_QUEUE_SOURCE:
        return OWNER_GRADER
    return UNKNOWN_GRADER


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
