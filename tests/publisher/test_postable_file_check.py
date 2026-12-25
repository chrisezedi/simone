"""The three plain sentences for a video file that can't be posted, from ffprobe's findings."""

import os
from pathlib import Path

import pytest

from agents.publisher import postable_file_check
from agents.publisher.postable_file_check import (
    reason_video_cannot_be_a_short,
    reason_video_file_cannot_be_read,
)
from agents.video.media_checks import ProbedMedia, ProbedStream

MOVED = "The video file was moved or deleted"
WRONG_SHAPE = "YouTube Shorts must be vertical or square"
TOO_LONG = "YouTube Shorts can be at most 3 minutes"
CANNOT_OPEN = "Simone isn't allowed to open the video file"


def probed(width: int, height: int, seconds: float | None) -> ProbedMedia:
    stream = ProbedStream(codec_type="video", codec_name="h264", width=width, height=height)
    return ProbedMedia(format_name="mp4", duration_seconds=seconds, streams=[stream])


class FakeFfprobe:
    """Stands in for ffprobe, counting how often it is asked."""

    def __init__(self, answer: ProbedMedia | None) -> None:
        self.answer = answer
        self.asked_paths: list[Path] = []

    def __call__(self, path: Path) -> ProbedMedia | None:
        self.asked_paths.append(path)
        return self.answer


def video_file(folder: Path, name: str = "video.mp4") -> Path:
    path = folder / name
    path.write_bytes(b"not really a video")
    return path


def use_ffprobe(monkeypatch: pytest.MonkeyPatch, answer: ProbedMedia | None) -> FakeFfprobe:
    fake = FakeFfprobe(answer)
    monkeypatch.setattr(postable_file_check, "probe_media", fake)
    return fake


def test_a_missing_file_is_moved_or_deleted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = use_ffprobe(monkeypatch, probed(1080, 1920, 30))
    assert reason_video_cannot_be_a_short(tmp_path / "gone.mp4") == MOVED
    assert fake.asked_paths == []


def test_a_folder_in_place_of_the_file_is_moved_or_deleted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    use_ffprobe(monkeypatch, probed(1080, 1920, 30))
    assert reason_video_cannot_be_a_short(tmp_path) == MOVED


@pytest.mark.skipif(os.geteuid() == 0, reason="root can open any file")
def test_a_file_that_cannot_be_opened_cannot_be_posted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Like the videos macOS blocks: the upload would fail halfway, so it is refused up front.
    fake = use_ffprobe(monkeypatch, probed(1080, 1920, 30))
    blocked = video_file(tmp_path)
    blocked.chmod(0o000)
    try:
        assert reason_video_cannot_be_a_short(blocked) == CANNOT_OPEN
    finally:
        blocked.chmod(0o644)
    assert fake.asked_paths == []


def test_a_vertical_short_video_can_be_posted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    use_ffprobe(monkeypatch, probed(1080, 1920, 58.4))
    assert reason_video_cannot_be_a_short(video_file(tmp_path)) is None


def test_a_square_video_can_be_posted(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    use_ffprobe(monkeypatch, probed(1080, 1080, 30))
    assert reason_video_cannot_be_a_short(video_file(tmp_path)) is None


def test_a_wide_video_is_the_wrong_shape(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    use_ffprobe(monkeypatch, probed(1920, 1080, 30))
    assert reason_video_cannot_be_a_short(video_file(tmp_path)) == WRONG_SHAPE


def test_exactly_three_minutes_is_allowed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    use_ffprobe(monkeypatch, probed(1080, 1920, 180.0))
    assert reason_video_cannot_be_a_short(video_file(tmp_path)) is None


def test_a_little_over_three_minutes_is_too_long(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    use_ffprobe(monkeypatch, probed(1080, 1920, 180.5))
    assert reason_video_cannot_be_a_short(video_file(tmp_path)) == TOO_LONG


def test_when_ffprobe_cannot_run_the_video_is_not_called_the_wrong_shape(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    use_ffprobe(monkeypatch, None)
    assert reason_video_cannot_be_a_short(video_file(tmp_path)) is None


def test_a_file_with_no_picture_size_is_not_called_the_wrong_shape(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    no_size = ProbedMedia(format_name="mp4", duration_seconds=30, streams=[])
    use_ffprobe(monkeypatch, no_size)
    assert reason_video_cannot_be_a_short(video_file(tmp_path)) is None


def test_the_answer_is_remembered_while_the_file_is_unchanged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = use_ffprobe(monkeypatch, probed(1920, 1080, 30))
    path = video_file(tmp_path)
    for _ in range(3):
        assert reason_video_cannot_be_a_short(path) == WRONG_SHAPE
    assert len(fake.asked_paths) == 1


def test_a_changed_file_is_asked_about_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = use_ffprobe(monkeypatch, probed(1920, 1080, 30))
    path = video_file(tmp_path)
    reason_video_cannot_be_a_short(path)
    path.write_bytes(b"a longer, replaced file")
    os.utime(path, ns=(1, 1))
    fake.answer = probed(1080, 1920, 30)
    assert reason_video_cannot_be_a_short(path) is None
    assert len(fake.asked_paths) == 2


def test_an_answer_that_ffprobe_could_not_give_is_not_remembered(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = use_ffprobe(monkeypatch, None)
    path = video_file(tmp_path)
    reason_video_cannot_be_a_short(path)
    fake.answer = probed(1920, 1080, 30)
    assert reason_video_cannot_be_a_short(path) == WRONG_SHAPE


def test_the_file_check_for_every_platform_never_minds_the_shape_or_length(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = use_ffprobe(monkeypatch, probed(1920, 1080, 900))
    assert reason_video_file_cannot_be_read(video_file(tmp_path)) is None
    assert reason_video_file_cannot_be_read(tmp_path / "gone.mp4") == MOVED
    assert fake.asked_paths == []
