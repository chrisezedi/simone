"""judge_test_run: one judge test's task, its marks and tallies, and the printed report.

Nothing here touches the network or a model: the judge is a fake LLM client.
"""

import asyncio
from dataclasses import replace

import pytest
from langfuse import Evaluation
from langfuse.api import DatasetItem
from langfuse.experiment import ExperimentItem, ExperimentItemResult
from pydantic import BaseModel

from scriptwriter.judge_test_run import (
    JudgedSetItem,
    JudgeTestRunDescription,
    NumberedSetItem,
    UnreadableSetItemError,
    build_judge_task,
    build_judge_test_report,
    evaluate_fails_caught_and_passes_kept,
    evaluate_verdict_and_agreement,
    judge_set_item_from_output,
    mark_agreement,
    pair_set_items_with_outputs,
    read_judge_test_set_items,
    tally_by_grader,
    tally_fails_and_passes,
)
from scriptwriter.script_judges import JudgeVerdict
from simone.costs import add_cost
from simone.llm.errors import LLMCallError, StepName
from simone.pipeline.prompt_store import FetchedPrompt

SET_NAME = "scriptwriter/judges/hook_grabs_attention/set-1"
HOOK_PROMPT = FetchedPrompt(
    name="scriptwriter-judges/hook_grabs_attention", version=3, text="You grade the hook."
)
SECRET_IN_ERROR = "secret response body sk-123"


def make_set_dataset_item(
    trace_id: str,
    *,
    key_grade: str,
    key_reason: str = "",
    graded_by: str = "gemini",
    judge_input: str | None = None,
) -> DatasetItem:
    return DatasetItem.model_validate(
        {
            "id": f"{SET_NAME}-{trace_id}",
            "status": "ACTIVE",
            "input": {"judge_input": judge_input or f"Frame 1\nScene: {trace_id}"},
            "expected_output": {"grade": key_grade, "reason": key_reason},
            "metadata": {
                "source_trace_id": trace_id,
                "source_run": "stress-run",
                "graded_by": graded_by,
            },
            "dataset_id": "set-dataset",
            "dataset_name": SET_NAME,
            "created_at": "2026-12-02T12:00:00Z",
            "updated_at": "2026-12-02T12:00:00Z",
            "media_references": [],
        }
    )


def judged_output(
    verdict: str, reason: str = "the judge's reason", ending_starts_at: str | None = None
) -> dict[str, object]:
    output: dict[str, object] = {
        "status": "judged",
        "verdict": verdict,
        "failed_condition": 1 if verdict == "fail" else None,
        "reason": reason,
    }
    if ending_starts_at is not None:
        output["ending_starts_at"] = ending_starts_at
    return output


def couldnt_judge_output() -> dict[str, object]:
    return {"status": "couldnt_judge", "error_detail": "openrouter:judge_hook: timeout (no status)"}


def set_item(
    number: int, key_grade: str, *, graded_by: str = "gemini", key_reason: str = ""
) -> NumberedSetItem:
    dataset_item = make_set_dataset_item(
        f"trace-{number}", key_grade=key_grade, key_reason=key_reason, graded_by=graded_by
    )
    return replace(read_judge_test_set_items([dataset_item])[0], number=number)


def judged(
    number: int,
    key_grade: str,
    judge_grade: str | None,
    *,
    graded_by: str = "gemini",
    key_reason: str = "",
    judge_reason: str = "the judge's reason",
    judge_ending_starts_at: str | None = None,
) -> JudgedSetItem:
    output = (
        couldnt_judge_output()
        if judge_grade is None
        else judged_output(judge_grade, judge_reason, judge_ending_starts_at)
    )
    return judge_set_item_from_output(
        set_item(number, key_grade, graded_by=graded_by, key_reason=key_reason), output
    )


# --- reading the set ------------------------------------------------------------------------------


