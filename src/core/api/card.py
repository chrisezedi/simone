"""The board card of a brief: its column, state, current step, reason, fact count and the
question the brief answers.

The backend decides every state; the board only displays it (docs/specs frontend requirements,
"Card values decided by the backend"). ``error_detail`` is developer text, so the reason is
translated into plain words and never shown raw. A brief that came up short names its question
(angle first): the wording is built here from the ``angle_question`` column, never stored.
"""

import re
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import Literal

from pydantic import BaseModel

from agents.research.pipeline.check_main_answer import (
    MAIN_ANSWER_CHECK_ERROR,
    MAIN_ANSWER_FAILED,
)
from agents.research.pipeline.find_facts import NO_USABLE_SOURCES
from agents.research.pipeline.gate import MIN_VERIFIED, NOT_ENOUGH
from agents.research.pipeline.run import GATE_ERROR, SCAN_NO_USABLE_SOURCES
from agents.research.pipeline.schemas import AngleSource
from agents.research.pipeline.steps import TOTAL_STEPS, step_for_key
from agents.video.cards.card_steps import CARD_STEP_LABELS, CARD_STEPS_IN_ORDER, card_step_number
from core.db.briefs_repo import INTERRUPTED, BriefSummary
from core.db.post_deliveries_repo import DeliveryStatus, PostPlatform, is_posted_anywhere
from core.finished_video_store import video_file_state_on_this_computer
from core.prompt_store import PROMPT_DIFFERS_DETAIL_START, PROMPT_DIFFERS_REASON

CardColumn = Literal[
    "researching", "brief_ready", "script_ready", "video_ready", "published", "issues"
]
CardState = Literal[
    "running",
    "failed_checks",
    "couldnt_finish",
    "ready",  # a passed brief with no script yet
    "writing_script",
    "script_failed",
    "script_ready",  # a ready script with no video yet: Make video
    "waiting_for_video",  # waiting for another video to finish
    "making_video",
    "stopping_video",  # the owner pressed Stop; the job stops at its next check
    "video_failed",
    "video_ready",
    "video_missing",  # ready, but the file was moved or deleted
]
# The states of a card whose brief passed: the brief stays readable in all of them.
PASSED_BRIEF_STATES: frozenset[CardState] = frozenset(
    {
        "ready",
        "writing_script",
        "script_failed",
        "script_ready",
        "waiting_for_video",
        "making_video",
        "stopping_video",
        "video_failed",
        "video_ready",
        "video_missing",
    }
)
# A script-ready card whose video is in progress or failed stays in Script ready.
SCRIPT_READY_COLUMN_STATES: frozenset[CardState] = frozenset(
    {"script_ready", "waiting_for_video", "making_video", "stopping_video", "video_failed"}
)

NOT_ENOUGH_SOURCES = "Not enough usable sources found"
NOT_ENOUGH_FACTS = "Not enough facts found"
# True whether facts failed or the judges were unsure: unsure facts don't count towards the minimum.
FACTS_FAILED = f"Too few facts passed fact-checking ({MIN_VERIFIED} needed)"
FACT_CHECK_UNAVAILABLE = "Fact-checking was unavailable"
SHOWN_INTERRUPTED = "Interrupted"
FAILED_FORMAT = "Failed the format check"
WENT_WRONG = "Something went wrong"

# A shortfall on a brief that answers a question names the question (or, when the quick scan
# found nothing to choose a question from, the topic).
NOT_ENOUGH_SOURCES_FOR = "Not enough usable sources for: "
NOT_ENOUGH_FACTS_TO_ANSWER = "Not enough facts to answer: "
MAIN_ANSWER_DID_NOT_HOLD_UP = "The main answer didn't hold up"

RETIRED_PREFIX = "Retired: "  # written for the owner to read, so shown as it is
# "<n> claims extracted (needs 8)" / "<n> claims after cross-check (needs 8)", maybe followed by
# "; N sources failed: ...".
_TOO_FEW_CLAIMS = re.compile(r"\d+ claims (extracted|after cross-check) \(needs \d+\)")


class CardStep(BaseModel):
    number: int
    total: int
    label: str


class CardTimes(BaseModel):
    """How long Simone worked on each finished stage, in seconds; ``None`` for a stage that
    hasn't finished. The time a card waits for the owner between stages isn't counted."""

    research_seconds: float | None
    script_seconds: float | None
    video_seconds: float | None  # every try of the video
    total_seconds: float  # the finished stages added up


class CardDeliveryOut(BaseModel):
    """The video on one platform it was sent to."""

    platform: PostPlatform
    status: DeliveryStatus
    address: str | None  # the video there, once posted
    failure_reason: str | None  # why the last try to post failed, in plain words


