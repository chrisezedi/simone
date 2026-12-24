"""Picking the leading answer: the best answer in the first research's facts, used only to guide the
second research.

It is picked with the same prompt as the main answer, but it is not the main answer: it is never
scored, checked or saved, and nothing after the second research is told about it. The real answer is
sometimes only found by the second research, so the main answer is chosen later, from the facts of
both (``settle_main_answer.py``).
"""

from agents.research.pipeline.angle import AngleQuestion
from agents.research.pipeline.find_facts import FoundFacts
from agents.research.pipeline.run_context import RunContext
from agents.research.pipeline.settle_main_answer import run_unscored_choice_stage


def pick_leading_answer(
    question: AngleQuestion, first_research: FoundFacts, ctx: RunContext
) -> str:
    """The leading answer's sentence, from one choice. Only the sentence is returned: the question
    the model sharpened to fit it is dropped, because the question stays as it was asked until a
    main answer passes its check."""
    choice = run_unscored_choice_stage("pick-leading-answer", question, first_research, ctx)
    return choice.main_answer.text
