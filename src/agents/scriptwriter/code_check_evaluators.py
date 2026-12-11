"""Run the four code checks inside a Langfuse experiment, and count their results.

Where it sits in the flow: brief → script → **checked** → Langfuse. ``run_on_dataset`` passes
these to Langfuse's ``run_experiment``:
- **four item evaluators, one per check** (``CODE_CHECK_EVALUATORS``). Langfuse calls each one
  on every dataset item with its ``input`` (the brief) and ``output`` (what our task returned),
  and saves the evaluation it returns as a score on the item's trace: ``pass`` or ``fail``, the
  reason as the comment on a fail, and the limit in the score's metadata. They are separate
  because the SDK drops all of an evaluator's results when it raises, so one crashing check must
  not take the other three with it (ADR 0022).
- **one run evaluator** (``evaluate_code_check_pass_rates``), which saves a
  ``<check>_pass_rate`` score on the run for each check.

Three cases are kept apart so none is ever shown as a pass or a fail:
- a brief whose script was not written: no evaluation, counted "without a script". Our task
  never raises, so Langfuse runs the evaluators on these failed outputs too;
- a written script that can't be read, or a check that crashes: the evaluator raises, Langfuse
  logs it and saves nothing, and the count says "not checked";
- a written, readable script: pass or fail.

The terminal summary is counted from the finished run's item results with the same function the
run evaluator uses (``tally_code_checks_of_item_results``), so the two always agree. Nothing is
read back from Langfuse.

The checks themselves are in ``code_checks``; nothing here decides pass or fail.
"""

from collections.abc import Callable, Sequence
from dataclasses import dataclass

from langfuse import Evaluation
from langfuse.experiment import ExperimentItemResult
from pydantic import TypeAdapter

from agents.scriptwriter.brief_to_model_input import validate_brief
from agents.scriptwriter.code_checks import (
    CODE_CHECK_NAMES,
    CheckResult,
    check_fact_tags_exist_in_brief,
    check_length_within_60_to_120_seconds,
    check_on_screen_text_is_short,
    check_voiceover_fits_frame_duration,
)
from agents.scriptwriter.script_form import ScriptFrame
from agents.scriptwriter.write_script import FailedScriptOutput, ScriptOutputForDatasetItem

PASS_VALUE = "pass"
FAIL_VALUE = "fail"
PASS_RATE_SUFFIX = "_pass_rate"
# The width the check names are padded to in the terminal, so the counts line up.
CHECK_NAME_COLUMN_WIDTH = 34

# Reads a saved output as either a written script or a failed one, by its "status".
SAVED_OUTPUT_READER: TypeAdapter[ScriptOutputForDatasetItem] = TypeAdapter(
    ScriptOutputForDatasetItem
)


# --- reading what Langfuse passes in --------------------------------------------------------------


def read_frames_of_written_script(output: object) -> list[ScriptFrame] | None:
    """The frames of the script in our task's output; None when no script was written.

    Raises ``ValueError`` (pydantic's ``ValidationError``) when the output can't be read.
    """
    saved_output = SAVED_OUTPUT_READER.validate_python(output)
    if isinstance(saved_output, FailedScriptOutput):
        return None
    return saved_output.script.frames


def read_fact_ids_in_brief(brief_as_given: object) -> set[str]:
    """The IDs of the facts in the brief the scriptwriter was given.

    Raises ``InvalidBriefError`` (a ``ValueError``) when the brief can't be read.
    """
    gated_brief = validate_brief(brief_as_given)
    return {fact.id for fact in gated_brief.claims}


def build_evaluation(check_result: CheckResult) -> Evaluation:
    """The check's result as a Langfuse evaluation: pass or fail, the reason, and the limit."""
    return Evaluation(
        name=check_result.check_name,
        value=PASS_VALUE if check_result.passed else FAIL_VALUE,
        data_type="CATEGORICAL",
        comment=check_result.reason,
        metadata={"limit": check_result.limit},
    )


def evaluate_written_script(
    output: object, run_check: Callable[[list[ScriptFrame]], CheckResult]
) -> list[Evaluation]:
    """One evaluation from running the check on the written script; none when none was written."""
    frames = read_frames_of_written_script(output)
    if frames is None:
        return []
    return [build_evaluation(run_check(frames))]


# --- the four item evaluators ---------------------------------------------------------------------
# Langfuse calls each with these keyword arguments and names its span after the function, so each
# check has its own plainly named function rather than one built in a loop.


def evaluate_fact_tags_exist_in_brief(
    *,
    input: object,
    output: object,
    expected_output: object,
    metadata: object,
    **unused_keyword_arguments: object,
) -> list[Evaluation]:
    """``fact_tags_exist_in_brief`` on one dataset item's script, against its brief."""

    def run_check(frames: list[ScriptFrame]) -> CheckResult:
        return check_fact_tags_exist_in_brief(frames, read_fact_ids_in_brief(input))

    return evaluate_written_script(output, run_check)


def evaluate_length_within_60_to_120_seconds(
    *,
    input: object,
    output: object,
    expected_output: object,
    metadata: object,
    **unused_keyword_arguments: object,
) -> list[Evaluation]:
    """``length_within_60_to_120_seconds`` on one dataset item's script."""
    return evaluate_written_script(output, check_length_within_60_to_120_seconds)


