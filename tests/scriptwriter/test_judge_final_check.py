"""judge_final_check: scoring a judge's five runs on its set, and the final-check report.

Nothing here touches the network or a model: each run is a list of judged set items built here.
"""

from collections.abc import Sequence

import pytest

from agents.scriptwriter.judge_final_check import (
    FinalCheckDescription,
    FinalCheckResult,
    build_final_check_report,
    check_final_runs,
)
from agents.scriptwriter.judge_test_run import (
    JudgedSetItem,
    JudgeTestRunDescription,
    NumberedSetItem,
)

SET_NAME = "scriptwriter/judges/hook_grabs_attention/set-3"
DESCRIPTION = FinalCheckDescription(
    run_description=JudgeTestRunDescription(
        judge_name="hook_grabs_attention",
        prompt_version=3,
        model="anthropic/claude-sonnet-5.5",
        set_name=SET_NAME,
        set_number=3,
    ),
    reasoning_effort="medium",
)
COULDNT_JUDGE = None


def make_set_item(
    number: int, key_grade: str, *, graded_by: str = "gemini", key_reason: str = ""
) -> NumberedSetItem:
    if key_grade not in ("pass", "fail"):
        raise ValueError(key_grade)
    return NumberedSetItem(
        item_id=f"{SET_NAME}-trace-{number}",
        number=number,
        judge_input=f"Frame 1\nScene: script {number}",
        key_grade="pass" if key_grade == "pass" else "fail",
        key_reason=key_reason,
        source_trace_id=f"trace-{number}",
        source_run="stress-run",
        graded_by=graded_by,
    )


def judge_one_run(
    set_items: Sequence[NumberedSetItem],
    grades_in_set_order: Sequence[str | None],
    *,
    reason_of_run: str = "the judge's reason",
    ending_starts_at_of_run: str | None = None,
) -> list[JudgedSetItem]:
    """One run: each set item with the grade given (``None`` is couldn't judge)."""
    judged_set_items: list[JudgedSetItem] = []
    for set_item, grade in zip(set_items, grades_in_set_order, strict=True):
        if grade is None:
            judged_set_items.append(JudgedSetItem(set_item, None, None, "timeout (no status)"))
        elif grade == "pass":
            judged_set_items.append(
                JudgedSetItem(set_item, "pass", reason_of_run, None, ending_starts_at_of_run)
            )
        else:
            judged_set_items.append(
                JudgedSetItem(set_item, "fail", reason_of_run, None, ending_starts_at_of_run)
            )
    return judged_set_items


def runs_where_every_script_gets_the_same_answer(
    set_items: Sequence[NumberedSetItem], grades_in_set_order: Sequence[str | None]
) -> list[list[JudgedSetItem]]:
    return [judge_one_run(set_items, grades_in_set_order) for _ in range(5)]


def trace_url_for(trace_id: str) -> str:
    return f"https://langfuse.example/project/p1/traces/{trace_id}"


RUN_LINKS = [f"https://langfuse.example/run-{run}" for run in range(1, 6)]


def report(result: FinalCheckResult, cost_usd: float | None = 0.5) -> str:
    return "\n".join(
        build_final_check_report(
            DESCRIPTION,
            result,
            cost_usd=cost_usd,
            run_links=RUN_LINKS,
            langfuse_trace_url_for=trace_url_for,
        )
    )


def line_containing(text: str, words: str) -> str:
    return next(line for line in text.splitlines() if words in line)


def perfect_set(fail_count: int, pass_count: int) -> list[NumberedSetItem]:
    fails = [make_set_item(number, "fail") for number in range(1, fail_count + 1)]
    passes = [
        make_set_item(number, "pass")
        for number in range(fail_count + 1, fail_count + pass_count + 1)
    ]
    return fails + passes


def key_grades(set_items: Sequence[NumberedSetItem]) -> list[str | None]:
    return [set_item.key_grade for set_item in set_items]


# --- scoring five runs ----------------------------------------------------------------------------


