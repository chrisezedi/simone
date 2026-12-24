"""The move_videos_to_library command: finished videos saved before the video library existed are
copied into it, from a copy the server can read, and the database is pointed at the library copy.
Nothing is ever deleted."""

import os
from pathlib import Path

import pytest
import sqlalchemy as sa
from sqlmodel import Session, col, update

from core.db.models import VideoRow
from core.db.videos_repo import finish_video, get_video_for_brief
from core.finished_video_store import LocalFolderVideoStore
from scripts.move_videos_to_library import move_videos_to_library
from tests.db.test_videos_repo import start_video

VIDEO_BYTES = b"a finished video"


def finished_video_in_downloads(
    session: Session, tmp_path: Path, *, topic: str = "why cats"
) -> tuple[str, Path, Path]:
    """A ready video saved the old way: in a Downloads folder, with its working folder's render
    still there. Returns the brief id, the Downloads file and the render."""
    brief_id = start_video(session, topic=topic)
    downloads_folder = tmp_path / "Downloads" / f"2026-12-18 {topic}"
    downloads_folder.mkdir(parents=True)
    downloads_video = downloads_folder / f"{topic}.mp4"
    downloads_video.write_bytes(VIDEO_BYTES)
    (downloads_folder / "credits.txt").write_text("Photo: someone")
    working_dir = tmp_path / "work" / brief_id
    render = working_dir / "render" / "video.mp4"
    render.parent.mkdir(parents=True)
    render.write_bytes(VIDEO_BYTES)
    session.execute(
        update(VideoRow)
        .where(col(VideoRow.brief_id) == brief_id)
        .values(working_dir=str(working_dir))
    )
    session.commit()
    assert finish_video(
        session,
        brief_id,
        folder_path=str(downloads_folder),
        video_path=str(downloads_video),
        credits=[{"kind": "voice", "text": "AI narration (Qwen)"}],
        notes=[],
        part_names=[],
        anthropic_usd=1.0,
        openrouter_usd=0.1,
        render_seconds=10.0,
        file_bytes=len(VIDEO_BYTES),
        langfuse_trace_id=None,
    )
    return brief_id, downloads_video, render


@pytest.fixture
def library(tmp_path: Path) -> LocalFolderVideoStore:
    return LocalFolderVideoStore(tmp_path / "library")


def test_a_dry_run_says_what_it_would_move_and_changes_nothing(
    session: Session, tmp_path: Path, library: LocalFolderVideoStore
) -> None:
    brief_id, downloads_video, _ = finished_video_in_downloads(session, tmp_path)

    report = move_videos_to_library(session, library, apply=False)

    assert [(line.brief_id, line.outcome) for line in report] == [(brief_id, "would move")]
    assert not library.root.exists()
    moved = get_video_for_brief(session, brief_id)
    assert moved is not None and moved.video_path == str(downloads_video)


def test_apply_copies_the_video_into_the_library_and_points_the_database_there(
    session: Session, tmp_path: Path, library: LocalFolderVideoStore
) -> None:
    brief_id, downloads_video, render = finished_video_in_downloads(session, tmp_path)

    report = move_videos_to_library(session, library, apply=True)

    assert [line.outcome for line in report] == ["moved"]
    moved = get_video_for_brief(session, brief_id)
    assert moved is not None and moved.video_path is not None
    library_video = Path(moved.video_path)
    assert library_video.is_relative_to(library.root)
    assert library_video.read_bytes() == VIDEO_BYTES
    assert moved.folder_path == str(library_video.parent)
    assert (library_video.parent / "credits.txt").read_text() == "Photo: someone"
    # Nothing is deleted: the Downloads copy and the render stay.
    assert downloads_video.is_file() and render.is_file()


def test_running_it_again_moves_nothing(
    session: Session, tmp_path: Path, library: LocalFolderVideoStore
) -> None:
    finished_video_in_downloads(session, tmp_path)
    move_videos_to_library(session, library, apply=True)

    again = move_videos_to_library(session, library, apply=True)

    assert [line.outcome for line in again] == ["already in the library"]
    assert len(list(library.root.iterdir())) == 1


@pytest.mark.skipif(os.geteuid() == 0, reason="root can open any file")
def test_a_blocked_downloads_copy_is_moved_from_the_render_with_credits_from_the_database(
    session: Session, tmp_path: Path, library: LocalFolderVideoStore
) -> None:
    # The 18 December videos: macOS won't let the server open the Downloads copy or its credits.
    brief_id, downloads_video, _render = finished_video_in_downloads(session, tmp_path)
    downloads_video.chmod(0o000)
    (downloads_video.parent / "credits.txt").chmod(0o000)
    try:
        report = move_videos_to_library(session, library, apply=True)
    finally:
        downloads_video.chmod(0o644)
        (downloads_video.parent / "credits.txt").chmod(0o644)

    assert [line.outcome for line in report] == ["moved"]
    moved = get_video_for_brief(session, brief_id)
    assert moved is not None and moved.video_path is not None
    assert Path(moved.video_path).read_bytes() == VIDEO_BYTES
    assert "AI narration (Qwen)" in (Path(moved.video_path).parent / "credits.txt").read_text()


def test_the_render_is_used_only_when_it_is_the_same_size_as_the_saved_video(
    session: Session, tmp_path: Path, library: LocalFolderVideoStore
) -> None:
    brief_id, _downloads_video, render = finished_video_in_downloads(session, tmp_path)
    render.write_bytes(b"a newer, different render")

    move_videos_to_library(session, library, apply=True)

    moved = get_video_for_brief(session, brief_id)
    assert moved is not None and moved.video_path is not None
    assert Path(moved.video_path).read_bytes() == VIDEO_BYTES  # from the Downloads copy


def test_a_video_with_no_readable_copy_is_left_alone_and_reported(
    session: Session, tmp_path: Path, library: LocalFolderVideoStore
) -> None:
    brief_id, downloads_video, render = finished_video_in_downloads(session, tmp_path)
    downloads_video.unlink()
    render.unlink()

    report = move_videos_to_library(session, library, apply=True)

    assert [line.outcome for line in report] == ["no readable copy found"]
    left = get_video_for_brief(session, brief_id)
    assert left is not None and left.video_path == str(downloads_video)


@pytest.mark.skipif(os.geteuid() == 0, reason="root can write anywhere")
def test_each_failed_copy_is_reported_and_the_run_carries_on(
    session: Session, tmp_path: Path
) -> None:
    first, first_downloads, _ = finished_video_in_downloads(session, tmp_path, topic="why cats")
    finished_video_in_downloads(session, tmp_path, topic="why dogs")
    library = LocalFolderVideoStore(tmp_path / "library")
    library.root.mkdir()
    library.root.chmod(0o500)  # the library can't be written to
    try:
        report = move_videos_to_library(session, library, apply=True)
    finally:
        library.root.chmod(0o755)

    # Both are tried and reported; neither database row changes.
    assert [line.outcome for line in report] == ["copy failed", "copy failed"]
    assert all(line.problem for line in report)
    kept = get_video_for_brief(session, first)
    assert kept is not None and kept.video_path == str(first_downloads)


def test_only_the_test_database_is_touched_here(migrated_engine: sa.Engine) -> None:
    assert migrated_engine.url.database == "simone_test"