class CardOut(BaseModel):
    column: CardColumn
    state: CardState
    step: CardStep | None  # only while running, once the first step has started
    reason: str | None  # plain words; None on a running or ready card
    fact_count: int | None  # facts in the stored brief; None when there is none
    # The question the brief answers, once known; None on old briefs.
    angle_question: str | None
    angle_source: AngleSource | None  # "owner": "Your question"; "simone": "Simone's angle"
    angle_attempt: int | None  # 2: Simone's second angle, "Simone's angle (2nd try)"
    # After a second angle: the first question and why it didn't work, in plain words (stored
    # by the run, never worked out here). None otherwise.
    first_angle_question: str | None
    first_angle_failure: str | None
    # Dollars spent so far on this brief's video: every try of the video PLUS every draft of its
    # post. (``BriefSummary.video_cost_usd`` is the video alone.) None when nothing was spent.
    video_cost_usd: float | None = None
    times: CardTimes | None = None  # None until a stage has finished
    is_writing_post: bool = False  # a draft of the video's post is being written
    # Every platform the video was sent to, YouTube first; empty when it was never sent.
    deliveries: list[CardDeliveryOut] = []
    # In Issues: the owner moved it there, or its research failed. It keeps its state and buttons.
    in_issues: bool = False
    note: str | None = None  # the owner's note on the card; None when there is none
    note_addressed: bool = False  # the owner ticked the note Addressed


def card_state(summary: BriefSummary) -> CardState:
    if summary.status == "running":
        return "running"
    if summary.status == "complete":
        return _passed_brief_state(summary) if summary.passed else "failed_checks"
    if summary.status == "insufficient":
        # Judged: the judges removed too many facts. Not judged: not enough material found.
        return "failed_checks" if summary.judged_with is not None else "couldnt_finish"
    return "couldnt_finish"  # error, even when judged: a judge outage is not a failed check


def _passed_brief_state(summary: BriefSummary) -> CardState:
    """A passed brief's card follows its script (ADR 0033)."""
    if summary.script_status == "writing":
        return "writing_script"
    if summary.script_status == "failed":
        return "script_failed"
    if summary.script_status == "ready":
        return _video_state(summary)
    return "ready"


def _video_state(summary: BriefSummary) -> CardState:
    """A ready script's card follows its video (3D videos spec, "API and board")."""
    if summary.video_status == "waiting":
        return "waiting_for_video"
    if summary.video_status == "making":
        return "stopping_video" if summary.video_stop_requested else "making_video"
    if summary.video_status == "failed":
        return "video_failed"
    if summary.video_status == "ready":
        playable = (
            summary.video_path is not None
            and video_file_state_on_this_computer(summary.video_path) == "ready"
        )
        return "video_ready" if playable else "video_missing"
    return "script_ready"


# Research that didn't pass goes to Issues by itself (the owner's request, 2026-12-23).
RESEARCH_FAILED_STATES: frozenset[CardState] = frozenset({"failed_checks", "couldnt_finish"})


def _board_column(summary: BriefSummary, state: CardState) -> CardColumn:
    """The board column: Issues once the owner moved the card there or its research failed (it
    wins over every other column, so a card never shows twice), else Published once the video is
    on at least one platform (even if its file has since gone from disk), else the column its
    state belongs in. A Retry of failed research is a new, running card, so it shows under
    Researching again."""
    if summary.moved_to_issues_at is not None or state in RESEARCH_FAILED_STATES:
        return "issues"
    if is_posted_anywhere(summary.post_deliveries):
        return "published"
    return _column_for_state(state)


def _column_for_state(state: CardState) -> CardColumn:
    """The column a card's state belongs in, before the owner's Issues move or a posted video is
    considered."""
    if state in ("video_ready", "video_missing"):
        return "video_ready"
    if state in SCRIPT_READY_COLUMN_STATES:
        return "script_ready"
    if state in PASSED_BRIEF_STATES:
        return "brief_ready"
    return "researching"


def card_reason(
    error_detail: str | None, *, angle_question: str | None = None, topic: str | None = None
) -> str:
    """The plain-words reason for an ``error_detail`` (never the raw text). A brief short of
    sources or facts, or whose main answer failed its check, names its
    ``angle_question``; a quick scan that found no usable pages names the ``topic``.
    Every other reason is the same with or without a question."""
    if error_detail == SCAN_NO_USABLE_SOURCES and topic is not None:
        return f"{NOT_ENOUGH_SOURCES_FOR}{topic}"
    reason = _plain_reason(error_detail)
    if angle_question is not None and reason == NOT_ENOUGH_SOURCES:
        return f"{NOT_ENOUGH_SOURCES_FOR}{angle_question}"
    if angle_question is not None and reason == NOT_ENOUGH_FACTS:
        return f"{NOT_ENOUGH_FACTS_TO_ANSWER}{angle_question}"
    if angle_question is not None and reason == MAIN_ANSWER_DID_NOT_HOLD_UP:
        return f"{MAIN_ANSWER_DID_NOT_HOLD_UP}: {angle_question}"
    return reason