def evaluate_voiceover_fits_frame_duration(
    *,
    input: object,
    output: object,
    expected_output: object,
    metadata: object,
    **unused_keyword_arguments: object,
) -> list[Evaluation]:
    """``voiceover_fits_frame_duration`` on one dataset item's script."""
    return evaluate_written_script(output, check_voiceover_fits_frame_duration)


def evaluate_on_screen_text_is_short(
    *,
    input: object,
    output: object,
    expected_output: object,
    metadata: object,
    **unused_keyword_arguments: object,
) -> list[Evaluation]:
    """``on_screen_text_is_short`` on one dataset item's script."""
    return evaluate_written_script(output, check_on_screen_text_is_short)


# In the same order as CODE_CHECK_NAMES.
CODE_CHECK_EVALUATORS = (
    evaluate_fact_tags_exist_in_brief,
    evaluate_length_within_60_to_120_seconds,
    evaluate_voiceover_fits_frame_duration,
    evaluate_on_screen_text_is_short,
)


# --- counting the results -------------------------------------------------------------------------


@dataclass(frozen=True)
class CheckTally:
    """How one check went across a run's scripts."""

    check_name: str
    passed_count: int
    failed_count: int
    not_checked_count: int  # written scripts with no result for this check
    without_script_count: int  # briefs whose script was not written

    @property
    def checked_count(self) -> int:
        return self.passed_count + self.failed_count

    @property
    def written_count(self) -> int:
        return self.checked_count + self.not_checked_count

    @property
    def pass_rate(self) -> float | None:
        """The share of checked scripts that passed; None when none was checked."""
        if self.checked_count == 0:
            return None
        return self.passed_count / self.checked_count


def tally_code_checks_of_item_results(
    item_results: Sequence[ExperimentItemResult],
) -> tuple[CheckTally, ...]:
    """Count, for each check in order, its passes, fails, scripts not checked and briefs without
    a script, from a finished run's item results."""
    tallies: list[CheckTally] = []
    for check_name in CODE_CHECK_NAMES:
        tallies.append(tally_one_check(check_name, item_results))
    return tuple(tallies)


def tally_one_check(check_name: str, item_results: Sequence[ExperimentItemResult]) -> CheckTally:
    passed_count = failed_count = not_checked_count = without_script_count = 0
    for item_result in item_results:
        if not was_script_written(item_result.output):
            without_script_count += 1
            continue
        check_value = find_check_value(item_result.evaluations, check_name)
        if check_value == PASS_VALUE:
            passed_count += 1
        elif check_value == FAIL_VALUE:
            failed_count += 1
        else:
            not_checked_count += 1
    return CheckTally(
        check_name=check_name,
        passed_count=passed_count,
        failed_count=failed_count,
        not_checked_count=not_checked_count,
        without_script_count=without_script_count,
    )


def was_script_written(output: object) -> bool:
    """Whether the output is a written script (or one that can't be read, which still counts as
    written: its checks are "not checked"), rather than a failed brief."""
    try:
        return read_frames_of_written_script(output) is not None
    except ValueError:
        return True


def find_check_value(evaluations: Sequence[Evaluation], check_name: str) -> object:
    """The value of the check's evaluation; None when the check left none."""
    for evaluation in evaluations:
        if evaluation.name == check_name:
            return evaluation.value
    return None


# --- the run evaluator ----------------------------------------------------------------------------


def evaluate_code_check_pass_rates(
    *, item_results: list[ExperimentItemResult], **unused_keyword_arguments: object
) -> list[Evaluation]:
    """One ``<check>_pass_rate`` score per check for the whole run, with its counts as the
    comment. A check with nothing checked gets no score: there is nothing to divide."""
    evaluations: list[Evaluation] = []
    for tally in tally_code_checks_of_item_results(item_results):
        if tally.pass_rate is None:
            continue
        evaluations.append(
            Evaluation(
                name=f"{tally.check_name}{PASS_RATE_SUFFIX}",
                value=tally.pass_rate,
                data_type="NUMERIC",
                comment=describe_tally_counts(tally),
            )
        )
    return evaluations


def describe_tally_counts(tally: CheckTally) -> str:
    """For example "14 of 15 checked pass, 0 not checked, 0 without a script"."""
    return (
        f"{tally.passed_count} of {tally.checked_count} checked pass, "
        f"{tally.not_checked_count} not checked, "
        f"{tally.without_script_count} without a script"
    )


# --- the terminal summary -------------------------------------------------------------------------


def describe_check_tallies(tallies: tuple[CheckTally, ...]) -> list[str]:
    """The lines the commands print after a run: a header, then one line per check."""
    if not tallies:
        return []
    written_count = tallies[0].written_count
    without_script_count = tallies[0].without_script_count
    if written_count == 0:
        return [
            "Checks: no scripts were written, so nothing was checked "
            f"({without_script_count} without a script)"
        ]
    lines = [
        f"Checks ({count_scripts(written_count)} written, {without_script_count} without a script):"
    ]
    for tally in tallies:
        line = f"  {tally.check_name:<{CHECK_NAME_COLUMN_WIDTH}}"
        line += f"{tally.passed_count} of {tally.checked_count} pass"
        if tally.not_checked_count:
            line += f", {tally.not_checked_count} not checked"
        lines.append(line)
    return lines


def count_scripts(script_count: int) -> str:
    return f"{script_count} script" if script_count == 1 else f"{script_count} scripts"
