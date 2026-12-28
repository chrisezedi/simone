"""The board card: state rules, plain-words reasons and the current step (no database)."""

import os
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from pydantic import JsonValue

from agents.research.pipeline.check_main_answer import MAIN_ANSWER_FAILED, MainAnswerCheckError
from agents.research.pipeline.gate import INVALID_BRIEF, NOT_ENOUGH
from agents.research.pipeline.run import GATE_ERROR, ORIGIN_UNREADABLE, SCAN_NO_USABLE_SOURCES
from agents.research.pipeline.schemas import AngleSource
from agents.research.pipeline.steps import BOARD_STEPS, BoardStep
from core.api.card import CardOut, CardStep, CardTimes, card_for, card_reason
from core.db.briefs_repo import INTERRUPTED, BriefSummary, Status
from core.db.post_deliveries_repo import DeliveryRecord, DeliveryStatus, PostPlatform
from core.db.scripts_repo import ScriptStatus
from core.db.videos_repo import VideoStatus, VideoStep
from core.prompt_store import PROMPT_DIFFERS_REASON, PromptDiffersFromRepositoryError

JUDGED: dict[str, JsonValue] = {"M2": {"model": "typesafe/jev-1.14"}}
WHEN = datetime(2026, 11, 29, 12, 0, tzinfo=UTC)
RETIRED = "Retired: made before fact-checking existed"


def summary(
    status: Status,
    *,
    passed: bool | None = None,
    error_detail: str | None = None,
    judged: bool = False,
    current_step: str | None = None,
    fact_count: int | None = None,
    script_status: ScriptStatus | None = None,
    script_failure_reason: str | None = None,
    topic: str = "t",
    angle_question: str | None = None,
    angle_source: AngleSource | None = None,
    angle_attempt: int | None = None,
    first_angle_question: str | None = None,
    first_angle_failure: str | None = None,
    video_status: VideoStatus | None = None,
    video_step: VideoStep | None = None,
    video_chapters_done: int | None = None,
    video_chapter_count: int | None = None,
    video_failure_reason: str | None = None,
    video_path: str | None = None,
) -> BriefSummary:
    return BriefSummary(
        id="b_1",
        topic=topic,
        origin="api",
        topic_type=None,
        status=status,
        passed=passed,
        error_detail=error_detail,
        schema_version=2,
        rulebook_version=None,
        created_at=WHEN,
        updated_at=WHEN,
        judged_with=JUDGED if judged else None,
        current_step=current_step,
        fact_count=fact_count,
        script_status=script_status,
        script_failure_reason=script_failure_reason,
        angle_question=angle_question,
        angle_source=angle_source,
        angle_attempt=angle_attempt,
        first_angle_question=first_angle_question,
        first_angle_failure=first_angle_failure,
        video_status=video_status,
        video_step=video_step,
        video_chapters_done=video_chapters_done,
        video_chapter_count=video_chapter_count,
        video_failure_reason=video_failure_reason,
        video_path=video_path,
    )


@pytest.mark.parametrize(
    ("brief", "state", "column"),
    [
        (summary("running"), "running", "researching"),
        (summary("complete", passed=True), "ready", "brief_ready"),
        (summary("complete", passed=True, judged=True), "ready", "brief_ready"),
        (summary("complete", passed=False), "failed_checks", "issues"),
        (summary("insufficient", error_detail=NOT_ENOUGH, judged=True), "failed_checks",
         "issues"),
        (summary("insufficient", error_detail="no usable sources"), "couldnt_finish",
         "issues"),
        (summary("error", error_detail="exa: http 500"), "couldnt_finish", "issues"),
        (summary("error", error_detail=f"{GATE_ERROR}: jev down", judged=True), "couldnt_finish",
         "issues"),
    ],
)  # fmt: skip
def test_state_and_column_follow_the_rules(brief: BriefSummary, state: str, column: str) -> None:
    card = card_for(brief)
    assert (card.state, card.column) == (state, column)