def test_a_three_to_two_script_counts_its_majority_and_flipped() -> None:
    set_items = [make_set_item(1, "fail")]
    runs = [judge_one_run(set_items, [grade]) for grade in ("fail", "pass", "fail", "pass", "fail")]
    result = check_final_runs(set_items, runs)
    script = result.scripts_across_runs[0]
    assert script.majority_grade == "fail"
    assert script.flipped
    assert result.majority_tally.fails_caught == 1
    assert result.flipped_count == 1


def test_no_majority_counts_as_a_miss_not_left_out() -> None:
    set_items = [make_set_item(1, "fail"), make_set_item(2, "pass")]
    no_majority = ["pass", "pass", "fail", "fail", COULDNT_JUDGE]
    runs = [judge_one_run(set_items, [grade, "pass"]) for grade in no_majority]
    result = check_final_runs(set_items, runs)
    assert result.scripts_across_runs[0].majority_grade is None
    assert result.majority_tally.fails_caught == 0
    assert result.majority_tally.key_fails_judged == 1
    assert result.majority_tally.fails_caught_rate == 0.0


def test_three_couldnt_judge_answers_are_no_majority_and_a_miss() -> None:
    set_items = [make_set_item(1, "pass")]
    grades = [COULDNT_JUDGE, COULDNT_JUDGE, COULDNT_JUDGE, "pass", "pass"]
    result = check_final_runs(set_items, [judge_one_run(set_items, [grade]) for grade in grades])
    assert result.scripts_across_runs[0].majority_grade is None
    assert result.majority_tally.passes_kept == 0
    assert result.majority_tally.key_passes_judged == 1


def test_one_couldnt_judge_flips_the_script_and_the_rest_give_the_majority() -> None:
    set_items = [make_set_item(1, "pass")]
    grades = ["pass", "pass", COULDNT_JUDGE, "pass", "pass"]
    result = check_final_runs(set_items, [judge_one_run(set_items, [grade]) for grade in grades])
    script = result.scripts_across_runs[0]
    assert script.flipped
    assert script.majority_grade == "pass"
    assert result.majority_tally.passes_kept == 1


def test_five_couldnt_judge_answers_still_count_as_flipped() -> None:
    set_items = [make_set_item(1, "pass")]
    result = check_final_runs(set_items, [judge_one_run(set_items, [COULDNT_JUDGE])] * 5)
    assert result.scripts_across_runs[0].flipped
    assert result.scripts_across_runs[0].majority_grade is None


def test_a_set_item_missing_from_a_run_is_couldnt_judge_in_that_run() -> None:
    set_items = [make_set_item(1, "pass"), make_set_item(2, "pass")]
    full_run = judge_one_run(set_items, ["pass", "pass"])
    run_missing_script_2 = full_run[:1]
    result = check_final_runs(set_items, [full_run] * 4 + [run_missing_script_2])
    script_2 = result.scripts_across_runs[1]
    assert script_2.verdicts == ("pass", "pass", "pass", "pass", "couldn't judge")
    assert script_2.flipped


def test_runs_are_matched_by_set_item_not_by_position() -> None:
    set_items = [make_set_item(1, "fail"), make_set_item(2, "pass")]
    in_set_order = judge_one_run(set_items, ["fail", "pass"])
    reversed_run = list(reversed(in_set_order))
    result = check_final_runs(set_items, [in_set_order, reversed_run] * 2 + [in_set_order])
    assert [script.flipped for script in result.scripts_across_runs] == [False, False]


def test_no_runs_is_refused() -> None:
    with pytest.raises(ValueError, match="run"):
        check_final_runs([make_set_item(1, "pass")], [])


def test_every_bar_met_is_trusted() -> None:
    set_items = perfect_set(fail_count=5, pass_count=15)
    result = check_final_runs(
        set_items, runs_where_every_script_gets_the_same_answer(set_items, key_grades(set_items))
    )
    assert result.is_trusted
    assert not result.is_trusted_on_few_fails
    assert result.missed_bars == ()


