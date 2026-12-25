"""The file Instagram downloads: always full HD, and never too big to arrive."""

import subprocess
from pathlib import Path

import pytest

from agents.publisher import instagram_file
from agents.publisher.instagram_file import MOST_BYTES_SENT_AS_IT_IS, full_hd_file_for_instagram
from agents.video.media_checks import probe_media
from tests.api.test_post_routes_api import make_media_file


@pytest.fixture
def full_hd_video(tmp_path: Path) -> Path:
    return make_media_file(tmp_path, "video.mp4", "1080x1920")


def test_a_video_that_is_not_too_big_is_used_as_it_is(full_hd_video: Path, tmp_path: Path) -> None:
    assert MOST_BYTES_SENT_AS_IT_IS == 60_000_000
    assert full_hd_file_for_instagram(full_hd_video, tmp_path / "copies") == full_hd_video


def test_a_big_video_gets_a_copy_with_the_same_width_and_height(
    full_hd_video: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(instagram_file, "MOST_BYTES_SENT_AS_IT_IS", 10)
    before = full_hd_video.read_bytes()
    folder = tmp_path / "copies"
    folder.mkdir()

    copy_path = full_hd_file_for_instagram(full_hd_video, folder)

    assert copy_path is not None and copy_path.parent == folder
    probed = probe_media(copy_path)
    picture = None if probed is None else probed.first_stream("video")
    assert picture is not None
    assert (picture.width, picture.height) == (1080, 1920)
    assert full_hd_video.read_bytes() == before


def test_a_missing_video_gives_no_file(tmp_path: Path) -> None:
    assert full_hd_file_for_instagram(tmp_path / "gone.mp4", tmp_path) is None


@pytest.mark.parametrize("problem", [FileNotFoundError(), subprocess.TimeoutExpired("ffmpeg", 1)])
def test_a_copy_that_cannot_be_made_gives_no_file(
    full_hd_video: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, problem: Exception
) -> None:
    def fail(*_: object, **__: object) -> None:
        raise problem

    monkeypatch.setattr(instagram_file, "MOST_BYTES_SENT_AS_IT_IS", 10)
    monkeypatch.setattr("agents.publisher.instagram_file.subprocess.run", fail)
    assert full_hd_file_for_instagram(full_hd_video, tmp_path) is None


def test_a_broken_video_gives_no_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(instagram_file, "MOST_BYTES_SENT_AS_IT_IS", 10)
    broken = tmp_path / "broken.mp4"
    broken.write_bytes(b"not a video at all")
    assert full_hd_file_for_instagram(broken, tmp_path) is None