def test_set_items_are_numbered_in_set_order_with_their_key_and_grader() -> None:
    set_items = read_judge_test_set_items(
        [
            make_set_dataset_item(
                "trace-a", key_grade="fail", key_reason="no hook", graded_by="owner"
            ),
            make_set_dataset_item("trace-b", key_grade="pass"),
        ]
    )
    assert [(s.number, s.source_trace_id, s.key_grade, s.graded_by) for s in set_items] == [
        (1, "trace-a", "fail", "owner"),
        (2, "trace-b", "pass", "gemini"),
    ]
    assert set_items[0].key_reason == "no hook"


def test_an_unreadable_set_item_is_refused_naming_it() -> None:
    broken = make_set_dataset_item("trace-a", key_grade="maybe")
    with pytest.raises(UnreadableSetItemError, match="trace-a"):
        read_judge_test_set_items([broken])


# --- marks and tallies ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("key_grade", "judge_grade", "expected_mark"),
    [
        ("pass", "pass", "agree"),
        ("fail", "fail", "agree"),
        ("fail", "pass", "false_pass"),
        ("pass", "fail", "false_fail"),
    ],
)
def test_marks(key_grade: str, judge_grade: str, expected_mark: str) -> None:
    assert judged(1, key_grade, judge_grade).agreement == expected_mark


def test_mark_agreement_compares_the_key_with_the_judge() -> None:
    assert mark_agreement("fail", "pass") == "false_pass"
    assert mark_agreement("pass", "fail") == "false_fail"
    assert mark_agreement("pass", "pass") == "agree"


def test_fails_caught_and_passes_kept_leave_out_couldnt_judge() -> None:
    tally = tally_fails_and_passes(
        [
            judged(1, "fail", "fail"),
            judged(2, "fail", "pass"),
            judged(3, "fail", None),
            judged(4, "pass", "pass"),
            judged(5, "pass", "fail"),
            judged(6, "pass", "pass"),
            judged(7, "pass", None),
        ]
    )
    assert (tally.fails_caught, tally.key_fails_judged) == (1, 2)
    assert (tally.passes_kept, tally.key_passes_judged) == (2, 3)
    assert tally.fails_caught_rate == pytest.approx(0.5)
    assert tally.passes_kept_rate == pytest.approx(2 / 3)
    assert tally.couldnt_judge_count == 2
    assert tally.key_fails_in_set == 3


def test_a_set_with_no_fails_has_no_fails_caught_rate() -> None:
    tally = tally_fails_and_passes([judged(1, "pass", "pass")])
    assert tally.fails_caught_rate is None
    assert tally.passes_kept_rate == 1.0


def test_tallies_are_split_by_grader() -> None:
    by_grader = tally_by_grader(
        [
            judged(1, "fail", "fail", graded_by="owner"),
            judged(2, "fail", "pass", graded_by="owner"),
            judged(3, "pass", "pass", graded_by="gemini"),
            judged(4, "fail", "fail", graded_by="gemini"),
        ]
    )
    assert list(by_grader) == ["gemini", "owner"]
    assert (by_grader["owner"].fails_caught, by_grader["owner"].key_fails_judged) == (1, 2)
    assert (by_grader["gemini"].passes_kept, by_grader["gemini"].key_passes_judged) == (1, 1)


def test_a_set_item_without_a_result_counts_as_couldnt_judge() -> None:
    set_items = read_judge_test_set_items(
        [
            make_set_dataset_item("trace-a", key_grade="fail"),
            make_set_dataset_item("trace-b", key_grade="pass"),
        ]
    )
    paired = pair_set_items_with_outputs(set_items, {set_items[1].item_id: judged_output("pass")})
    assert [p.judge_grade for p in paired] == [None, "pass"]
    assert paired[0].couldnt_judge_detail is not None


# --- the task -------------------------------------------------------------------------------------


