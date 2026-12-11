from pathlib import Path

import pytest

from simone.llm.client import Usage
from simone.video.video_cost_ledger import (
    NOT_PAID_FROM_ANTHROPIC_NOTE,
    CostLedger,
    CostLimitReachedError,
    ModelPrice,
    worst_case_call_cost_usd,
)


def usage(*, is_byok: bool | None, reported: float | None, upstream: float | None) -> Usage:
    return Usage(
        model="anthropic/claude-opus-5.5",
        prompt_tokens=100,
        completion_tokens=50,
        total_tokens=150,
        is_byok=is_byok,
        reported_cost=reported,
        upstream_cost=upstream,
        cost_usd=upstream if is_byok else reported,
    )


def test_a_byok_claude_call_is_split_between_anthropic_and_openrouter(tmp_path: Path) -> None:
    ledger = CostLedger(tmp_path / "cost-ledger.json")
    ledger.add_claude_call(
        "planning",
        usage(is_byok=True, reported=0.01, upstream=0.40),
        generation_id="gen-1",
    )
    assert ledger.anthropic_usd() == pytest.approx(0.40)
    assert ledger.openrouter_usd() == pytest.approx(0.01)
    assert ledger.total_usd() == pytest.approx(0.41)
    assert ledger.notes() == []


def test_a_claude_call_not_paid_by_the_owners_key_goes_to_openrouter_with_a_note(
    tmp_path: Path,
) -> None:
    ledger = CostLedger(tmp_path / "cost-ledger.json")
    ledger.add_claude_call(
        "writing_chapters", usage(is_byok=False, reported=0.30, upstream=None), "gen-2"
    )
    assert ledger.anthropic_usd() == 0
    assert ledger.openrouter_usd() == pytest.approx(0.30)
    assert ledger.notes() == [NOT_PAID_FROM_ANTHROPIC_NOTE]


def test_other_services_are_paid_from_openrouter(tmp_path: Path) -> None:
    ledger = CostLedger(tmp_path / "cost-ledger.json")
    ledger.add_openrouter_spend("voicing", 0.03)
    ledger.add_openrouter_spend("timing", None)
    assert ledger.openrouter_usd() == pytest.approx(0.03)


def test_every_entry_is_saved_at_once_and_read_back(tmp_path: Path) -> None:
    path = tmp_path / "cost-ledger.json"
    CostLedger(path).add_claude_call("planning", usage(is_byok=True, reported=0, upstream=0.2), "g")
    CostLedger(path).add_openrouter_spend("voicing", 0.03)
    reread = CostLedger(path)
    assert reread.total_usd() == pytest.approx(0.23)
    assert [entry.step for entry in reread.entries()] == ["planning", "voicing"]
    assert reread.entries()[0].generation_id == "g"


def test_the_worst_case_counts_the_prompt_and_every_allowed_output_token() -> None:
    opus = ModelPrice(input_usd_per_million=4, output_usd_per_million=20)
    worst = worst_case_call_cost_usd(prompt_characters=30_000, max_tokens=10_000, price=opus)
    # 30,000 characters is at most 10,000 tokens: 10,000 * $4/M + 10,000 * $20/M.
    assert worst == pytest.approx(0.04 + 0.20)


def test_a_call_that_could_go_past_the_limit_is_refused_before_it_runs(tmp_path: Path) -> None:
    ledger = CostLedger(tmp_path / "cost-ledger.json")
    ledger.add_openrouter_spend("voicing", 2.80)
    ledger.make_sure_there_is_room_for(worst_case_usd=0.10, limit_usd=3)
    with pytest.raises(CostLimitReachedError) as raised:
        ledger.make_sure_there_is_room_for(worst_case_usd=0.30, limit_usd=3)
    assert raised.value.spent_usd == pytest.approx(2.80)
    assert str(raised.value) == "Cost limit reached ($2.80 spent)"


def test_claude_spend_known_only_as_a_total_is_put_on_whoever_paid(tmp_path: Path) -> None:
    ledger = CostLedger(tmp_path / "cost-ledger.json")
    ledger.add_claude_spend("planning", "anthropic/claude-opus-5.5", total_usd=0.16, is_byok=True)
    ledger.add_claude_spend("planning", None, total_usd=0.05, is_byok=None)
    assert ledger.anthropic_usd() == pytest.approx(0.16)
    assert ledger.openrouter_usd() == pytest.approx(0.05)
    assert ledger.notes() == [NOT_PAID_FROM_ANTHROPIC_NOTE]


def test_each_run_is_numbered_and_its_spending_kept_apart(tmp_path: Path) -> None:
    first = CostLedger(tmp_path / "cost-ledger.json")
    assert first.start_run() == 1
    first.add_openrouter_spend("voicing", 1.0)
    second = CostLedger(tmp_path / "cost-ledger.json")
    assert second.start_run() == 2
    second.add_openrouter_spend("planning", 0.25)
    assert [entry.run for entry in second.entries()] == [1, 2]
    assert second.spent_before_this_run_usd() == pytest.approx(1.0)
    assert second.total_usd() == pytest.approx(1.25)
    assert second.total_usd(this_run_only=True) == pytest.approx(0.25)
    assert second.openrouter_usd(this_run_only=True) == pytest.approx(0.25)


def test_a_ledger_saved_before_runs_were_numbered_reads_as_run_1(tmp_path: Path) -> None:
    path = tmp_path / "cost-ledger.json"
    path.write_text(
        '[{"step": "voicing", "service": "openrouter", "model": null, "anthropic_usd": 0,'
        ' "openrouter_usd": 0.5, "generation_id": null, "is_byok": null}]'
    )
    ledger = CostLedger(path)
    assert ledger.start_run() == 2


def test_each_paid_call_is_told_once_it_is_saved(tmp_path: Path) -> None:
    told: list[float] = []
    ledger = CostLedger(
        tmp_path / "cost-ledger.json", on_cost_added=lambda saved: told.append(saved.total_usd())
    )
    ledger.add_openrouter_spend("voicing", 0.02)
    ledger.add_openrouter_spend("making_pictures", 0.03)
    assert told == pytest.approx([0.02, 0.05])
