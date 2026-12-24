"""Settling the main answer: Simone chooses it from the facts of both researches, and the judges
check it before the brief is written. This module holds the order of the steps and their trace;
``choose_main_answer.py`` and ``check_main_answer.py`` hold the decisions, and ``run.py`` saves the
result.

The leading answer that guided the second research (``pick_leading_answer.py``) has no say here: the
main answer may be the same or a different one.

**Two tries.** When the first answer fails its check, Simone tries once more, without the facts the
check did not keep. The second answer may be a different one, or the same one resting on facts that
passed. What the judges already said is reused, so nothing is paid for twice.

**Dropping a fact.** When the sentence is true but a fact under it did not pass, that fact is
dropped and the sentence scored again on the facts that did. If they still support it, the answer
has passed and no second try is needed. A dropped fact never reaches the writer.

**Two wordings a try.** Right after choosing, Jev scores whether the sentence says no more than its
facts. That costs almost nothing, so a sentence that scores too low gets one more choice before the
paid judges run. If the second one scores too low too, the try has failed and the paid judges are
never called for it.

Every choice after the first is told which answers were refused before it, and why. It always
starts from the question as it was asked, never from one sharpened to fit a refused answer.

An experiment brief has no judges: its answer is chosen once and stays unchecked. It keeps its
question as it was too, because a question is only sharpened to fit an answer that passed.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace

from agents.research.pipeline.angle import AngleQuestion
from agents.research.pipeline.check_main_answer import (
    MIN_SENTENCE_SUPPORT,
    SAYS_MORE_THAN_ITS_FACTS,
    AnswerOnFewerFacts,
    MainAnswerCheck,
    VerdictsSoFar,
    can_rest_on_fewer_facts,
    check_main_answer,
    check_that_failed_on_its_sentence_score,
    rest_on_facts_that_passed,
    score_sentence,
)
from agents.research.pipeline.choose_main_answer import (
    MainAnswerChoice,
    RefusedAnswer,
    choose_main_answer,
)
from agents.research.pipeline.find_facts import FoundFacts, leave_out_facts
from agents.research.pipeline.gate import FactResult, GateJudges
from agents.research.pipeline.main_answer import LockedMainAnswer, MainAnswer, lock_main_answer
from agents.research.pipeline.run_context import RunContext, prompt_metadata
from agents.research.pipeline.verdict_rows import main_answer_verdict_rows
from core.db.briefs_repo import VerdictRow
from core.tracing import JsonValue, excerpt


@dataclass(frozen=True)
class SettledMainAnswer:
    """The chosen answer and what the judges found; ``check`` is ``None`` when there were no
    judges (an experiment). ``judged_facts`` are the facts the judges read in either try, by id,
    so the final gate does not judge them again. ``dropped_fact_ids`` are the facts the passing
    answer was first chosen with and no longer rests on."""

    main_answer: MainAnswer
    check: MainAnswerCheck | None
    judged_facts: Mapping[str, FactResult] = field(default_factory=dict)
    dropped_fact_ids: Sequence[str] = ()

    def locked(self, merged_into: Mapping[str, str]) -> LockedMainAnswer:
        """The answer for the later steps, once cross-checking has said where its facts are."""
        is_checked = self.check is not None and self.check.passed
        return lock_main_answer(self.main_answer, merged_into, is_checked=is_checked)

    @property
    def verdict_rows(self) -> list[VerdictRow]:
        """The judges' rows on the answer's own sentence; none when it was not checked."""
        return [] if self.check is None else main_answer_verdict_rows(self.main_answer, self.check)

    @property
    def fact_ids_to_leave_out(self) -> set[str]:
        """The facts the writer must not get: those shown to be false or not backed by their page,
        and those dropped from the answer. A fact the judges were only unsure about in a failed
        try is not among them."""
        removed = {
            fact_id for fact_id, fact in self.judged_facts.items() if fact.outcome == "removed"
        }
        return removed | set(self.dropped_fact_ids)


@dataclass(frozen=True)
class _ScoredAnswer:
    main_answer: MainAnswer
    sentence_score: float

    @property
    def scored_too_low(self) -> bool:
        return self.sentence_score < MIN_SENTENCE_SUPPORT


@dataclass(frozen=True)
class _Try:
    """One try: the answer it ended on and that answer's check. ``refused`` is every answer
    refused so far, the earlier try's included, in order. ``judged_facts`` are all the facts the
    judges read for it, ``dropped_fact_ids`` those the answer passed without."""

    main_answer: MainAnswer
    check: MainAnswerCheck
    refused: list[RefusedAnswer]
    judged_facts: list[FactResult]
    dropped_fact_ids: list[str]

    @property
    def reached_the_paid_judges(self) -> bool:
        return self.check.truth is not None


def settle_main_answer(
    question: AngleQuestion, found: FoundFacts, ctx: RunContext
) -> SettledMainAnswer:
    """Choose the main answer from ``found``, the facts of both researches, and have the judges
    check it, with one more try when the first answer fails.

    When both tries fail, the failed answer is returned (``check.passed`` is False): ending the run
    is the caller's job. Raises ``MainAnswerCheckError`` when a judge is down.
    """
    if ctx.judges is None:
        return _settle_without_judges(question, found, ctx)
    first = _run_one_try(question, found, ctx, ctx.judges, [], VerdictsSoFar())
    if first.check.passed:
        return _result_of_tries(first, [first])
    second = _run_one_try(
        question,
        leave_out_facts(found, _facts_not_kept(first.check)),
        ctx,
        ctx.judges,
        first.refused,
        VerdictsSoFar.of(first.main_answer, first.check),
    )
    # When only the first try reached the paid judges, it is the one to report: their verdicts say
    # more about why the run ended than a sentence score alone.
    only_the_first_was_judged = first.reached_the_paid_judges and not second.reached_the_paid_judges
    return _result_of_tries(first if only_the_first_was_judged else second, [first, second])


def _result_of_tries(reported: _Try, tries: Sequence[_Try]) -> SettledMainAnswer:
    """The ``reported`` try's answer and check, with every fact judged in any of the ``tries``."""
    judged_facts = {fact.claim.id: fact for each_try in tries for fact in each_try.judged_facts}
    return SettledMainAnswer(
        reported.main_answer, reported.check, judged_facts, reported.dropped_fact_ids
    )


