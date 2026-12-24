"""Checking the main answer with the judges, before the brief is written around it.

First Jev scores whether the sentence says no more than its facts (``score_sentence``), which costs
almost nothing. A sentence under ``MIN_SENTENCE_SUPPORT`` has failed already
(``check_that_failed_on_its_sentence_score``). For any other (``check_main_answer``), each fact gets
both of the gate's judges and the truth judge reads the sentence. The answer passes only if every
fact is "kept", the truth verdict is "pass" and the score is high enough.

A true sentence can still fail because of one fact under it. ``rest_on_facts_that_passed`` then
drops that fact and scores the sentence again on the others, so a good answer isn't lost to a fact
it doesn't need.

A judge that is down is an error (``MainAnswerCheckError``), never a failed answer.
"""

from collections.abc import Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from dataclasses import dataclass, field, replace

from pydantic import JsonValue

from agents.research.pipeline.extract import IdentifiedCandidate
from agents.research.pipeline.gate import (
    FactResult,
    FactRun,
    GateJudges,
    JudgeVerdict,
    factual_verdict_for_text,
    judge_fact_with_both_judges,
)
from agents.research.pipeline.jev import JevError
from agents.research.pipeline.main_answer import ANSWER_CLAIM_ID, MainAnswer
from agents.research.pipeline.schemas import Claim, Quote
from agents.research.pipeline.search_stage import SourceDoc
from agents.research.search.exa_search import SearchError
from core.llm.errors import LLMCallError

# Jev's "says no more than its facts" score the sentence needs (tested 2026-12-16: overreaching
# sentences scored 0.12 or less, faithful ones 0.72 or more).
MIN_SENTENCE_SUPPORT = 0.6
# The run's details when the answer fails its check (``insufficient``) and when a judge was down
# (``error``, followed by ": <reason>"). ``core.api.card`` turns them into the card's words.
MAIN_ANSWER_FAILED = "main answer did not hold up"
MAIN_ANSWER_CHECK_ERROR = "main answer check could not run"
# Why a sentence under ``MIN_SENTENCE_SUPPORT`` is refused, for the next choice and the trace.
SAYS_MORE_THAN_ITS_FACTS = "the sentence says more than its facts"


def claim_from_extracted_fact(extracted_fact: IdentifiedCandidate) -> Claim:
    """A fact from extraction as the claim the judges read. The fields the judges never look at
    (support, dispute, hook) take their plainest values: cross-checking has not run yet."""
    return Claim(
        id=extracted_fact.id,
        text=extracted_fact.text,
        quotes=[Quote(source_id=extracted_fact.source_id, text=extracted_fact.quote)],
        source_ids=[extracted_fact.source_id],
        support="single_source",
        disputed=False,
        hook_potential=False,
    )


@dataclass(frozen=True)
class MainAnswerCheck:
    """What the judges found. ``fact_results`` are the answer's facts in its own order, as the gate
    would record them (so the final gate can reuse each one); ``truth`` is the M3 verdict on the
    sentence and ``no_more_than_facts`` the M2 one, both saved under claim id ``answer``.

    A sentence that scored too low never reached the paid judges: it has no ``fact_results``, and
    its ``truth`` is ``None``."""

    passed: bool
    fact_results: list[FactResult]
    truth: JudgeVerdict | None
    no_more_than_facts: JudgeVerdict
    problems: list[str]  # plain words for each reason it did not pass; empty when it passed


@dataclass(frozen=True)
class VerdictsSoFar:
    """What the paid judges already said earlier in this run, so nothing is paid for twice: each
    fact by its id, and the truth verdict on each sentence by its exact words."""

    facts: Mapping[str, FactResult] = field(default_factory=dict)
    sentences: Mapping[str, JudgeVerdict] = field(default_factory=dict)

    @classmethod
    def of(cls, main_answer: MainAnswer, check: MainAnswerCheck) -> "VerdictsSoFar":
        """The verdicts one check left behind."""
        return cls(
            facts={fact.claim.id: fact for fact in check.fact_results},
            sentences={} if check.truth is None else {main_answer.text: check.truth},
        )


class MainAnswerCheckError(Exception):
    """A judge could not run (its call failed after the retries). That is an outage, not a verdict:
    the answer is neither passed nor failed."""

    def __init__(self, detail: str) -> None:
        self.detail = detail
        super().__init__(self.error_detail())

    def error_detail(self) -> str:
        """The ``briefs.error_detail`` string."""
        return f"{MAIN_ANSWER_CHECK_ERROR}: {self.detail}"


