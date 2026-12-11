"""Tests for running the code checks inside a Langfuse experiment, and for counting the results.

The evaluators are called the way the Langfuse SDK calls them: with keyword arguments ``input``
(the dataset item's brief), ``output`` (our task's return value), ``expected_output`` and
``metadata``.
"""

import pytest
from langfuse import Evaluation
from langfuse.experiment import ExperimentItemResult
from pydantic import JsonValue

from agents.scriptwriter.code_check_evaluators import (
    CODE_CHECK_EVALUATORS,
    CheckTally,
    describe_check_tallies,
    evaluate_code_check_pass_rates,
    evaluate_fact_tags_exist_in_brief,
    evaluate_length_within_60_to_120_seconds,
    evaluate_on_screen_text_is_short,
    evaluate_voiceover_fits_frame_duration,
    tally_code_checks_of_item_results,
)
from agents.scriptwriter.code_checks import CODE_CHECK_NAMES
from agents.scriptwriter.script_form import ScriptFrame
from agents.scriptwriter.storyboard_markdown import build_storyboard_markdown
from agents.scriptwriter.write_script import FailedScriptOutput, ScriptOutput
from tests.scriptwriter.test_brief_to_model_input import airplane_mode_brief
from tests.scriptwriter.test_script_form import make_script_form
from tests.scriptwriter.test_storyboard_markdown import make_frame


def written_output(frames: list[ScriptFrame]) -> JsonValue:
    """A written script's output, as our task returns it to Langfuse."""
    script = make_script_form(message="m", arc="a", frames=frames)
    script_output = ScriptOutput(
        script=script, storyboard_markdown=build_storyboard_markdown(script)
    )
    output: JsonValue = script_output.model_dump(mode="json")
    return output


def failed_output() -> JsonValue:
    output: JsonValue = FailedScriptOutput(error_detail="credits (402)").model_dump(mode="json")
    return output


def sixty_second_script_with_a_missing_tag() -> list[ScriptFrame]:
    """20 frames of 3 s (60 s), with a short voiceover each; frame 2 tags C99, not in the brief."""
    frames = [make_frame(duration_seconds=3, voiceover="A short line.", facts=["C9"])] * 20
    frames[1] = make_frame(duration_seconds=3, voiceover="A short line.", facts=["C99"])
    return frames


# --- the four item evaluators ---------------------------------------------------------------------


def test_there_is_one_evaluator_per_check_in_the_checks_order() -> None:
    # One evaluator per check: the SDK drops all of an evaluator's results when it raises, so
    # one crashing check must not take the other three with it.
    assert (
        evaluate_fact_tags_exist_in_brief,
        evaluate_length_within_60_to_120_seconds,
        evaluate_voiceover_fits_frame_duration,
        evaluate_on_screen_text_is_short,
    ) == CODE_CHECK_EVALUATORS


def test_a_failing_check_becomes_a_fail_with_its_reason_and_limit() -> None:
    evaluations = evaluate_fact_tags_exist_in_brief(
        input=airplane_mode_brief(),
        output=written_output(sixty_second_script_with_a_missing_tag()),
        expected_output=None,
        metadata=None,
    )

    assert len(evaluations) == 1
    [evaluation] = evaluations
    assert evaluation.name == "fact_tags_exist_in_brief"
    assert evaluation.value == "fail"
    assert evaluation.data_type == "CATEGORICAL"
    assert evaluation.comment == "Frame 2 tags C99, which isn't in the brief"
    assert evaluation.metadata == {"limit": "every fact tag is a fact in the brief"}


def test_a_passing_check_becomes_a_pass_with_no_comment() -> None:
    [evaluation] = evaluate_length_within_60_to_120_seconds(
        input=airplane_mode_brief(),
        output=written_output(sixty_second_script_with_a_missing_tag()),
        expected_output=None,
        metadata=None,
    )

    assert evaluation.name == "length_within_60_to_120_seconds"
    assert evaluation.value == "pass"
    assert evaluation.comment is None
    assert evaluation.metadata == {"limit": "60 to 120 seconds"}


@pytest.mark.parametrize("evaluator_index", range(4))
def test_a_failed_output_gets_no_evaluation_from_any_check(evaluator_index: int) -> None:
    # Our task never raises, so Langfuse runs the evaluators on failed outputs too.
    evaluator = CODE_CHECK_EVALUATORS[evaluator_index]

    evaluations = evaluator(
        input=airplane_mode_brief(), output=failed_output(), expected_output=None, metadata=None
    )

    assert evaluations == []


def test_an_output_that_cant_be_read_raises_so_the_sdk_counts_it_not_checked() -> None:
    with pytest.raises(ValueError):
        evaluate_on_screen_text_is_short(
            input=airplane_mode_brief(),
            output={"status": "ok", "script": "not a script"},
            expected_output=None,
            metadata=None,
        )


