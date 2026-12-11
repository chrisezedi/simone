"""One judge test (improving mode, one run): the task, the marks, the tallies and the report.

Where it sits in the flow: test set (``judge_test_set``, ``scriptwriter/judges/<judge>/set-<n>``)
→ **a judge on every item, as one Langfuse experiment** → marks against the answer key → report.
``scripts.test_scriptwriter_judge`` runs it; everything here is free of network calls except the
judge's own model call inside the task.

The words used:
- a *fail* is a script the answer key grades ``fail``; *fails caught* is the share of those the
  judge also failed, *passes kept* the share of the key's passes the judge also passed;
- *couldn't judge* is a script whose judge call failed. It is left out of both rates and
  counted on its own, so a broken call never looks like a pass or a fail.

The run evaluator and the printed report count with the same function
(``tally_fails_and_passes``), so Langfuse's run scores and the terminal always agree.
"""

import asyncio
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Annotated, Literal

from langfuse import Evaluation
from langfuse.api import DatasetItem
from langfuse.experiment import ExperimentItem, ExperimentItemResult, TaskFunction
from pydantic import BaseModel, ConfigDict, Field, JsonValue, TypeAdapter, ValidationError

from agents.scriptwriter.judge_test_set import JudgeTestSetGrade as Grade
from agents.scriptwriter.script_judges import ScriptJudgeName, judge_script
from agents.scriptwriter.write_script import ScriptwriterLLMClient
from core.config import (
    SCRIPT_JUDGE_MIN_FAILS,
    SCRIPT_JUDGE_MIN_FAILS_CAUGHT,
    SCRIPT_JUDGE_MIN_PASSES_KEPT,
)
from core.llm.errors import LLMCallError
from core.prompt_store import FetchedPrompt

AgreementMark = Literal["agree", "false_pass", "false_fail"]

# Below this many fails, a 90% bar can only be met by catching every fail; the report says so.
FAILS_BELOW_WHICH_THE_BAR_MEANS_EVERY_FAIL = 10
# Shown for a script that has a set item but no result from Langfuse (it skipped the item).
NO_RESULT_FROM_LANGFUSE = "no result from Langfuse"


# --- reading the set ------------------------------------------------------------------------------


class SetItemInput(BaseModel):
    """A set item's input: the exact text the judge reads (ADR 0031)."""

    judge_input: str


class AnswerKeyGrade(BaseModel):
    """A set item's expected output: the answer key's grade and its reason ("" when none)."""

    grade: Grade
    reason: str


class SetItemMetadata(BaseModel):
    """Where a set item came from, and who graded it (owner or gemini)."""

    source_trace_id: str
    source_run: str
    graded_by: str


@dataclass(frozen=True)
class NumberedSetItem:
    """One script of the test set as read back from Langfuse, checked before anything is paid
    for (``judge_test_set.JudgeTestSetItem`` is the shape written; this is the shape read).

    ``number`` is its place in the set (from 1), so a disagreement can be found again.
    """

    item_id: str
    number: int
    judge_input: str
    key_grade: Grade
    key_reason: str
    source_trace_id: str
    source_run: str
    graded_by: str


class UnreadableSetItemError(ValueError):
    """A set item doesn't have the shape the set builder writes; the message names it."""


def read_judge_test_set_item(dataset_item: DatasetItem, number: int) -> NumberedSetItem:
    """One dataset item as a set item. Raises ``UnreadableSetItemError`` naming the item."""
    try:
        item_input = SetItemInput.model_validate(dataset_item.input)
        answer_key_grade = AnswerKeyGrade.model_validate(dataset_item.expected_output)
        item_metadata = SetItemMetadata.model_validate(dataset_item.metadata)
    except ValidationError:
        raise UnreadableSetItemError(
            f"test set item {dataset_item.id} can't be read (it needs judge_input, a pass or "
            "fail grade with a reason, and source_trace_id, source_run and graded_by)"
        ) from None
    return NumberedSetItem(
        item_id=dataset_item.id,
        number=number,
        judge_input=item_input.judge_input,
        key_grade=answer_key_grade.grade,
        key_reason=answer_key_grade.reason,
        source_trace_id=item_metadata.source_trace_id,
        source_run=item_metadata.source_run,
        graded_by=item_metadata.graded_by,
    )