@pytest.mark.parametrize(
    ("error_detail", "reason"),
    [
        ("no usable sources", "Not enough usable sources found"),
        ("no usable sources; 2 sources failed: openrouter:extract: http (503)",
         "Not enough usable sources found"),
        ("3 claims extracted (needs 8)", "Not enough facts found"),
        ("3 claims extracted (needs 8); 2 sources failed: openrouter: http 503",
         "Not enough facts found"),
        ("7 claims after cross-check (needs 8)", "Not enough facts found"),
        ("0 claims after cross-check (needs 8); 1 sources failed: exa: timeout",
         "Not enough facts found"),
        (NOT_ENOUGH, "Too few facts passed fact-checking (8 needed)"),
        (GATE_ERROR, "Fact-checking was unavailable"),
        (f"{GATE_ERROR}: jev: http 503", "Fact-checking was unavailable"),
        (ORIGIN_UNREADABLE, "Something went wrong"),
        (INVALID_BRIEF, "Something went wrong"),
        (INTERRUPTED, "Interrupted"),
        ("openrouter: credits: no money", "Something went wrong"),
        ("exa: http 500", "Something went wrong"),
        ("internal: KeyError", "Something went wrong"),
        (RETIRED, RETIRED),
        ("pipeline not implemented", "Something went wrong"),
        ("a secret traceback", "Something went wrong"),
        (None, "Something went wrong"),
    ],
)  # fmt: skip
def test_reasons_are_plain_words(error_detail: str | None, reason: str) -> None:
    assert card_reason(error_detail) == reason


def test_the_strings_matched_are_the_ones_the_pipeline_writes() -> None:
    assert (NOT_ENOUGH, GATE_ERROR, INTERRUPTED) == (
        "not enough verified facts", "fact check could not run", "interrupted",
    )  # fmt: skip
    assert (ORIGIN_UNREADABLE, INVALID_BRIEF) == (
        "could not read where the brief came from", "gate produced an invalid brief",
    )  # fmt: skip


def test_a_brief_that_failed_the_format_check_says_so() -> None:
    card = card_for(summary("complete", passed=False, fact_count=8))
    assert card == CardOut(
        column="issues",
        state="failed_checks",
        step=None,
        reason="Failed the format check",
        fact_count=8,
        angle_question=None,
        angle_source=None,
        angle_attempt=None,
        first_angle_question=None,
        first_angle_failure=None,
        in_issues=True,
    )


def test_a_retired_brief_shows_its_reason_as_it_is() -> None:
    card = card_for(summary("complete", passed=False, error_detail=RETIRED, fact_count=8))
    assert (card.state, card.reason) == ("failed_checks", RETIRED)


def test_judged_insufficient_and_judged_error_have_their_own_reasons() -> None:
    insufficient = card_for(summary("insufficient", error_detail=NOT_ENOUGH, judged=True))
    error = card_for(summary("error", error_detail=f"{GATE_ERROR}: x", judged=True))
    assert insufficient.reason == "Too few facts passed fact-checking (8 needed)"
    assert error.reason == "Fact-checking was unavailable"


def test_running_and_ready_cards_have_no_reason() -> None:
    assert card_for(summary("running")).reason is None
    assert card_for(summary("complete", passed=True)).reason is None


@pytest.mark.parametrize("step", BOARD_STEPS, ids=lambda s: s.key)
def test_a_running_card_shows_its_step(step: BoardStep) -> None:
    card = card_for(summary("running", current_step=step.key))
    assert card.step == CardStep(number=step.number, total=10, label=step.label)


def test_the_board_steps_are_the_ten_in_the_table() -> None:
    assert [(s.number, s.label, s.stages) for s in BOARD_STEPS] == [
        (1, "Planning", ("plan-topic", "quick-scan", "choose-angle", "target-queries")),
        # Simone's second angle is chosen, and its searches written, in step 2.
        (
            2,
            "Searching sources",
            ("choose-second-angle", "second-target-queries", "search-sources"),
        ),
        (3, "Extracting claims", ("extract-claims", "widen-quotes")),
        (
            4,
            "Researching the answer",
            (
                "pick-leading-answer",
                "enriching-queries",
                "search-enriching-sources",
                "extract-enriching-claims",
                "widen-enriching-quotes",
            ),
        ),
        (
            5,
            "Choosing the main answer",
            ("choose-main-answer", "check-main-answer", "drop-facts-that-did-not-pass"),
        ),
        (6, "Cross-checking", ("cross-check-claims",)),
        (7, "Writing brief", ("synthesize-brief",)),
        (8, "Reviewing draft", ("reflect-draft", "revise-draft")),
        (9, "Checking format", ("validate-brief",)),
        (10, "Judging facts", ("judge-facts",)),
    ]


