"""Planning the cards: Opus turns a timed script into a card plan for an editorial-stack video.

Where it sits in the flow: script → voice → word timing → **card plan** → pictures → page.

Opus gets the pinned ``video/plan_cards`` prompt as its instructions, and a request built here:
the topic and the script as JSON, where every frame lists its spoken words one by one, each with
the second it is spoken, so Opus can keep every card on screen long enough. The answer must fill
in ``CardPlan``.

If the plan breaks the free rules (``find_card_plan_problems``), it goes back to Opus once with
the problems. Whatever is still wrong after that is fixed in code (``repair_card_plan``), and
the plan comes back with one short note for the owner ("The card plan was repaired: ..."). The
step fails only when even the repaired plan breaks a rule (its cards don't cover every frame
once and in order), or when Opus can't answer at all.
"""

import json
import logging
from typing import Protocol

from pydantic import BaseModel

from scriptwriter.script_form import ScriptForm
from simone.config import VIDEO_OPUS_PRICE
from simone.costs import metered
from simone.llm.client import MAX_TOKENS, StructuredResult
from simone.llm.errors import LLMCallError, StepName
from simone.pipeline.prompt_store import FetchedPrompt
from simone.video.cards.card_plan import CardPlan, find_card_plan_problems, repair_card_plan
from simone.video.frame_timing import FrameTimings
from simone.video.opus_failure_reasons import plain_reason_for_opus_failure
from simone.video.video_cost_ledger import CostLedger, worst_case_call_cost_usd
from simone.video.video_steps import VideoStepError
from simone.video.word_timing import WordAlignment

__all__ = [
    "PLAN_CARDS_PROMPT_NAME",
    "CardPlanAndNotes",
    "CardPlanner",
    "build_card_plan_request",
    "plan_the_cards",
]

PLAN_CARDS_PROMPT_NAME = "video/plan_cards"
PLAN_CARDS_STEP: StepName = "video_plan_cards"
PROBLEMS_SHOWN_IN_THE_FAILURE = 3

logger = logging.getLogger(__name__)


class CardPlanAndNotes(BaseModel):
    """A card plan that keeps the free rules, and the owner's notes about it: one line when code
    had to repair it, none when Opus got it right. Saved as one, so a resume keeps the notes."""

    plan: CardPlan
    notes: list[str]


class CardPlanner(Protocol):
    """The one method of ``LLMClient`` card planning uses (tests pass a fake)."""

    def structured_with_usage[T: BaseModel](
        self, step: StepName, *, system: str, user: str, schema: type[T]
    ) -> StructuredResult[T]: ...


def build_card_plan_request(
    *, topic: str, script: ScriptForm, timings: FrameTimings, alignment: WordAlignment
) -> str:
    """What Opus reads: the topic and the script's frames, numbered from 1, each with its
    voiceover and its spoken words, each word with the second it is spoken."""
    frames = [
        {
            "number": number,
            "start_seconds": round(time.start, 2),
            "duration_seconds": round(time.duration, 2),
            "voiceover": frame.voiceover,
            "words": [
                {"word": word.text, "second": round(word.start, 2)}
                for word in alignment.words
                if word.frame_number == number
            ],
        }
        for number, (frame, time) in enumerate(
            zip(script.frames, timings.frames, strict=True), start=1
        )
    ]
    timed_script = {
        "topic": topic,
        "total_seconds": round(timings.total_seconds, 2),
        "frames": frames,
    }
    return f"<script>\n{json.dumps(timed_script, ensure_ascii=False, indent=2)}\n</script>"


def plan_the_cards(
    *,
    topic: str,
    script: ScriptForm,
    timings: FrameTimings,
    alignment: WordAlignment,
    llm: CardPlanner,
    prompt: FetchedPrompt,
    ledger: CostLedger,
    cost_limit_usd: float,
) -> CardPlanAndNotes:
    """A card plan that keeps the free rules. Asks Opus once, sends the problems back once,
    then repairs in code what is left, with a note saying so. Raises ``VideoStepError`` when
    Opus can't answer or the cards still don't cover the frames, and ``CostLimitReachedError``
    before a call that could go past the limit."""
    total_seconds = timings.total_seconds
    request = build_card_plan_request(
        topic=topic, script=script, timings=timings, alignment=alignment
    )
    plan = _ask_for_a_card_plan(request, llm, prompt, ledger, cost_limit_usd)
    problems = find_card_plan_problems(plan, script, alignment, total_seconds, topic=topic)
    if not problems:
        return CardPlanAndNotes(plan=plan, notes=[])
    logger.info("The first card plan broke %d rules; sending them back.", len(problems))
    problem_lines = "\n".join(f"- {problem}" for problem in problems)
    second_request = (
        f"{request}\n\n<problems>\nYour last plan broke these rules. Fix them and send the "
        f"whole plan again:\n{problem_lines}\n</problems>"
    )
    plan = _ask_for_a_card_plan(second_request, llm, prompt, ledger, cost_limit_usd)
    problems = find_card_plan_problems(plan, script, alignment, total_seconds, topic=topic)
    if not problems:
        return CardPlanAndNotes(plan=plan, notes=[])
    logger.info("Repairing the card plan in code: %s", problems)
    repaired = repair_card_plan(plan, script, alignment, total_seconds, topic=topic)
    still_broken = find_card_plan_problems(repaired, script, alignment, total_seconds, topic=topic)
    if still_broken:
        raise VideoStepError(
            "planning",
            "The card plan didn't fit the script: "
            + " ".join(still_broken[:PROBLEMS_SHOWN_IN_THE_FAILURE]),
        )
    return CardPlanAndNotes(plan=repaired, notes=[_repair_note(problems)])


def _repair_note(problems: list[str]) -> str:
    """One short line for the owner: the first thing code fixed, and how many more."""
    more = f" (and {len(problems) - 1} more)" if len(problems) > 1 else ""
    return f"The card plan was repaired: {problems[0]}{more}"


def _ask_for_a_card_plan(
    request: str,
    llm: CardPlanner,
    prompt: FetchedPrompt,
    ledger: CostLedger,
    cost_limit_usd: float,
) -> CardPlan:
    """One Opus call, refused beforehand if its worst case could pass the cost limit; what it
    really cost goes on the ledger under "planning", even when it fails."""
    ledger.make_sure_there_is_room_for(
        worst_case_usd=worst_case_call_cost_usd(
            prompt_characters=len(prompt.text) + len(request),
            max_tokens=MAX_TOKENS[PLAN_CARDS_STEP],
            price=VIDEO_OPUS_PRICE,
        ),
        limit_usd=cost_limit_usd,
    )
    result: StructuredResult[CardPlan] | None = None
    failure: LLMCallError | None = None
    # The structured client may retry inside one call; the meter counts every attempt.
    with metered() as meter:
        try:
            result = llm.structured_with_usage(
                PLAN_CARDS_STEP, system=prompt.text, user=request, schema=CardPlan
            )
        except LLMCallError as error:
            failure = error
    spent = meter.summary()["llm"]
    if spent:
        ledger.add_claude_spend(
            "planning",
            result.usage.model if result else None,
            total_usd=spent,
            is_byok=result.usage.is_byok if result else None,
        )
    if result is None:
        kind = failure.kind if failure else "http"
        raise VideoStepError(
            "planning", f"Couldn't plan the cards: {plain_reason_for_opus_failure(kind)}"
        )
    return result.value
