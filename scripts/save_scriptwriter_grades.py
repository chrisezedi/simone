"""Save pasted grades (Gemini's JSON answer) as scores on a scriptwriter run's traces.

    uv run --env-file .env python -m scripts.save_scriptwriter_grades \\
        --run NAME --score human-ending-pays-off-hook --graded-by gemini --file answer.json
    (add --apply to write)

    --run NAME        the run's full name, or its label (the newest run with that label wins)
    --score NAME      the score to save: one of the four human-* answer key scores
    --graded-by NAME  who graded, saved in each score's metadata as graded_by
    --file PATH       the answer: a JSON list of
                      {"script": 1, "topic": "...", "grade": "pass" | "fail",
                       "ending_starts_at": "...", "reason": "..."}
    --apply           write the scores

Scripts are numbered the way the review page and the grading page number them
(``scriptwriter.run_scripts``), so "script 3" is the same script everywhere.

Before anything is written, every entry is checked: the script exists and can be graded, its
topic matches that script's topic (ignoring case, spacing and HTML escapes, so a shifted list is
caught), the grade is pass or fail, a fail has a reason, the ending score has
``ending_starts_at``, and every gradable script is graded exactly once. A script whose trace
already has a score with this name (from anyone, the annotation queue included) is refused, so
nothing ever needs deleting (Langfuse allows 50 score deletions a day). If anything is wrong,
every problem is listed and nothing is written. The dry run does all these checks too.

With --apply each grade becomes a CATEGORICAL score on the script's trace, under a fixed ID
("<trace ID>-<score name>"), with the reason as its comment (for the ending, followed by
``Ending starts at: "<words>"``) and ``{"graded_by": ...}`` as its metadata. Then it flushes, and
reads the scores back (Langfuse saves them a little later, so it waits up to about 30 seconds)
to confirm each one exists. Tracing must be on for ``create_score`` to send anything, so this
connects with ``langfuse_from_env`` (``scripts.load_topics``), not with tracing off.

If some scores can't be read back, they are named. They may still arrive: check Langfuse before
running it again, because a rerun refuses every script that already has the score.

Exit codes: 0 done, 1 bad arguments, 2 the answer has problems, a script already has the score,
couldn't start (file, settings, Langfuse, no such run), couldn't write, or a score couldn't be
read back.
"""

import argparse
import html
import sys
import time
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, Protocol

from langfuse.api import GetScoresV3Response
from pydantic import BaseModel, ConfigDict, Field, JsonValue, TypeAdapter, ValidationError
from pydantic_core import ErrorDetails

from scripts.load_topics import langfuse_from_env
from scriptwriter.review_page_data import (
    LangfuseApiWithExperiments,
    ReviewPageLangfuseClient,
    ScriptwriterRunNotFoundError,
)
from scriptwriter.run_scripts import NumberedScript, read_run_scripts
from simone.config import ConfigError

ANSWER_KEY_SCORE_NAMES = (
    "human-easy-to-understand",
    "human-hook-grabs-attention",
    "human-ending-pays-off-hook",
    "human-script-grounding",
)
ENDING_SCORE_NAME = "human-ending-pays-off-hook"
SCORE_DATA_TYPE: Literal["CATEGORICAL"] = "CATEGORICAL"
# "subject" brings back the trace each score is on.
SCORE_FIELD_GROUPS = "subject"
SCORES_PAGE_SIZE = 100
# Langfuse saves a score a little after it is sent: read back every 5 seconds, 6 times at most.
READ_BACK_WAIT_SECONDS = 5.0
READ_BACK_ATTEMPTS = 6


# --- the parts of the Langfuse client this command uses -------------------------------------------


class LangfuseScoresApi(Protocol):
    """Langfuse's ``api.scores``: only ``get_many``, which lists scores a page at a time."""

    def get_many(
        self,
        *,
        limit: int | None = None,
        cursor: str | None = None,
        fields: str | None = None,
        name: str | None = None,
        trace_id: str | None = None,
    ) -> GetScoresV3Response: ...


class LangfuseApiForSavingGrades(LangfuseApiWithExperiments, Protocol):
    """The client's ``api``: ``experiments`` for the run, plus ``scores``."""

    @property
    def scores(self) -> LangfuseScoresApi: ...