def _plain_reason(error_detail: str | None) -> str:
    if error_detail is None:
        return WENT_WRONG
    if error_detail.startswith(RETIRED_PREFIX):
        return error_detail
    if error_detail == SCAN_NO_USABLE_SOURCES or _is_no_usable_sources(error_detail):
        return NOT_ENOUGH_SOURCES
    if _TOO_FEW_CLAIMS.match(error_detail):
        return NOT_ENOUGH_FACTS
    if error_detail == NOT_ENOUGH:
        return FACTS_FAILED
    if error_detail == MAIN_ANSWER_FAILED:
        return MAIN_ANSWER_DID_NOT_HOLD_UP
    # Bare, or followed by the judge that was down: "fact check could not run: ...".
    if error_detail.startswith((GATE_ERROR, MAIN_ANSWER_CHECK_ERROR)):
        return FACT_CHECK_UNAVAILABLE
    if error_detail.startswith(PROMPT_DIFFERS_DETAIL_START):
        return PROMPT_DIFFERS_REASON
    if error_detail == INTERRUPTED:
        return SHOWN_INTERRUPTED
    # ORIGIN_UNREADABLE, INVALID_BRIEF, service errors (openrouter:, exa:, internal:) and
    # anything else.
    return WENT_WRONG


def _is_no_usable_sources(error_detail: str) -> bool:
    """``no usable sources``, bare or followed by why every page failed (``; N sources failed:
    ...``)."""
    return error_detail == NO_USABLE_SOURCES or error_detail.startswith(f"{NO_USABLE_SOURCES};")


def _reason(summary: BriefSummary, state: CardState) -> str | None:
    if state == "script_failed":
        return summary.script_failure_reason or WENT_WRONG  # already plain words
    if state == "video_failed":
        return summary.video_failure_reason or WENT_WRONG  # already plain words
    if state in PASSED_BRIEF_STATES or state == "running":
        return None
    if summary.status == "complete" and summary.error_detail is None:
        return FAILED_FORMAT  # complete and not passed, with no other reason written
    return card_reason(
        summary.error_detail, angle_question=summary.angle_question, topic=summary.topic
    )


def _step(summary: BriefSummary, state: CardState) -> CardStep | None:
    if state == "making_video":
        return _video_step(summary)
    step = step_for_key(summary.current_step) if state == "running" else None
    if step is None:
        return None
    return CardStep(number=step.number, total=TOTAL_STEPS, label=step.label)


def card_for(summary: BriefSummary) -> CardOut:
    state = card_state(summary)
    column = _board_column(summary, state)
    return CardOut(
        column=column,
        state=state,
        step=_step(summary, state),
        reason=_reason(summary, state),
        fact_count=summary.fact_count,
        angle_question=summary.angle_question,
        angle_source=summary.angle_source,
        angle_attempt=summary.angle_attempt,
        first_angle_question=summary.first_angle_question,
        first_angle_failure=summary.first_angle_failure,
        video_cost_usd=_cost_so_far(summary),
        times=_times(summary),
        is_writing_post=summary.is_writing_post,
        deliveries=[
            CardDeliveryOut(
                platform=delivery.platform,
                status=delivery.status,
                address=delivery.address,
                failure_reason=delivery.failure_reason,
            )
            for delivery in summary.post_deliveries
        ],
        in_issues=column == "issues",
        note=summary.owner_note,
        note_addressed=summary.owner_note_addressed,
    )


def dollars_as_shown(total: Decimal) -> float:
    """A cost in dollars as the board gets it: rounded half up to four decimals, in one place so
    the card and the video panel, which both add up the same money, show the same number."""
    return float(total.quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP))


def _cost_so_far(summary: BriefSummary) -> float | None:
    """The video's cost plus its post drafts' cost; None when nothing was spent."""
    total = (summary.video_cost_usd or Decimal(0)) + (summary.post_draft_cost_usd or Decimal(0))
    return dollars_as_shown(total) if total else None


def _times(summary: BriefSummary) -> CardTimes | None:
    research = _seconds_between(summary.created_at, summary.finished_at)
    script = _seconds_between(summary.script_started_at, summary.script_finished_at)
    video = _seconds_between(summary.video_started_at, summary.video_finished_at)
    if video is not None:
        video += summary.video_earlier_tries_seconds or 0.0
    finished = [seconds for seconds in (research, script, video) if seconds is not None]
    if not finished:
        return None
    return CardTimes(
        research_seconds=research,
        script_seconds=script,
        video_seconds=video,
        total_seconds=sum(finished),
    )


def _seconds_between(started_at: datetime | None, finished_at: datetime | None) -> float | None:
    if started_at is None or finished_at is None:
        return None
    return max((finished_at - started_at).total_seconds(), 0.0)


def _video_step(summary: BriefSummary) -> CardStep | None:
    """ "Step 3 of 7: Planning cards" while a video is being made (the card look's steps)."""
    step = summary.video_step
    if step is None:
        return None
    label = CARD_STEP_LABELS[step]
    done, count = summary.video_chapters_done, summary.video_chapter_count
    if step == "writing_chapters" and done is not None and count:
        label = f"Writing chapter {min(done + 1, count)} of {count}"
    return CardStep(number=card_step_number(step), total=len(CARD_STEPS_IN_ORDER), label=label)
