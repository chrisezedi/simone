"""The judges gate: outcome rules, code-only removal and the brief's ending, with fake judges."""

import json
from datetime import UTC, datetime
from typing import Literal

import pytest

from agents.research.pipeline.gate import (
    FactResult,
    GateJudges,
    GateResult,
    JudgeVerdict,
    JudgeVerdictValue,
    outcome_for,
    run_gate,
)
from agents.research.pipeline.schemas import Brief, Cited, Claim, KeyPoint, Quote, Source
from core.costs import metered
from core.llm.errors import LLMCallError
from core.prompt_store import FetchedPrompt
from tests.fake_judges import FakeJev, FakeJudgeLLM, FakeJudgeSearch, fake_judges

TOPIC = "green tea"
PROMPT = FetchedPrompt(name="simone/judge-true", version=1, text="Judge the fact.")


def quote_of(n: int) -> str:
    return f"the page says thing number {n} plainly"


def source_of(n: int) -> str:
    return "S3" if n == 3 else ("S1" if n % 2 else "S2")


def claim(n: int, text: str | None = None) -> Claim:
    sid = source_of(n)
    return Claim(
        id=f"C{n}",
        text=text or f"fact number {n}",
        quotes=[Quote(source_id=sid, text=quote_of(n))],
        source_ids=[sid],
        support="single_source",
        disputed=False,
        hook_potential=False,
    )


PLANTED = "green tea cures insomnia"
PLANTED_POINT = "Tea is a sleep cure, among other things"


def make_brief(count: int = 10) -> Brief:
    return Brief(
        topic=TOPIC,
        topic_type="evergreen",
        researched_at=datetime(2026, 11, 29, tzinfo=UTC),
        summary=Cited(text="Tea cures sleep problems.", claim_ids=["C1", "C3"]),
        angle=Cited(text="An angle.", claim_ids=["C1"]),
        claims=[claim(n, PLANTED if n == 3 else None) for n in range(1, count + 1)],
        key_points=[
            KeyPoint(id="K1", text="Point one.", claim_ids=["C1"]),
            KeyPoint(id="K2", text=PLANTED_POINT, claim_ids=["C2", "C3", "C4"]),
            KeyPoint(id="K3", text="Point three.", claim_ids=["C5"]),
            KeyPoint(id="K4", text="Point four.", claim_ids=["C6"]),
            KeyPoint(id="K5", text="Point five.", claim_ids=["C7"]),
        ],
        caveats=[Cited(text="A caveat.", claim_ids=["C8"])],
        sources=[
            Source(id=sid, title=f"T {sid}", url=f"https://{sid.lower()}.com", publisher=sid)
            for sid in ("S1", "S2", "S3")
        ],
    )


def pages_for(brief: Brief) -> dict[str, str]:
    pages: dict[str, list[str]] = {}
    for c in brief.claims:
        for q in c.quotes:
            pages.setdefault(q.source_id, []).append(f"Intro. {q.text}. Outro.")
    return {sid: "\n\n".join(parts) for sid, parts in pages.items()}


def judges(
    llm: FakeJudgeLLM | None = None,
    jev: FakeJev | None = None,
    search: FakeJudgeSearch | None = None,
) -> GateJudges:
    return fake_judges(PROMPT, llm=llm, jev=jev, search=search)


def run(
    brief: Brief, j: GateJudges, *, pages: dict[str, str] | None = None, parallel: int = 6
) -> GateResult:
    return run_gate(
        brief,
        topic=TOPIC,
        pages=pages_for(brief) if pages is None else pages,
        judges=j,
        max_parallel=parallel,
    )


def by_id(result: GateResult) -> dict[str, FactResult]:
    return {f.claim.id: f for f in result.facts}


def test_every_fact_passing_both_judges_passes_the_brief_unchanged() -> None:
    brief = make_brief()
    llm = FakeJudgeLLM()
    result = run(brief, judges(llm))
    assert set(llm.systems) == {PROMPT.text}  # the judge runs with the prompt it was given
    assert result.ending == "passed"
    assert result.brief is not None
    assert result.brief.model_dump() == brief.model_dump()
    assert [f.outcome for f in result.facts] == ["kept"] * 10
    assert [f.claim.id for f in result.facts] == [c.id for c in brief.claims]  # brief order
    assert (result.deleted_elements, result.error_detail) == ([], None)