class SaveGradesLangfuseClient(ReviewPageLangfuseClient, Protocol):
    """The part of the ``Langfuse`` client used here (tests pass a fake)."""

    @property
    def api(self) -> LangfuseApiForSavingGrades: ...

    def create_score(
        self,
        *,
        name: str,
        value: str,
        trace_id: str,
        score_id: str,
        data_type: Literal["CATEGORICAL"],
        comment: str | None,
        metadata: dict[str, str],
    ) -> None: ...

    def flush(self) -> None: ...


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
    score_name: str
    graded_by: str
    answer_file: Path
    should_write: bool  # --apply


# --- the pasted answer ----------------------------------------------------------------------------


class PastedGrade(BaseModel):
    """One entry of the pasted answer. Strict: "2" is not a script number, and unknown keys are
    refused, so a misspelt "reason" isn't silently dropped."""

    model_config = ConfigDict(strict=True, extra="forbid")

    script: int
    topic: str
    grade: Literal["pass", "fail"]
    ending_starts_at: str = ""
    reason: str = ""


@dataclass(frozen=True)
class GradableScript:
    """A script that can be graded: it was written, and its trace ID was saved."""

    number: int
    topic: str
    trace_id: str


@dataclass(frozen=True)
class GradeToSave:
    script: GradableScript
    grade: Literal["pass", "fail"]
    comment: str | None
    score_id: str


# --- one score, as this command reads it ----------------------------------------------------------


class ScoreSubject(BaseModel):
    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    kind: str
    id: str
    trace_id: str | None = Field(default=None, alias="traceId")


class ScoreOnTrace(BaseModel):
    """The fields of a Langfuse score this command needs."""

    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    id: str
    subject: ScoreSubject | None = None

    @property
    def trace_id(self) -> str | None:
        """The trace the score is on (an observation's score is on its trace too)."""
        if self.subject is None:
            return None
        if self.subject.kind == "trace":
            return self.subject.id
        return self.subject.trace_id


# --- the command ----------------------------------------------------------------------------------


def connect_to_langfuse() -> SaveGradesLangfuseClient:
    """The Langfuse client with tracing on: ``create_score`` sends nothing with tracing off."""
    return langfuse_from_env()


def main(
    argv: Sequence[str] | None = None,
    *,
    connect: Callable[[], SaveGradesLangfuseClient] = connect_to_langfuse,
    wait: Callable[[float], None] = time.sleep,
) -> int:
    """Run the command and return its exit code (see the module docstring)."""
    try:
        command_line_arguments = parse_command_line(argv)
    except ArgumentsStopTheCommandError as arguments_stop:
        return arguments_stop.exit_code
    try:
        pasted_entries = read_answer_file(command_line_arguments.answer_file)
    except CouldNotStartError as file_error:
        print(f"Couldn't read the answer: {file_error}")
        return 2
    try:
        langfuse_client = connect()
        run_scripts = read_run_scripts(langfuse_client, command_line_arguments.run_name_or_label)
    except (ConfigError, ScriptwriterRunNotFoundError) as known_error:
        # These messages are ours and hold no key or response body.
        print(f"Couldn't start: {known_error}")
        return 2
    except Exception as error:
        print(f"Couldn't start: Langfuse or unexpected error ({type(error).__name__})")
        return 2
    print(f"Run: {run_scripts.run.details.run_name}")
    gradable_scripts = find_gradable_scripts(run_scripts.scripts)
    print_scripts_left_out(run_scripts.scripts)
    answer_problems, grades_to_save = check_answer(
        pasted_entries, run_scripts.scripts, gradable_scripts, command_line_arguments.score_name
    )
    try:
        existing_score_problems = find_scripts_that_already_have_the_score(
            langfuse_client, command_line_arguments.score_name, gradable_scripts
        )
    except Exception as error:
        error_name = type(error).__name__
        print(f"Couldn't read the existing scores: Langfuse or unexpected error ({error_name})")
        return 2
    every_problem = answer_problems + existing_score_problems
    if every_problem:
        print(f"Nothing was written. {len(every_problem)} problem(s):")
        for problem in every_problem:
            print(f"  {problem}")
        return 2
    print_grades_to_save(grades_to_save, command_line_arguments.score_name)
    if not command_line_arguments.should_write:
        print("Dry run: nothing was written. Run again with --apply to save these grades.")
        return 0
    try:
        write_scores(langfuse_client, grades_to_save, command_line_arguments)
    except Exception as error:
        print(
            f"Couldn't finish writing: Langfuse or unexpected error ({type(error).__name__}). "
            "Some scores may have been saved: check Langfuse before running it again."
        )
        return 2
    try:
        missing_grades = read_back_until_every_score_exists(
            langfuse_client, grades_to_save, command_line_arguments.score_name, wait
        )
    except Exception as error:
        error_name = type(error).__name__
        print(f"Couldn't read the scores back: Langfuse or unexpected error ({error_name})")
        return 2
    return report_read_back(grades_to_save, missing_grades)


