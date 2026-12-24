"""Tests for the videos repository (one video per board brief, waiting its turn in the video
lane) against the real test database."""

from decimal import Decimal

import pytest
import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session

from core.db.briefs_repo import get_brief
from core.db.models import VideoRow
from core.db.videos_repo import (
    VIDEO_INTERRUPTED_REASON,
    VIDEO_STOPPED_REASON,
    AnotherVideoIsMakingError,
    VideoRecord,
    claim_waiting_video,
    fail_video,
    find_making_video_brief_id,
    finish_video,
    get_script_to_film,
    get_video_for_brief,
    interrupt_unfinished_videos,
    list_ready_video_files,
    queue_new_video,
    record_chapters,
    record_moved_video_file,
    record_video_cost,
    record_video_step,
    request_video_stop,
    requeue_failed_video,
    start_video_on_request,
    video_should_stop,
)
from tests.db.test_scripts_repo import make_finished_brief, write_ready_script

CREDITS: list[object] = [{"kind": "ai_picture", "subject": "lion", "model": "seedream"}]


def make_brief_with_ready_script(session: Session, topic: str = "why cats") -> str:
    brief_id = make_finished_brief(session, topic=topic)
    write_ready_script(session, brief_id)
    return brief_id


def queue_video(session: Session, topic: str = "why cats") -> str:
    brief_id = make_brief_with_ready_script(session, topic)
    script = get_script_to_film(session, brief_id)
    assert script is not None
    queue_new_video(
        session,
        brief_id,
        script_id=script.script_id,
        working_dir=f"/w/{brief_id}",
        cost_limit_usd=3.0,
    )
    return brief_id


def start_video(session: Session, topic: str = "why cats") -> str:
    brief_id = queue_video(session, topic)
    assert claim_waiting_video(session, brief_id)
    return brief_id


def finish(session: Session, brief_id: str) -> bool:
    return finish_video(
        session,
        brief_id,
        folder_path="/d/2026-12-06 why cats",
        video_path="/d/2026-12-06 why cats/why cats.mp4",
        credits=CREDITS,
        notes=["No free photo of Ada Lovelace; shown as a stand-in"],
        part_names=["Piston", "Crankshaft"],
        anthropic_usd=1.25,
        openrouter_usd=0.10,
        render_seconds=40.5,
        file_bytes=1234,
        langfuse_trace_id="trace-1",
    )


def video(session: Session, brief_id: str) -> VideoRecord:
    found = get_video_for_brief(session, brief_id)
    assert found is not None
    return found


class TestScriptToFilm:
    def test_a_ready_script_can_be_filmed(self, session: Session) -> None:
        brief_id = make_brief_with_ready_script(session, "why cats")
        script = get_script_to_film(session, brief_id)
        assert script is not None
        assert script.topic == "why cats"
        assert script.script["frames"] == [{"title": "Hook", "voiceover": "Hi", "scene": "A"}]

    def test_a_writing_script_cannot(self, session: Session) -> None:
        brief_id = make_finished_brief(session)
        assert get_script_to_film(session, brief_id) is None

    def test_an_unknown_brief_has_none(self, session: Session) -> None:
        assert get_script_to_film(session, "b_missing") is None


