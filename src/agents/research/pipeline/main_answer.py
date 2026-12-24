"""The main answer: the one answer a brief is built around, as the research steps hand it on.

Simone chooses it (``choose_main_answer.py``) and the judges check it (``check_main_answer.py``);
``settle_main_answer.py`` runs the two in order. An answer that passes is locked
(``lock_main_answer``): later steps never reword it or remove the facts under it.
"""

from collections.abc import Mapping
from dataclasses import dataclass

from agents.research.pipeline.angle import AngleQuestion

# The id the sentence's verdict rows are saved under.
ANSWER_CLAIM_ID = "answer"


@dataclass(frozen=True)
class MainAnswer:
    """The chosen answer: its sentence, the ids of the 1 to 3 facts it rests on, and the question
    it answers (the owner's exactly as typed, or Simone's, sharpened to fit the answer)."""

    text: str
    claim_ids: tuple[str, ...]
    question: AngleQuestion


@dataclass(frozen=True)
class LockedMainAnswer:
    """The answer as every later step gets it: a sentence nobody rewords, and the facts nobody
    drops. ``is_checked`` is False on an experiment's answer, which no judge has read."""

    text: str
    claim_ids: tuple[str, ...]
    is_checked: bool


def lock_main_answer(
    main_answer: MainAnswer, merged_into: Mapping[str, str], *, is_checked: bool
) -> LockedMainAnswer:
    """``main_answer`` after cross-checking. ``merged_into`` says where each fact ended up, so
    when two of the answer's facts were merged it cites the one that remains, once."""
    remaining_ids = dict.fromkeys(merged_into[fact_id] for fact_id in main_answer.claim_ids)
    return LockedMainAnswer(main_answer.text, tuple(remaining_ids), is_checked)