def test_a_brief_that_cant_be_read_raises_for_the_fact_tags_check() -> None:
    with pytest.raises(ValueError):
        evaluate_fact_tags_exist_in_brief(
            input={"not": "a brief"},
            output=written_output(sixty_second_script_with_a_missing_tag()),
            expected_output=None,
            metadata=None,
        )


# --- counting the results -------------------------------------------------------------------------


def item_result(output: JsonValue, evaluations: list[Evaluation]) -> ExperimentItemResult:
    return ExperimentItemResult(
        item={"input": None}, output=output, evaluations=evaluations, trace_id=None
    )


def check_evaluation(check_name: str, value: str) -> Evaluation:
    return Evaluation(name=check_name, value=value, data_type="CATEGORICAL")


def all_four(value: str) -> list[Evaluation]:
    return [check_evaluation(check_name, value) for check_name in CODE_CHECK_NAMES]


def find_tally(tallies: tuple[CheckTally, ...], check_name: str) -> CheckTally:
    [tally] = [tally for tally in tallies if tally.check_name == check_name]
    return tally


def test_results_are_counted_per_check_as_pass_fail_not_checked_and_without_a_script() -> None:
    written = written_output(sixty_second_script_with_a_missing_tag())
    item_results = [
        item_result(written, all_four("pass")),
        # Its voiceover check failed, and its on-screen check crashed (no evaluation).
        item_result(
            written,
            [
                check_evaluation("fact_tags_exist_in_brief", "pass"),
                check_evaluation("length_within_60_to_120_seconds", "pass"),
                check_evaluation("voiceover_fits_frame_duration", "fail"),
            ],
        ),
        item_result(failed_output(), []),
    ]

    tallies = tally_code_checks_of_item_results(item_results)

    assert tuple(tally.check_name for tally in tallies) == CODE_CHECK_NAMES
    assert find_tally(tallies, "voiceover_fits_frame_duration") == CheckTally(
        check_name="voiceover_fits_frame_duration",
        passed_count=1,
        failed_count=1,
        not_checked_count=0,
        without_script_count=1,
    )
    on_screen_tally = find_tally(tallies, "on_screen_text_is_short")
    assert on_screen_tally.passed_count == 1
    assert on_screen_tally.not_checked_count == 1
    assert on_screen_tally.checked_count == 1
    assert on_screen_tally.pass_rate == 1.0


def test_the_pass_rate_is_none_when_nothing_was_checked() -> None:
    tallies = tally_code_checks_of_item_results([item_result(failed_output(), [])])

    assert find_tally(tallies, "fact_tags_exist_in_brief").pass_rate is None


# --- the run evaluator ----------------------------------------------------------------------------


def test_the_run_gets_one_pass_rate_per_check_with_its_counts() -> None:
    written = written_output(sixty_second_script_with_a_missing_tag())
    item_results = [
        item_result(written, all_four("pass")),
        item_result(
            written, [*all_four("pass")[:3], check_evaluation("on_screen_text_is_short", "fail")]
        ),
        item_result(failed_output(), []),
    ]

    evaluations = evaluate_code_check_pass_rates(item_results=item_results)

    assert [evaluation.name for evaluation in evaluations] == [
        f"{check_name}_pass_rate" for check_name in CODE_CHECK_NAMES
    ]
    on_screen_rate = evaluations[3]
    assert on_screen_rate.value == 0.5
    assert on_screen_rate.data_type == "NUMERIC"
    assert on_screen_rate.comment == "1 of 2 checked pass, 0 not checked, 1 without a script"


def test_a_run_with_nothing_checked_gets_no_pass_rates() -> None:
    assert evaluate_code_check_pass_rates(item_results=[item_result(failed_output(), [])]) == []


# --- the terminal summary -------------------------------------------------------------------------


def test_the_terminal_summary_has_a_header_and_one_line_per_check() -> None:
    written = written_output(sixty_second_script_with_a_missing_tag())
    tallies = tally_code_checks_of_item_results(
        [
            item_result(written, all_four("pass")),
            item_result(written, all_four("pass")[:3]),
            item_result(failed_output(), []),
        ]
    )

    assert describe_check_tallies(tallies) == [
        "Checks (2 scripts written, 1 without a script):",
        "  fact_tags_exist_in_brief          2 of 2 pass",
        "  length_within_60_to_120_seconds   2 of 2 pass",
        "  voiceover_fits_frame_duration     2 of 2 pass",
        "  on_screen_text_is_short           1 of 1 pass, 1 not checked",
    ]


def test_the_terminal_summary_says_when_nothing_was_checked() -> None:
    tallies = tally_code_checks_of_item_results([item_result(failed_output(), [])])

    assert describe_check_tallies(tallies) == [
        "Checks: no scripts were written, so nothing was checked (1 without a script)"
    ]
