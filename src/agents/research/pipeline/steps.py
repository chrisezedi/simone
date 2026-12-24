"""Simone's internal stages grouped into the 10 steps the board shows, in the order they run.

The pipeline saves the step's ``key`` on the brief (``briefs.current_step``) as each step starts;
the API turns it back into ``{number, total, label}``. This table is the one place the grouping
lives.
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class BoardStep:
    number: int  # 1-based, in run order
    key: str  # what ``briefs.current_step`` stores
    label: str  # what the board shows
    stages: tuple[str, ...]  # the internal stage names (tracing step names) in this step


BOARD_STEPS: tuple[BoardStep, ...] = (
    # Planning settles the question first: the plan, then (for a topic that isn't a question)
    # the quick scan and the angle choice, then the searches aimed at the question.
    BoardStep(
        1,
        "planning",
        "Planning",
        ("plan-topic", "quick-scan", "choose-angle", "target-queries"),
    ),
    # Simone's second angle (after her first came up short) is chosen and its searches written
    # in step 2, so the card goes back to "Searching sources" as soon as the retry starts.
    BoardStep(
        2,
        "searching_sources",
        "Searching sources",
        ("choose-second-angle", "second-target-queries", "search-sources"),
    ),
    BoardStep(3, "extracting_claims", "Extracting claims", ("extract-claims", "widen-quotes")),
    # The second research, guided by the leading answer, which is picked just before it.
    BoardStep(
        4,
        "researching_answer",
        "Researching the answer",
        (
            "pick-leading-answer",
            "enriching-queries",
            "search-enriching-sources",
            "extract-enriching-claims",
            "widen-enriching-quotes",
        ),
    ),
    # Chosen and checked after both researches, from all their facts.
    BoardStep(
        5,
        "choosing_main_answer",
        "Choosing the main answer",
        ("choose-main-answer", "check-main-answer", "drop-facts-that-did-not-pass"),
    ),
    BoardStep(6, "cross_checking", "Cross-checking", ("cross-check-claims",)),
    BoardStep(7, "writing_brief", "Writing brief", ("synthesize-brief",)),
    BoardStep(8, "reviewing_draft", "Reviewing draft", ("reflect-draft", "revise-draft")),
    BoardStep(9, "checking_format", "Checking format", ("validate-brief",)),
    BoardStep(10, "judging_facts", "Judging facts", ("judge-facts",)),
)
TOTAL_STEPS = len(BOARD_STEPS)

_BY_STAGE = {stage: step for step in BOARD_STEPS for stage in step.stages}
_BY_KEY = {step.key: step for step in BOARD_STEPS}


def step_for_stage(stage: str) -> BoardStep | None:
    """The board step an internal stage belongs to; ``None`` for stages the board does not show
    (e.g. the ``fact Cn`` steps recorded after the save)."""
    return _BY_STAGE.get(stage)


def step_for_key(key: str | None) -> BoardStep | None:
    """The board step a stored ``current_step`` names; ``None`` when unset or unknown."""
    return None if key is None else _BY_KEY.get(key)