def _facts_not_kept(check: MainAnswerCheck) -> set[str]:
    """The facts the judges did not pass, unsure ones included: no answer may rest on them."""
    return {fact.claim.id for fact in check.fact_results if fact.outcome != "kept"}


def _run_one_try(
    question: AngleQuestion,
    found: FoundFacts,
    ctx: RunContext,
    judges: GateJudges,
    refused_before: Sequence[RefusedAnswer],
    verdicts_so_far: VerdictsSoFar,
) -> _Try:
    """Choose an answer, with a second wording when its sentence scores too low, and check it."""
    refused = list(refused_before)
    scored = _run_choice_stage(question, found, ctx, judges, refused)
    if scored.scored_too_low:
        refused.append(_as_refused_answer(scored.main_answer, [SAYS_MORE_THAN_ITS_FACTS]))
        scored = _run_choice_stage(question, found, ctx, judges, refused)
    if scored.scored_too_low:
        check = check_that_failed_on_its_sentence_score(
            scored.main_answer, scored.sentence_score, judges
        )
    else:
        check = _run_check_stage(scored, found, ctx, judges, verdicts_so_far)
    if can_rest_on_fewer_facts(check):
        on_fewer_facts = _run_drop_facts_stage(scored.main_answer, check, found, ctx, judges)
        if on_fewer_facts.check.passed:
            return _Try(
                on_fewer_facts.main_answer,
                on_fewer_facts.check,
                refused,
                judged_facts=check.fact_results,
                dropped_fact_ids=on_fewer_facts.dropped_fact_ids,
            )
    if not check.passed:
        refused.append(_as_refused_answer(scored.main_answer, check.problems))
    return _Try(
        scored.main_answer, check, refused, judged_facts=check.fact_results, dropped_fact_ids=[]
    )


def _as_refused_answer(main_answer: MainAnswer, reasons: Sequence[str]) -> RefusedAnswer:
    return RefusedAnswer(main_answer.text, main_answer.claim_ids, tuple(reasons))


def _settle_without_judges(
    question: AngleQuestion, found: FoundFacts, ctx: RunContext
) -> SettledMainAnswer:
    """An experiment's answer: one choice, neither scored nor checked."""
    choice = run_unscored_choice_stage("choose-main-answer", question, found, ctx)
    return SettledMainAnswer(replace(choice.main_answer, question=question), check=None)


def run_unscored_choice_stage(
    stage: str, question: AngleQuestion, found: FoundFacts, ctx: RunContext
) -> MainAnswerChoice:
    """One choice that no judge scores, on the trace as ``stage``: an experiment's main answer, or
    any run's leading answer."""
    with ctx.run.stage(
        stage,
        "chain",
        input=_choice_stage_input(question, found, []),
        metadata=prompt_metadata(ctx.prompts.choose_main_answer),
    ) as span:
        choice = _request_choice_from_model(question, found, ctx, [])
        span.set_output(_choice_stage_output(choice))
    return choice