def test_a_flip_rate_over_five_percent_is_not_trusted_naming_it() -> None:
    set_items = perfect_set(fail_count=10, pass_count=10)
    steady = key_grades(set_items)
    # Scripts 11 and 12 (key pass) flip 4 to 1, so the majority is still right: 2 of 20 = 10%.
    flipping = ["fail", "fail", *steady[12:]]
    runs = [judge_one_run(set_items, steady) for _ in range(4)]
    runs.append(judge_one_run(set_items, [*steady[:10], *flipping]))
    result = check_final_runs(set_items, runs)
    assert result.flip_rate == pytest.approx(0.10)
    assert not result.is_trusted
    assert not result.is_trusted_on_few_fails
    assert result.missed_bars == ("flip rate",)
    assert 'Not trusted: misses "flip rate".' in report(result)


def test_one_flip_in_twenty_one_scripts_meets_the_bar() -> None:
    set_items = perfect_set(fail_count=11, pass_count=10)
    steady = key_grades(set_items)
    runs = [judge_one_run(set_items, steady) for _ in range(4)]
    runs.append(judge_one_run(set_items, ["pass", *steady[1:]]))
    result = check_final_runs(set_items, runs)
    assert result.is_trusted
    flip_line = line_containing(report(result), "flip rate")
    assert "1 of 21" in flip_line and "(5%)" in flip_line and "bar 5%" in flip_line
    assert flip_line.rstrip().endswith("ok")


def test_fewer_than_five_fails_with_every_other_bar_met_is_trusted_on_few_fails() -> None:
    set_items = perfect_set(fail_count=3, pass_count=10)
    result = check_final_runs(
        set_items, runs_where_every_script_gets_the_same_answer(set_items, key_grades(set_items))
    )
    assert not result.is_trusted
    assert result.is_trusted_on_few_fails
    assert result.missed_bars == ("fails in set",)
    assert "Trusted on few fails (3) once the three stress rounds are done" in report(result)


def test_few_fails_and_another_missed_bar_is_plainly_not_trusted() -> None:
    set_items = perfect_set(fail_count=3, pass_count=10)
    grades = key_grades(set_items)
    grades[0] = "pass"
    result = check_final_runs(
        set_items, runs_where_every_script_gets_the_same_answer(set_items, grades)
    )
    assert not result.is_trusted
    assert not result.is_trusted_on_few_fails
    assert result.missed_bars == ("fails caught", "fails in set")
    assert 'Not trusted: misses "fails caught", "fails in set".' in report(result)


def test_a_set_with_no_fails_misses_fails_caught() -> None:
    set_items = perfect_set(fail_count=0, pass_count=5)
    result = check_final_runs(
        set_items, runs_where_every_script_gets_the_same_answer(set_items, key_grades(set_items))
    )
    assert result.missed_bars == ("fails caught", "fails in set")


# --- the report -----------------------------------------------------------------------------------


def trusted_result() -> FinalCheckResult:
    set_items = perfect_set(fail_count=11, pass_count=10)
    return check_final_runs(
        set_items, runs_where_every_script_gets_the_same_answer(set_items, key_grades(set_items))
    )


def test_the_report_opens_with_the_header_and_the_run_count() -> None:
    lines = report(trusted_result()).splitlines()
    assert lines[0] == (
        "Judge: hook_grabs_attention · prompt v3 · anthropic/claude-sonnet-5.5 · "
        "test set 3 (21 scripts, 11 fails)"
    )
    assert lines[1] == "Final check: 5 runs"


def test_the_report_shows_the_four_bars_in_order() -> None:
    lines = report(trusted_result()).splitlines()
    assert [line.split()[0:2] for line in lines[2:6]] == [
        ["fails", "caught"],
        ["passes", "kept"],
        ["flip", "rate"],
        ["fails", "in"],
    ]
    assert "11 of 11" in lines[2] and "(100%)" in lines[2] and "ok" in lines[2]
    assert "0 of 21" in lines[4] and "(0%)" in lines[4] and "bar 5%" in lines[4]