def read_judge_test_set_items(dataset_items: Sequence[DatasetItem]) -> list[NumberedSetItem]:
    """Every item of the set, numbered in set order. Raises ``UnreadableSetItemError``."""
    set_items: list[NumberedSetItem] = []
    for position, dataset_item in enumerate(dataset_items, start=1):
        set_items.append(read_judge_test_set_item(dataset_item, position))
    return set_items


# --- what the task returns ------------------------------------------------------------------------


class JudgedOutput(BaseModel):
    """The task's output when the judge answered."""

    model_config = ConfigDict(extra="forbid")

    status: Literal["judged"] = "judged"
    verdict: Grade
    failed_condition: int | None
    reason: str
    # Outputs saved before judges quoted an ending start don't have it, so it defaults to None.
    ending_starts_at: str | None = None


class CouldNotJudgeOutput(BaseModel):
    """The task's output when the judge call failed: a short reason that holds no secret."""

    model_config = ConfigDict(extra="forbid")

    status: Literal["couldnt_judge"] = "couldnt_judge"
    error_detail: str


JudgeTestOutput = Annotated[JudgedOutput | CouldNotJudgeOutput, Field(discriminator="status")]
JUDGE_TEST_OUTPUT_READER: TypeAdapter[JudgedOutput | CouldNotJudgeOutput] = TypeAdapter(
    JudgeTestOutput
)


def describe_judge_failure(error: Exception) -> str:
    """Why a judge call failed, safe to save and print.

    ``LLMCallError`` has its own short form; any other error is named by its type only, because
    its message could hold a key or a response body.
    """
    if isinstance(error, LLMCallError):
        return error.error_detail()
    return type(error).__name__


async def judge_item_or_describe_failure(
    experiment_item: ExperimentItem,
    judge_name: ScriptJudgeName,
    *,
    llm_client: ScriptwriterLLMClient,
    prompt: FetchedPrompt,
) -> JudgedOutput | CouldNotJudgeOutput:
    """The judge's verdict on one set item, or why it couldn't judge. Never raises."""
    try:
        if not isinstance(experiment_item, DatasetItem):
            raise UnreadableSetItemError("experiment item is not a dataset item")
        item_input = SetItemInput.model_validate(experiment_item.input)
        # to_thread copies the context, so the call's cost lands on the run's cost meter and
        # its generation nests under the item's trace.
        verdict = await asyncio.to_thread(
            judge_script, judge_name, item_input.judge_input, llm_client=llm_client, prompt=prompt
        )
    except Exception as error:
        # One failed call must not stop the run: it becomes this item's "couldn't judge".
        return CouldNotJudgeOutput(error_detail=describe_judge_failure(error))
    return JudgedOutput(
        verdict=verdict.verdict,
        failed_condition=verdict.failed_condition,
        reason=verdict.reason,
        ending_starts_at=verdict.ending_starts_at,
    )


def build_judge_task(
    judge_name: ScriptJudgeName, *, llm_client: ScriptwriterLLMClient, prompt: FetchedPrompt
) -> TaskFunction:
    """The task Langfuse runs once per set item: the judge on the item's ``judge_input``."""

    # Langfuse calls the task with the keyword ``item``, so that name is fixed by the SDK.
    async def judge_one_set_item(
        *, item: ExperimentItem, **unused_keyword_arguments: object
    ) -> JsonValue:
        judge_output = await judge_item_or_describe_failure(
            item, judge_name, llm_client=llm_client, prompt=prompt
        )
        output_for_langfuse: JsonValue = judge_output.model_dump(mode="json")
        return output_for_langfuse

    return judge_one_set_item


# --- marks ----------------------------------------------------------------------------------------


def mark_agreement(key_grade: Grade, judge_grade: Grade) -> AgreementMark:
    """``agree``, or which way the judge got it wrong against the answer key."""
    if key_grade == judge_grade:
        return "agree"
    if key_grade == "fail":
        return "false_pass"
    return "false_fail"


