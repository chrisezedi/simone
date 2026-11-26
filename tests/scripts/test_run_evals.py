"""The eval runner's agreement tally and setup errors (the real path runs against live services)."""

from pathlib import Path

import pytest

from scripts import run_evals
from scripts.run_evals import Tally


def test_agreement_leaves_out_unsure_on_either_side() -> None:
    tally = Tally()
    tally.add("judge-true", "pass", "pass", "t:C1")
    tally.add("judge-true", "fail", "fail", "t:C2")
    tally.add("judge-true", "pass", "fail", "t:C3")  # a false pass
    tally.add("judge-true", "fail", "pass", "t:C4")  # a false fail
    tally.add("judge-true", "unsure", "pass", "t:C5")
    tally.add("judge-true", "pass", "unsure", "t:C6")
    tally.add("judge-true", "pass", None, "t:C7")  # no human grade
    assert tally.compared["judge-true"] == 4
    assert tally.agree["judge-true"] == 2
    assert tally.false_pass["judge-true"] == ["t:C3"]
    assert tally.false_fail["judge-true"] == ["t:C4"]
    report = tally.report()
    assert "judge-true: fail 2, pass 4, unsure 1" in report
    assert "agrees with the human grade on 2 of 4 (50%" in report
    assert "false passes: t:C3" in report


def test_errored_facts_are_listed() -> None:
    tally = Tally()
    tally.errored.append("t:C1 (jev: http 503)")
    assert "errored (no score written): t:C1 (jev: http 503)" in tally.report()


def test_a_sheet_without_trace_ids_is_a_setup_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    sheet = tmp_path / "empty.md"
    sheet.write_text("# nothing here\n")
    monkeypatch.setattr(run_evals, "load_settings_from_env", lambda: object())
    monkeypatch.setattr(run_evals, "langfuse_from_env", lambda: object())
    assert run_evals.main(["m2", "--sheet", str(sheet)]) == 2
    assert "no trace ids" in capsys.readouterr().err
