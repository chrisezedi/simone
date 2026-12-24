"""Checking the main answer with the judges."""

import pytest

from agents.research.pipeline.check_main_answer import (
    MIN_SENTENCE_SUPPORT,
    MainAnswerCheck,
    MainAnswerCheckError,
    VerdictsSoFar,
    check_main_answer,
    check_that_failed_on_its_sentence_score,
    claim_from_extracted_fact,
    score_sentence,
)
from agents.research.pipeline.gate import JudgeVerdict
from agents.research.pipeline.main_answer import MainAnswer
from agents.research.pipeline.schemas import Claim, Quote
from agents.research.pipeline.search_stage import SourceDoc
from core.llm.errors import LLMCallError
from core.prompt_store import FetchedPrompt
from tests.fake_judges import FakeJev, FakeJudgeLLM, fake_judges
from tests.pipeline.main_answer_samples import (
    ANSWER,
    FACTS,
    SENTENCE,
    SIMONE_QUESTION,
    SOURCES,
    TOPIC,
    quote_of,
    source,
)

JUDGE_PROMPT = FetchedPrompt(name="simone/judge-true", version=1, text="Judge the fact.")


# --- turning an extracted fact into the claim the judges read -----------------------------------


def test_an_extracted_fact_becomes_a_claim_the_judges_can_read() -> None:
    assert claim_from_extracted_fact(FACTS[0]) == Claim(
        id="C1",
        text="fact number 1",
        quotes=[Quote(source_id="S1", text=quote_of(1))],
        source_ids=["S1"],
        support="single_source",
        disputed=False,
        hook_potential=False,
    )


# --- checking -----------------------------------------------------------------------------------


def check(
    *,
    llm: FakeJudgeLLM | None = None,
    jev: FakeJev | None = None,
    answer: MainAnswer = ANSWER,
    sources: list[SourceDoc] | None = None,
    verdicts_so_far: VerdictsSoFar | None = None,
) -> MainAnswerCheck:
    judges = fake_judges(JUDGE_PROMPT, llm=llm, jev=jev)
    return check_main_answer(
        answer,
        FACTS,
        SOURCES if sources is None else sources,
        topic=TOPIC,
        judges=judges,
        sentence_score=score_sentence(answer, FACTS, judges),
        verdicts_so_far=verdicts_so_far or VerdictsSoFar(),
    )


def truth_of(result: MainAnswerCheck) -> JudgeVerdict:
    """The truth judge's verdict on the sentence, which every answer the judges read has."""
    assert result.truth is not None
    return result.truth


def test_an_answer_whose_facts_and_sentence_all_pass_passes() -> None:
    result = check()
    assert result.passed is True
    assert result.problems == []
    assert [f.claim.id for f in result.fact_results] == ["C1", "C2"]  # the answer's order
    assert [f.outcome for f in result.fact_results] == ["kept", "kept"]
    assert (truth_of(result).criterion, truth_of(result).verdict) == ("M3", "pass")
    assert (result.no_more_than_facts.criterion, result.no_more_than_facts.verdict) == (
        "M2",
        "pass",
    )


def test_the_sentence_is_judged_for_truth_and_against_the_texts_of_its_facts() -> None:
    llm, jev = FakeJudgeLLM(), FakeJev()
    check(llm=llm, jev=jev)
    assert SENTENCE in llm.asked
    assert jev.asked_sentences == [(SENTENCE, ["fact number 1", "fact number 2"])]


def test_every_fact_gets_both_judges_like_in_the_gate() -> None:
    llm, jev = FakeJudgeLLM(), FakeJev()
    check(llm=llm, jev=jev)
    assert sorted(f for f in llm.asked if f.startswith("fact")) == [
        "fact number 1",
        "fact number 2",
    ]
    assert sorted(jev.asked) == ["fact number 1", "fact number 2"]


def test_a_fact_that_fails_the_truth_judge_fails_the_answer() -> None:
    result = check(llm=FakeJudgeLLM(verdicts={"fact number 2": "fail"}))
    assert result.passed is False
    assert [f.outcome for f in result.fact_results] == ["kept", "removed"]
    assert result.problems == [
        'fact C2 ("fact number 2") was found false: reason for fact number 2'
    ]


def test_a_fact_that_is_only_unsure_does_not_count_as_a_pass() -> None:
    result = check(llm=FakeJudgeLLM(verdicts={"fact number 1": "unsure"}))
    assert result.passed is False
    assert [f.outcome for f in result.fact_results] == ["unsure", "kept"]
    assert result.problems == [
        'fact C1 ("fact number 1") could not be confirmed as true: reason for fact number 1'
    ]