@dataclass(frozen=True)
class JudgedSetItem:
    """One set item with the judge's answer; ``judge_grade`` is ``None`` when it couldn't judge."""

    set_item: NumberedSetItem
    judge_grade: Grade | None
    judge_reason: str | None
    couldnt_judge_detail: str | None
    # Last, so the positional constructions above keep working; None for the hook judge.
    judge_ending_starts_at: str | None = None

    @property
    def agreement(self) -> AgreementMark | None:
        if self.judge_grade is None:
            return None
        return mark_agreement(self.set_item.key_grade, self.judge_grade)


def judge_set_item_from_output(set_item: NumberedSetItem, output: object) -> JudgedSetItem:
    """Pair a set item with the task's output; an unreadable output counts as couldn't judge."""
    try:
        judge_output = JUDGE_TEST_OUTPUT_READER.validate_python(output)
    except ValidationError:
        return JudgedSetItem(set_item, None, None, "the judge's output can't be read")
    if isinstance(judge_output, CouldNotJudgeOutput):
        return JudgedSetItem(set_item, None, None, judge_output.error_detail)
    return JudgedSetItem(
        set_item,
        judge_output.verdict,
        judge_output.reason,
        None,
        judge_ending_starts_at=judge_output.ending_starts_at,
    )


def pair_set_items_with_outputs(
    set_items: Sequence[NumberedSetItem], outputs_by_item_id: Mapping[str, object]
) -> list[JudgedSetItem]:
    """Every set item, in set order, with its output; one without a result is couldn't judge."""
    judged_set_items: list[JudgedSetItem] = []
    for set_item in set_items:
        if set_item.item_id not in outputs_by_item_id:
            judged_set_items.append(JudgedSetItem(set_item, None, None, NO_RESULT_FROM_LANGFUSE))
            continue
        output = outputs_by_item_id[set_item.item_id]
        judged_set_items.append(judge_set_item_from_output(set_item, output))
    return judged_set_items


# --- tallies --------------------------------------------------------------------------------------


@dataclass(frozen=True)
class FailsAndPassesTally:
    """Fails caught and passes kept, counted only over the scripts the judge answered."""

    key_fails_in_set: int
    key_fails_judged: int
    fails_caught: int
    key_passes_judged: int
    passes_kept: int
    couldnt_judge_count: int

    @property
    def fails_caught_rate(self) -> float | None:
        if self.key_fails_judged == 0:
            return None
        return self.fails_caught / self.key_fails_judged

    @property
    def passes_kept_rate(self) -> float | None:
        if self.key_passes_judged == 0:
            return None
        return self.passes_kept / self.key_passes_judged


def tally_fails_and_passes(judged_set_items: Sequence[JudgedSetItem]) -> FailsAndPassesTally:
    """Count fails caught and passes kept; a couldn't-judge script counts only on its own."""
    key_fails_in_set = 0
    key_fails_judged = 0
    fails_caught = 0
    key_passes_judged = 0
    passes_kept = 0
    couldnt_judge_count = 0
    for judged_set_item in judged_set_items:
        key_grade = judged_set_item.set_item.key_grade
        if key_grade == "fail":
            key_fails_in_set += 1
        if judged_set_item.judge_grade is None:
            couldnt_judge_count += 1
        elif key_grade == "fail":
            key_fails_judged += 1
            if judged_set_item.judge_grade == "fail":
                fails_caught += 1
        else:
            key_passes_judged += 1
            if judged_set_item.judge_grade == "pass":
                passes_kept += 1
    return FailsAndPassesTally(
        key_fails_in_set=key_fails_in_set,
        key_fails_judged=key_fails_judged,
        fails_caught=fails_caught,
        key_passes_judged=key_passes_judged,
        passes_kept=passes_kept,
        couldnt_judge_count=couldnt_judge_count,
    )


