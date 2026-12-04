"""Step 4's own checks: a broken picture is named before rendering, and a rendered video of the
wrong length is thrown away, never saved."""

from collections.abc import Callable
from pathlib import Path

import pytest

from simone.video.frame_timing import FrameTime, FrameTimings
from simone.video.rendering import render_the_video, saved_render_is_valid
from simone.video.video_steps import VideoStepError
from simone.video.video_working_folder import VideoWorkingFolder
from tests.video.test_make_video_job import fake_probe
from tests.video.test_render_page import picture

TIMINGS = FrameTimings(
    frames=[FrameTime(start=0.0, duration=2.0), FrameTime(start=2.0, duration=2.0)],
    total_seconds=4.0,
)


class WritesAVideo:
    def __init__(self, seconds: float) -> None:
        self.seconds = seconds
        self.renders = 0

    def render(self, project_dir: Path, output_path: Path, should_stop: Callable[[], bool]) -> None:
        self.renders += 1
        output_path.write_bytes(f"VIDEO:{self.seconds}".encode())


@pytest.fixture
def folder(tmp_path: Path) -> VideoWorkingFolder:
    folder = VideoWorkingFolder(tmp_path)
    folder.pictures_dir.mkdir()
    for number in (1, 2):
        folder.picture_path(number, "jpg").write_bytes(b"GOOD picture")
    folder.voice_path.write_bytes(b"AUDIO:3.5")
    return folder


def render(folder: VideoWorkingFolder, renderer: WritesAVideo) -> float:
    return render_the_video(
        [picture(1), picture(2)],
        TIMINGS,
        folder,
        renderer=renderer,
        probe=fake_probe,
        should_stop=lambda: False,
        clock=iter([10.0, 52.5]).__next__,
    )


def test_a_good_render_is_saved_with_its_render_time(folder: VideoWorkingFolder) -> None:
    assert render(folder, WritesAVideo(4.3)) == 42.5
    assert saved_render_is_valid(folder, TIMINGS, fake_probe)
    assert folder.read_job_record().render_seconds == 42.5


def test_a_broken_picture_is_named_and_nothing_is_rendered(folder: VideoWorkingFolder) -> None:
    folder.picture_path(2, "jpg").write_bytes(b"broken")
    renderer = WritesAVideo(4.0)
    with pytest.raises(VideoStepError) as caught:
        render(folder, renderer)
    assert caught.value.reason == "Couldn't render: frame 2's picture couldn't be read"
    assert caught.value.file == folder.picture_path(2, "jpg")
    assert renderer.renders == 0


def test_a_video_of_the_wrong_length_is_thrown_away(folder: VideoWorkingFolder) -> None:
    with pytest.raises(VideoStepError) as caught:
        render(folder, WritesAVideo(30.0))
    assert caught.value.reason == "Couldn't render: the video was 30.0 s long, expected 4.0 s"
    assert not folder.rendered_video_path.exists()
    assert [p.name for p in folder.render_dir.iterdir() if p.suffix == ".mp4"] == []