class FakeJudgeClient:
    """Answers every judge call with the same verdict, or raises the error it is given."""

    def __init__(self, verdict: JudgeVerdict | None = None, error: Exception | None = None) -> None:
        self.verdict = verdict
        self.error = error
        self.cost_per_call_usd: float | None = None
        self.calls: list[tuple[StepName, str, str]] = []

    def structured[T: BaseModel](
        self, step: StepName, *, system: str, user: str, schema: type[T]
    ) -> T:
        self.calls.append((step, system, user))
        add_cost("llm", self.cost_per_call_usd)
        if self.error is not None:
            raise self.error
        assert self.verdict is not None
        return schema.model_validate(self.verdict.model_dump())


def run_task(client: FakeJudgeClient, item: ExperimentItem) -> object:
    task = build_judge_task("hook_grabs_attention", llm_client=client, prompt=HOOK_PROMPT)
    result = task(item=item)
    assert asyncio.iscoroutine(result)
    return asyncio.run(result)


def test_the_task_judges_the_items_judge_input_with_the_prompt() -> None:
    verdict = JudgeVerdict(
        verdict="fail", failed_condition=2, reason='"Hello" is not a hook', ending_starts_at=None
    )
    client = FakeJudgeClient(verdict=verdict)
    output = run_task(
        client, make_set_dataset_item("trace-a", key_grade="fail", judge_input="Frame 1 text")
    )
    assert client.calls == [("judge_hook_grabs_attention", "You grade the hook.", "Frame 1 text")]
    assert output == {
        "status": "judged",
        "verdict": "fail",
        "failed_condition": 2,
        "reason": '"Hello" is not a hook',
        "ending_starts_at": None,
    }


def test_the_task_output_includes_the_judges_ending_start() -> None:
    verdict = JudgeVerdict(
        verdict="pass",
        failed_condition=None,
        reason="the ending lands",
        ending_starts_at="So next time you",
    )
    output = run_task(
        FakeJudgeClient(verdict=verdict), make_set_dataset_item("t", key_grade="pass")
    )
    assert isinstance(output, dict)
    assert output["ending_starts_at"] == "So next time you"


def test_an_output_saved_without_an_ending_start_still_reads() -> None:
    judged_set_item = judge_set_item_from_output(set_item(1, "pass"), judged_output("pass"))
    assert judged_set_item.judge_grade == "pass"
    assert judged_set_item.judge_ending_starts_at is None


def test_an_output_with_an_ending_start_keeps_it() -> None:
    output = judged_output("fail", ending_starts_at="So next time you")
    judged_set_item = judge_set_item_from_output(set_item(1, "pass"), output)
    assert judged_set_item.judge_ending_starts_at == "So next time you"


def test_a_failed_judge_call_becomes_couldnt_judge_without_leaking_error_text() -> None:
    client = FakeJudgeClient(error=RuntimeError(SECRET_IN_ERROR))
    output = run_task(client, make_set_dataset_item("trace-a", key_grade="fail"))
    assert output == {"status": "couldnt_judge", "error_detail": "RuntimeError"}


def test_an_llm_call_error_keeps_its_safe_detail() -> None:
    error = LLMCallError("judge_hook_grabs_attention", "timeout", SECRET_IN_ERROR)
    output = run_task(FakeJudgeClient(error=error), make_set_dataset_item("t", key_grade="pass"))
    assert output == {"status": "couldnt_judge", "error_detail": error.error_detail()}
    assert SECRET_IN_ERROR not in str(output)


def test_an_item_that_is_not_a_set_item_becomes_couldnt_judge() -> None:
    output = run_task(FakeJudgeClient(), {"input": "plain data"})
    assert isinstance(output, dict) and output["status"] == "couldnt_judge"


# --- the evaluators -------------------------------------------------------------------------------


def evaluate_item(output: object, key_grade: str, key_reason: str = "") -> list[Evaluation]:
    dataset_item = make_set_dataset_item("trace-a", key_grade=key_grade, key_reason=key_reason)
    return evaluate_verdict_and_agreement(
        input=dataset_item.input,
        output=output,
        expected_output=dataset_item.expected_output,
        metadata=dataset_item.metadata,
    )