def tally_by_grader(
    judged_set_items: Sequence[JudgedSetItem],
) -> dict[str, FailsAndPassesTally]:
    """The same tally for each grader (``graded_by``), in grader name order.

    A judge could score well just by telling hard stress topics (mostly the owner's fails) from
    easy dev briefs (mostly Gemini's passes); the split shows that.
    """
    items_by_grader: dict[str, list[JudgedSetItem]] = {}
    for judged_set_item in judged_set_items:
        grader = judged_set_item.set_item.graded_by
        items_by_grader.setdefault(grader, []).append(judged_set_item)
    tallies_by_grader: dict[str, FailsAndPassesTally] = {}
    for grader in sorted(items_by_grader):
        tallies_by_grader[grader] = tally_fails_and_passes(items_by_grader[grader])
    return tallies_by_grader


# --- the evaluators -------------------------------------------------------------------------------
# Langfuse calls these with keyword arguments; the names it passes are fixed by the SDK.


def evaluate_verdict_and_agreement(
    *,
    input: object,
    output: object,
    expected_output: object,
    metadata: object,
    **unused_keyword_arguments: object,
) -> list[Evaluation]:
    """``verdict`` and ``agreement`` on one item, both with the judge's reason as the comment.

    A couldn't-judge item gets no score: it is neither a pass nor a fail. An item whose output
    or answer key can't be read raises; Langfuse logs it and saves nothing.
    """
    judge_output = JUDGE_TEST_OUTPUT_READER.validate_python(output)
    if isinstance(judge_output, CouldNotJudgeOutput):
        return []
    answer_key_grade = AnswerKeyGrade.model_validate(expected_output)
    agreement = mark_agreement(answer_key_grade.grade, judge_output.verdict)
    key_reason = answer_key_grade.reason or "(none)"
    return [
        Evaluation(
            name="verdict",
            value=judge_output.verdict,
            data_type="CATEGORICAL",
            comment=judge_output.reason,
        ),
        Evaluation(
            name="agreement",
            value=agreement,
            data_type="CATEGORICAL",
            comment=(f"{judge_output.reason} | answer key: {answer_key_grade.grade}, {key_reason}"),
        ),
    ]


def judged_set_items_of_results(
    item_results: Sequence[ExperimentItemResult],
) -> list[JudgedSetItem]:
    """The run's results as judged set items; a result whose item can't be read is skipped."""
    judged_set_items: list[JudgedSetItem] = []
    for position, item_result in enumerate(item_results, start=1):
        if not isinstance(item_result.item, DatasetItem):
            continue
        try:
            set_item = read_judge_test_set_item(item_result.item, position)
        except UnreadableSetItemError:
            continue
        judged_set_items.append(judge_set_item_from_output(set_item, item_result.output))
    return judged_set_items


def evaluate_fails_caught_and_passes_kept(
    *, item_results: list[ExperimentItemResult], **unused_keyword_arguments: object
) -> list[Evaluation]:
    """``fails_caught`` and ``passes_kept`` on the run (0 to 1).

    A rate with nothing to count (no fails, or no passes, judged) gets no score rather than a
    misleading 0.
    """
    tally = tally_fails_and_passes(judged_set_items_of_results(item_results))
    evaluations: list[Evaluation] = []
    if tally.fails_caught_rate is not None:
        evaluations.append(
            Evaluation(
                name="fails_caught",
                value=tally.fails_caught_rate,
                data_type="NUMERIC",
                comment=f"{tally.fails_caught} of {tally.key_fails_judged} answer key fails",
            )
        )
    if tally.passes_kept_rate is not None:
        evaluations.append(
            Evaluation(
                name="passes_kept",
                value=tally.passes_kept_rate,
                data_type="NUMERIC",
                comment=f"{tally.passes_kept} of {tally.key_passes_judged} answer key passes",
            )
        )
    return evaluations


# --- the report -----------------------------------------------------------------------------------

# Builds the Langfuse link of one trace from its trace ID.
LangfuseTraceUrlBuilder = Callable[[str], str]

MIDDLE_DOT = "\N{MIDDLE DOT}"
LABEL_COLUMN_WIDTH = 22
COUNT_COLUMN_WIDTH = 10
RATE_COLUMN_WIDTH = 8
GRADER_COLUMN_WIDTH = 18
DETAIL_INDENT = "     "
OPTIMISTIC_LINE = (
    "Optimistic: these scripts were also used to improve the judge; there is no held-back set yet."
)


