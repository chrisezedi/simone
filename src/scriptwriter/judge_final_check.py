"""The final check of one judge (``--final``): its five runs scored together, and the report.

Where it sits in the flow: test set → **the same judge run five times on every script, as five
Langfuse experiments** → each script's majority answer and whether it flipped → report and, when
trusted, the config entry that locks the judge (ADR 0027, ADR 0028).
``scripts.test_scriptwriter_judge`` runs the five experiments; everything here is pure.

The words used:
- a script's *verdicts* are its answers in each run, in run order: ``pass``, ``fail`` or
  ``couldn't judge``;
- its *majority answer* is the pass or fail that more than half the runs gave (3 of 5). A
  script without one has *no majority*, and counts as a fail not caught or a pass not kept, so
  an unsure judge can't score better by being unsure;
- a script *flipped* when its verdicts are not all the same, or any run couldn't judge it. The
  *flip rate* is the share of the set's scripts that flipped (the same measure as Simone's
  ``JUDGE_MAX_FLIP_RATE``).
"""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from scriptwriter.judge_test_run import (
    DETAIL_INDENT,
    NO_RESULT_FROM_LANGFUSE,
    OPTIMISTIC_LINE,
    FailsAndPassesTally,
    JudgedSetItem,
    JudgeTestRunDescription,
    LangfuseTraceUrlBuilder,
    NumberedSetItem,
    build_by_grader_table_lines,
    build_fails_caught_line,
    build_fails_in_set_line,
    build_judge_ending_start_lines,
    build_passes_kept_line,
    build_rate_line,
    build_report_header_line,
    describe_count,
    meets_bar,
)
from scriptwriter.judge_test_set import JudgeTestSetGrade as Grade
from simone.config import (
    SCRIPT_JUDGE_MAX_FLIP_RATE,
    SCRIPT_JUDGE_MIN_FAILS,
    SCRIPT_JUDGE_MIN_FAILS_CAUGHT,
    SCRIPT_JUDGE_MIN_PASSES_KEPT,
)

VerdictInOneRun = Literal["pass", "fail", "couldn't judge"]
COULDNT_JUDGE_VERDICT: VerdictInOneRun = "couldn't judge"

# The names of the four bars, as the report and the verdict line print them.
FAILS_CAUGHT_BAR = "fails caught"
PASSES_KEPT_BAR = "passes kept"
FLIP_RATE_BAR = "flip rate"
FAILS_IN_SET_BAR = "fails in set"


# --- scoring the runs -----------------------------------------------------------------------------


@dataclass(frozen=True)
class ScriptAcrossRuns:
    """One script of the set with its judged result from every run, in run order.

    ``judged_in_each_run`` has one entry per run; a run with no result for the script holds a
    couldn't-judge entry for it.
    """

    set_item: NumberedSetItem
    judged_in_each_run: tuple[JudgedSetItem, ...]

    @property
    def verdicts(self) -> tuple[VerdictInOneRun, ...]:
        return tuple(verdict_of(judged) for judged in self.judged_in_each_run)

    @property
    def majority_grade(self) -> Grade | None:
        """The pass or fail more than half the runs gave; ``None`` when there is no majority."""
        run_count = len(self.judged_in_each_run)
        for grade in ("pass", "fail"):
            runs_that_gave_it = sum(
                1 for judged in self.judged_in_each_run if judged.judge_grade == grade
            )
            if runs_that_gave_it * 2 > run_count:
                return "pass" if grade == "pass" else "fail"
        return None

    @property
    def runs_that_gave_the_majority(self) -> int:
        majority_grade = self.majority_grade
        return sum(1 for judged in self.judged_in_each_run if judged.judge_grade == majority_grade)

    @property
    def first_majority_run(self) -> JudgedSetItem | None:
        """This script's result from the first run that gave the majority answer."""
        majority_grade = self.majority_grade
        if majority_grade is None:
            return None
        for judged in self.judged_in_each_run:
            if judged.judge_grade == majority_grade:
                return judged
        return None

    @property
    def majority_judge_reason(self) -> str | None:
        """The judge's reason from the first run that gave the majority answer."""
        first_majority_run = self.first_majority_run
        return None if first_majority_run is None else first_majority_run.judge_reason

    @property
    def majority_judge_ending_starts_at(self) -> str | None:
        """Where the judge's ending starts, from the same run that gave the majority reason."""
        first_majority_run = self.first_majority_run
        return None if first_majority_run is None else first_majority_run.judge_ending_starts_at

    @property
    def flipped(self) -> bool:
        """The runs didn't all give the same verdict, or a run couldn't judge the script."""
        verdicts = self.verdicts
        return len(set(verdicts)) > 1 or COULDNT_JUDGE_VERDICT in verdicts