def test_the_report_keeps_the_few_fails_note_on_the_fails_line() -> None:
    set_items = perfect_set(fail_count=3, pass_count=10)
    result = check_final_runs(
        set_items, runs_where_every_script_gets_the_same_answer(set_items, key_grades(set_items))
    )
    fails_line = line_containing(report(result), "fails caught")
    assert "(below 10 fails, 90% means every fail)" in fails_line


def test_a_trusted_report_says_so_and_prints_the_lock_entry() -> None:
    text = report(trusted_result())
    lines = text.splitlines()
    assert "Trusted." in lines
    assert (
        "Optimistic: these scripts were also used to improve the judge; "
        "there is no held-back set yet."
    ) in lines
    entry_start = lines.index('"hook_grabs_attention": LockedScriptJudge(')
    assert lines[entry_start : entry_start + 4] == [
        '"hook_grabs_attention": LockedScriptJudge(',
        '    prompt_version=3, model="anthropic/claude-sonnet-5.5", reasoning_effort="medium",',
        "    test_set=3, fails_in_test_set=11,",
        "),",
    ]


def test_the_lock_entry_is_printed_on_few_fails_but_not_when_untrusted() -> None:
    few_fails_set = perfect_set(fail_count=3, pass_count=10)
    few_fails = check_final_runs(
        few_fails_set,
        runs_where_every_script_gets_the_same_answer(few_fails_set, key_grades(few_fails_set)),
    )
    assert "    test_set=3, fails_in_test_set=3," in report(few_fails).splitlines()
    untrusted_set = perfect_set(fail_count=10, pass_count=10)
    grades = key_grades(untrusted_set)
    grades[0] = "pass"
    grades[1] = "pass"
    untrusted = check_final_runs(
        untrusted_set, runs_where_every_script_gets_the_same_answer(untrusted_set, grades)
    )
    assert "LockedScriptJudge" not in report(untrusted)


def test_flipped_scripts_are_listed_with_their_verdicts_in_run_order() -> None:
    set_items = [make_set_item(1, "pass"), make_set_item(2, "fail")]
    script_1_grades = ["pass", "fail", "pass", COULDNT_JUDGE, "fail"]
    runs = [judge_one_run(set_items, [grade, "fail"]) for grade in script_1_grades]
    text = report(check_final_runs(set_items, runs))
    flipped = text[text.index("Scripts that flipped") :]
    assert "Script 1   key: pass   pass  fail  pass  couldn't judge  fail" in flipped
    assert trace_url_for("trace-1") in flipped
    assert "Script 2 " not in flipped.split("\n\n")[0]


def test_no_flipped_scripts_says_so() -> None:
    assert "Scripts that flipped: none" in report(trusted_result())


def test_the_by_grader_table_counts_majority_answers() -> None:
    set_items = [
        make_set_item(1, "fail", graded_by="owner"),
        make_set_item(2, "fail", graded_by="owner"),
        make_set_item(3, "pass", graded_by="gemini"),
    ]
    # Script 1: fail 3 of 5 (caught). Script 2: no majority (a miss). Script 3: pass 4 of 5.
    runs = [
        judge_one_run(set_items, ["fail", "fail", "pass"]),
        judge_one_run(set_items, ["fail", "fail", "pass"]),
        judge_one_run(set_items, ["fail", "pass", "pass"]),
        judge_one_run(set_items, ["pass", "pass", "pass"]),
        judge_one_run(set_items, ["pass", COULDNT_JUDGE, "fail"]),
    ]
    text = report(check_final_runs(set_items, runs))
    owner_line = next(line for line in text.splitlines() if line.strip().startswith("owner"))
    gemini_line = next(line for line in text.splitlines() if line.strip().startswith("gemini"))
    assert "1 of 2" in owner_line and "0 of 0" in owner_line
    assert "0 of 0" in gemini_line and "1 of 1" in gemini_line