@dataclass(frozen=True)
class JudgeTestRunDescription:
    """What was tested, for the report's header line."""

    judge_name: ScriptJudgeName
    prompt_version: int
    model: str
    set_name: str
    set_number: int


def describe_count(caught_or_kept: int, out_of: int) -> str:
    return f"{caught_or_kept} of {out_of}"


def describe_rate(rate: float | None) -> str:
    return "(n/a)" if rate is None else f"({rate:.0%})"


def meets_bar(rate: float | None, bar: float, *, bar_is_a_maximum: bool = False) -> bool:
    """Whether a rate meets its bar; a rate with nothing to count never does.

    Most bars are a minimum (higher is better); the flip rate's is a maximum.
    """
    if rate is None:
        return False
    return rate <= bar if bar_is_a_maximum else rate >= bar


def describe_bar_result(rate: float | None, bar: float, *, bar_is_a_maximum: bool = False) -> str:
    if rate is None:
        return "n/a"
    return "ok" if meets_bar(rate, bar, bar_is_a_maximum=bar_is_a_maximum) else "MISSED"


def build_rate_line(
    label: str, count: str, rate: float | None, bar: float, *, bar_is_a_maximum: bool = False
) -> str:
    """One bar line: the count, the rate, the bar and whether it was met."""
    return (
        f"  {label:<{LABEL_COLUMN_WIDTH}}{count:<{COUNT_COLUMN_WIDTH}}"
        f"{describe_rate(rate):<{RATE_COLUMN_WIDTH}}bar {bar:.0%}   "
        f"{describe_bar_result(rate, bar, bar_is_a_maximum=bar_is_a_maximum)}"
    )


def build_fails_caught_line(tally: FailsAndPassesTally) -> str:
    """The fails-caught bar line, with the "below 10 fails" note when the set has few fails."""
    fails_line = build_rate_line(
        "fails caught",
        describe_count(tally.fails_caught, tally.key_fails_judged),
        tally.fails_caught_rate,
        SCRIPT_JUDGE_MIN_FAILS_CAUGHT,
    )
    if tally.key_fails_in_set < FAILS_BELOW_WHICH_THE_BAR_MEANS_EVERY_FAIL:
        fails_line += (
            f"   (below {FAILS_BELOW_WHICH_THE_BAR_MEANS_EVERY_FAIL} fails, "
            f"{SCRIPT_JUDGE_MIN_FAILS_CAUGHT:.0%} means every fail)"
        )
    return fails_line


def build_passes_kept_line(tally: FailsAndPassesTally) -> str:
    return build_rate_line(
        "passes kept",
        describe_count(tally.passes_kept, tally.key_passes_judged),
        tally.passes_kept_rate,
        SCRIPT_JUDGE_MIN_PASSES_KEPT,
    )


def build_fails_in_set_line(tally: FailsAndPassesTally) -> str:
    enough_fails = tally.key_fails_in_set >= SCRIPT_JUDGE_MIN_FAILS
    return (
        f"  {'fails in set':<{LABEL_COLUMN_WIDTH}}"
        f"{tally.key_fails_in_set:<{COUNT_COLUMN_WIDTH + RATE_COLUMN_WIDTH}}"
        f"bar {SCRIPT_JUDGE_MIN_FAILS}     {'ok' if enough_fails else 'too few'}"
    )


def build_bar_lines(tally: FailsAndPassesTally) -> list[str]:
    return [
        build_fails_caught_line(tally),
        build_passes_kept_line(tally),
        build_fails_in_set_line(tally),
    ]


def build_by_grader_table_lines(tallies_by_grader: Mapping[str, FailsAndPassesTally]) -> list[str]:
    """The by-grader table from tallies already split by grader, in the order given."""
    lines = [f"{'By grader:':<{GRADER_COLUMN_WIDTH + 2}}{'fails caught':<16}passes kept"]
    for grader, tally in tallies_by_grader.items():
        fails = describe_count(tally.fails_caught, tally.key_fails_judged)
        passes = describe_count(tally.passes_kept, tally.key_passes_judged)
        lines.append(f"  {grader:<{GRADER_COLUMN_WIDTH}}{fails:<16}{passes}")
    return lines


