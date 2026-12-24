"""The judges gate: outcome rules, code-only removal and the brief's ending, with fake judges."""

import json
from datetime import UTC, datetime
from typing import Literal

import pytest

from agents.research.pipeline.gate import (
    FactResult,
    FactRun,
    GateJudges,
    GateResult,
    JudgeVerdict,
    JudgeVerdictValue,
    factual_verdict_for_text,
    judge_fact_with_both_judges,
    outcome_for,
    run_gate,
)
from agents.research.pipeline.jev import sentence_wording_id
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


def test_a_checked_answer_that_stays_is_still_marked_checked() -> None:
    brief = question_brief().model_copy(
        update={
            "answer": Cited(text="Tea has caffeine.", claim_ids=["C1"]),
            "answer_is_checked": True,
        }
    )
    result = run(brief, judges(FakeJudgeLLM(verdicts={PLANTED: "fail"})))
    assert result.brief is not None
    assert result.brief.answer_is_checked is True


def test_a_deleted_answer_is_no_longer_marked_checked() -> None:
    brief = question_brief().model_copy(update={"answer_is_checked": True})
    result = run(brief, judges(FakeJudgeLLM(verdicts={PLANTED: "fail"})))
    assert result.brief is not None
    assert (result.brief.answer, result.brief.answer_is_checked) == (None, False)


# --- one fact, both judges (the main answer's check reuses this) --------------------------------


def judge_one(claim_to_judge: Claim, j: GateJudges) -> FactRun:
    brief = make_brief()
    return judge_fact_with_both_judges(
        claim_to_judge,
        publishers={s.id: s.publisher for s in brief.sources},
        topic=TOPIC,
        pages=pages_for(brief),
        judges=j,
    )


def test_one_fact_passing_both_judges_is_kept() -> None:
    run_of_one = judge_one(claim(1), judges())
    assert run_of_one.error_detail is None
    assert run_of_one.result.claim == claim(1)
    assert run_of_one.result.outcome == "kept"
    assert run_of_one.result.m2 is not None and run_of_one.result.m2.verdict == "pass"
    assert run_of_one.result.m3 is not None and run_of_one.result.m3.verdict == "pass"


def test_one_fact_failing_the_truth_judge_is_removed() -> None:
    j = judges(llm=FakeJudgeLLM(verdicts={"fact number 2": "fail"}))
    assert judge_one(claim(2), j).result.outcome == "removed"


def test_one_fact_with_a_judge_outage_comes_back_with_the_error_not_raised() -> None:
    j = judges(jev=FakeJev(errors={"fact number 1"}))
    run_of_one = judge_one(claim(1), j)
    assert run_of_one.error_detail == "jev: http 503"
    assert run_of_one.result.outcome is None


def test_the_truth_judge_can_be_asked_about_any_text_such_as_a_sentence() -> None:
    llm = FakeJudgeLLM(verdicts={"A plain sentence.": "fail"})
    verdict = factual_verdict_for_text("answer", "A plain sentence.", TOPIC, judges(llm=llm))
    assert (verdict.criterion, verdict.verdict) == ("M3", "fail")
    assert llm.asked == ["A plain sentence."]


def test_the_truth_judge_refusing_a_text_gives_no_verdict_instead_of_raising() -> None:
    refusal = LLMCallError("judge_true", "refusal", "refused")
    llm = FakeJudgeLLM(errors={"A plain sentence.": refusal})
    verdict = factual_verdict_for_text("answer", "A plain sentence.", TOPIC, judges(llm=llm))
    assert verdict.verdict is None


# --- facts already judged with the main answer --------------------------------------------------


def judged_earlier(n: int) -> FactResult:
    """Fact ``n`` as the main answer's check judged it: both judges passed it."""
    fact = claim(n)
    judged = judge_fact_with_both_judges(
        fact, publishers={}, topic=TOPIC, pages=pages_for(make_brief()), judges=judges()
    )
    return judged.result


def test_a_fact_judged_with_the_main_answer_is_not_judged_again() -> None:
    llm, jev, search = FakeJudgeLLM(), FakeJev(), FakeJudgeSearch()
    brief = make_brief()
    earlier = judged_earlier(1)
    result = run_gate(
        brief,
        topic=TOPIC,
        pages=pages_for(brief),
        judges=judges(llm, jev, search),
        already_judged={"C1": earlier},
    )
    assert "fact number 1" not in llm.asked and "fact number 1" not in jev.asked
    assert len(search.asked) == 9
    assert [f.claim.id for f in result.facts] == [c.id for c in brief.claims]
    reused = by_id(result)["C1"]
    assert (reused.m2, reused.m3, reused.outcome) == (earlier.m2, earlier.m3, "kept")


def test_an_earlier_verdict_stands_when_the_fact_gained_a_quote_and_a_credit() -> None:
    brief = make_brief()
    credited = brief.claims[0].model_copy(
        update={
            "text": "According to X, fact number 1",
            "quotes": [*brief.claims[0].quotes, Quote(source_id="S2", text="never on the page")],
            "source_ids": ["S1", "S2"],
            "disputed": True,
        }
    )
    changed = brief.model_copy(update={"claims": [credited, *brief.claims[1:]]})
    llm = FakeJudgeLLM(verdicts={credited.text: "fail"})
    result = run_gate(
        changed,
        topic=TOPIC,
        pages=pages_for(brief),
        judges=judges(llm),
        already_judged={"C1": judged_earlier(1)},
    )
    assert result.ending == "passed"
    assert by_id(result)["C1"].claim == credited  # as it is in the brief
    assert by_id(result)["C1"].outcome == "kept"


def test_earlier_verdicts_count_towards_the_minimum_and_are_kept_on_an_error() -> None:
    brief = make_brief()
    outage = LLMCallError("judge_true", "http", "down", 503)
    result = run_gate(
        brief,
        topic=TOPIC,
        pages=pages_for(brief),
        judges=judges(FakeJudgeLLM(errors={"fact number 2": outage})),
        max_parallel=1,
        already_judged={"C9": judged_earlier(9)},
    )
    assert result.ending == "error"
    assert by_id(result)["C9"].outcome == "kept"


def test_the_sentence_question_is_one_of_the_judge_versions_recorded() -> None:
    m2 = run(make_brief(), judges()).judged_with["M2"]
    assert isinstance(m2, dict)
    assert m2["sentence_wording"] == sentence_wording_id()
