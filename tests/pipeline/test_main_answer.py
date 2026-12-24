"""Locking the main answer, once cross-checking has said where its facts are."""

from agents.research.pipeline.main_answer import LockedMainAnswer, lock_main_answer
from tests.pipeline.main_answer_samples import ANSWER, SENTENCE


def test_a_locked_answer_cites_the_fact_that_remains_when_one_was_merged() -> None:
    merged_into = {"C1": "C1", "C2": "C1", "C3": "C3"}
    locked = lock_main_answer(ANSWER, merged_into, is_checked=True)
    assert locked == LockedMainAnswer(text=SENTENCE, claim_ids=("C1",), is_checked=True)


def test_a_locked_answer_keeps_its_facts_when_none_were_merged() -> None:
    locked = lock_main_answer(ANSWER, {"C1": "C1", "C2": "C2"}, is_checked=False)
    assert locked == LockedMainAnswer(text=SENTENCE, claim_ids=("C1", "C2"), is_checked=False)