class TestQueue:
    def test_a_new_video_waits_as_an_editorial_video_with_its_limit(self, session: Session) -> None:
        found = video(session, queue_video(session))
        assert (found.status, found.style, found.current_step) == ("waiting", "editorial", None)
        assert found.cost_limit_usd == Decimal("3.0000")
        assert found.finished_at is None

    def test_many_videos_may_wait_while_one_is_making(self, session: Session) -> None:
        making = start_video(session, "a")
        waiting = [queue_video(session, "b"), queue_video(session, "c")]
        assert find_making_video_brief_id(session) == making
        assert [video(session, b).status for b in waiting] == ["waiting", "waiting"]

    def test_a_brief_gets_one_video(self, session: Session) -> None:
        brief_id = queue_video(session)
        script = get_script_to_film(session, brief_id)
        assert script is not None
        with pytest.raises(IntegrityError):
            queue_new_video(
                session, brief_id, script_id=script.script_id, working_dir="/w", cost_limit_usd=3
            )

    def test_claiming_starts_it_at_voicing(self, session: Session) -> None:
        found = video(session, start_video(session))
        assert (found.status, found.current_step) == ("making", "voicing")

    def test_a_second_claim_while_one_is_making_is_refused(self, session: Session) -> None:
        start_video(session, "a")
        second = queue_video(session, "b")
        with pytest.raises(AnotherVideoIsMakingError):
            claim_waiting_video(session, second)
        assert video(session, second).status == "waiting"

    def test_only_a_waiting_video_is_claimed(self, session: Session) -> None:
        brief_id = start_video(session)
        assert not claim_waiting_video(session, brief_id)

    def test_retry_waits_again_keeping_its_cost_and_allowing_more(self, session: Session) -> None:
        brief_id = start_video(session)
        record_video_cost(session, brief_id, anthropic_usd=2.5, openrouter_usd=0.45)
        fail_video(session, brief_id, reason="Cost limit reached ($2.95 spent)")
        assert requeue_failed_video(session, brief_id, more_usd=3.0)
        found = video(session, brief_id)
        assert (found.status, found.failed_step, found.failure_reason) == ("waiting", None, None)
        assert (found.cost_anthropic_usd, found.cost_openrouter_usd) == (
            Decimal("2.5000"),
            Decimal("0.4500"),
        )
        assert found.cost_limit_usd == Decimal("5.9500")
        assert found.finished_at is None

    def test_only_a_failed_video_is_queued_again(self, session: Session) -> None:
        brief_id = start_video(session)
        assert not requeue_failed_video(session, brief_id, more_usd=3.0)
        finish(session, brief_id)
        assert not requeue_failed_video(session, brief_id, more_usd=3.0)


class TestChecks:
    def _insert(self, session: Session, brief_id: str, values: str) -> None:
        script = get_script_to_film(session, brief_id)
        assert script is not None
        session.execute(
            sa.text(
                "INSERT INTO videos (brief_id, script_id, working_dir, status, current_step, "
                "failed_step, failure_reason, folder_path, video_path, credits, finished_at) "
                f"VALUES (:id, :script_id, '/w', {values})"
            ),
            {"id": brief_id, "script_id": script.script_id},
        )

    @pytest.mark.parametrize(
        "values",
        [
            "'making', NULL, NULL, NULL, NULL, NULL, NULL, NULL",  # making with no step
            "'ready', 'saving', NULL, NULL, '/d', '/d/v.mp4', '[]', now()",  # step once ready
            "'failed', NULL, NULL, 'why', NULL, NULL, NULL, now()",  # failed with no step
            "'failed', NULL, 'voicing', NULL, NULL, NULL, NULL, now()",  # failed, no reason
            "'making', 'voicing', 'voicing', 'why', NULL, NULL, NULL, NULL",  # failure, making
            "'ready', NULL, NULL, NULL, NULL, '/d/v.mp4', '[]', now()",  # ready, no folder
            "'ready', NULL, NULL, NULL, '/d', NULL, '[]', now()",  # ready, no file
            "'ready', NULL, NULL, NULL, '/d', '/d/v.mp4', NULL, now()",  # ready, no credits
            "'making', 'voicing', NULL, NULL, '/d', NULL, NULL, NULL",  # outputs while making
            "'making', 'voicing', NULL, NULL, NULL, NULL, NULL, now()",  # finished, making
            "'ready', NULL, NULL, NULL, '/d', '/d/v.mp4', '[]', NULL",  # ready, unfinished
            "'waiting', NULL, NULL, NULL, NULL, NULL, NULL, now()",  # finished, waiting
            "'waiting', 'voicing', NULL, NULL, NULL, NULL, NULL, NULL",  # a step while waiting
        ],
    )
    def test_refuses_an_inconsistent_row(self, session: Session, values: str) -> None:
        brief_id = make_brief_with_ready_script(session)
        with pytest.raises(IntegrityError):
            self._insert(session, brief_id, values)
        session.rollback()

    def test_two_making_rows_are_refused_by_the_database(self, session: Session) -> None:
        first = make_brief_with_ready_script(session, "a")
        second = make_brief_with_ready_script(session, "b")
        self._insert(session, first, "'making', 'voicing', NULL, NULL, NULL, NULL, NULL, NULL")
        with pytest.raises(IntegrityError):
            self._insert(session, second, "'making', 'voicing', NULL, NULL, NULL, NULL, NULL, NULL")
        session.rollback()

    def test_many_waiting_rows_are_allowed(self, session: Session) -> None:
        for topic in ("a", "b", "c"):
            brief_id = make_brief_with_ready_script(session, topic)
            self._insert(session, brief_id, "'waiting', NULL, NULL, NULL, NULL, NULL, NULL, NULL")
        session.commit()

    def test_many_finished_rows_are_allowed(self, session: Session) -> None:
        first = make_brief_with_ready_script(session, "a")
        second = make_brief_with_ready_script(session, "b")
        failed = "'failed', NULL, 'voicing', 'why', NULL, NULL, NULL, now()"
        self._insert(session, first, failed)
        self._insert(session, second, failed)
        session.commit()

    def test_one_video_per_brief(self, session: Session) -> None:
        brief_id = start_video(session)
        with pytest.raises(IntegrityError):
            self._insert(
                session, brief_id, "'failed', NULL, 'voicing', 'why', NULL, NULL, NULL, now()"
            )
        session.rollback()

    def test_deleting_the_brief_deletes_its_video(self, session: Session) -> None:
        brief_id = start_video(session)
        session.execute(sa.text("DELETE FROM briefs WHERE id = :id"), {"id": brief_id})
        session.commit()
        assert get_video_for_brief(session, brief_id) is None


