"""Tests for the videos repository (one video per board brief) against the real test database."""

from decimal import Decimal

import pytest
import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session

from simone.db.videos_repo import (
    VIDEO_INTERRUPTED_REASON,
    AnotherVideoIsMakingError,
    fail_video,
    find_making_video_brief_id,
    finish_video,
    get_script_to_film,
    get_video_for_brief,
    interrupt_making_videos,
    record_saved_folder,
    record_video_step,
    remake_missing_video,
    resume_failed_video,
    start_new_video,
)
from tests.db.test_scripts_repo import make_finished_brief, write_ready_script

CREDITS: list[object] = [{"frame": 1, "kind": "ai", "model": "google/nano"}]


def make_brief_with_ready_script(session: Session, topic: str = "why cats") -> str:
    brief_id = make_finished_brief(session, topic=topic)
    write_ready_script(session, brief_id)
    return brief_id


def start_video(session: Session, topic: str = "why cats") -> str:
    brief_id = make_brief_with_ready_script(session, topic)
    script = get_script_to_film(session, brief_id)
    assert script is not None
    start_new_video(session, brief_id, script_id=script.script_id, working_dir=f"/w/{brief_id}")
    return brief_id


def finish(session: Session, brief_id: str) -> bool:
    return finish_video(
        session,
        brief_id,
        folder_path="/d/2026-12-03 why cats",
        video_path="/d/2026-12-03 why cats/why cats.mp4",
        credits=CREDITS,
        notes=["Frames timed roughly"],
        cost_usd=0.12,
        render_seconds=40.5,
        file_bytes=1234,
        langfuse_trace_id="trace-1",
    )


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


class TestStart:
    def test_a_new_video_starts_at_finding_pictures(self, session: Session) -> None:
        brief_id = start_video(session)
        video = get_video_for_brief(session, brief_id)
        assert video is not None
        assert (video.status, video.current_step) == ("making", "finding_pictures")
        assert video.working_dir == f"/w/{brief_id}"
        assert video.finished_at is None
        assert find_making_video_brief_id(session) == brief_id

    def test_only_one_video_may_be_making(self, session: Session) -> None:
        start_video(session, "a")
        second = make_brief_with_ready_script(session, "b")
        script = get_script_to_film(session, second)
        assert script is not None
        with pytest.raises(AnotherVideoIsMakingError):
            start_new_video(session, second, script_id=script.script_id, working_dir="/w/b")
        assert get_video_for_brief(session, second) is None

    def test_a_failed_video_resumes_at_its_failed_step(self, session: Session) -> None:
        brief_id = start_video(session)
        record_video_step(session, brief_id, "rendering")
        fail_video(session, brief_id, reason="Couldn't render", cost_usd=0.2)

        assert resume_failed_video(session, brief_id)

        video = get_video_for_brief(session, brief_id)
        assert video is not None
        assert (video.status, video.current_step, video.failed_step) == (
            "making",
            "rendering",
            None,
        )
        assert video.failure_reason is None
        assert video.cost_usd == Decimal("0.2")  # the money already spent stays counted

    def test_resuming_while_another_video_is_making_is_refused(self, session: Session) -> None:
        failed = start_video(session, "a")
        fail_video(session, failed, reason="x")
        start_video(session, "b")
        with pytest.raises(AnotherVideoIsMakingError):
            resume_failed_video(session, failed)
        video = get_video_for_brief(session, failed)
        assert video is not None
        assert video.status == "failed"

    def test_a_ready_video_whose_file_went_missing_starts_again_fresh(
        self, session: Session
    ) -> None:
        brief_id = start_video(session)
        record_saved_folder(session, brief_id, "/d/2026-12-03 why cats")
        assert finish(session, brief_id)

        assert remake_missing_video(session, brief_id)

        video = get_video_for_brief(session, brief_id)
        assert video is not None
        assert (video.status, video.current_step) == ("making", "finding_pictures")
        assert video.folder_path is None
        assert video.video_path is None
        assert video.credits is None
        assert video.saved_folder_path is None
        assert video.cost_usd is None

    def test_only_a_failed_video_resumes(self, session: Session) -> None:
        brief_id = start_video(session)
        assert not resume_failed_video(session, brief_id)
        assert not remake_missing_video(session, brief_id)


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
    def test_finish_saves_every_output(self, session: Session) -> None:
        brief_id = start_video(session)
        assert record_saved_folder(session, brief_id, "/d/2026-12-03 why cats")
        assert finish(session, brief_id)

        video = get_video_for_brief(session, brief_id)
        assert video is not None
        assert video.status == "ready"
        assert video.current_step is None
        assert video.saved_folder_path == "/d/2026-12-03 why cats"
        assert video.folder_path == "/d/2026-12-03 why cats"
        assert video.video_path == "/d/2026-12-03 why cats/why cats.mp4"
        assert video.credits == CREDITS
        assert video.notes == ["Frames timed roughly"]
        assert video.cost_usd == Decimal("0.12")
        assert video.render_seconds == 40.5
        assert video.file_bytes == 1234
        assert video.langfuse_trace_id == "trace-1"
        assert video.finished_at is not None

    def test_fail_keeps_the_current_step_as_the_failed_step(self, session: Session) -> None:
        brief_id = start_video(session)
        record_video_step(session, brief_id, "voicing")
        assert fail_video(session, brief_id, reason="Couldn't voice the script")

        video = get_video_for_brief(session, brief_id)
        assert video is not None
        assert (video.status, video.failed_step, video.failure_reason) == (
            "failed",
            "voicing",
            "Couldn't voice the script",
        )
        assert video.current_step is None
        assert video.finished_at is not None

    def test_fail_can_name_the_step(self, session: Session) -> None:
        brief_id = start_video(session)
        assert fail_video(session, brief_id, reason="x", step="timing")
        video = get_video_for_brief(session, brief_id)
        assert video is not None
        assert video.failed_step == "timing"

    def test_writes_after_the_video_ended_change_nothing(self, session: Session) -> None:
        brief_id = start_video(session)
        assert fail_video(session, brief_id, reason=VIDEO_INTERRUPTED_REASON)

        assert not record_video_step(session, brief_id, "saving")
        assert not record_saved_folder(session, brief_id, "/d/x")
        assert not finish(session, brief_id)
        assert not fail_video(session, brief_id, reason="late")

        video = get_video_for_brief(session, brief_id)
        assert video is not None
        assert (video.status, video.failure_reason) == ("failed", VIDEO_INTERRUPTED_REASON)
        assert video.saved_folder_path is None


class TestInterruptSweep:
    def test_marks_the_making_video_failed_at_its_step(self, session: Session) -> None:
        making = start_video(session, "a")
        record_video_step(session, making, "rendering")
        failed = make_brief_with_ready_script(session, "b")

        assert interrupt_making_videos(session) == [making]

        video = get_video_for_brief(session, making)
        assert video is not None
        assert (video.status, video.failed_step, video.failure_reason) == (
            "failed",
            "rendering",
            VIDEO_INTERRUPTED_REASON,
        )
        assert get_video_for_brief(session, failed) is None
        assert find_making_video_brief_id(session) is None

    def test_nothing_to_sweep(self, session: Session) -> None:
        assert interrupt_making_videos(session) == []
