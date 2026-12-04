"""Starting a video: refusals, a fresh start, Retry (resume) and "Make video again"."""

from pathlib import Path

from sqlmodel import Session

from simone.db.videos_repo import fail_video, finish_video, get_video_for_brief
from simone.video.start_video import start_video
from tests.db.test_scripts_repo import make_finished_brief
from tests.db.test_videos_repo import make_brief_with_ready_script


def finish(session: Session, brief_id: str, video_path: Path) -> None:
    assert finish_video(
        session,
        brief_id,
        folder_path=str(video_path.parent),
        video_path=str(video_path),
        credits=[],
        notes=[],
        cost_usd=0.1,
        render_seconds=1.0,
        file_bytes=1,
        langfuse_trace_id=None,
    )


def test_an_unknown_brief_is_refused(session: Session, tmp_path: Path) -> None:
    assert start_video(session, "b_missing", tmp_path).outcome == "no_such_brief"


def test_a_brief_without_a_ready_script_is_refused(session: Session, tmp_path: Path) -> None:
    brief_id = make_finished_brief(session)  # its script is still writing
    assert start_video(session, brief_id, tmp_path).outcome == "no_ready_script"
    assert get_video_for_brief(session, brief_id) is None


def test_a_new_video_starts_in_its_own_working_folder(session: Session, tmp_path: Path) -> None:
    brief_id = make_brief_with_ready_script(session, "why cats")
    started = start_video(session, brief_id, tmp_path)
    assert (started.outcome, started.topic) == ("started", "why cats")
    video = get_video_for_brief(session, brief_id)
    assert video is not None
    assert video.working_dir == str(tmp_path / brief_id)


def test_another_video_being_made_is_refused_and_named(session: Session, tmp_path: Path) -> None:
    first = make_brief_with_ready_script(session, "a")
    start_video(session, first, tmp_path)
    second = make_brief_with_ready_script(session, "b")
    refused = start_video(session, second, tmp_path)
    assert (refused.outcome, refused.making_brief_id) == ("another_video_making", first)
    again = start_video(session, first, tmp_path)
    assert (again.outcome, again.making_brief_id) == ("another_video_making", first)


def test_a_failed_video_resumes_with_its_working_folder(session: Session, tmp_path: Path) -> None:
    brief_id = make_brief_with_ready_script(session)
    start_video(session, brief_id, tmp_path)
    kept = tmp_path / brief_id / "voice.mp3"
    kept.parent.mkdir(parents=True)
    kept.write_bytes(b"mp3")
    fail_video(session, brief_id, reason="Couldn't render", step="rendering")

    resumed = start_video(session, brief_id, tmp_path)

    assert (resumed.outcome, resumed.failed_step, resumed.failure_reason) == (
        "resumed",
        "rendering",
        "Couldn't render",
    )
    assert kept.exists()


def test_a_ready_video_whose_file_exists_is_refused(session: Session, tmp_path: Path) -> None:
    brief_id = make_brief_with_ready_script(session)
    start_video(session, brief_id, tmp_path)
    video_file = tmp_path / "Simone Videos" / "v.mp4"
    video_file.parent.mkdir()
    video_file.write_bytes(b"mp4")
    finish(session, brief_id, video_file)

    refused = start_video(session, brief_id, tmp_path)

    assert (refused.outcome, refused.existing_video_path) == ("already_made", str(video_file))


def test_a_ready_video_whose_file_is_gone_is_made_again_from_scratch(
    session: Session, tmp_path: Path
) -> None:
    brief_id = make_brief_with_ready_script(session)
    start_video(session, brief_id, tmp_path)
    leftover = tmp_path / brief_id / "voice.mp3"
    leftover.parent.mkdir(parents=True)
    leftover.write_bytes(b"old")
    finish(session, brief_id, tmp_path / "gone.mp4")

    remade = start_video(session, brief_id, tmp_path)

    assert remade.outcome == "remade"
    assert not leftover.exists()  # the working folder starts empty
    video = get_video_for_brief(session, brief_id)
    assert video is not None
    assert (video.status, video.current_step) == ("making", "finding_pictures")