class TestGuardedWrites:
    def test_progress_and_cost_are_recorded_while_making(self, session: Session) -> None:
        brief_id = start_video(session)
        assert record_video_step(session, brief_id, "writing_chapters")
        assert record_chapters(session, brief_id, done=2, count=6)
        assert record_video_cost(session, brief_id, anthropic_usd=0.8, openrouter_usd=0.05)
        found = video(session, brief_id)
        assert (found.current_step, found.chapters_done, found.chapter_count) == (
            "writing_chapters",
            2,
            6,
        )
        assert found.cost_usd == Decimal("0.85")

    def test_finish_saves_every_output(self, session: Session) -> None:
        brief_id = start_video(session)
        assert finish(session, brief_id)
        found = video(session, brief_id)
        assert (found.status, found.current_step) == ("ready", None)
        assert found.video_path == "/d/2026-12-06 why cats/why cats.mp4"
        assert found.credits == CREDITS
        assert found.part_names == ["Piston", "Crankshaft"]
        assert (found.cost_anthropic_usd, found.cost_openrouter_usd, found.cost_usd) == (
            Decimal("1.2500"),
            Decimal("0.1000"),
            Decimal("1.35"),
        )
        assert found.finished_at is not None

    def test_fail_keeps_the_current_step_as_the_failed_step(self, session: Session) -> None:
        brief_id = start_video(session)
        record_video_step(session, brief_id, "checking")
        assert fail_video(session, brief_id, reason="Chapter 2 still looks broken")
        found = video(session, brief_id)
        assert (found.status, found.failed_step, found.current_step) == (
            "failed",
            "checking",
            None,
        )

    def test_fail_can_name_the_step(self, session: Session) -> None:
        brief_id = start_video(session)
        fail_video(session, brief_id, reason="Took too long", step="rendering")
        assert video(session, brief_id).failed_step == "rendering"

    def test_a_waiting_video_fails_at_the_first_step(self, session: Session) -> None:
        brief_id = queue_video(session)
        assert fail_video(session, brief_id, reason="Stopped")
        assert video(session, brief_id).failed_step == "voicing"

    def test_writes_after_the_video_ended_change_nothing(self, session: Session) -> None:
        brief_id = start_video(session)
        finish(session, brief_id)
        assert not record_video_step(session, brief_id, "saving")
        assert not record_chapters(session, brief_id, done=1, count=5)
        assert not record_video_cost(session, brief_id, anthropic_usd=9, openrouter_usd=9)
        assert not fail_video(session, brief_id, reason="late")
        assert video(session, brief_id).status == "ready"

    def test_the_job_stops_once_its_video_is_no_longer_making(self, session: Session) -> None:
        brief_id = start_video(session)
        assert not video_should_stop(session, brief_id)
        session.execute(
            sa.text("UPDATE videos SET stop_requested = true WHERE brief_id = :id"),
            {"id": brief_id},
        )
        session.commit()
        assert video_should_stop(session, brief_id)
        fail_video(session, brief_id, reason="Stopped")
        assert video_should_stop(session, brief_id)
        assert video_should_stop(session, "b_missing")