def test_each_fact_gets_both_verdicts_with_the_judge_versions() -> None:
    result = run(make_brief(), judges())
    c1 = by_id(result)["C1"]
    assert c1.m2 is not None and c1.m3 is not None
    assert (c1.m2.criterion, c1.m2.verdict, c1.m2.judge_model) == (
        "M2",
        "pass",
        "typesafe/jev-1.14",
    )
    assert (c1.m2.judge_provider, c1.m2.prompt_version) == (None, None)
    assert c1.m2.sources == [{"source_id": "S1", "status": "backs", "noul": 0.9}]
    assert (c1.m3.criterion, c1.m3.verdict, c1.m3.reason) == (
        "M3",
        "pass",
        "reason for fact number 1",
    )
    assert (c1.m3.judge_model, c1.m3.judge_provider) == ("anthropic/claude-sonnet-5.5", "anthropic")
    assert c1.m3.prompt_version == "simone/judge-true@1"
    assert c1.m3.sources == [{"url": "https://ev.com", "title": "Ev", "line": "a line"}]
    assert isinstance(result.judged_with, dict)
    m3 = result.judged_with["M3"]
    assert isinstance(m3, dict) and m3["prompt_version"] == "simone/judge-true@1"


def test_leak_a_removed_fact_and_everything_that_cited_it_are_gone() -> None:
    """C3 fails M3. The summary and K2 (which also cites good facts) cited it: both are
    deleted, never fixed by taking C3 out of their citations."""
    brief = make_brief()
    result = run(brief, judges(FakeJudgeLLM(verdicts={PLANTED: "fail"})))
    assert result.ending == "passed"
    assert result.brief is not None
    stored = json.dumps(result.brief.model_dump(mode="json"))
    for text in (PLANTED, PLANTED_POINT, "Tea cures sleep problems."):
        assert text not in stored
    assert result.brief.summary is None
    assert [k.id for k in result.brief.key_points] == ["K1", "K3", "K4", "K5"]
    assert result.brief.angle == brief.angle
    assert sorted(result.deleted_elements) == ["K2", "summary"]
    c3 = by_id(result)["C3"]
    assert (c3.outcome, c3.removal_reason) == ("removed", "the accuracy check failed it")
    assert c3.claim.text == PLANTED  # the snapshot keeps the removed fact readable


def test_sources_no_remaining_fact_cites_are_dropped() -> None:
    result = run(make_brief(), judges(FakeJudgeLLM(verdicts={PLANTED: "fail"})))
    assert result.brief is not None
    assert [s.id for s in result.brief.sources] == ["S1", "S2"]  # only C3 cited S3


def test_seven_kept_and_three_unsure_is_insufficient() -> None:
    unsure = {"fact number 1": "unsure", "fact number 2": "unsure", "fact number 4": "unsure"}
    result = run(make_brief(), judges(FakeJudgeLLM(verdicts=unsure)))
    assert result.ending == "insufficient"
    assert result.brief is None
    assert [f.outcome for f in result.facts].count("unsure") == 3
    assert len(result.facts) == 10


def test_unsure_facts_stay_marked_and_cited_but_do_not_count() -> None:
    result = run(make_brief(), judges(FakeJudgeLLM(verdicts={"fact number 2": "unsure"})))
    assert result.ending == "passed"
    assert result.brief is not None
    assert "C2" in [c.id for c in result.brief.claims]
    assert by_id(result)["C2"].outcome == "unsure"
    assert result.deleted_elements == []


def test_a_fact_none_of_whose_quotes_could_be_looked_up_is_removed() -> None:
    brief = make_brief()
    pages = {sid: text for sid, text in pages_for(brief).items() if sid != "S3"}
    result = run(brief, judges(), pages=pages)
    c3 = by_id(result)["C3"]
    assert c3.m2 is not None and c3.m2.verdict == "unsure"  # the judge itself is unchanged
    assert (c3.outcome, c3.removal_reason) == ("removed", "quote could not be checked")


def test_m2_fail_removes_the_fact() -> None:
    result = run(make_brief(), judges(jev=FakeJev(scores={"fact number 5": 0.1})))
    c5 = by_id(result)["C5"]
    assert (c5.outcome, c5.removal_reason) == ("removed", "its quotes don't back it")
    assert "K3" in result.deleted_elements


@pytest.mark.parametrize(("kind", "words"), [("refusal", "refused"), ("truncated", "cut off")])
def test_a_refused_or_cut_off_factual_check_removes_the_fact(kind: str, words: str) -> None:
    error = LLMCallError("judge_true", "refusal" if kind == "refusal" else "truncated", "x")
    result = run(make_brief(), judges(FakeJudgeLLM(errors={"fact number 6": error})))
    assert result.ending == "passed"
    c6 = by_id(result)["C6"]
    assert c6.m3 is not None
    assert c6.m3.verdict is None
    assert words in c6.m3.reason
    assert (c6.outcome, c6.removal_reason) == ("removed", "could not be checked")