def build_by_grader_lines(judged_set_items: Sequence[JudgedSetItem]) -> list[str]:
    return build_by_grader_table_lines(tally_by_grader(judged_set_items))


def build_judge_ending_start_lines(judge_ending_starts_at: str | None) -> list[str]:
    """The line quoting where the judge thinks the ending starts; none when it gave no start."""
    if judge_ending_starts_at is None:
        return []
    return [f'{DETAIL_INDENT}judge\'s ending starts at: "{judge_ending_starts_at}"']


def build_disagreement_lines(
    judged_set_items: Sequence[JudgedSetItem], langfuse_trace_url_for: LangfuseTraceUrlBuilder
) -> list[str]:
    """Every script where the judge and the answer key disagree, with both reasons."""
    disagreements = [
        judged_set_item
        for judged_set_item in judged_set_items
        if judged_set_item.agreement in ("false_pass", "false_fail")
    ]
    if not disagreements:
        return ["Disagreements: none"]
    lines = ["Disagreements (answer key vs judge):"]
    for judged_set_item in disagreements:
        set_item = judged_set_item.set_item
        lines.append(
            f"  Script {set_item.number}   key: {set_item.key_grade}   "
            f"judge: {judged_set_item.judge_grade}   ({set_item.graded_by}, {set_item.source_run})"
        )
        lines.append(f"{DETAIL_INDENT}judge reason: {judged_set_item.judge_reason}")
        lines.extend(build_judge_ending_start_lines(judged_set_item.judge_ending_starts_at))
        lines.append(f"{DETAIL_INDENT}key reason: {set_item.key_reason or '(none)'}")
        lines.append(f"{DETAIL_INDENT}trace: {langfuse_trace_url_for(set_item.source_trace_id)}")
    return lines


def build_couldnt_judge_lines(judged_set_items: Sequence[JudgedSetItem]) -> list[str]:
    not_judged = [item for item in judged_set_items if item.judge_grade is None]
    if not not_judged:
        return []
    lines = [f"Couldn't judge: {len(not_judged)} scripts (left out of both rates)"]
    for judged_set_item in not_judged:
        lines.append(
            f"  Script {judged_set_item.set_item.number}: {judged_set_item.couldnt_judge_detail}"
        )
    return lines


def build_report_header_line(
    description: JudgeTestRunDescription, script_count: int, key_fails_in_set: int
) -> str:
    """The report's first line: judge, prompt version, model, set, scripts and fails."""
    return (
        f"Judge: {description.judge_name} {MIDDLE_DOT} prompt v{description.prompt_version} "
        f"{MIDDLE_DOT} {description.model} {MIDDLE_DOT} test set {description.set_number} "
        f"({script_count} scripts, {key_fails_in_set} fails)"
    )


def build_judge_test_report(
    description: JudgeTestRunDescription,
    judged_set_items: Sequence[JudgedSetItem],
    *,
    cost_usd: float | None,
    run_link: str,
    langfuse_trace_url_for: LangfuseTraceUrlBuilder,
) -> list[str]:
    """The printed report of one improving run, laid out as in the spec's example."""
    tally = tally_fails_and_passes(judged_set_items)
    lines = [
        build_report_header_line(description, len(judged_set_items), tally.key_fails_in_set),
        "Improving run: one run; this can't make a judge trusted (use the final check)",
        *build_bar_lines(tally),
        OPTIMISTIC_LINE,
        "",
        *build_by_grader_lines(judged_set_items),
        "",
        *build_disagreement_lines(judged_set_items, langfuse_trace_url_for),
    ]
    couldnt_judge_lines = build_couldnt_judge_lines(judged_set_items)
    if couldnt_judge_lines:
        lines.extend(["", *couldnt_judge_lines])
    cost = "unknown" if cost_usd is None else f"${cost_usd:.4f}"
    lines.extend(["", f"Judges' cost: {cost}", f"Run: {run_link}"])
    return lines