def test_the_item_evaluator_writes_verdict_and_agreement_with_the_judges_reason() -> None:
    evaluations = evaluate_item(judged_output("pass", "it opens with a question"), "fail", "dull")
    assert [(e.name, e.value, e.data_type) for e in evaluations] == [
        ("verdict", "pass", "CATEGORICAL"),
        ("agreement", "false_pass", "CATEGORICAL"),
    ]
    assert evaluations[0].comment == "it opens with a question"
    assert (
        evaluations[1].comment is not None and "it opens with a question" in evaluations[1].comment
    )


def test_the_item_evaluator_writes_nothing_for_couldnt_judge() -> None:
    assert evaluate_item(couldnt_judge_output(), "fail") == []


def item_result(dataset_item: DatasetItem, output: object) -> ExperimentItemResult:
    return ExperimentItemResult(item=dataset_item, output=output, evaluations=[], trace_id=None)


def test_the_run_evaluator_writes_fails_caught_and_passes_kept() -> None:
    evaluations = evaluate_fails_caught_and_passes_kept(
        item_results=[
            item_result(make_set_dataset_item("a", key_grade="fail"), judged_output("fail")),
            item_result(make_set_dataset_item("b", key_grade="fail"), judged_output("pass")),
            item_result(make_set_dataset_item("c", key_grade="pass"), judged_output("pass")),
            item_result(make_set_dataset_item("d", key_grade="pass"), couldnt_judge_output()),
        ]
    )
    values = {e.name: (e.value, e.data_type) for e in evaluations}
    assert values == {"fails_caught": (0.5, "NUMERIC"), "passes_kept": (1.0, "NUMERIC")}


def test_the_run_evaluator_skips_a_rate_with_nothing_to_count() -> None:
    evaluations = evaluate_fails_caught_and_passes_kept(
        item_results=[
            item_result(make_set_dataset_item("c", key_grade="pass"), judged_output("pass")),
        ]
    )
    assert [e.name for e in evaluations] == ["passes_kept"]


# --- the report -----------------------------------------------------------------------------------

DESCRIPTION = JudgeTestRunDescription(
    judge_name="hook_grabs_attention",
    prompt_version=3,
    model="anthropic/claude-sonnet-5.5",
    set_name=SET_NAME,
    set_number=1,
)


def trace_url_for(trace_id: str) -> str:
    return f"https://langfuse.example/project/p1/traces/{trace_id}"


def report(judged_items: list[JudgedSetItem], cost_usd: float | None = 0.0123) -> str:
    return "\n".join(
        build_judge_test_report(
            DESCRIPTION,
            judged_items,
            cost_usd=cost_usd,
            run_link="https://langfuse.example/run",
            langfuse_trace_url_for=trace_url_for,
        )
    )


def test_the_report_header_names_judge_prompt_model_and_set() -> None:
    text = report([judged(1, "fail", "fail"), judged(2, "pass", "pass")])
    assert text.splitlines()[0] == (
        "Judge: hook_grabs_attention · prompt v3 · anthropic/claude-sonnet-5.5 · "
        "test set 1 (2 scripts, 1 fails)"
    )


def test_the_report_shows_the_bars_and_the_few_fails_note() -> None:
    text = report([judged(1, "fail", "fail"), judged(2, "fail", "pass"), judged(3, "pass", "pass")])
    fails_line = next(line for line in text.splitlines() if "fails caught" in line)
    assert "1 of 2" in fails_line and "(50%)" in fails_line and "bar 90%" in fails_line
    assert "MISSED" in fails_line
    assert "(below 10 fails, 90% means every fail)" in fails_line
    passes_line = next(line for line in text.splitlines() if "passes kept" in line)
    assert "1 of 1" in passes_line and "ok" in passes_line
    in_set_line = next(line for line in text.splitlines() if "fails in set" in line)
    assert "2" in in_set_line and "bar 5" in in_set_line and "too few" in in_set_line


def test_the_few_fails_note_goes_away_at_10_fails() -> None:
    text = report([judged(n, "fail", "fail") for n in range(1, 11)])
    assert "below 10 fails" not in text
    in_set_line = next(line for line in text.splitlines() if "fails in set" in line)
    assert "ok" in in_set_line