def _facts_of_answer(
    main_answer: MainAnswer, facts: Sequence[IdentifiedCandidate]
) -> list[IdentifiedCandidate]:
    facts_by_id = {fact.id: fact for fact in facts}
    return [facts_by_id[fact_id] for fact_id in main_answer.claim_ids]


def score_sentence(
    main_answer: MainAnswer, facts: Sequence[IdentifiedCandidate], judges: GateJudges
) -> float:
    """How surely (0 to 1) the sentence says no more than its facts say together. Nearly free, so
    it is asked before paying for the other judges. Raises ``MainAnswerCheckError`` when Jev is
    down."""
    fact_texts = [fact.text for fact in _facts_of_answer(main_answer, facts)]
    try:
        return judges.jev.sentence_within_facts(main_answer.text, fact_texts)
    except JevError as error:
        raise MainAnswerCheckError(error.error_detail()) from error


def _sentence_support_verdict(
    score: float, fact_ids: Sequence[str], judges: GateJudges
) -> JudgeVerdict:
    sources: JsonValue = [{"fact_ids": list(fact_ids), "noul": score}]
    return JudgeVerdict(
        criterion="M2",
        verdict="pass" if score >= MIN_SENTENCE_SUPPORT else "fail",
        reason=(
            f"Jev scored the sentence {score:.2f} for saying no more than its facts "
            f"(it needs {MIN_SENTENCE_SUPPORT:.1f})"
        ),
        sources=sources,
        judge_model=judges.jev_model,
        judge_provider=None,
        prompt_version=None,
    )


def _named_fact(fact: FactResult) -> str:
    """The fact by its id and its words: a later choice no longer gets a refused fact in its list,
    so the id alone would say nothing."""
    return f'fact {fact.claim.id} ("{fact.claim.text}")'


def _on_one_line(text: str) -> str:
    return " ".join(text.split())


def _problems_with_fact(fact: FactResult) -> list[str]:
    """What the judges found wrong with one fact, each with the judge's own reason."""
    problems: list[str] = []
    name = _named_fact(fact)
    if fact.m2 is not None and fact.m2.verdict != "pass":
        problems.append(
            f"the quote under {name} does not clearly back it: {_on_one_line(fact.m2.reason)}"
        )
    if fact.m3 is None or fact.m3.verdict == "pass":
        return problems
    truth_reason = _on_one_line(fact.m3.reason)
    if fact.m3.verdict == "fail":
        problems.append(f"{name} was found false: {truth_reason}")
    elif fact.m3.verdict == "unsure":
        problems.append(f"{name} could not be confirmed as true: {truth_reason}")
    else:
        problems.append(f"the truth of {name} could not be judged: {truth_reason}")
    return problems


def _problems_found(
    fact_results: Sequence[FactResult], truth: JudgeVerdict, support: JudgeVerdict
) -> list[str]:
    problems = [problem for fact in fact_results for problem in _problems_with_fact(fact)]
    if truth.verdict != "pass":
        problems.append(f"the sentence was not judged true: {_on_one_line(truth.reason)}")
    if support.verdict != "pass":
        problems.append(SAYS_MORE_THAN_ITS_FACTS)
    return problems


def check_that_failed_on_its_sentence_score(
    main_answer: MainAnswer, sentence_score: float, judges: GateJudges
) -> MainAnswerCheck:
    """The check of a sentence that scored under ``MIN_SENTENCE_SUPPORT``: it has failed already,
    so the paid judges are not called for it."""
    return MainAnswerCheck(
        passed=False,
        fact_results=[],
        truth=None,
        no_more_than_facts=_sentence_support_verdict(sentence_score, main_answer.claim_ids, judges),
        problems=[SAYS_MORE_THAN_ITS_FACTS],
    )


