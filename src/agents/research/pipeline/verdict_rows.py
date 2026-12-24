"""The verdict rows a run saves: the format check's, the judges' on every fact, and the judges' on
the main answer's own sentence."""

from collections.abc import Sequence

from pydantic import JsonValue

from agents.research.pipeline.check_main_answer import MainAnswerCheck
from agents.research.pipeline.gate import FactResult, GateResult, JudgeVerdict, Outcome
from agents.research.pipeline.main_answer import ANSWER_CLAIM_ID, MainAnswer
from agents.research.pipeline.validate import ValidationResult
from agents.research.rulebook import RULEBOOK_VERSION
from core.db.briefs_repo import Judged, VerdictRow


def format_verdict_row(result: ValidationResult) -> VerdictRow:
    """The M1 format verdict: the only check Simone records itself."""
    return VerdictRow(
        criterion="M1",
        source="code",
        claim_id=None,
        verdict="pass" if result.m1_passed else "fail",
        reason="; ".join(result.problems) or None,
        rulebook_version=RULEBOOK_VERSION,
    )


def _judge_row(
    claim_id: str, verdict: JudgeVerdict, outcome: Outcome | None, snapshot: JsonValue
) -> VerdictRow:
    return VerdictRow(
        criterion=verdict.criterion,
        source="judge",
        claim_id=claim_id,
        verdict=verdict.verdict,
        reason=verdict.reason,
        rulebook_version=RULEBOOK_VERSION,
        judge_model=verdict.judge_model,
        judge_provider=verdict.judge_provider,
        prompt_version=verdict.prompt_version,
        judge_sources=verdict.sources,
        outcome=outcome,
        fact=snapshot,
    )


def _fact_verdict_rows(facts: Sequence[FactResult]) -> list[VerdictRow]:
    """One row per fact per judge that finished, with the fact's outcome and a snapshot of it."""
    return [
        _judge_row(fact.claim.id, verdict, fact.outcome, _fact_snapshot(fact))
        for fact in facts
        for verdict in (fact.m2, fact.m3)
        if verdict is not None
    ]


def _fact_snapshot(fact: FactResult) -> JsonValue:
    """The fact as judged, so it stays readable after it has left the brief."""
    return {
        "text": fact.claim.text,
        "quotes": [{"source_id": q.source_id, "text": q.text} for q in fact.claim.quotes],
        "source_ids": list(fact.claim.source_ids),
    }


def main_answer_verdict_rows(main_answer: MainAnswer, check: MainAnswerCheck) -> list[VerdictRow]:
    """The truth judge's row on the answer's sentence (when that judge read it), and Jev's on
    whether it says no more than its facts. They have no outcome: the sentence is not a fact, so it
    is never kept or removed."""
    snapshot: JsonValue = {
        "text": main_answer.text,
        "quotes": [],
        "source_ids": [],
        "claim_ids": list(main_answer.claim_ids),
    }
    return [
        _judge_row(ANSWER_CLAIM_ID, verdict, None, snapshot)
        for verdict in (check.truth, check.no_more_than_facts)
        if verdict is not None
    ]


def _judged_event(
    facts: Sequence[FactResult], deleted_elements: Sequence[str]
) -> dict[str, JsonValue]:
    """The ``judged`` event's detail. It counts facts only, never the main answer's sentence."""
    return {
        "judged": len(facts),
        "removed": [fact.claim.id for fact in facts if fact.outcome == "removed"],
        "unsure": [fact.claim.id for fact in facts if fact.outcome == "unsure"],
        "deleted_elements": list(deleted_elements),
    }


def judgement_to_save_from_gate(gate: GateResult, main_answer_rows: Sequence[VerdictRow]) -> Judged:
    """What a run that reached the gate saves: every fact's rows, then the main answer's own."""
    return Judged(
        verdicts=[*_fact_verdict_rows(gate.facts), *main_answer_rows],
        event=_judged_event(gate.facts, gate.deleted_elements),
        judged_with=gate.judged_with,
    )


def judgement_to_save_for_failed_main_answer(
    main_answer: MainAnswer, check: MainAnswerCheck, judged_with: dict[str, JsonValue]
) -> Judged:
    """What a run that ends because its main answer failed the check saves: the rows of the facts
    the answer rests on, then its own."""
    return Judged(
        verdicts=[
            *_fact_verdict_rows(check.fact_results),
            *main_answer_verdict_rows(main_answer, check),
        ],
        event=_judged_event(check.fact_results, []),
        judged_with=judged_with,
    )