def parse_command_line(argv: Sequence[str] | None) -> CommandLineArguments:
    """Raises ``ArgumentsStopTheCommandError`` after --help or for bad arguments."""
    parser = argparse.ArgumentParser(
        description="Save pasted grades as scores on a scriptwriter run (dry run unless --apply)."
    )
    parser.add_argument("--run", required=True, help="the run's full name or its label")
    parser.add_argument(
        "--score", required=True, choices=ANSWER_KEY_SCORE_NAMES, help="the score to save"
    )
    parser.add_argument("--graded-by", required=True, help="who graded, e.g. gemini")
    parser.add_argument("--file", required=True, type=Path, help="the pasted JSON answer")
    parser.add_argument("--apply", action="store_true", help="write the scores")
    try:
        parsed_arguments = parser.parse_args(argv)
    except SystemExit as argparse_stop:
        # argparse ends the program itself (0 after --help, 2 for a bad argument); catching it
        # lets main return its own exit code, and lets tests call main.
        if argparse_stop.code == 0:
            raise ArgumentsStopTheCommandError(0) from None
        raise ArgumentsStopTheCommandError(1) from None
    run_name_or_label: str = parsed_arguments.run
    score_name: str = parsed_arguments.score
    graded_by: str = parsed_arguments.graded_by
    answer_file: Path = parsed_arguments.file
    should_write: bool = parsed_arguments.apply
    if not graded_by.strip():
        print("--graded-by can't be empty")
        raise ArgumentsStopTheCommandError(1)
    return CommandLineArguments(
        run_name_or_label=run_name_or_label,
        score_name=score_name,
        graded_by=graded_by.strip(),
        answer_file=answer_file,
        should_write=should_write,
    )


# --- reading and checking the answer --------------------------------------------------------------


def read_answer_file(answer_file: Path) -> list[JsonValue]:
    """The answer's entries, not yet checked. Raises ``CouldNotStartError`` for a missing file,
    invalid JSON, or JSON that isn't a list."""
    try:
        answer_text = answer_file.read_text(encoding="utf-8")
    except OSError:
        raise CouldNotStartError(f"couldn't read {answer_file}") from None
    try:
        answer: JsonValue = TypeAdapter(JsonValue).validate_json(answer_text)
    except ValidationError:
        raise CouldNotStartError(f"{answer_file} isn't valid JSON") from None
    if not isinstance(answer, list):
        raise CouldNotStartError(f"{answer_file} must hold a JSON list of grades")
    return answer


def find_gradable_scripts(numbered_scripts: Sequence[NumberedScript]) -> list[GradableScript]:
    gradable_scripts: list[GradableScript] = []
    for numbered_script in numbered_scripts:
        if numbered_script.saved_script is None or numbered_script.trace_id is None:
            continue
        gradable_scripts.append(
            GradableScript(
                number=numbered_script.number,
                topic=numbered_script.topic,
                trace_id=numbered_script.trace_id,
            )
        )
    return gradable_scripts


def check_answer(
    pasted_entries: list[JsonValue],
    numbered_scripts: Sequence[NumberedScript],
    gradable_scripts: list[GradableScript],
    score_name: str,
) -> tuple[list[str], list[GradeToSave]]:
    """Every problem with the answer, and (when there are none) the grades to save in script
    order."""
    problems: list[str] = []
    valid_grades: list[PastedGrade] = []
    script_numbers_with_an_entry: list[int] = []
    for entry_position, pasted_entry in enumerate(pasted_entries, start=1):
        script_number = read_script_number(pasted_entry)
        if script_number is not None:
            script_numbers_with_an_entry.append(script_number)
        try:
            valid_grades.append(PastedGrade.model_validate(pasted_entry))
        except ValidationError as validation_error:
            entry_label = f"entry {entry_position}"
            if script_number is not None:
                entry_label += f" (script {script_number})"
            for error_details in validation_error.errors():
                problems.append(f"{entry_label}: {describe_entry_error(error_details)}")
    numbered_scripts_by_number = {script.number: script for script in numbered_scripts}
    gradable_scripts_by_number = {script.number: script for script in gradable_scripts}
    grades_to_save: list[GradeToSave] = []
    for pasted_grade in valid_grades:
        script_number = pasted_grade.script
        if script_number not in numbered_scripts_by_number:
            problems.append(f"script {script_number}: the run has no such script")
            continue
        gradable_script = gradable_scripts_by_number.get(script_number)
        if gradable_script is None:
            problems.append(f"script {script_number}: it failed, so it can't be graded")
            continue
        entry_problems = check_grade_against_script(pasted_grade, gradable_script, score_name)
        problems += entry_problems
        if not entry_problems:
            grades_to_save.append(make_grade_to_save(pasted_grade, gradable_script, score_name))
    entry_counts_by_script_number = Counter(script_numbers_with_an_entry)
    for script_number, entry_count in sorted(entry_counts_by_script_number.items()):
        if entry_count > 1:
            problems.append(f"script {script_number}: graded {entry_count} times")
    for gradable_script in gradable_scripts:
        if gradable_script.number not in entry_counts_by_script_number:
            problems.append(f"script {gradable_script.number}: not graded")
    grades_to_save.sort(key=lambda grade_to_save: grade_to_save.script.number)
    return problems, grades_to_save