def check_main_answer(
    main_answer: MainAnswer,
    facts: Sequence[IdentifiedCandidate],
    sources: Sequence[SourceDoc],
    *,
    topic: str,
    judges: GateJudges,
    sentence_score: float,
    verdicts_so_far: VerdictsSoFar,
) -> MainAnswerCheck:
    """Run the paid judges on the answer, in parallel (the cost meter and trace carry into each).

    ``facts`` and ``sources`` are those of both researches; the answer's own facts are picked out by
    id. ``sentence_score`` is ``score_sentence``'s, taken as given: asking twice could give two
    different answers. A fact or sentence in ``verdicts_so_far`` keeps the verdict it has.
    Raises ``MainAnswerCheckError`` when any judge call fails after its retries.
    """
    claims = [claim_from_extracted_fact(fact) for fact in _facts_of_answer(main_answer, facts)]
    pages = {source.id: source.text for source in sources}
    publishers = {source.id: source.publisher for source in sources}
    with ThreadPoolExecutor(
        max_workers=len(claims) + 1, thread_name_prefix="simone-main-answer"
    ) as pool:
        fact_futures = [
            pool.submit(
                copy_context().run,
                _judge_fact,
                claim,
                publishers,
                topic,
                pages,
                judges,
                verdicts_so_far,
            )
            for claim in claims
        ]
        truth_future = pool.submit(
            copy_context().run,
            _judge_truth_of_sentence,
            main_answer.text,
            topic,
            judges,
            verdicts_so_far,
        )
        try:
            fact_results = [future.result() for future in fact_futures]
            truth = truth_future.result()
        except (JevError, SearchError, LLMCallError) as error:
            raise MainAnswerCheckError(error.error_detail()) from error
    support = _sentence_support_verdict(sentence_score, main_answer.claim_ids, judges)
    passed = (
        all(fact.outcome == "kept" for fact in fact_results)
        and truth.verdict == "pass"
        and support.verdict == "pass"
    )
    problems = _problems_found(fact_results, truth, support)
    return MainAnswerCheck(passed, fact_results, truth, support, problems)


@dataclass(frozen=True)
class AnswerOnFewerFacts:
    """A true sentence resting only on those of its facts that passed, and its check."""

    main_answer: MainAnswer
    check: MainAnswerCheck
    sentence_score: float
    dropped_fact_ids: list[str]


def can_rest_on_fewer_facts(check: MainAnswerCheck) -> bool:
    """Whether the sentence is true and only some of its facts did not pass."""
    facts_kept = [fact.outcome == "kept" for fact in check.fact_results]
    is_true = check.truth is not None and check.truth.verdict == "pass"
    return is_true and any(facts_kept) and not all(facts_kept)


def rest_on_facts_that_passed(
    main_answer: MainAnswer,
    check: MainAnswerCheck,
    facts: Sequence[IdentifiedCandidate],
    judges: GateJudges,
) -> AnswerOnFewerFacts:
    """Drop the facts that did not pass and score the same sentence on the rest. The paid judges'
    verdicts stand, so only the score is asked for again. Raises ``MainAnswerCheckError`` when Jev
    is down."""
    kept = [fact for fact in check.fact_results if fact.outcome == "kept"]
    dropped = [fact.claim.id for fact in check.fact_results if fact.outcome != "kept"]
    on_fewer_facts = replace(main_answer, claim_ids=tuple(fact.claim.id for fact in kept))
    score = score_sentence(on_fewer_facts, facts, judges)
    support = _sentence_support_verdict(score, on_fewer_facts.claim_ids, judges)
    passed = support.verdict == "pass"
    new_check = MainAnswerCheck(
        passed=passed,
        fact_results=kept,
        truth=check.truth,
        no_more_than_facts=support,
        problems=[] if passed else [SAYS_MORE_THAN_ITS_FACTS],
    )
    return AnswerOnFewerFacts(on_fewer_facts, new_check, score, dropped)


def _judge_fact(
    claim: Claim,
    publishers: dict[str, str],
    topic: str,
    pages: dict[str, str],
    judges: GateJudges,
    verdicts_so_far: VerdictsSoFar,
) -> FactResult:
    """One of the answer's facts through both judges, unless they already read it. A judge outage
    is raised, not recorded."""
    if claim.id in verdicts_so_far.facts:
        return verdicts_so_far.facts[claim.id]
    run: FactRun = judge_fact_with_both_judges(
        claim, publishers=publishers, topic=topic, pages=pages, judges=judges
    )
    if run.error_detail is not None:
        raise MainAnswerCheckError(run.error_detail)
    return run.result


def _judge_truth_of_sentence(
    sentence: str, topic: str, judges: GateJudges, verdicts_so_far: VerdictsSoFar
) -> JudgeVerdict:
    """The truth judge on the answer's sentence, unless it already read these exact words."""
    if sentence in verdicts_so_far.sentences:
        return verdicts_so_far.sentences[sentence]
    return factual_verdict_for_text(ANSWER_CLAIM_ID, sentence, topic, judges)