def test_a_judge_error_ends_the_gate_as_error_with_the_facts_reached_so_far() -> None:
    error = LLMCallError("judge_true", "http", "boom", 502)
    llm = FakeJudgeLLM(errors={"fact number 2": error})
    result = run(make_brief(), judges(llm), parallel=1)
    assert result.ending == "error"
    assert result.error_detail == "fact check could not run: openrouter:judge_true: http (502)"
    assert result.brief is None
    assert [f.claim.id for f in result.facts] == ["C1", "C2"]  # later checks never started
    c1, c2 = result.facts
    assert c1.outcome == "kept"
    assert c2.m2 is not None and (c2.m3, c2.outcome) == (None, None)
    assert llm.asked == ["fact number 1", "fact number 2"]


@pytest.mark.parametrize("failing", ["jev", "exa"])
def test_jev_and_exa_failures_are_gate_errors_too(failing: str) -> None:
    jev = FakeJev(errors={"fact number 1"} if failing == "jev" else set())
    search = FakeJudgeSearch(error_for_fact="fact number 1" if failing == "exa" else None)
    result = run(make_brief(), judges(jev=jev, search=search), parallel=1)
    assert result.ending == "error"
    detail = "jev: http 503" if failing == "jev" else "exa: http (500)"
    assert result.error_detail == f"fact check could not run: {detail}"
    [c1] = result.facts
    assert (c1.m2 is None) == (failing == "jev")


def test_judging_threads_count_their_costs_on_the_callers_meter() -> None:
    with metered() as meter:
        run(make_brief(), judges())
    spent = meter.summary()
    assert spent["llm"] == pytest.approx(0.30)
    assert spent["exa"] == pytest.approx(0.02)
    assert spent["jev"] == pytest.approx(0.01)


def test_outcome_rules_table() -> None:
    def v(criterion: Literal["M2", "M3"], verdict: JudgeVerdictValue) -> JudgeVerdict:
        return JudgeVerdict(criterion, verdict, "", [], "m", None, None)

    cases: list[tuple[JudgeVerdictValue, JudgeVerdictValue, bool, str]] = [
        ("pass", "pass", False, "kept"),
        ("pass", "unsure", False, "unsure"),
        ("unsure", "unsure", False, "unsure"),
        ("unsure", "pass", False, "unsure"),
        ("fail", "pass", False, "removed"),
        ("unsure", "fail", False, "removed"),
        ("pass", None, False, "removed"),
        ("unsure", "pass", True, "removed"),
    ]
    for m2, m3, no_quote, expected in cases:
        assert outcome_for(v("M2", m2), v("M3", m3), no_quote_checkable=no_quote)[0] == expected


def test_a_brief_without_an_angle_goes_through_the_gate() -> None:
    no_angle = make_brief().model_copy(update={"angle": None})
    result = run(no_angle, judges(FakeJudgeLLM(verdicts={PLANTED: "fail"})))
    assert result.ending == "passed"
    assert result.brief is not None
    assert result.brief.angle is None
    assert "angle" not in result.deleted_elements


def question_brief() -> Brief:
    return make_brief().model_copy(
        update={
            "angle": None,
            "angle_question": "Does green tea help you sleep?",
            "angle_source": "owner",
            "answer": Cited(text="It cures sleep problems.", claim_ids=["C3"]),
        }
    )


def test_a_removed_fact_cited_by_the_answer_deletes_the_answer_without_failing() -> None:
    result = run(question_brief(), judges(FakeJudgeLLM(verdicts={PLANTED: "fail"})))
    assert result.ending == "passed"
    assert result.brief is not None
    assert result.brief.answer is None
    assert "answer" in result.deleted_elements
    assert result.brief.angle_question == "Does green tea help you sleep?"
    assert result.brief.angle_source == "owner"


def test_an_answer_citing_only_kept_facts_stays() -> None:
    brief = question_brief().model_copy(
        update={"answer": Cited(text="Tea has caffeine.", claim_ids=["C1"])}
    )
    result = run(brief, judges(FakeJudgeLLM(verdicts={PLANTED: "fail"})))
    assert result.brief is not None
    assert result.brief.answer == brief.answer
    assert "answer" not in result.deleted_elements