def read_script_number(pasted_entry: JsonValue) -> int | None:
    """The entry's script number, if it has a whole-number one, even when the rest is broken."""
    if not isinstance(pasted_entry, dict):
        return None
    script_number = pasted_entry.get("script")
    if isinstance(script_number, bool) or not isinstance(script_number, int):
        return None
    return script_number


def describe_entry_error(error_details: ErrorDetails) -> str:
    """Our own words for pydantic's error (its text can quote the whole entry)."""
    field_name = ".".join(str(location_part) for location_part in error_details["loc"])
    error_type = error_details["type"]
    if error_type == "model_type":
        return "must be a JSON object"
    if error_type == "missing":
        return f"{field_name} is missing"
    if error_type == "extra_forbidden":
        return f"{field_name} isn't a known field"
    if error_type == "literal_error":
        return f'{field_name} must be "pass" or "fail"'
    if field_name == "script":
        return "script must be a whole number"
    return f"{field_name} must be text"


def check_grade_against_script(
    pasted_grade: PastedGrade, gradable_script: GradableScript, score_name: str
) -> list[str]:
    """The topic matches, a fail has a reason, and the ending score says where the ending
    starts."""
    problems: list[str] = []
    script_label = f"script {pasted_grade.script}"
    if normalise_topic(pasted_grade.topic) != normalise_topic(gradable_script.topic):
        problems.append(
            f"{script_label}: the topic \"{pasted_grade.topic}\" doesn't match the script's "
            f'topic "{gradable_script.topic}"'
        )
    if pasted_grade.grade == "fail" and not pasted_grade.reason.strip():
        problems.append(f"{script_label}: a fail needs a reason")
    if score_name == ENDING_SCORE_NAME and not pasted_grade.ending_starts_at.strip():
        problems.append(f"{script_label}: ending_starts_at is empty")
    return problems


def normalise_topic(topic: str) -> str:
    """HTML escapes undone (a topic copied from the grading page's source can hold "&#x27;"),
    lowercase, with runs of spaces made one and the ends trimmed."""
    return " ".join(html.unescape(topic).split()).casefold()


def make_grade_to_save(
    pasted_grade: PastedGrade, gradable_script: GradableScript, score_name: str
) -> GradeToSave:
    return GradeToSave(
        script=gradable_script,
        grade=pasted_grade.grade,
        comment=make_comment(pasted_grade, score_name),
        score_id=make_score_id(gradable_script.trace_id, score_name),
    )


def make_comment(pasted_grade: PastedGrade, score_name: str) -> str | None:
    """The reason; for the ending, followed by where the ending starts. None when empty."""
    comment_lines: list[str] = []
    if pasted_grade.reason.strip():
        comment_lines.append(pasted_grade.reason.strip())
    if score_name == ENDING_SCORE_NAME:
        comment_lines.append(f'Ending starts at: "{pasted_grade.ending_starts_at.strip()}"')
    return "\n".join(comment_lines) if comment_lines else None


def make_score_id(trace_id: str, score_name: str) -> str:
    """A fixed ID, as ``simone.evals.scores`` builds them: one score of this name per trace."""
    return f"{trace_id}-{score_name}"


# --- scores already in Langfuse -------------------------------------------------------------------


