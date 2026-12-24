"""The verdict rows a run saves for its main answer."""

from agents.research.pipeline.angle import AngleQuestion
from agents.research.pipeline.check_main_answer import MainAnswerCheck
from agents.research.pipeline.gate import FactResult, JudgeVerdict
from agents.research.pipeline.main_answer import MainAnswer
from agents.research.pipeline.schemas import Claim, Quote
from agents.research.pipeline.verdict_rows import (
    judgement_to_save_for_failed_main_answer,
    main_answer_verdict_rows,
)
from agents.research.rulebook import RULEBOOK_VERSION
from core.db.briefs_repo import VerdictRow

ANSWER = MainAnswer("Tides follow the moon.", ("C1",), AngleQuestion("Why tides?", "simone"))
SNAPSHOT = {
    "text": "Tides follow the moon.",
    "quotes": [],
    "source_ids": [],
    "claim_ids": ["C1"],
}


def verdict(criterion: str, value: str) -> JudgeVerdict:
    return JudgeVerdict(
        criterion="M3" if criterion == "M3" else "M2",
        verdict="pass" if value == "pass" else "fail",
        reason=f"{criterion} reason",
        sources=[{"noul": 0.1}],
        judge_model="a-judge",
        judge_provider=None,
        prompt_version=None,
    )


def failed_check() -> MainAnswerCheck:
    claim = Claim(
        id="C1",
        text="The moon pulls the sea.",
        quotes=[Quote(source_id="S1", text="the moon pulls")],
        source_ids=["S1"],
        support="single_source",
        disputed=False,
        hook_potential=False,
    )
    fact = FactResult(claim, verdict("M2", "pass"), verdict("M3", "fail"), "removed", "failed")
    return MainAnswerCheck(
        passed=False,
        fact_results=[fact],
        truth=verdict("M3", "pass"),
        no_more_than_facts=verdict("M2", "fail"),
        problems=["C1 did not pass"],
    )


def test_the_sentence_gets_one_row_per_judge_under_its_own_id_with_no_fact_outcome() -> None:
    truth, support = main_answer_verdict_rows(ANSWER, failed_check())
    assert truth == VerdictRow(
        criterion="M3", source="judge", claim_id="answer", verdict="pass", reason="M3 reason",
        rulebook_version=RULEBOOK_VERSION, judge_model="a-judge", judge_sources=[{"noul": 0.1}],
        outcome=None, fact=SNAPSHOT,
    )  # fmt: skip
    assert (support.criterion, support.claim_id, support.verdict) == ("M2", "answer", "fail")
    assert support.fact == SNAPSHOT


def test_a_failed_answer_saves_its_facts_rows_then_its_own_and_the_event_counts_only_facts() -> (
    None
):
    judged = judgement_to_save_for_failed_main_answer(
        ANSWER, failed_check(), {"M2": {"model": "a-judge"}}
    )
    assert [(row.claim_id, row.criterion, row.outcome) for row in judged.verdicts] == [
        ("C1", "M2", "removed"),
        ("C1", "M3", "removed"),
        ("answer", "M3", None),
        ("answer", "M2", None),
    ]
    assert judged.event == {
        "judged": 1, "removed": ["C1"], "unsure": [], "deleted_elements": [],
    }  # fmt: skip
    assert judged.judged_with == {"M2": {"model": "a-judge"}}