def test_a_disagreement_shows_the_key_reason_and_a_reason_from_a_majority_run() -> None:
    set_items = [make_set_item(1, "fail", key_reason="opens on a date")]
    runs = [
        judge_one_run(set_items, ["fail"], reason_of_run="minority reason"),
        judge_one_run(set_items, ["pass"], reason_of_run="a bold claim"),
        judge_one_run(set_items, ["pass"], reason_of_run="a bold claim again"),
        judge_one_run(set_items, ["fail"], reason_of_run="minority reason"),
        judge_one_run(set_items, ["pass"], reason_of_run="a bold claim, third"),
    ]
    text = report(check_final_runs(set_items, runs))
    disagreements = text[text.index("Disagreements") :]
    assert "Script 1   key: fail   majority: pass (3 of 5)" in disagreements
    assert "judge reason: a bold claim" in disagreements
    assert "minority reason" not in disagreements
    assert "key reason: opens on a date" in disagreements
    assert trace_url_for("trace-1") in disagreements


def test_a_disagreement_shows_the_ending_start_of_the_majority_run_that_gave_the_reason() -> None:
    set_items = [make_set_item(1, "fail")]
    runs = [
        judge_one_run(
            set_items, ["fail"], reason_of_run="minority", ending_starts_at_of_run="Minority words"
        ),
        judge_one_run(
            set_items, ["pass"], reason_of_run="a bold claim", ending_starts_at_of_run="So try it"
        ),
        judge_one_run(set_items, ["pass"], ending_starts_at_of_run="Later words"),
        judge_one_run(set_items, ["fail"], ending_starts_at_of_run="Minority words"),
        judge_one_run(set_items, ["pass"], ending_starts_at_of_run="Later words"),
    ]
    text = report(check_final_runs(set_items, runs))
    disagreements = text[text.index("Disagreements") :].splitlines()
    reason_line = disagreements.index("     judge reason: a bold claim")
    assert disagreements[reason_line + 1] == '     judge\'s ending starts at: "So try it"'
    assert not any("Minority words" in line or "Later words" in line for line in disagreements)


def test_a_disagreement_without_an_ending_start_has_no_ending_line() -> None:
    set_items = [make_set_item(1, "fail")]
    runs = [judge_one_run(set_items, ["pass"]) for _ in range(5)]
    assert "ending starts at" not in report(check_final_runs(set_items, runs))


def test_no_disagreements_says_so() -> None:
    assert "Disagreements: none" in report(trusted_result())


def test_scripts_with_no_majority_and_couldnt_judge_counts_are_listed() -> None:
    set_items = [make_set_item(1, "fail"), make_set_item(2, "pass")]
    runs = [
        judge_one_run(set_items, [grade, script_2_grade])
        for grade, script_2_grade in zip(
            ["pass", "pass", "fail", "fail", COULDNT_JUDGE],
            ["pass", COULDNT_JUDGE, "pass", "pass", "pass"],
            strict=True,
        )
    ]
    text = report(check_final_runs(set_items, runs))
    no_majority = text[text.index("No majority") :]
    assert "No majority: 1 scripts (each counted as a miss)" in no_majority
    assert "Script 1" in no_majority
    assert "Couldn't judge: 2 answers over 5 runs" in text
    couldnt_judge = text[text.index("Couldn't judge") :]
    assert "Script 1: run 5: timeout (no status)" in couldnt_judge
    assert "Script 2: run 2: timeout (no status)" in couldnt_judge


def test_the_report_shows_the_cost_of_all_runs_and_a_link_per_run() -> None:
    text = report(trusted_result(), cost_usd=0.4987)
    assert "Judges' cost (5 runs): $0.4987" in text
    for run_number, run_link in enumerate(RUN_LINKS, start=1):
        assert f"Run {run_number} of 5: {run_link}" in text
    assert "Judges' cost (5 runs): unknown" in report(trusted_result(), cost_usd=None)
