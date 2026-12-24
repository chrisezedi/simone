"""The finished-video store: the one place that decides where finished videos live."""

import os
from datetime import date
from pathlib import Path

import pytest

from core.finished_video_store import LocalFolderVideoStore, VideoFileUnavailableError

DAY = date(2026, 12, 24)


def rendered_video(tmp_path: Path, data: bytes = b"a rendered video") -> Path:
    path = tmp_path / "work" / "render" / "video.mp4"
    path.parent.mkdir(parents=True)
    path.write_bytes(data)
    return path


def test_saves_the_video_and_its_credits_in_a_dated_topic_folder(tmp_path: Path) -> None:
    store = LocalFolderVideoStore(tmp_path / "library")

    saved = store.save_video(
        topic="How dams work?",
        day=DAY,
        rendered_video=rendered_video(tmp_path),
        credits_text="Photo: someone",
    )

    folder = tmp_path / "library" / "2026-12-24 How dams work"
    assert saved.video_path == folder / "How dams work.mp4"
    assert saved.video_path.read_bytes() == b"a rendered video"
    assert saved.credits_path.read_text() == "Photo: someone"
    assert saved.file_bytes == len(b"a rendered video")


def test_a_second_video_of_the_same_topic_that_day_gets_its_own_folder(tmp_path: Path) -> None:
    store = LocalFolderVideoStore(tmp_path / "library")
    video = rendered_video(tmp_path)

    first = store.save_video(topic="Tides", day=DAY, rendered_video=video, credits_text="")
    second = store.save_video(topic="Tides", day=DAY, rendered_video=video, credits_text="")

    assert first.video_path.parent.name == "2026-12-24 Tides"
    assert second.video_path.parent.name == "2026-12-24 Tides (2)"


def test_a_folder_that_cannot_be_written_to_says_where(tmp_path: Path) -> None:
    blocked = tmp_path / "library"
    blocked.write_text("a file where the folder should be")
    store = LocalFolderVideoStore(blocked)

    with pytest.raises(OSError):
        store.save_video(
            topic="Tides", day=DAY, rendered_video=rendered_video(tmp_path), credits_text=""
        )


def test_a_video_that_opens_is_ready(tmp_path: Path) -> None:
    video = rendered_video(tmp_path)
    assert LocalFolderVideoStore(tmp_path).video_file_state(str(video)) == "ready"


def test_a_video_that_is_gone_is_missing(tmp_path: Path) -> None:
    gone = tmp_path / "gone.mp4"
    assert LocalFolderVideoStore(tmp_path).video_file_state(str(gone)) == "missing"


def test_a_folder_in_place_of_the_video_is_missing(tmp_path: Path) -> None:
    assert LocalFolderVideoStore(tmp_path).video_file_state(str(tmp_path)) == "missing"


@pytest.mark.skipif(os.geteuid() == 0, reason="root can open any file")
def test_a_video_that_exists_but_cannot_be_opened_is_cannot_open(tmp_path: Path) -> None:
    # Like the videos macOS blocks: the file is there (stat works) but opening it is refused.
    video = rendered_video(tmp_path)
    video.chmod(0o000)
    try:
        assert LocalFolderVideoStore(tmp_path).video_file_state(str(video)) == "cannot_open"
    finally:
        video.chmod(0o644)


def test_readable_video_file_gives_the_path_of_a_video_that_opens(tmp_path: Path) -> None:
    video = rendered_video(tmp_path)
    assert LocalFolderVideoStore(tmp_path).readable_video_file(str(video)) == video


@pytest.mark.skipif(os.geteuid() == 0, reason="root can open any file")
def test_readable_video_file_says_why_a_video_cannot_be_played(tmp_path: Path) -> None:
    video = rendered_video(tmp_path)
    video.chmod(0o000)
    store = LocalFolderVideoStore(tmp_path)
    try:
        with pytest.raises(VideoFileUnavailableError) as blocked:
            store.readable_video_file(str(video))
        assert blocked.value.state == "cannot_open"
    finally:
        video.chmod(0o644)

    with pytest.raises(VideoFileUnavailableError) as gone:
        store.readable_video_file(str(tmp_path / "gone.mp4"))
    assert gone.value.state == "missing"


@pytest.mark.skipif(os.geteuid() == 0, reason="root can open any file")
def test_a_video_in_a_folder_that_cannot_be_searched_is_cannot_open(tmp_path: Path) -> None:
    # Then even asking whether the file is there is refused; that must not crash the board.
    video = rendered_video(tmp_path)
    video.parent.chmod(0o000)
    try:
        assert LocalFolderVideoStore(tmp_path).video_file_state(str(video)) == "cannot_open"
    finally:
        video.parent.chmod(0o755)