def test_a_running_card_before_the_first_step_or_with_an_unknown_step_has_none() -> None:
    assert card_for(summary("running")).step is None
    assert card_for(summary("running", current_step="no-such-step")).step is None


def test_a_finished_card_never_shows_a_step() -> None:
    assert card_for(summary("error", current_step="planning")).step is None


def test_fact_count_is_passed_through() -> None:
    assert card_for(summary("complete", passed=True, fact_count=9)).fact_count == 9
    assert card_for(summary("running")).fact_count is None


@pytest.mark.parametrize(
    ("script_status", "state", "column"),
    [
        (None, "ready", "brief_ready"),
        ("writing", "writing_script", "brief_ready"),
        ("failed", "script_failed", "brief_ready"),
        ("ready", "script_ready", "script_ready"),
    ],
)
def test_a_passed_brief_card_follows_its_script(
    script_status: ScriptStatus | None, state: str, column: str
) -> None:
    card = card_for(summary("complete", passed=True, script_status=script_status))
    assert (card.state, card.column) == (state, column)


def test_a_failed_script_shows_its_plain_reason() -> None:
    card = card_for(
        summary(
            "complete",
            passed=True,
            script_status="failed",
            script_failure_reason="The model service didn't answer",
        )
    )
    assert card.reason == "The model service didn't answer"


def test_a_failed_script_with_no_reason_says_something_went_wrong() -> None:
    card = card_for(summary("complete", passed=True, script_status="failed"))
    assert card.reason == "Something went wrong"


def test_writing_and_ready_scripts_have_no_reason() -> None:
    for script_status in ("writing", "ready"):
        card = card_for(summary("complete", passed=True, script_status=script_status))
        assert card.reason is None


def test_a_script_never_changes_a_card_whose_brief_did_not_pass() -> None:
    card = card_for(summary("complete", passed=False, script_status="ready"))
    assert (card.state, card.column) == ("failed_checks", "issues")


# --- the question a brief answers (angle first) ------------------------------------------------

QUESTION = "Why was the election called early?"


@pytest.mark.parametrize(
    ("error_detail", "reason"),
    [
        ("no usable sources", f"Not enough usable sources for: {QUESTION}"),
        ("no usable sources; 2 sources failed: openrouter:extract: http (503)",
         f"Not enough usable sources for: {QUESTION}"),
        ("3 claims extracted (needs 8)", f"Not enough facts to answer: {QUESTION}"),
        ("3 claims extracted (needs 8); 2 sources failed: openrouter: http 503",
         f"Not enough facts to answer: {QUESTION}"),
        ("7 claims after cross-check (needs 8)", f"Not enough facts to answer: {QUESTION}"),
        (NOT_ENOUGH, "Too few facts passed fact-checking (8 needed)"),
        ("exa: http 500", "Something went wrong"),
        (INTERRUPTED, "Interrupted"),
    ],
)  # fmt: skip
def test_a_shortfall_names_the_question_and_other_reasons_are_unchanged(
    error_detail: str, reason: str
) -> None:
    brief = summary(
        "insufficient", error_detail=error_detail, angle_question=QUESTION, angle_source="simone"
    )
    assert card_for(brief).reason == reason


def test_a_main_answer_that_failed_its_check_names_the_question() -> None:
    card = card_for(
        summary(
            "insufficient",
            error_detail=MAIN_ANSWER_FAILED,
            judged=True,
            angle_question=QUESTION,
            angle_source="simone",
        )
    )
    assert (card.state, card.column) == ("failed_checks", "issues")
    assert card.reason == f"The main answer didn't hold up: {QUESTION}"
    assert MAIN_ANSWER_FAILED == "main answer did not hold up"


def test_a_judge_outage_during_the_main_answers_check_reads_like_one_in_the_gate() -> None:
    detail = MainAnswerCheckError("jev: http 503").error_detail()
    card = card_for(summary("error", error_detail=detail, angle_question=QUESTION))
    assert (card.state, card.reason) == ("couldnt_finish", "Fact-checking was unavailable")