def test_the_report_says_it_is_an_improving_run_and_optimistic() -> None:
    text = report([judged(1, "fail", "fail")])
    assert "Improving run: one run; this can't make a judge trusted (use the final check)" in text
    assert (
        "Optimistic: these scripts were also used to improve the judge; "
        "there is no held-back set yet."
    ) in text


def test_the_report_shows_the_by_grader_table() -> None:
    text = report(
        [
            judged(1, "fail", "fail", graded_by="owner"),
            judged(2, "pass", "pass", graded_by="gemini"),
            judged(3, "pass", "fail", graded_by="gemini"),
        ]
    )
    lines = text.splitlines()
    table_start = lines.index(next(line for line in lines if line.startswith("By grader")))
    assert "fails caught" in lines[table_start] and "passes kept" in lines[table_start]
    gemini_line = next(line for line in lines if line.strip().startswith("gemini"))
    owner_line = next(line for line in lines if line.strip().startswith("owner"))
    assert "0 of 0" in gemini_line and "1 of 2" in gemini_line
    assert "1 of 1" in owner_line and "0 of 0" in owner_line


def test_every_disagreement_shows_both_reasons_and_a_trace_link() -> None:
    text = report(
        [
            judged(1, "fail", "fail"),
            judged(2, "fail", "pass", key_reason="opens on a date", judge_reason="a bold claim"),
            judged(3, "pass", "fail", key_reason="", judge_reason='"Hi" is not a hook'),
        ]
    )
    disagreements = text[text.index("Disagreements") :]
    assert "Script 1 " not in disagreements
    assert "Script 2" in disagreements and "Script 3" in disagreements
    assert "key: fail   judge: pass" in disagreements
    assert "opens on a date" in disagreements and "a bold claim" in disagreements
    assert "key reason: (none)" in disagreements and '"Hi" is not a hook' in disagreements
    assert trace_url_for("trace-2") in disagreements and trace_url_for("trace-3") in disagreements


def test_a_disagreement_shows_the_judges_ending_start_when_it_has_one() -> None:
    text = report(
        [
            judged(1, "pass", "fail", judge_reason="it trails off"),
            judged(2, "fail", "pass", judge_reason="it lands", judge_ending_starts_at="So try it"),
        ]
    )
    disagreements = text[text.index("Disagreements") :].splitlines()
    reason_line = disagreements.index("     judge reason: it lands")
    assert disagreements[reason_line + 1] == '     judge\'s ending starts at: "So try it"'
    assert sum("judge's ending starts at" in line for line in disagreements) == 1


def test_a_disagreement_without_an_ending_start_has_no_ending_line() -> None:
    text = report([judged(1, "pass", "fail", judge_reason="it trails off")])
    assert "ending starts at" not in text


def test_no_disagreements_says_so() -> None:
    assert "Disagreements: none" in report([judged(1, "fail", "fail")])


def test_couldnt_judge_is_counted_and_left_out_of_the_rates() -> None:
    text = report([judged(1, "fail", "fail"), judged(2, "fail", None), judged(3, "pass", None)])
    fails_line = next(line for line in text.splitlines() if "fails caught" in line)
    assert "1 of 1" in fails_line
    assert "Couldn't judge: 2 scripts (left out of both rates)" in text
    assert "Script 2" in text[text.index("Couldn't judge") :]


def test_a_set_with_no_fails_reports_no_rate() -> None:
    text = report([judged(1, "pass", "pass")])
    fails_line = next(line for line in text.splitlines() if "fails caught" in line)
    assert "0 of 0" in fails_line and "n/a" in fails_line


def test_the_report_shows_the_judges_cost_and_the_run() -> None:
    text = report([judged(1, "fail", "fail")], cost_usd=0.0123)
    assert "Judges' cost: $0.0123" in text
    assert "Run: https://langfuse.example/run" in text
    assert "Judges' cost: unknown" in report([judged(1, "fail", "fail")], cost_usd=None)
