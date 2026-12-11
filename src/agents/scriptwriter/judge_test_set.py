"""One judge's fixed test set: every script the answer key graded for that judge's rubric.

Where it sits in the flow: answer key grades + the graded scripts → **test set items** →
a frozen Langfuse dataset, ``scriptwriter/judges/<judge>/set-<n>`` (ADR 0029). The judge
test command then runs a judge on one set, so two judge versions are always scored on the
same scripts.

Each item stores the text the judge reads (``judge_input.build_judge_input``), not the
script, so a test measures exactly what the judge saw; a change to the input builder only
reaches a judge through a rebuilt set. Each item has:

- ID ``<set name>-<trace id>``
- input ``{"judge_input": <text>}``
- expected output ``{"grade": "pass"|"fail", "reason": <the grade's comment, or "">}``
- metadata ``{"source_trace_id", "source_run", "graded_by"}``

A graded script that can't become an item (its output can't be read, its trace isn't in any
scriptwriter run, or its grade isn't pass or fail) is listed with the reason and left out.

A set is never changed after it is written: a rebuild is always the next set number. The set
name helpers are here so the judge test command finds the highest set the same way.
"""

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Literal

from agents.scriptwriter.answer_key import (
    FAIL_GRADE,
    GRADER_ORDER,
    PASS_GRADE,
    AnswerKeyScore,
    find_grader,
)
from agents.scriptwriter.brief_to_model_input import UNREADABLE_TOPIC
from agents.scriptwriter.judge_input import JUDGES_THAT_READ_THE_TOPIC, build_judge_input
from agents.scriptwriter.review_page_data import SavedScriptOutput, read_script_output
from agents.scriptwriter.script_judges import ScriptJudgeName

JUDGE_TEST_SET_NAME_PREFIX = "scriptwriter/judges"
SET_NUMBER_PREFIX = "set-"

JudgeTestSetGrade = Literal["pass", "fail"]


# --- set names ------------------------------------------------------------------------------------


def build_judge_test_set_name(judge_name: ScriptJudgeName, set_number: int) -> str:
    """For example "scriptwriter/judges/hook_grabs_attention/set-1"."""
    return f"{JUDGE_TEST_SET_NAME_PREFIX}/{judge_name}/{SET_NUMBER_PREFIX}{set_number}"


def read_set_number(judge_name: ScriptJudgeName, dataset_name: str) -> int | None:
    """The set number of one of this judge's sets, or None for any other dataset name."""
    set_name_start = f"{JUDGE_TEST_SET_NAME_PREFIX}/{judge_name}/{SET_NUMBER_PREFIX}"
    if not dataset_name.startswith(set_name_start):
        return None
    set_number_text = dataset_name.removeprefix(set_name_start)
    if not set_number_text.isdigit():
        return None
    return int(set_number_text)


def find_highest_set_number(judge_name: ScriptJudgeName, dataset_names: Iterable[str]) -> int:
    """The highest of this judge's set numbers among these dataset names; 0 when it has none."""
    set_numbers = [
        set_number
        for dataset_name in dataset_names
        if (set_number := read_set_number(judge_name, dataset_name)) is not None
    ]
    return max(set_numbers, default=0)


# --- what goes into a set -------------------------------------------------------------------------


@dataclass(frozen=True)
class GradedScriptSource:
    """Where a graded trace's script came from: the scriptwriter run (experiment) it was written
    in, its brief's topic, and the saved output, unread."""

    trace_id: str
    source_run: str
    topic: str
    unvalidated_output: object


@dataclass(frozen=True)
class JudgeTestSetItem:
    """One script of a judge's test set, ready to write as a dataset item."""

    item_id: str
    source_trace_id: str
    source_run: str
    topic: str
    graded_by: str
    grade: JudgeTestSetGrade
    reason: str
    judge_input: str

    @property
    def input(self) -> dict[str, str]:
        return {"judge_input": self.judge_input}

    @property
    def expected_output(self) -> dict[str, str]:
        return {"grade": self.grade, "reason": self.reason}

    @property
    def metadata(self) -> dict[str, str]:
        return {
            "source_trace_id": self.source_trace_id,
            "source_run": self.source_run,
            "graded_by": self.graded_by,
        }