def test_a_quick_scan_with_no_usable_pages_names_the_topic() -> None:
    brief = summary("insufficient", error_detail=SCAN_NO_USABLE_SOURCES, topic="Spanish election")
    assert card_for(brief).reason == "Not enough usable sources for: Spanish election"
    assert SCAN_NO_USABLE_SOURCES == "quick scan: no usable sources"


def test_an_old_brief_short_of_sources_keeps_its_reason() -> None:
    brief = summary("insufficient", error_detail="no usable sources", topic="Spanish election")
    assert card_for(brief).reason == "Not enough usable sources found"


def test_the_card_carries_the_question_and_who_asked_it() -> None:
    card = card_for(summary("running", angle_question="why do cats purr?", angle_source="owner"))
    assert (card.angle_question, card.angle_source) == ("why do cats purr?", "owner")
    old = card_for(summary("running"))
    assert (old.angle_question, old.angle_source) == (None, None)


def test_the_card_carries_a_second_angles_attempt_and_the_first_angle() -> None:
    card = card_for(
        summary(
            "insufficient",
            error_detail="3 claims extracted (needs 8)",
            angle_question=QUESTION,
            angle_source="simone",
            angle_attempt=2,
            first_angle_question="Who won the 1923 vote?",
            first_angle_failure="Not enough facts found",
        )
    )
    assert (card.angle_attempt, card.first_angle_question, card.first_angle_failure) == (
        2, "Who won the 1923 vote?", "Not enough facts found",
    )  # fmt: skip
    assert card.reason == f"Not enough facts to answer: {QUESTION}"  # the second question
    old = card_for(summary("running"))
    assert (old.angle_attempt, old.first_angle_question, old.first_angle_failure) == (
        None, None, None,
    )  # fmt: skip


# --- videos (3D videos spec, "API and board") -------------------------------------------------


def with_video(**video: object) -> BriefSummary:
    return summary("complete", passed=True, script_status="ready").model_copy(update=video)


def test_a_script_ready_card_with_no_video_can_make_one() -> None:
    card = card_for(with_video())
    assert (card.state, card.column) == ("script_ready", "script_ready")


def test_a_waiting_video_stays_in_script_ready() -> None:
    card = card_for(with_video(video_status="waiting"))
    assert (card.state, card.column, card.step, card.reason) == (
        "waiting_for_video",
        "script_ready",
        None,
        None,
    )


def test_a_video_being_made_shows_its_step() -> None:
    card = card_for(with_video(video_status="making", video_step="planning"))
    assert (card.state, card.column) == ("making_video", "script_ready")
    assert card.step == CardStep(number=3, total=7, label="Planning cards")


def test_an_old_3d_row_writing_chapters_still_names_the_chapter() -> None:
    """The card look has no "Writing chapters" step; a 3D row still on it counts as step 4."""
    card = card_for(
        with_video(
            video_status="making",
            video_step="writing_chapters",
            video_chapters_done=2,
            video_chapter_count=6,
        )
    )
    assert card.step == CardStep(number=4, total=7, label="Writing chapter 3 of 6")
    before_the_first = card_for(with_video(video_status="making", video_step="writing_chapters"))
    assert before_the_first.step is not None
    assert before_the_first.step.label == "Writing chapters"
    all_written = card_for(
        with_video(
            video_status="making",
            video_step="writing_chapters",
            video_chapters_done=6,
            video_chapter_count=6,
        )
    )
    assert all_written.step is not None
    assert all_written.step.label == "Writing chapter 6 of 6"


def test_a_video_asked_to_stop_shows_stopping_until_the_job_notices() -> None:
    card = card_for(
        with_video(video_status="making", video_step="rendering", video_stop_requested=True)
    )
    assert (card.state, card.column, card.step, card.reason) == (
        "stopping_video",
        "script_ready",
        None,
        None,
    )


def test_a_failed_video_shows_its_reason_in_script_ready() -> None:
    card = card_for(
        with_video(video_status="failed", video_failure_reason="Cost limit reached ($3.01 spent)")
    )
    assert (card.state, card.column, card.reason) == (
        "video_failed",
        "script_ready",
        "Cost limit reached ($3.01 spent)",
    )


