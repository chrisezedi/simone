"""Correct one answer-key grade in Langfuse, after a judge test showed the grade was wrong.

    uv run --env-file .env python -m scripts.correct_scriptwriter_grade \\
        --judge hook_grabs_attention --trace TRACE_ID --grade fail \\
        --reason "The first frame opens on a date, not a question." \\
        --after-test "TEST RUN NAME"
    (add --apply to write)

    --judge NAME        the judge whose answer-key score is corrected (one of the four)
    --trace ID          the trace the score is on
    --grade GRADE       the new grade: pass or fail
    --reason TEXT       the new reason (needed on a fail; on a pass it may be left out)
    --after-test NAME   the judge test run that showed the grade was wrong
    --apply             write the corrected score

It reads the judge's answer-key score on the trace (the latest, with a warning, if the trace
has more than one) and prints it as it is now (grade, reason, grader, score ID, timestamp) and
as it will be (grade, reason, metadata). The dry run writes nothing.

It refuses, writing nothing, when the trace has no such score, when the score's ID or timestamp
can't be read, or when the new grade and reason are the same as the current ones.

With --apply the score is sent again in full under its own ID, so Langfuse replaces it rather
than adding a second one (Langfuse allows only 50 score deletions a day). Kept: the score ID,
name, timestamp, trace ID, config ID, and the CATEGORICAL data type. Changed: the value is the
new grade, the comment is the new reason (an empty reason is sent as an empty comment, so an
old reason never stays behind), and the metadata is everything the score already had plus
``graded_by: owner``, ``first_graded_by``, ``first_grade``, ``first_reason`` (the grade before
this correction) and ``corrected_after`` (the test run). A score corrected before keeps its
``first_*`` values, so the original grade is never lost. Tracing must be on for
``create_score`` to send anything, so this connects with ``langfuse_from_env``
(``scripts.load_topics``).

Then it flushes and reads the trace's scores back (Langfuse saves them a little later, so it
waits up to about 30 seconds). It succeeds when the trace has the same scores as before and the
corrected one shows the new grade. If a score with a new ID appears, the replacement didn't
take: every score ID is named, with the new one to delete (one deletion).

Exit codes: 0 done (dry run or written and read back), 1 bad arguments, 2 refused or couldn't
start (settings, Langfuse, no such score, same grade and reason), 3 written (or writing stopped
partway) but the read back didn't confirm it: check Langfuse.
"""

import argparse
import json
import sys
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Literal, Protocol

from pydantic import JsonValue, ValidationError

from agents.scriptwriter.answer_key import (
    FAIL_GRADE,
    OWNER_GRADER,
    PASS_GRADE,
    AnswerKeyScore,
    AnswerKeyScoresApi,
    NoAnswerKeyScoreError,
    find_answer_key_score_name,
    find_grader,
    find_latest_answer_key_score_on_trace,
    read_every_score,
)
from agents.scriptwriter.script_judges import ALL_SCRIPT_JUDGE_NAMES, ScriptJudgeName
from core.config import ConfigError
from scripts.load_topics import langfuse_from_env

SCORE_DATA_TYPE: Literal["CATEGORICAL"] = "CATEGORICAL"
# Langfuse saves a score a little after it is sent: read back every 5 seconds, 6 times at most.
READ_BACK_WAIT_SECONDS = 5.0
READ_BACK_ATTEMPTS = 6
FIRST_GRADE_METADATA_KEYS = ("first_graded_by", "first_grade", "first_reason")


# --- the parts of the Langfuse client this command uses -------------------------------------------


class ApiWithAnswerKeyScores(Protocol):
    @property
    def scores(self) -> AnswerKeyScoresApi: ...


class CorrectGradeLangfuseClient(Protocol):
    """The part of the ``Langfuse`` client used here (tests pass a fake)."""

    @property
    def api(self) -> ApiWithAnswerKeyScores: ...

    def create_score(
        self,
        *,
        name: str,
        value: str,
        trace_id: str,
        score_id: str,
        data_type: Literal["CATEGORICAL"],
        comment: str,
        config_id: str | None,
        metadata: dict[str, JsonValue],
        timestamp: datetime,
        environment: str | None,
    ) -> None: ...

    def flush(self) -> None: ...


