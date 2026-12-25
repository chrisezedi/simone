"""The board's picture of a finished video: cut from the video's first picture card."""

import os
import subprocess
from pathlib import Path

from agents.video.cards.cover_picture import load_or_make_cover_picture
from agents.video.media_checks import probe_media


def make_video(path: Path, colour: str, seconds: int = 2) -> None:
    """A real 1080x1920 mp4 of one colour."""
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-f", "lavfi",
         "-i", f"color=c={colour}:s=1080x1920:d={seconds}:r=10", "-pix_fmt", "yuv420p", str(path)],
        check=True,
    )  # fmt: skip


def test_the_picture_is_a_card_shaped_jpeg_kept_beside_the_video(tmp_path: Path) -> None:
    video = tmp_path / "Tides.mp4"
    make_video(video, "blue")

    picture = load_or_make_cover_picture(video)

    kept = tmp_path / "Tides cover.jpg"
    assert picture is not None
    assert kept.read_bytes() == picture
    probed = probe_media(kept)
    assert probed is not None
    picture_stream = probed.first_stream("video")
    assert picture_stream is not None
    assert (picture_stream.width, picture_stream.height) == (640, 446)


def test_the_kept_picture_is_used_again(tmp_path: Path) -> None:
    video = tmp_path / "Tides.mp4"
    make_video(video, "blue")
    (tmp_path / "Tides cover.jpg").write_bytes(b"made earlier")

    assert load_or_make_cover_picture(video) == b"made earlier"


def test_a_picture_older_than_the_video_is_made_again(tmp_path: Path) -> None:
    video = tmp_path / "Tides.mp4"
    make_video(video, "blue")
    kept = tmp_path / "Tides cover.jpg"
    kept.write_bytes(b"of an earlier video")
    os.utime(kept, (1, 1))

    assert load_or_make_cover_picture(video) != b"of an earlier video"


def test_a_folder_that_cannot_be_written_to_still_gives_the_picture(tmp_path: Path) -> None:
    video = tmp_path / "Tides.mp4"
    make_video(video, "blue")
    tmp_path.chmod(0o500)
    try:
        assert load_or_make_cover_picture(video)
    finally:
        tmp_path.chmod(0o700)


def test_a_file_that_is_not_a_video_has_no_picture(tmp_path: Path) -> None:
    video = tmp_path / "Tides.mp4"
    video.write_bytes(b"mp4")

    assert load_or_make_cover_picture(video) is None
    assert not (tmp_path / "Tides cover.jpg").exists()