def _run_choice_stage(
    question: AngleQuestion,
    found: FoundFacts,
    ctx: RunContext,
    judges: GateJudges,
    refused: Sequence[RefusedAnswer],
) -> _ScoredAnswer:
    """One choice, with Jev's score for its sentence."""
    with ctx.run.stage(
        "choose-main-answer",
        "chain",
        input=_choice_stage_input(question, found, refused),
        metadata=prompt_metadata(ctx.prompts.choose_main_answer),
    ) as span:
        choice = _request_choice_from_model(question, found, ctx, refused)
        output = _choice_stage_output(choice)
        span.set_output(output)  # kept even if Jev is down
        scored = _ScoredAnswer(
            choice.main_answer, score_sentence(choice.main_answer, found.facts, judges)
        )
        output = {**output, "sentence_score": scored.sentence_score}
        if scored.scored_too_low:
            output["refused_because"] = [SAYS_MORE_THAN_ITS_FACTS]
        span.set_output(output)
    return scored


def _request_choice_from_model(
    question: AngleQuestion,
    found: FoundFacts,
    ctx: RunContext,
    refused: Sequence[RefusedAnswer],
) -> MainAnswerChoice:
    return choose_main_answer(
        question,
        found.facts,
        found.sources,
        ctx.deps.llm,
        ctx.prompts.choose_main_answer,
        topic=ctx.topic,
        refused=refused,
    )


def _choice_stage_input(
    question: AngleQuestion, found: FoundFacts, refused: Sequence[RefusedAnswer]
) -> JsonValue:
    """What the choice was given, for the trace; ``refused_answers`` only when there are some."""
    given: dict[str, JsonValue] = {
        "question": question.text,
        "asked_by": question.source,
        "claim_ids": [fact.id for fact in found.facts],
    }
    if refused:
        given["refused_answers"] = [
            {
                "main_answer": excerpt(answer.text),
                "claim_ids": list(answer.claim_ids),
                "reasons": [excerpt(reason) for reason in answer.reasons],
            }
            for answer in refused
        ]
    return given


def _choice_stage_output(choice: MainAnswerChoice) -> dict[str, JsonValue]:
    """Every candidate, which one was chosen and why, for the trace."""
    return {
        "candidates": [
            {
                "question": excerpt(candidate.question),
                "main_answer": excerpt(candidate.main_answer),
                "fact_ids": candidate.fact_ids,
            }
            for candidate in choice.candidates
        ],
        "chosen": choice.chosen_number,
        "why": excerpt(choice.why),
    }


def _run_check_stage(
    scored: _ScoredAnswer,
    found: FoundFacts,
    ctx: RunContext,
    judges: GateJudges,
    verdicts_so_far: VerdictsSoFar,
) -> MainAnswerCheck:
    """The paid judges on an answer whose sentence scored high enough, on the trace."""
    main_answer = scored.main_answer
    with ctx.run.stage(
        "check-main-answer",
        "guardrail",
        input={"main_answer": main_answer.text, "claim_ids": list(main_answer.claim_ids)},
        metadata=prompt_metadata(judges.prompt),
    ) as span:
        check = check_main_answer(
            main_answer,
            found.facts,
            found.sources,
            topic=ctx.topic,
            judges=judges,
            sentence_score=scored.sentence_score,
            verdicts_so_far=verdicts_so_far,
        )
        span.set_output(_check_stage_output(check, scored.sentence_score))
    return check


def _run_drop_facts_stage(
    main_answer: MainAnswer,
    check: MainAnswerCheck,
    found: FoundFacts,
    ctx: RunContext,
    judges: GateJudges,
) -> AnswerOnFewerFacts:
    """The same sentence on only the facts that passed, on the trace."""
    with ctx.run.stage(
        "drop-facts-that-did-not-pass",
        "guardrail",
        input={"main_answer": main_answer.text, "claim_ids": list(main_answer.claim_ids)},
    ) as span:
        on_fewer_facts = rest_on_facts_that_passed(main_answer, check, found.facts, judges)
        span.set_output(
            {
                "dropped": list(on_fewer_facts.dropped_fact_ids),
                "sentence_score": on_fewer_facts.sentence_score,
                "answer_is_kept": on_fewer_facts.check.passed,
            }
        )
    return on_fewer_facts


def _check_stage_output(check: MainAnswerCheck, sentence_score: float) -> JsonValue:
    return {
        "passed": check.passed,
        "facts": {
            fact.claim.id: {
                "outcome": fact.outcome,
                "quote_supports_fact": fact.m2.verdict if fact.m2 is not None else None,
                "fact_is_true": fact.m3.verdict if fact.m3 is not None else None,
            }
            for fact in check.fact_results
        },
        "sentence_is_true": check.truth.verdict if check.truth is not None else None,
        "sentence_is_true_reason": excerpt(check.truth.reason) if check.truth is not None else None,
        "sentence_score": sentence_score,
        "problems": [excerpt(problem) for problem in check.problems],
    }