def test_a_fact_the_truth_judge_refuses_fails_the_answer_and_says_so() -> None:
    refusal = LLMCallError("judge_true", "refusal", "refused")
    result = check(llm=FakeJudgeLLM(errors={"fact number 1": refusal}))
    assert result.passed is False
    assert result.problems == [
        'the truth of fact C1 ("fact number 1") could not be judged: '
        "could not be checked: the judge refused it"
    ]


def test_a_fact_whose_quote_is_not_on_its_page_fails_the_answer() -> None:
    empty_pages = [source(1), SourceDoc(**{**vars(source(2)), "text": "nothing relevant here"})]
    result = check(sources=empty_pages)
    assert result.passed is False
    assert result.fact_results[1].outcome == "removed"
    [problem] = result.problems
    assert problem.startswith(
        'the quote under fact C2 ("fact number 2") does not clearly back it: 0 of 1 quotes back it'
    )


def test_a_sentence_that_fails_the_truth_judge_fails_the_answer() -> None:
    result = check(llm=FakeJudgeLLM(verdicts={SENTENCE: "fail"}))
    assert result.passed is False
    assert truth_of(result).verdict == "fail"
    assert [f.outcome for f in result.fact_results] == ["kept", "kept"]
    assert any("true" in problem for problem in result.problems)


def test_a_sentence_the_truth_judge_is_unsure_about_fails_the_answer() -> None:
    result = check(llm=FakeJudgeLLM(verdicts={SENTENCE: "unsure"}))
    assert result.passed is False
    assert truth_of(result).verdict == "unsure"


def test_a_sentence_the_truth_judge_refuses_fails_the_answer() -> None:
    refusal = LLMCallError("judge_true", "refusal", "refused")
    result = check(llm=FakeJudgeLLM(errors={SENTENCE: refusal}))
    assert result.passed is False
    assert truth_of(result).verdict is None


def test_the_sentence_must_score_at_least_point_six_for_saying_no_more_than_its_facts() -> None:
    assert MIN_SENTENCE_SUPPORT == 0.6
    just_enough = check(jev=FakeJev(sentence_scores={SENTENCE: 0.6}))
    assert just_enough.passed is True
    too_little = check(jev=FakeJev(sentence_scores={SENTENCE: 0.59}))
    assert too_little.passed is False
    assert too_little.no_more_than_facts.verdict == "fail"
    assert any("more than its facts" in problem for problem in too_little.problems)


def test_the_sentence_score_is_kept_on_its_verdict() -> None:
    result = check(jev=FakeJev(sentence_scores={SENTENCE: 0.12}))
    verdict = result.no_more_than_facts
    assert verdict.sources == [{"fact_ids": ["C1", "C2"], "noul": 0.12}]
    assert "0.12" in verdict.reason
    assert (verdict.judge_provider, verdict.prompt_version) == (None, None)


def test_an_answer_refused_on_its_sentence_score_has_that_one_verdict_and_no_other() -> None:
    result = check_that_failed_on_its_sentence_score(ANSWER, 0.12, fake_judges(JUDGE_PROMPT))
    assert (result.passed, result.fact_results, result.truth) == (False, [], None)
    assert result.no_more_than_facts.verdict == "fail"
    assert result.no_more_than_facts.sources == [{"fact_ids": ["C1", "C2"], "noul": 0.12}]
    assert result.problems == ["the sentence says more than its facts"]


def test_facts_and_sentences_judged_before_keep_their_verdicts_and_are_not_paid_for_again() -> None:
    earlier_answer = MainAnswer(SENTENCE, ("C1", "C3"), SIMONE_QUESTION)
    earlier = check(answer=earlier_answer)
    llm, jev = FakeJudgeLLM(), FakeJev()
    result = check(llm=llm, jev=jev, verdicts_so_far=VerdictsSoFar.of(earlier_answer, earlier))
    assert result.passed is True
    assert (llm.asked, jev.asked) == (["fact number 2"], ["fact number 2"])
    assert [f.claim.id for f in result.fact_results] == ["C1", "C2"]
    assert (result.fact_results[0], result.truth) == (earlier.fact_results[0], earlier.truth)


def test_a_judge_outage_on_a_fact_is_an_error_not_a_failed_answer() -> None:
    with pytest.raises(MainAnswerCheckError) as caught:
        check(jev=FakeJev(errors={"fact number 2"}))
    assert caught.value.error_detail() == "main answer check could not run: jev: http 503"


def test_a_jev_outage_on_the_sentence_is_an_error_not_a_failed_answer() -> None:
    with pytest.raises(MainAnswerCheckError, match="jev: http 503"):
        check(jev=FakeJev(sentence_errors={SENTENCE}))


def test_a_truth_judge_outage_on_the_sentence_is_an_error_not_a_failed_answer() -> None:
    outage = LLMCallError("judge_true", "http", "down", 503)
    with pytest.raises(MainAnswerCheckError, match="judge_true"):
        check(llm=FakeJudgeLLM(errors={SENTENCE: outage}))