def read_scores_on_traces(
    langfuse_client: SaveGradesLangfuseClient, score_name: str, trace_ids: list[str]
) -> list[ScoreOnTrace]:
    """Every score with this name on these traces, page by page."""
    every_score: list[ScoreOnTrace] = []
    if not trace_ids:
        return every_score
    cursor: str | None = None
    while True:
        scores_page = langfuse_client.api.scores.get_many(
            name=score_name,
            trace_id=",".join(trace_ids),
            fields=SCORE_FIELD_GROUPS,
            limit=SCORES_PAGE_SIZE,
            cursor=cursor,
        )
        every_score += [
            ScoreOnTrace.model_validate_json(langfuse_score.json())
            for langfuse_score in scores_page.data
        ]
        cursor = scores_page.meta.cursor
        if not cursor or not scores_page.data:
            return every_score


def find_scripts_that_already_have_the_score(
    langfuse_client: SaveGradesLangfuseClient,
    score_name: str,
    gradable_scripts: list[GradableScript],
) -> list[str]:
    """One problem per script whose trace already has a score with this name."""
    trace_ids = [gradable_script.trace_id for gradable_script in gradable_scripts]
    existing_scores = read_scores_on_traces(langfuse_client, score_name, trace_ids)
    trace_ids_with_the_score = {existing_score.trace_id for existing_score in existing_scores}
    problems: list[str] = []
    for gradable_script in gradable_scripts:
        if gradable_script.trace_id in trace_ids_with_the_score:
            problems.append(
                f"script {gradable_script.number} already has {score_name} "
                f"(trace {gradable_script.trace_id}); it is never overwritten"
            )
    return problems


# --- what is printed ------------------------------------------------------------------------------


def print_scripts_left_out(numbered_scripts: Sequence[NumberedScript]) -> None:
    """The scripts that can't be graded (no script, or no trace), with why."""
    for numbered_script in numbered_scripts:
        if numbered_script.saved_script is None or numbered_script.trace_id is None:
            problem = numbered_script.problem or "no script"
            print(f"Left out, can't be graded: {numbered_script.number}. {problem}")


def print_grades_to_save(grades_to_save: list[GradeToSave], score_name: str) -> None:
    print(f"{len(grades_to_save)} {score_name} grade(s) to save:")
    for grade_to_save in grades_to_save:
        print(
            f"  {grade_to_save.script.number}. {grade_to_save.grade}  {grade_to_save.script.topic}"
        )
        for comment_line in (grade_to_save.comment or "").splitlines():
            print(f"       {comment_line}")


# --- writing and reading back ---------------------------------------------------------------------


def write_scores(
    langfuse_client: SaveGradesLangfuseClient,
    grades_to_save: list[GradeToSave],
    command_line_arguments: CommandLineArguments,
) -> None:
    for grade_to_save in grades_to_save:
        langfuse_client.create_score(
            name=command_line_arguments.score_name,
            value=grade_to_save.grade,
            trace_id=grade_to_save.script.trace_id,
            score_id=grade_to_save.score_id,
            data_type=SCORE_DATA_TYPE,
            comment=grade_to_save.comment,
            metadata={"graded_by": command_line_arguments.graded_by},
        )
    langfuse_client.flush()
    print(f"Sent {len(grades_to_save)} score(s); reading them back")


def read_back_until_every_score_exists(
    langfuse_client: SaveGradesLangfuseClient,
    grades_to_save: list[GradeToSave],
    score_name: str,
    wait: Callable[[float], None],
) -> list[GradeToSave]:
    """The grades whose score (by its fixed ID) still can't be read after the last attempt."""
    missing_grades = list(grades_to_save)
    for _ in range(READ_BACK_ATTEMPTS):
        wait(READ_BACK_WAIT_SECONDS)
        trace_ids = [missing_grade.script.trace_id for missing_grade in missing_grades]
        found_score_ids = {
            found_score.id
            for found_score in read_scores_on_traces(langfuse_client, score_name, trace_ids)
        }
        missing_grades = [
            missing_grade
            for missing_grade in missing_grades
            if missing_grade.score_id not in found_score_ids
        ]
        if not missing_grades:
            break
    return missing_grades


def report_read_back(grades_to_save: list[GradeToSave], missing_grades: list[GradeToSave]) -> int:
    found_count = len(grades_to_save) - len(missing_grades)
    print(f"Read back {found_count} of {len(grades_to_save)} scores")
    if not missing_grades:
        return 0
    waited_seconds = round(READ_BACK_WAIT_SECONDS * READ_BACK_ATTEMPTS)
    print(
        f"Not found after writing (after {waited_seconds} seconds). They may still arrive: "
        "check Langfuse before running it again, since a rerun refuses every script that "
        "already has the score."
    )
    for missing_grade in missing_grades:
        print(f"  script {missing_grade.script.number} (trace {missing_grade.script.trace_id})")
    return 2


if __name__ == "__main__":
    sys.exit(main())
