"""The checks every saved file must pass before a step counts it as saved (ADR 0035)."""

import shutil
import subprocess
from pathlib import Path

import pytest

from simone.video.media_checks import (
    ProbedMedia,
    ProbedStream,
    parse_ffprobe_output,
    picture_problem,
    probe_media,
    video_problem,
    voice_problem,
)


def picture(codec: str = "mjpeg", width: int = 1024, height: int = 768) -> ProbedMedia:
    return ProbedMedia(
        format_name="image2",
        duration_seconds=None,
        streams=[ProbedStream(codec_type="video", codec_name=codec, width=width, height=height)],
    )


def video(seconds: float | None) -> ProbedMedia:
    return ProbedMedia(
        format_name="mov,mp4,m4a,3gp,3g2,mj2",
        duration_seconds=seconds,
        streams=[
            ProbedStream(codec_type="video", codec_name="h264", width=1080, height=1920),
            ProbedStream(codec_type="audio", codec_name="aac", width=None, height=None),
        ],
    )


class TestPictures:
    @pytest.mark.parametrize("codec", ["mjpeg", "png", "webp"])
    def test_a_big_enough_jpeg_png_or_webp_passes(self, codec: str) -> None:
        assert picture_problem(picture(codec)) is None

    def test_a_file_that_wont_open_fails(self) -> None:
        assert picture_problem(None) == "couldn't be read"

    def test_a_picture_under_600_px_on_its_shorter_side_fails(self) -> None:
        assert picture_problem(picture(width=1024, height=599)) == (
            "is too small (599 px on its shorter side; at least 600 needed)"
        )

    def test_another_kind_of_picture_fails(self) -> None:
        assert picture_problem(picture("tiff")) == "isn't a JPEG, PNG or WebP picture"

    def test_a_picture_ffprobe_sees_as_0_by_0_wont_open(self) -> None:
        assert picture_problem(picture(width=0, height=0)) == "couldn't be read"

    def test_a_file_with_no_picture_fails(self) -> None:
        empty = ProbedMedia(format_name="mp3", duration_seconds=3.0, streams=[])
        assert picture_problem(empty) == "isn't a JPEG, PNG or WebP picture"


class TestVoice:
    def test_a_plausible_length_passes(self) -> None:
        assert voice_problem(52.0, character_count=870) is None  # about 17 characters a second

    def test_a_voice_that_wont_open_fails(self) -> None:
        assert voice_problem(None, character_count=870) == "the audio couldn't be read"

    def test_far_too_short_fails_and_says_what_was_expected(self) -> None:
        assert voice_problem(3.0, character_count=870) == (
            "the audio was 3 s long, expected about 54 s"
        )

    def test_far_too_long_fails(self) -> None:
        assert voice_problem(200.0, character_count=870) == (
            "the audio was 200 s long, expected about 54 s"
        )


class TestRenderedVideo:
    def test_a_video_within_a_second_of_the_frames_passes(self) -> None:
        assert video_problem(video(52.6), expected_seconds=52.0) is None

    def test_a_video_that_wont_open_fails(self) -> None:
        assert video_problem(None, expected_seconds=52.0) == "the video file couldn't be read"

    def test_a_video_of_the_wrong_length_fails(self) -> None:
        assert video_problem(video(30.0), expected_seconds=52.0) == (
            "the video was 30.0 s long, expected 52.0 s"
        )

    def test_a_video_with_no_picture_fails(self) -> None:
        sound_only = ProbedMedia(format_name="mp4", duration_seconds=52.0, streams=[])
        assert video_problem(sound_only, expected_seconds=52.0) == "the video has no picture"


def test_ffprobe_output_is_read() -> None:
    output = (
        '{"streams": [{"codec_type": "video", "codec_name": "mjpeg", "width": 768, '
        '"height": 1376}], "format": {"format_name": "image2", "duration": "0.040000"}}'
    )
    probed = parse_ffprobe_output(output)
    assert probed == ProbedMedia(
        format_name="image2",
        duration_seconds=0.04,
        streams=[ProbedStream(codec_type="video", codec_name="mjpeg", width=768, height=1376)],
    )


def test_unreadable_ffprobe_output_means_the_file_wont_open() -> None:
    assert parse_ffprobe_output("not json") is None


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="needs ffmpeg")
def test_probe_media_reads_a_real_picture_and_refuses_a_broken_one(tmp_path: Path) -> None:
    real = tmp_path / "real.png"
    subprocess.run(
        ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=c=red:s=640x960", "-frames:v", "1",
         str(real)],
        check=True,
    )  # fmt: skip
    probed = probe_media(real)
    assert probed is not None
    assert picture_problem(probed) is None

    broken = tmp_path / "broken.jpg"
    broken.write_bytes(b"not a picture")
    assert picture_problem(probe_media(broken)) == "couldn't be read"
    assert probe_media(tmp_path / "missing.jpg") is None


def fake_probe(path: Path) -> ProbedMedia | None:
    """Fake files say what they are: GOOD (a picture), AUDIO:<s> or VIDEO:<s>. Used by the
    video job's tests in place of FFprobe."""
    data = path.read_bytes() if path.is_file() else b""
    if data.startswith(b"GOOD"):
        stream = ProbedStream(codec_type="video", codec_name="mjpeg", width=1000, height=1000)
        return ProbedMedia(format_name="jpeg_pipe", duration_seconds=None, streams=[stream])
    kind, _, seconds = data.decode(errors="replace").partition(":")
    if kind == "AUDIO":
        stream = ProbedStream(codec_type="audio", codec_name="mp3")
        return ProbedMedia(format_name="mp3", duration_seconds=float(seconds), streams=[stream])
    if kind == "VIDEO":
        stream = ProbedStream(codec_type="video", codec_name="h264", width=1080, height=1920)
        return ProbedMedia(format_name="mp4", duration_seconds=float(seconds), streams=[stream])
    return None