def verdict_of(judged_set_item: JudgedSetItem) -> VerdictInOneRun:
    if judged_set_item.judge_grade is None:
        return COULDNT_JUDGE_VERDICT
    return judged_set_item.judge_grade


def gather_scripts_across_runs(
    set_items: Sequence[NumberedSetItem],
    judged_set_items_of_each_run: Sequence[Sequence[JudgedSetItem]],
) -> list[ScriptAcrossRuns]:
    """Every set item, in set order, with its result from each run, matched by set item ID."""
    judged_by_item_id_of_each_run = [
        {judged.set_item.item_id: judged for judged in judged_set_items_of_run}
        for judged_set_items_of_run in judged_set_items_of_each_run
    ]
    scripts_across_runs: list[ScriptAcrossRuns] = []
    for set_item in set_items:
        judged_in_each_run: list[JudgedSetItem] = []
        for judged_by_item_id in judged_by_item_id_of_each_run:
            judged_in_this_run = judged_by_item_id.get(set_item.item_id)
            if judged_in_this_run is None:
                judged_in_this_run = JudgedSetItem(set_item, None, None, NO_RESULT_FROM_LANGFUSE)
            judged_in_each_run.append(judged_in_this_run)
        scripts_across_runs.append(ScriptAcrossRuns(set_item, tuple(judged_in_each_run)))
    return scripts_across_runs


def tally_majority_answers(scripts_across_runs: Sequence[ScriptAcrossRuns]) -> FailsAndPassesTally:
    """Fails caught and passes kept from each script's majority answer.

    Unlike one improving run's tally, every script stays in the rates: a script with no majority
    is a fail not caught or a pass not kept. ``couldnt_judge_count`` counts those scripts.
    """
    key_fails_in_set = 0
    fails_caught = 0
    key_passes_in_set = 0
    passes_kept = 0
    no_majority_count = 0
    for script in scripts_across_runs:
        majority_grade = script.majority_grade
        if majority_grade is None:
            no_majority_count += 1
        if script.set_item.key_grade == "fail":
            key_fails_in_set += 1
            if majority_grade == "fail":
                fails_caught += 1
        else:
            key_passes_in_set += 1
            if majority_grade == "pass":
                passes_kept += 1
    return FailsAndPassesTally(
        key_fails_in_set=key_fails_in_set,
        key_fails_judged=key_fails_in_set,
        fails_caught=fails_caught,
        key_passes_judged=key_passes_in_set,
        passes_kept=passes_kept,
        couldnt_judge_count=no_majority_count,
    )


def tally_majority_answers_by_grader(
    scripts_across_runs: Sequence[ScriptAcrossRuns],
) -> dict[str, FailsAndPassesTally]:
    """The majority-answer tally for each grader (``graded_by``), in grader name order."""
    scripts_by_grader: dict[str, list[ScriptAcrossRuns]] = {}
    for script in scripts_across_runs:
        scripts_by_grader.setdefault(script.set_item.graded_by, []).append(script)
    return {
        grader: tally_majority_answers(scripts_by_grader[grader])
        for grader in sorted(scripts_by_grader)
    }