def test_a_ready_video_moves_to_video_ready(tmp_path: Path) -> None:
    video = tmp_path / "pistons.mp4"
    video.write_bytes(b"mp4")
    card = card_for(with_video(video_status="ready", video_path=str(video)))
    assert (card.state, card.column, card.reason) == ("video_ready", "video_ready", None)


@pytest.mark.skipif(os.geteuid() == 0, reason="root can open any file")
def test_a_ready_video_whose_file_cannot_be_opened_is_missing(tmp_path: Path) -> None:
    # macOS can block the server from a file that is there: is_file() alone would say ready.
    video = tmp_path / "pistons.mp4"
    video.write_bytes(b"mp4")
    video.chmod(0o000)
    try:
        card = card_for(with_video(video_status="ready", video_path=str(video)))
    finally:
        video.chmod(0o644)
    assert (card.state, card.column) == ("video_missing", "video_ready")


def test_a_ready_video_whose_file_is_gone_is_missing(tmp_path: Path) -> None:
    card = card_for(with_video(video_status="ready", video_path=str(tmp_path / "gone.mp4")))
    assert (card.state, card.column) == ("video_missing", "video_ready")


def test_the_card_carries_what_its_video_cost_so_far() -> None:
    making = card_for(with_video(video_status="making", video_cost_usd=Decimal("0.6058")))
    assert making.video_cost_usd == pytest.approx(0.6058)


def test_a_card_with_no_video_or_no_spend_shows_no_cost() -> None:
    assert card_for(with_video(video_status="waiting")).video_cost_usd is None
    assert (
        card_for(with_video(video_status="making", video_cost_usd=Decimal(0))).video_cost_usd
        is None
    )


def test_the_cards_cost_includes_what_the_posts_drafts_cost() -> None:
    card = card_for(
        with_video(
            video_status="ready",
            video_cost_usd=Decimal("1.35"),
            post_draft_cost_usd=Decimal("0.012"),
        )
    )
    assert card.video_cost_usd == pytest.approx(1.362)


def test_a_card_with_a_post_but_no_video_cost_shows_the_drafts_cost() -> None:
    card = card_for(with_video(video_status="ready", post_draft_cost_usd=Decimal("0.012")))
    assert card.video_cost_usd == pytest.approx(0.012)


def test_a_card_says_when_its_post_is_being_written() -> None:
    assert card_for(with_video(is_writing_post=True)).is_writing_post is True
    assert card_for(with_video()).is_writing_post is False


def test_the_card_adds_up_how_long_each_finished_stage_took() -> None:
    worked = summary("complete", passed=True, script_status="ready").model_copy(
        update={
            "finished_at": WHEN + timedelta(minutes=6),
            "script_started_at": WHEN + timedelta(hours=2),  # the wait before it isn't counted
            "script_finished_at": WHEN + timedelta(hours=2, seconds=50),
            "video_started_at": WHEN + timedelta(hours=5),
            "video_finished_at": WHEN + timedelta(hours=5, minutes=20),
            "video_earlier_tries_seconds": 480.0,
        }
    )
    assert card_for(worked).times == CardTimes(
        research_seconds=360.0, script_seconds=50.0, video_seconds=1680.0, total_seconds=2090.0
    )


def test_a_stage_still_running_has_no_time_yet() -> None:
    assert card_for(summary("running")).times is None


# --- Published and Issues columns, and the owner's note ---------------------------------------


def delivery(
    platform: PostPlatform,
    status: DeliveryStatus,
    *,
    address: str | None = None,
    failure_reason: str | None = None,
) -> DeliveryRecord:
    return DeliveryRecord(
        platform=platform,
        status=status,
        platform_post_id=None,
        address=address,
        instagram_container_id=None,
        instagram_container_account_id=None,
        failure_reason=failure_reason,
        may_already_be_posted=False,
        started_at=WHEN,
        posted_at=WHEN if status == "posted" else None,
    )


