"""The per-run cost meter."""

import threading

import pytest

from simone.costs import CostMeter, add_cost, metered


def test_unknown_until_a_cost_is_reported() -> None:
    assert CostMeter().summary() == {"llm": None, "exa": None, "jev": None, "total": None}


def test_adds_by_kind_and_totals_only_known_kinds() -> None:
    meter = CostMeter()
    meter.add("llm", 0.01)
    meter.add("llm", 0.02)
    meter.add("exa", 0.005)
    meter.add("jev", None)  # a call that reported no cost changes nothing
    summary = meter.summary()
    assert summary["llm"] == pytest.approx(0.03)
    assert summary["exa"] == 0.005
    assert summary["jev"] is None
    assert summary["total"] == pytest.approx(0.035)


def test_add_cost_goes_to_the_current_meter_only_inside_metered() -> None:
    add_cost("llm", 1.0)  # outside a run: ignored
    with metered() as meter:
        add_cost("llm", 0.5)
    add_cost("llm", 2.0)
    assert meter.summary()["llm"] == 0.5


def test_concurrent_runs_count_only_their_own_calls() -> None:
    results: dict[str, float | None] = {}

    def run(name: str, amount: float) -> None:
        with metered() as meter:
            for _ in range(100):
                add_cost("llm", amount)
        results[name] = meter.summary()["llm"]

    threads = [threading.Thread(target=run, args=(n, a)) for n, a in (("a", 0.01), ("b", 1.0))]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert results["a"] == pytest.approx(1.0)
    assert results["b"] == pytest.approx(100.0)