@dataclass(frozen=True)
class LeftOutScript:
    """A graded script that is not in the set, and why."""

    trace_id: str
    topic: str
    reason: str


@dataclass(frozen=True)
class JudgeTestSet:
    """Everything one set would hold, and what was left out."""

    set_name: str
    items: tuple[JudgeTestSetItem, ...]
    left_out_scripts: tuple[LeftOutScript, ...]

    @property
    def fail_count(self) -> int:
        return sum(1 for item in self.items if item.grade == FAIL_GRADE)

    def describe_grades_by_grader(self) -> str:
        """For example "gemini: 13 pass, 8 fail; owner: 1 pass, 0 fail", or "none"."""
        descriptions: list[str] = []
        for grader in GRADER_ORDER:
            grader_items = [item for item in self.items if item.graded_by == grader]
            if not grader_items:
                continue
            fail_count = sum(1 for item in grader_items if item.grade == FAIL_GRADE)
            pass_count = len(grader_items) - fail_count
            descriptions.append(f"{grader}: {pass_count} pass, {fail_count} fail")
        return "; ".join(descriptions) if descriptions else "none"


def build_judge_test_set(
    judge_name: ScriptJudgeName,
    set_name: str,
    latest_scores: Sequence[AnswerKeyScore],
    graded_script_source_by_trace_id: Mapping[str, GradedScriptSource],
) -> JudgeTestSet:
    """One item per graded script (one score per trace, already the latest), ordered by run,
    then topic; the scripts that can't become items are listed in ``left_out_scripts``."""
    items: list[JudgeTestSetItem] = []
    left_out_scripts: list[LeftOutScript] = []
    for score in latest_scores:
        item_or_left_out = build_item_or_explain_why_not(
            judge_name,
            set_name,
            score,
            graded_script_source_by_trace_id.get(score.trace_id),
        )
        if isinstance(item_or_left_out, JudgeTestSetItem):
            items.append(item_or_left_out)
        else:
            left_out_scripts.append(item_or_left_out)
    items.sort(key=lambda item: (item.source_run, item.topic, item.source_trace_id))
    return JudgeTestSet(
        set_name=set_name, items=tuple(items), left_out_scripts=tuple(left_out_scripts)
    )


def build_item_or_explain_why_not(
    judge_name: ScriptJudgeName,
    set_name: str,
    score: AnswerKeyScore,
    graded_script_source: GradedScriptSource | None,
) -> JudgeTestSetItem | LeftOutScript:
    """The item for one graded trace, or why it is left out."""
    if graded_script_source is None:
        return LeftOutScript(
            trace_id=score.trace_id,
            topic="(unknown topic)",
            reason="no scriptwriter run has its trace, so its script can't be read",
        )
    topic = graded_script_source.topic
    grade = read_pass_or_fail(score.grade)
    if grade is None:
        return LeftOutScript(
            trace_id=score.trace_id,
            topic=topic,
            reason=f"its grade is {score.value!r}, not pass or fail",
        )
    if judge_name in JUDGES_THAT_READ_THE_TOPIC and topic == UNREADABLE_TOPIC:
        return LeftOutScript(
            trace_id=score.trace_id,
            topic=topic,
            reason="its topic can't be read, and this judge needs it",
        )
    script_output = read_script_output(graded_script_source.unvalidated_output)
    if not isinstance(script_output, SavedScriptOutput):
        return LeftOutScript(
            trace_id=score.trace_id,
            topic=topic,
            reason=f"no script to judge: {script_output.error_detail}",
        )
    return JudgeTestSetItem(
        item_id=f"{set_name}-{score.trace_id}",
        source_trace_id=score.trace_id,
        source_run=graded_script_source.source_run,
        topic=topic,
        graded_by=find_grader(score),
        grade=grade,
        reason=score.comment or "",
        judge_input=build_judge_input(judge_name, topic, script_output.script),
    )


def read_pass_or_fail(grade: str) -> JudgeTestSetGrade | None:
    if grade == PASS_GRADE:
        return "pass"
    if grade == FAIL_GRADE:
        return "fail"
    return None