@dataclass(frozen=True)
class FinalCheckResult:
    """The final check's scores and whether the judge is trusted.

    ``is_trusted`` and ``is_trusted_on_few_fails`` never both hold: on few fails, only the
    "fails in set" bar is missed, and the owner decides whether to lock the judge.
    """

    run_count: int
    scripts_across_runs: tuple[ScriptAcrossRuns, ...]
    majority_tally: FailsAndPassesTally

    @property
    def flipped_scripts(self) -> tuple[ScriptAcrossRuns, ...]:
        return tuple(script for script in self.scripts_across_runs if script.flipped)

    @property
    def flipped_count(self) -> int:
        return len(self.flipped_scripts)

    @property
    def flip_rate(self) -> float | None:
        if not self.scripts_across_runs:
            return None
        return self.flipped_count / len(self.scripts_across_runs)

    @property
    def missed_bars(self) -> tuple[str, ...]:
        """The bars missed, in report order; a rate with nothing to count is missed."""
        missed: list[str] = []
        if not meets_bar(self.majority_tally.fails_caught_rate, SCRIPT_JUDGE_MIN_FAILS_CAUGHT):
            missed.append(FAILS_CAUGHT_BAR)
        if not meets_bar(self.majority_tally.passes_kept_rate, SCRIPT_JUDGE_MIN_PASSES_KEPT):
            missed.append(PASSES_KEPT_BAR)
        if not meets_bar(self.flip_rate, SCRIPT_JUDGE_MAX_FLIP_RATE, bar_is_a_maximum=True):
            missed.append(FLIP_RATE_BAR)
        if self.majority_tally.key_fails_in_set < SCRIPT_JUDGE_MIN_FAILS:
            missed.append(FAILS_IN_SET_BAR)
        return tuple(missed)

    @property
    def is_trusted(self) -> bool:
        return not self.missed_bars

    @property
    def is_trusted_on_few_fails(self) -> bool:
        return self.missed_bars == (FAILS_IN_SET_BAR,)


def check_final_runs(
    set_items: Sequence[NumberedSetItem],
    judged_set_items_of_each_run: Sequence[Sequence[JudgedSetItem]],
) -> FinalCheckResult:
    """Score the final check's runs (given in run order) on the set. Raises ``ValueError`` when
    there are no runs."""
    if not judged_set_items_of_each_run:
        raise ValueError("a final check needs at least one run")
    scripts_across_runs = gather_scripts_across_runs(set_items, judged_set_items_of_each_run)
    return FinalCheckResult(
        run_count=len(judged_set_items_of_each_run),
        scripts_across_runs=tuple(scripts_across_runs),
        majority_tally=tally_majority_answers(scripts_across_runs),
    )


# --- the report -----------------------------------------------------------------------------------


@dataclass(frozen=True)
class FinalCheckDescription:
    """What was tested: the improving run's description plus the reasoning effort, which the
    lock entry records."""

    run_description: JudgeTestRunDescription
    reasoning_effort: str


def describe_script(set_item: NumberedSetItem) -> str:
    return f"Script {set_item.number}"


def build_flip_rate_line(result: FinalCheckResult) -> str:
    return build_rate_line(
        FLIP_RATE_BAR,
        describe_count(result.flipped_count, len(result.scripts_across_runs)),
        result.flip_rate,
        SCRIPT_JUDGE_MAX_FLIP_RATE,
        bar_is_a_maximum=True,
    )


def build_verdict_line(result: FinalCheckResult) -> str:
    if result.is_trusted:
        return "Trusted."
    if result.is_trusted_on_few_fails:
        return (
            f"Trusted on few fails ({result.majority_tally.key_fails_in_set}) once the three "
            "stress rounds are done; the owner decides whether to lock it."
        )
    missed = ", ".join(f'"{bar}"' for bar in result.missed_bars)
    return f"Not trusted: misses {missed}."


def build_flipped_script_lines(
    result: FinalCheckResult, langfuse_trace_url_for: LangfuseTraceUrlBuilder
) -> list[str]:
    """Every script that flipped, with its verdicts in run order and its trace link."""
    if not result.flipped_scripts:
        return ["Scripts that flipped: none"]
    lines = ["Scripts that flipped (verdicts in run order):"]
    for script in result.flipped_scripts:
        set_item = script.set_item
        lines.append(
            f"  {describe_script(set_item)}   key: {set_item.key_grade}   "
            f"{'  '.join(script.verdicts)}"
        )
        lines.append(f"{DETAIL_INDENT}trace: {langfuse_trace_url_for(set_item.source_trace_id)}")
    return lines


def build_majority_disagreement_lines(
    result: FinalCheckResult, langfuse_trace_url_for: LangfuseTraceUrlBuilder
) -> list[str]:
    """Every script whose majority answer differs from the answer key, with both reasons."""
    disagreements = [
        script
        for script in result.scripts_across_runs
        if script.majority_grade is not None and script.majority_grade != script.set_item.key_grade
    ]
    if not disagreements:
        return ["Disagreements: none"]
    lines = ["Disagreements (answer key vs the judge's majority answer):"]
    for script in disagreements:
        set_item = script.set_item
        lines.append(
            f"  {describe_script(set_item)}   key: {set_item.key_grade}   "
            f"majority: {script.majority_grade} "
            f"({script.runs_that_gave_the_majority} of {result.run_count})   "
            f"({set_item.graded_by}, {set_item.source_run})"
        )
        lines.append(f"{DETAIL_INDENT}judge reason: {script.majority_judge_reason}")
        lines.extend(build_judge_ending_start_lines(script.majority_judge_ending_starts_at))
        lines.append(f"{DETAIL_INDENT}key reason: {set_item.key_reason or '(none)'}")
        lines.append(f"{DETAIL_INDENT}trace: {langfuse_trace_url_for(set_item.source_trace_id)}")
    return lines


