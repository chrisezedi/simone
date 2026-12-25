"""The copy of a video made for Instagram: small enough to arrive, whatever the video's length."""

import subprocess
from pathlib import Path

import pytest

from agents.publisher.instagram_file import (
    COPY_SIZES_IN_SENDING_ORDER,
    HIGHEST_VIDEO_BITS_PER_SECOND,
    LIGHT_COPY,
    SHARP_COPY,
    CopySize,
    make_instagram_copy,
    video_bits_per_second_for,
)
from agents.video.media_checks import probe_media
from tests.api.test_post_routes_api import make_media_file

LARGEST = SHARP_COPY
every_size = pytest.mark.parametrize("size", [SHARP_COPY, LIGHT_COPY])


def test_the_sharp_copy_is_tried_once_and_then_the_light_one() -> None:
    assert COPY_SIZES_IN_SENDING_ORDER == (SHARP_COPY, LIGHT_COPY, LIGHT_COPY)
    assert LIGHT_COPY.most_bytes < SHARP_COPY.most_bytes


@every_size
@pytest.mark.parametrize(("width", "height"), [(360, 640), (300, 300), (640, 358)])
def test_the_copy_plays_keeps_the_shape_and_leaves_the_video_alone(
    tmp_path: Path, width: int, height: int, size: CopySize
) -> None:
    video_path = make_media_file(tmp_path, "video.mp4", f"{width}x{height}")
    before = video_path.read_bytes()
    folder = tmp_path / "copies"
    folder.mkdir()

    copy_path = make_instagram_copy(video_path, folder, size)

    assert copy_path is not None and copy_path.parent == folder
    probed = probe_media(copy_path)
    picture = None if probed is None else probed.first_stream("video")
    assert picture is not None and picture.width and picture.height
    assert picture.width == size.width
    assert picture.width / picture.height == pytest.approx(width / height, rel=0.01)
    assert video_path.read_bytes() == before


def test_a_file_that_is_no_video_gives_none(tmp_path: Path) -> None:
    not_a_video = tmp_path / "video.mp4"
    not_a_video.write_bytes(b"not a video")
    assert make_instagram_copy(not_a_video, tmp_path, LARGEST) is None
    assert make_instagram_copy(tmp_path / "gone.mp4", tmp_path, LARGEST) is None


def test_a_computer_without_ffmpeg_gives_none(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def not_installed(*arguments: object, **keyword_arguments: object) -> None:
        raise FileNotFoundError("ffmpeg")

    monkeypatch.setattr("agents.publisher.instagram_file.subprocess.run", not_installed)
    assert make_instagram_copy(tmp_path / "video.mp4", tmp_path, LARGEST) is None


@every_size
@pytest.mark.parametrize("seconds", [30, 45, 60, 90])
def test_the_picture_gets_what_the_sound_leaves_of_the_size(seconds: float, size: CopySize) -> None:
    video_bits = video_bits_per_second_for(seconds, size)
    assert size.lowest_video_bits_per_second < video_bits < HIGHEST_VIDEO_BITS_PER_SECOND
    whole_file_bytes = (video_bits + size.audio_bits_per_second) * seconds / 8
    assert 0.9 * size.most_bytes < whole_file_bytes < size.most_bytes


@every_size
@pytest.mark.parametrize("seconds", [0, 0.5, 5, 10])
def test_a_short_video_never_gets_more_than_it_needs(seconds: float, size: CopySize) -> None:
    assert video_bits_per_second_for(seconds, size) == HIGHEST_VIDEO_BITS_PER_SECOND == 2_000_000


@every_size
@pytest.mark.parametrize("seconds", [180, 900, 3600])
def test_a_long_video_stays_watchable_and_the_file_grows_instead(
    seconds: float, size: CopySize
) -> None:
    assert video_bits_per_second_for(seconds, size) == size.lowest_video_bits_per_second


@every_size
def test_a_minute_of_a_hard_picture_really_fits(tmp_path: Path, size: CopySize) -> None:
    """Moving noise is the worst case for a video file's size."""
    video_path = tmp_path / "noise.mp4"
    subprocess.run(
        [
            "ffmpeg", "-v", "error", "-f", "lavfi", "-i", "nullsrc=s=144x256:d=60:r=10",
            "-f", "lavfi", "-i", "sine=d=60", "-vf", "noise=alls=100:allf=t+u",
            "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-y", str(video_path),
        ],
        check=True,
    )  # fmt: skip
    copy_path = make_instagram_copy(video_path, tmp_path, size)
    assert copy_path is not None
    assert copy_path.stat().st_size <= size.most_bytes