class ArgumentsStopTheCommandError(Exception):
    """--help was printed, or the arguments were bad: the command ends with ``exit_code``."""

    def __init__(self, exit_code: int) -> None:
        super().__init__(exit_code)
        self.exit_code = exit_code


@dataclass(frozen=True)
class CommandLineArguments:
    judge_name: ScriptJudgeName
    trace_id: str
    new_grade: Literal["pass", "fail"]
    new_reason: str
    after_test_run: str
    should_write: bool  # --apply


@dataclass(frozen=True)
class CorrectedScore:
    """The score as it will be sent: the kept fields of the current score plus the changes."""

    score_id: str
    name: str
    trace_id: str
    timestamp: datetime
    config_id: str | None
    # The score's Langfuse environment (e.g. "sdk-experiment"): left out, the SDK would use the
    # client's own environment and move the score.
    environment: str | None
    new_grade: str
    new_reason: str
    new_metadata: dict[str, JsonValue]


# --- the command ----------------------------------------------------------------------------------


def connect_to_langfuse() -> CorrectGradeLangfuseClient:
    """The Langfuse client with tracing on: ``create_score`` sends nothing with tracing off."""
    return langfuse_from_env()


def main(
    argv: Sequence[str] | None = None,
    *,
    connect: Callable[[], CorrectGradeLangfuseClient] = connect_to_langfuse,
    wait: Callable[[float], None] = time.sleep,
) -> int:
    """Run the command and return its exit code (see the module docstring)."""
    try:
        command_line_arguments = parse_command_line(argv)
    except ArgumentsStopTheCommandError as arguments_stop:
        return arguments_stop.exit_code
    score_name = find_answer_key_score_name(command_line_arguments.judge_name)
    try:
        langfuse_client = connect()
        current_score = find_latest_answer_key_score_on_trace(
            langfuse_client.api.scores,
            command_line_arguments.judge_name,
            command_line_arguments.trace_id,
        )
        score_ids_before_writing = read_score_ids_on_trace(
            langfuse_client, score_name, command_line_arguments.trace_id
        )
    except (ConfigError, NoAnswerKeyScoreError) as known_error:
        # These messages are ours and hold no key or response body.
        print(f"Nothing was written: {known_error}")
        return 2
    except ValidationError:
        print(f"Nothing was written: the {score_name} score's ID or timestamp can't be read")
        return 2
    except Exception as error:
        print(f"Couldn't start: Langfuse or unexpected error ({type(error).__name__})")
        return 2
    if not current_score.id.strip():
        print(f"Nothing was written: the {score_name} score's ID or timestamp can't be read")
        return 2
    current_reason = current_score.comment or ""
    if (
        current_score.grade == command_line_arguments.new_grade
        and current_reason == command_line_arguments.new_reason
    ):
        print(f"Nothing was written: the score is already {current_score.grade} with this reason")
        return 2
    corrected_score = make_corrected_score(current_score, command_line_arguments)
    print_score_now(current_score)
    print_score_as_it_will_be(corrected_score)
    if not command_line_arguments.should_write:
        print("Dry run: nothing was written. Run again with --apply to correct the grade.")
        return 0
    try:
        write_corrected_score(langfuse_client, corrected_score)
    except Exception as error:
        print(
            f"Couldn't finish writing: Langfuse or unexpected error ({type(error).__name__}). "
            "The score may have been saved: check Langfuse before running it again."
        )
        return 3
    try:
        return read_back_until_the_correction_shows(
            langfuse_client, corrected_score, score_ids_before_writing, wait
        )
    except Exception as error:
        print(
            f"Couldn't read the score back: Langfuse or unexpected error "
            f"({type(error).__name__}). It was sent: check Langfuse."
        )
        return 3