ON_YOUTUBE = delivery("youtube", "posted", address="https://www.youtube.com/shorts/dQw4w9WgXcQ")
REFUSED_BY_INSTAGRAM = delivery("instagram", "failed", failure_reason="Instagram said no")
POSTED: dict[str, object] = {"post_deliveries": (ON_YOUTUBE,)}
IN_ISSUES = {"moved_to_issues_at": WHEN}


def test_a_posted_video_moves_to_published(tmp_path: Path) -> None:
    video = tmp_path / "pistons.mp4"
    video.write_bytes(b"mp4")
    deliveries = (ON_YOUTUBE, REFUSED_BY_INSTAGRAM)
    card = card_for(
        with_video(video_status="ready", video_path=str(video), post_deliveries=deliveries)
    )
    assert (card.state, card.column) == ("video_ready", "published")
    assert [item.model_dump() for item in card.deliveries] == [
        {
            "platform": "youtube",
            "status": "posted",
            "address": "https://www.youtube.com/shorts/dQw4w9WgXcQ",
            "failure_reason": None,
        },
        {
            "platform": "instagram",
            "status": "failed",
            "address": None,
            "failure_reason": "Instagram said no",
        },
    ]


def test_a_video_only_on_instagram_is_published_too(tmp_path: Path) -> None:
    on_instagram = delivery("instagram", "posted", address="https://www.instagram.com/reel/1/")
    card = card_for(
        with_video(
            video_status="ready",
            video_path=str(tmp_path / "gone.mp4"),
            post_deliveries=(on_instagram,),
        )
    )
    assert card.column == "published"


def test_a_posted_video_whose_file_is_gone_stays_in_published(tmp_path: Path) -> None:
    card = card_for(
        with_video(video_status="ready", video_path=str(tmp_path / "gone.mp4"), **POSTED)
    )
    assert (card.state, card.column) == ("video_missing", "published")


@pytest.mark.parametrize(
    "post",
    [
        {},  # ready, not posted
        {"post_deliveries": (delivery("youtube", "posting"),)},  # on its way
        {"post_deliveries": (REFUSED_BY_INSTAGRAM,)},  # the last try failed
    ],
)
def test_a_video_not_posted_anywhere_yet_stays_in_video_ready(
    tmp_path: Path, post: dict[str, object]
) -> None:
    video = tmp_path / "pistons.mp4"
    video.write_bytes(b"mp4")
    card = card_for(with_video(video_status="ready", video_path=str(video), **post))
    assert card.column == "video_ready"


@pytest.mark.parametrize(
    "brief",
    [
        summary("running"),
        summary("complete", passed=False),
        summary("error", error_detail="exa: http 500"),
        summary("complete", passed=True),
        with_video(),
        with_video(video_status="ready", video_path="/nowhere.mp4", **POSTED),
    ],
)
def test_a_card_moved_to_issues_shows_only_under_issues(brief: BriefSummary) -> None:
    """Issues wins over every other column, and the card keeps its own state (and buttons)."""
    in_issues = brief.model_copy(update=IN_ISSUES)
    card = card_for(in_issues)
    assert (card.column, card.in_issues) == ("issues", True)
    assert card.state == card_for(brief).state


def test_a_research_failure_goes_to_issues_by_itself() -> None:
    """No button needed: a card whose research failed is in Issues, and says so."""
    card = card_for(summary("error", error_detail="exa: http 500"))
    assert (card.column, card.in_issues) == ("issues", True)


def test_a_card_not_in_issues_says_so() -> None:
    assert card_for(summary("running")).in_issues is False


def test_the_card_carries_the_owners_note_and_whether_it_was_addressed() -> None:
    noted = summary("complete", passed=False).model_copy(
        update={"owner_note": "The facts are about the wrong river", "owner_note_addressed": True}
    )
    card = card_for(noted)
    assert (card.note, card.note_addressed) == ("The facts are about the wrong river", True)


def test_a_card_with_no_note_has_none() -> None:
    card = card_for(summary("running"))
    assert (card.note, card.note_addressed) == (None, False)


def test_a_prompt_that_was_not_uploaded_shows_what_to_do() -> None:
    error_detail = PromptDiffersFromRepositoryError("simone/reflect").error_detail()
    assert card_reason(error_detail) == PROMPT_DIFFERS_REASON
