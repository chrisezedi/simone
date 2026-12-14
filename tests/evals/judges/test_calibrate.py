"""Calibrating a judge: each verdict marked against the owner's grade, then totalled."""

from dataclasses import dataclass, field

import pytest
from pydantic import BaseModel

from agents.research.evals.judges.calibrate import (
    Agreement,
    Grade,
    JudgeOutput,
    agreement,
    consistency,
    factual_accuracy_task,
    grounded_task,
    mark,
    threshold_check,
    totals,
    trust_problems,
)
from agents.research.evals.judges.factual_accuracy import JudgeAnswer, JudgeSource
from agents.research.search.exa_search import SearchHit, SearchResponse
from core.llm.errors import StepName
from core.prompt_store import FetchedPrompt


@pytest.mark.parametrize(
    ("verdict", "expected", "result"),
    [
        ("pass", "pass", "agree"),
        ("fail", "fail", "agree"),
        ("pass", "fail", "false_pass"),
        ("fail", "pass", "false_fail"),
        ("unsure", "pass", "not_compared"),
        ("pass", "unsure", "not_compared"),
    ],
)
def test_agreement(verdict: Grade, expected: Grade, result: Agreement) -> None:
    assert agreement(verdict, expected) == result


def output(verdict: Grade) -> dict[str, object]:
    return JudgeOutput(verdict=verdict, comment=f"judge said {verdict}").model_dump()


def test_mark_reads_the_judge_output_and_the_owner_grade() -> None:
    m = mark(output("pass"), {"grade": "fail", "note": "Pixel only."})
    assert (m.verdict, m.expected, m.agreement, m.note) == (
        "pass",
        "fail",
        "false_pass",
        "Pixel only.",
    )


def test_totals_leave_unsure_out_of_the_agreement_rate() -> None:
    marks = [
        mark(output("pass"), {"grade": "pass"}),
        mark(output("fail"), {"grade": "fail"}),
        mark(output("pass"), {"grade": "fail"}),
        mark(output("unsure"), {"grade": "pass"}),
        mark(output("pass"), {"grade": "unsure"}),
    ]
    t = totals(marks)
    assert (t.items, t.compared, t.agreed, t.false_pass, t.false_fail) == (5, 3, 2, 1, 0)
    assert (t.judge_unsure, t.human_unsure) == (1, 1)
    assert t.agreement_rate == pytest.approx(2 / 3)


def test_a_badly_shaped_item_is_a_clear_error() -> None:
    with pytest.raises(ValueError, match="Expected"):
        mark(output("pass"), {"grade": "maybe"})


@dataclass
class FakeSearch:
    queries: list[str] = field(default_factory=list)

    def search(self, query: str) -> SearchResponse:
        self.queries.append(query)
        hit = SearchHit("https://nasa.gov", "NASA", None, None, "About 8 minutes.", 1)
        return SearchResponse(hits=[hit], cost_dollars=None)


@dataclass
class FakeJudge:
    users: list[str] = field(default_factory=list)

    def structured[T: BaseModel](
        self, step: StepName, *, system: str, user: str, schema: type[T]
    ) -> T:
        self.users.append(user)
        answer = JudgeAnswer(
            verdict="pass",
            reason="NASA agrees.",
            sources=[JudgeSource(url="https://nasa.gov", title="NASA", line="8 minutes")],
        )
        return schema.model_validate(answer.model_dump())


def test_factual_accuracy_task_sees_only_the_topic_and_the_fact() -> None:
    search, judge = FakeSearch(), FakeJudge()
    prompt = FetchedPrompt(name="simone/judge-true", version=1, text="Judge.")
    run = factual_accuracy_task(search=search, llm=judge, prompt=prompt)
    result = run({"topic": "Light", "fact": "Sunlight takes about 8 minutes to reach Earth."})
    assert result.verdict == "pass"
    assert search.queries == ["Light: Sunlight takes about 8 minutes to reach Earth."]
    assert "<topic>Light</topic>" in judge.users[0]


@dataclass
class FakeJev:
    def support(self, claim: str, passages: list[str]) -> list[float]:
        return [0.95] * len(passages)


def test_grounded_task_checks_quotes_against_the_item_pages() -> None:
    quote = "Honey bees can see ultraviolet light patterns on many flowers today"
    run = grounded_task(jev=FakeJev())
    result = run(
        {
            "fact": "Bees see ultraviolet light.",
            "quotes": [
                {"source_id": "S1", "publisher": "a.org", "text": quote},
                {
                    "source_id": "S2",
                    "publisher": "b.org",
                    "text": "Not on the page at all today ok",
                },
            ],
            "pages": {"S1": f"Intro. {quote}.", "S2": "Something else."},
        }
    )
    assert result.verdict == "pass"  # 1 of 2 is half
    assert result.comment.splitlines() == [
        "1 of 2 quotes back it",
        "S2 (b.org): not found on the page",
    ]


def test_consistency_counts_a_fact_as_flipped_when_any_run_differs() -> None:
    runs: list[dict[str, Grade]] = [
        {"a": "pass", "b": "fail", "c": "pass", "d": "pass"},
        {"a": "pass", "b": "fail", "c": "unsure", "d": "pass"},
        {"a": "pass", "b": "pass", "c": "pass"},  # d errored in this run
    ]
    c = consistency(runs)
    assert (c.runs, c.compared, c.flipped, c.missing) == (3, 3, ("b", "c"), ("d",))
    assert c.flip_rate == pytest.approx(2 / 3)


def test_consistency_of_identical_runs_is_no_flips() -> None:
    same: dict[str, Grade] = {"a": "pass", "b": "fail"}
    c = consistency([same, dict(same), dict(same)])
    assert (c.flipped, c.flip_rate) == ((), 0.0)


def test_consistency_needs_at_least_two_runs() -> None:
    with pytest.raises(ValueError, match="two runs"):
        consistency([{"a": "pass"}])


@pytest.mark.parametrize(
    ("value", "kwargs", "expected"),
    [
        (0.97, {"at_least": 0.95}, "meets the 95% minimum"),
        (0.94, {"at_least": 0.95}, "BELOW the 95% minimum"),
        (0.0, {"at_most": 0.05}, "within the 5% maximum"),
        (0.06, {"at_most": 0.05}, "ABOVE the 5% maximum"),
        (None, {"at_least": 0.95}, "not measured"),
    ],
)
def test_threshold_check(value: float | None, kwargs: dict[str, float], expected: str) -> None:
    assert threshold_check(value, **kwargs) == expected


def problems(agreement_rate: float | None, flip_rate: float | None) -> list[str]:
    return trust_problems(agreement_rate, flip_rate, min_agreement=0.95, max_flip_rate=0.05)


def test_a_judge_within_both_thresholds_has_no_problems() -> None:
    assert problems(0.97, 0.0) == []
    assert problems(0.97, None) == []  # a single run: flips not measured, not held against it


def test_each_missed_threshold_is_named() -> None:
    assert problems(0.93, 0.08) == [
        "agreement 93% is below the 95% minimum",
        "flip rate 8% is above the 5% maximum",
    ]


def test_no_compared_facts_is_not_trusted() -> None:
    assert problems(None, None) == ["agreement could not be measured"]