def parse_command_line(argv: Sequence[str] | None) -> CommandLineArguments:
    """Raises ``ArgumentsStopTheCommandError`` after --help or for bad arguments."""
    parser = argparse.ArgumentParser(
        description="Correct one scriptwriter answer-key grade (dry run unless --apply)."
    )
    parser.add_argument(
        "--judge", required=True, choices=ALL_SCRIPT_JUDGE_NAMES, help="the judge's name"
    )
    parser.add_argument("--trace", required=True, help="the trace the score is on")
    parser.add_argument(
        "--grade", required=True, choices=(PASS_GRADE, FAIL_GRADE), help="the new grade"
    )
    parser.add_argument("--reason", default="", help="the new reason (needed on a fail)")
    parser.add_argument(
        "--after-test", required=True, help="the judge test run that showed the grade was wrong"
    )
    parser.add_argument("--apply", action="store_true", help="write the corrected score")
    try:
        parsed_arguments = parser.parse_args(argv)
    except SystemExit as argparse_stop:
        # argparse ends the program itself (0 after --help, 2 for a bad argument); catching it
        # lets main return its own exit code, and lets tests call main.
        if argparse_stop.code == 0:
            raise ArgumentsStopTheCommandError(0) from None
        raise ArgumentsStopTheCommandError(1) from None
    judge_name_text: str = parsed_arguments.judge
    trace_id: str = parsed_arguments.trace
    grade_text: str = parsed_arguments.grade
    reason: str = parsed_arguments.reason
    after_test_run: str = parsed_arguments.after_test
    should_write: bool = parsed_arguments.apply
    new_grade: Literal["pass", "fail"] = "pass" if grade_text == PASS_GRADE else "fail"
    if new_grade == FAIL_GRADE and not reason.strip():
        print("--reason is missing: a fail needs a reason")
        raise ArgumentsStopTheCommandError(1)
    if not trace_id.strip():
        print("--trace can't be empty")
        raise ArgumentsStopTheCommandError(1)
    if not after_test_run.strip():
        print("--after-test can't be empty")
        raise ArgumentsStopTheCommandError(1)
    return CommandLineArguments(
        judge_name=find_judge_name(judge_name_text),
        trace_id=trace_id.strip(),
        new_grade=new_grade,
        new_reason=reason.strip(),
        after_test_run=after_test_run.strip(),
        should_write=should_write,
    )


def find_judge_name(judge_name_text: str) -> ScriptJudgeName:
    """The judge name as its own type (argparse has already checked it is one of the four)."""
    for judge_name in ALL_SCRIPT_JUDGE_NAMES:
        if judge_name == judge_name_text:
            return judge_name
    raise ArgumentsStopTheCommandError(1)


# --- the corrected score --------------------------------------------------------------------------


def make_corrected_score(
    current_score: AnswerKeyScore, command_line_arguments: CommandLineArguments
) -> CorrectedScore:
    return CorrectedScore(
        score_id=current_score.id,
        name=current_score.name,
        trace_id=current_score.trace_id,
        timestamp=current_score.timestamp,
        config_id=current_score.config_id,
        environment=current_score.environment,
        new_grade=command_line_arguments.new_grade,
        new_reason=command_line_arguments.new_reason,
        new_metadata=make_corrected_metadata(current_score, command_line_arguments.after_test_run),
    )


def make_corrected_metadata(
    current_score: AnswerKeyScore, after_test_run: str
) -> dict[str, JsonValue]:
    """Everything the score already had, plus who corrected it, after which test, and the
    grade before. An earlier correction's ``first_*`` values are kept, never overwritten."""
    first_grade_record: dict[str, JsonValue] = {
        "first_graded_by": find_grader(current_score),
        "first_grade": current_score.grade,
        "first_reason": current_score.comment or "",
    }
    corrected_metadata: dict[str, JsonValue] = dict(current_score.metadata or {})
    corrected_metadata["graded_by"] = OWNER_GRADER
    for metadata_key in FIRST_GRADE_METADATA_KEYS:
        if metadata_key not in corrected_metadata:
            corrected_metadata[metadata_key] = first_grade_record[metadata_key]
    corrected_metadata["corrected_after"] = after_test_run
    return corrected_metadata


# --- what is printed ------------------------------------------------------------------------------