class TestInterruptSweep:
    def test_waiting_and_making_videos_are_interrupted(self, session: Session) -> None:
        making = start_video(session, "a")
        record_video_step(session, making, "rendering")
        waiting = queue_video(session, "b")
        swept = interrupt_unfinished_videos(session)
        assert swept == sorted([making, waiting])
        assert [
            (video(session, b).failure_reason, video(session, b).failed_step)
            for b in (making, waiting)
        ] == [(VIDEO_INTERRUPTED_REASON, "rendering"), (VIDEO_INTERRUPTED_REASON, "voicing")]

    def test_nothing_to_sweep(self, session: Session) -> None:
        brief_id = start_video(session)
        finish(session, brief_id)
        assert interrupt_unfinished_videos(session) == []


class TestStartOnRequest:
    def start(self, session: Session, brief_id: str) -> str:
        return start_video_on_request(
            session, brief_id, working_dir=f"/w/3d/{brief_id}", cost_limit_usd=3.0
        )

    def test_a_brief_with_a_ready_script_gets_a_waiting_video(self, session: Session) -> None:
        brief_id = make_brief_with_ready_script(session)
        assert self.start(session, brief_id) == "queued"
        found = video(session, brief_id)
        assert (found.status, found.working_dir) == ("waiting", f"/w/3d/{brief_id}")

    def test_another_briefs_video_does_not_block_it(self, session: Session) -> None:
        start_video(session, "a")
        assert self.start(session, make_brief_with_ready_script(session, "b")) == "queued"

    def test_refusals(self, session: Session) -> None:
        assert self.start(session, "b_missing") == "no_such_brief"
        assert self.start(session, make_finished_brief(session)) == "no_ready_script"
        waiting = queue_video(session, "w")
        assert self.start(session, waiting) == "already_queued"
        made = start_video(session, "m")
        assert self.start(session, made) == "already_queued"
        finish(session, made)
        assert self.start(session, made) == "already_made"

    def test_an_experiment_brief_is_refused(self, session: Session) -> None:
        brief_id = make_brief_with_ready_script(session)
        session.execute(
            sa.text("UPDATE briefs SET origin = 'experiment' WHERE id = :id"), {"id": brief_id}
        )
        session.commit()
        assert self.start(session, brief_id) == "experiment_brief"

    def test_a_failed_video_is_queued_again_with_more_allowed(self, session: Session) -> None:
        brief_id = start_video(session)
        record_video_cost(session, brief_id, anthropic_usd=2.9, openrouter_usd=0.1)
        fail_video(session, brief_id, reason="Cost limit reached ($3.00 spent)")
        assert self.start(session, brief_id) == "requeued"
        found = video(session, brief_id)
        assert (found.status, found.cost_limit_usd) == ("waiting", Decimal("6.0000"))