def build_no_majority_lines(result: FinalCheckResult) -> list[str]:
    scripts_with_no_majority = [
        script for script in result.scripts_across_runs if script.majority_grade is None
    ]
    if not scripts_with_no_majority:
        return []
    lines = [f"No majority: {len(scripts_with_no_majority)} scripts (each counted as a miss)"]
    for script in scripts_with_no_majority:
        lines.append(
            f"  {describe_script(script.set_item)}   key: {script.set_item.key_grade}   "
            f"{'  '.join(script.verdicts)}"
        )
    return lines


def build_couldnt_judge_count_lines(result: FinalCheckResult) -> list[str]:
    """How many answers were couldn't judge over all runs, and each one's run and detail."""
    detail_lines: list[str] = []
    for script in result.scripts_across_runs:
        for run_number, judged in enumerate(script.judged_in_each_run, start=1):
            if judged.judge_grade is None:
                detail_lines.append(
                    f"  {describe_script(script.set_item)}: run {run_number}: "
                    f"{judged.couldnt_judge_detail}"
                )
    if not detail_lines:
        return []
    return [
        f"Couldn't judge: {len(detail_lines)} answers over {result.run_count} runs",
        *detail_lines,
    ]


def build_lock_entry_lines(
    description: FinalCheckDescription, result: FinalCheckResult
) -> list[str]:
    """The ``LOCKED_SCRIPT_JUDGES`` entry to paste into config, filled in from the check."""
    run_description = description.run_description
    return [
        f'"{run_description.judge_name}": LockedScriptJudge(',
        f"    prompt_version={run_description.prompt_version}, "
        f'model="{run_description.model}", '
        f'reasoning_effort="{description.reasoning_effort}",',
        f"    test_set={run_description.set_number}, "
        f"fails_in_test_set={result.majority_tally.key_fails_in_set},",
        "),",
    ]


def build_final_check_report(
    description: FinalCheckDescription,
    result: FinalCheckResult,
    *,
    cost_usd: float | None,
    run_links: Sequence[str],
    langfuse_trace_url_for: LangfuseTraceUrlBuilder,
) -> list[str]:
    """The printed report of a final check, laid out as in the spec's example.

    ``cost_usd`` is the judges' cost over all runs; ``run_links`` has one link per run, in run
    order.
    """
    tally = result.majority_tally
    lines = [
        build_report_header_line(
            description.run_description, len(result.scripts_across_runs), tally.key_fails_in_set
        ),
        f"Final check: {result.run_count} runs",
        build_fails_caught_line(tally),
        build_passes_kept_line(tally),
        build_flip_rate_line(result),
        build_fails_in_set_line(tally),
        build_verdict_line(result),
        OPTIMISTIC_LINE,
        "",
        *build_by_grader_table_lines(tally_majority_answers_by_grader(result.scripts_across_runs)),
        "",
        *build_flipped_script_lines(result, langfuse_trace_url_for),
        "",
        *build_majority_disagreement_lines(result, langfuse_trace_url_for),
    ]
    for optional_section in (
        build_no_majority_lines(result),
        build_couldnt_judge_count_lines(result),
    ):
        if optional_section:
            lines.extend(["", *optional_section])
    cost = "unknown" if cost_usd is None else f"${cost_usd:.4f}"
    lines.extend(["", f"Judges' cost ({result.run_count} runs): {cost}"])
    for run_number, run_link in enumerate(run_links, start=1):
        lines.append(f"Run {run_number} of {result.run_count}: {run_link}")
    if result.is_trusted or result.is_trusted_on_few_fails:
        lines.extend(
            ["", "To lock this judge, add to LOCKED_SCRIPT_JUDGES in src/simone/config.py:"]
        )
        lines.extend(build_lock_entry_lines(description, result))
    return lines