def print_score_now(current_score: AnswerKeyScore) -> None:
    print(f"{current_score.name} on trace {current_score.trace_id}, now:")
    print(f"  grade:      {current_score.grade}")
    print(f"  reason:     {current_score.comment or '(none)'}")
    print(f"  graded by:  {find_grader(current_score)}")
    print(f"  score ID:   {current_score.id}")
    print(f"  timestamp:  {current_score.timestamp.isoformat()}")


def print_score_as_it_will_be(corrected_score: CorrectedScore) -> None:
    print("As it will be:")
    print(f"  grade:      {corrected_score.new_grade}")
    print(f"  reason:     {corrected_score.new_reason or '(none)'}")
    print(f"  metadata:   {json.dumps(corrected_score.new_metadata, ensure_ascii=False)}")


# --- writing and reading back ---------------------------------------------------------------------


def write_corrected_score(
    langfuse_client: CorrectGradeLangfuseClient, corrected_score: CorrectedScore
) -> None:
    langfuse_client.create_score(
        name=corrected_score.name,
        value=corrected_score.new_grade,
        trace_id=corrected_score.trace_id,
        score_id=corrected_score.score_id,
        data_type=SCORE_DATA_TYPE,
        comment=corrected_score.new_reason,
        config_id=corrected_score.config_id,
        metadata=corrected_score.new_metadata,
        timestamp=corrected_score.timestamp,
        environment=corrected_score.environment,
    )
    langfuse_client.flush()
    print("Sent the corrected score; reading it back")


def read_score_ids_on_trace(
    langfuse_client: CorrectGradeLangfuseClient, score_name: str, trace_id: str
) -> list[str]:
    """One ID per score, so two scores under the same ID show up as two entries."""
    return [
        score.id
        for score in read_every_score(langfuse_client.api.scores, score_name, trace_id=trace_id)
    ]


def read_back_until_the_correction_shows(
    langfuse_client: CorrectGradeLangfuseClient,
    corrected_score: CorrectedScore,
    score_ids_before_writing: list[str],
    wait: Callable[[float], None],
) -> int:
    """0 when the trace has the same scores as before and the corrected one shows the new
    grade; 3 when an extra score appears (the replacement didn't take: under a new ID, or
    beside the old one under the same ID) or the new grade never shows."""
    for _ in range(READ_BACK_ATTEMPTS):
        wait(READ_BACK_WAIT_SECONDS)
        trace_scores = read_every_score(
            langfuse_client.api.scores, corrected_score.name, trace_id=corrected_score.trace_id
        )
        trace_score_ids = [score.id for score in trace_scores]
        new_score_ids = set(trace_score_ids) - set(score_ids_before_writing)
        if new_score_ids or len(trace_score_ids) > len(score_ids_before_writing):
            print_replacement_did_not_take(corrected_score, trace_score_ids, new_score_ids)
            return 3
        has_new_grade = any(
            score.id == corrected_score.score_id and score.grade == corrected_score.new_grade
            for score in trace_scores
        )
        if has_new_grade and sorted(trace_score_ids) == sorted(score_ids_before_writing):
            print(
                f"Corrected: {corrected_score.name} on trace {corrected_score.trace_id} is now "
                f"{corrected_score.new_grade} (score {corrected_score.score_id})"
            )
            return 0
    waited_seconds = round(READ_BACK_WAIT_SECONDS * READ_BACK_ATTEMPTS)
    print(
        f"The new grade didn't show after {waited_seconds} seconds. It may still arrive: "
        "check Langfuse before running it again."
    )
    return 3


def print_replacement_did_not_take(
    corrected_score: CorrectedScore, trace_score_ids: list[str], new_score_ids: set[str]
) -> None:
    print(
        f"The replacement didn't take: trace {corrected_score.trace_id} now has "
        f"{len(trace_score_ids)} {corrected_score.name} scores:"
    )
    for score_id in sorted(trace_score_ids):
        marker = "  (new: delete this one)" if score_id in new_score_ids else ""
        print(f"  {score_id}{marker}")
    if not new_score_ids:
        print("The extra score has the same ID: find it in Langfuse by its timestamp.")
    print("Delete the new score in Langfuse (one deletion) to get back to one score.")


if __name__ == "__main__":
    sys.exit(main())