class TestStop:
    """Feature 7: the board's Stop button."""

    def test_a_waiting_video_stops_at_once_and_is_never_started(self, session: Session) -> None:
        brief_id = queue_video(session)
        assert request_video_stop(session, brief_id) == "stopped"
        found = video(session, brief_id)
        assert (found.status, found.failure_reason, found.failed_step) == (
            "failed",
            VIDEO_STOPPED_REASON,
            "voicing",
        )
        assert not claim_waiting_video(session, brief_id)

    def test_a_video_being_made_is_asked_to_stop(self, session: Session) -> None:
        brief_id = start_video(session)
        assert not video_should_stop(session, brief_id)
        assert request_video_stop(session, brief_id) == "stopping"
        found = video(session, brief_id)
        assert (found.status, found.stop_requested) == ("making", True)
        assert video_should_stop(session, brief_id)
        assert request_video_stop(session, brief_id) == "stopping"  # asking again is harmless

    def test_a_finished_or_missing_video_cant_be_stopped(self, session: Session) -> None:
        brief_id = start_video(session)
        assert finish(session, brief_id)
        assert request_video_stop(session, brief_id) == "not_running"
        assert request_video_stop(session, "b_missing") == "no_such_brief"

    def test_retry_after_a_stop_clears_the_stop_and_allows_3_dollars_more(
        self, session: Session
    ) -> None:
        brief_id = start_video(session)
        request_video_stop(session, brief_id)
        assert fail_video(
            session, brief_id, reason=VIDEO_STOPPED_REASON, anthropic_usd=0.5, openrouter_usd=0.1
        )
        assert requeue_failed_video(session, brief_id, more_usd=3.0)
        found = video(session, brief_id)
        assert (found.status, found.stop_requested) == ("waiting", False)
        assert found.cost_limit_usd == Decimal("3.6000")


def test_retrying_an_old_failed_photo_video_makes_it_in_the_card_look(session: Session) -> None:
    brief_id = start_video(session)
    session.execute(
        sa.text("UPDATE videos SET style = 'photo' WHERE brief_id = :id"), {"id": brief_id}
    )
    session.commit()
    assert fail_video(session, brief_id, reason="Interrupted")
    assert requeue_failed_video(session, brief_id, more_usd=3.0)
    assert video(session, brief_id).style == "editorial"


def set_times(session: Session, brief_id: str, **minutes_ago: int) -> None:
    values = {
        name: sa.func.now() - sa.func.make_interval(0, 0, 0, 0, 0, minutes)
        for name, minutes in minutes_ago.items()
    }
    session.execute(sa.update(VideoRow).where(sa.column("brief_id") == brief_id).values(**values))
    session.commit()


def test_a_retried_video_keeps_how_long_its_earlier_tries_worked(session: Session) -> None:
    brief_id = start_video(session)
    fail_video(session, brief_id, reason="Cost limit reached")
    set_times(session, brief_id, started_at=30, finished_at=20)
    requeue_failed_video(session, brief_id, more_usd=1.0)
    summary = get_brief(session, brief_id)
    assert summary is not None
    assert summary.video_earlier_tries_seconds == pytest.approx(600, abs=1)


def test_an_interrupted_video_ended_at_its_last_sign_of_work(session: Session) -> None:
    # The server may be off all night before it notices: that isn't working time.
    brief_id = start_video(session)
    set_times(session, brief_id, started_at=500, updated_at=490)
    interrupt_unfinished_videos(session)
    found = video(session, brief_id)
    assert found.finished_at is not None
    assert (found.finished_at - found.started_at).total_seconds() == pytest.approx(600, abs=1)


# --- moving finished videos into the video library ------------------------------------------


def test_ready_video_files_lists_each_finished_video_with_its_topic(session: Session) -> None:
    brief_id = start_video(session, topic="why dogs")
    assert finish(session, brief_id)
    start_video(session, topic="still making")

    files = list_ready_video_files(session)

    assert [(f.brief_id, f.topic, f.video_path, f.file_bytes) for f in files] == [
        (brief_id, "why dogs", "/d/2026-12-06 why cats/why cats.mp4", 1234)
    ]
    assert files[0].working_dir == f"/w/{brief_id}"
    assert files[0].finished_at is not None


def test_a_moved_video_file_records_its_new_place(session: Session) -> None:
    brief_id = start_video(session)
    assert finish(session, brief_id)

    assert record_moved_video_file(
        session, brief_id, folder_path="/library/a", video_path="/library/a/why cats.mp4"
    )

    moved = video(session, brief_id)
    assert (moved.folder_path, moved.video_path, moved.status) == (
        "/library/a",
        "/library/a/why cats.mp4",
        "ready",
    )


def test_a_video_that_is_not_ready_is_never_moved(session: Session) -> None:
    brief_id = start_video(session)
    assert not record_moved_video_file(
        session, brief_id, folder_path="/library/a", video_path="/library/a/x.mp4"
    )
    assert video(session, brief_id).video_path is None
