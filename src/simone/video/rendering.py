"""Step 4, rendering: the HyperFrames page rendered to ``render/video.mp4``.

The page is rebuilt from the saved pictures, audio, timings and captions, every picture is
checked first (so a broken one is named), and the MP4 is written under a temporary name. It
counts as saved only once it opens, has a picture, and is within 1 s of the frames' total length.
"""

import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Protocol

from simone.video.captions import CaptionGroup
from simone.video.frame_pictures import FramePicture
from simone.video.frame_timing import FrameTimings
from simone.video.media_checks import ProbedMedia, picture_problem, video_problem
from simone.video.render_page import prepare_render_project
from simone.video.video_steps import VideoStepError
from simone.video.video_working_folder import (
    VideoWorkingFolder,
    move_into_place,
    partial_path_for,
)


class VideoRenderer(Protocol):
    """Renders a HyperFrames project (``HyperFramesRenderer``); tests pass a fake."""

    def render(
        self, project_dir: Path, output_path: Path, should_stop: Callable[[], bool]
    ) -> None: ...


def saved_render_is_valid(
    folder: VideoWorkingFolder,
    timings: FrameTimings,
    probe: Callable[[Path], ProbedMedia | None],
) -> bool:
    """Whether ``render/video.mp4`` is saved and is the length of the frames."""
    if not folder.rendered_video_path.is_file():
        return False
    problem = video_problem(
        probe(folder.rendered_video_path), expected_seconds=timings.total_seconds
    )
    return problem is None


def render_the_video(
    pictures: Sequence[FramePicture],
    timings: FrameTimings,
    folder: VideoWorkingFolder,
    *,
    renderer: VideoRenderer,
    probe: Callable[[Path], ProbedMedia | None],
    should_stop: Callable[[], bool],
    clock: Callable[[], float] = time.monotonic,
    captions: Sequence[CaptionGroup] = (),
    audio_path: Path | None = None,
) -> float:
    """Render and check the video; returns how long the render took, in seconds. The audio is
    ``audio_path`` (the mix), or the plain voice when it is ``None``."""
    for picture in pictures:
        picture_file = folder.pictures_dir / picture.file_name
        problem = picture_problem(probe(picture_file))
        if problem is not None:
            raise VideoStepError(
                "rendering",
                f"Couldn't render: frame {picture.frame_number}'s picture {problem}",
                picture_file,
            )
    project_dir = prepare_render_project(
        folder, pictures, timings, captions=captions, audio_path=audio_path
    )
    unchecked = partial_path_for(folder.rendered_video_path)
    unchecked.unlink(missing_ok=True)
    started = clock()
    try:
        renderer.render(project_dir, unchecked, should_stop)
        render_seconds = clock() - started
        problem = video_problem(probe(unchecked), expected_seconds=timings.total_seconds)
        if problem is not None:
            raise VideoStepError("rendering", f"Couldn't render: {problem}", unchecked)
        move_into_place(unchecked, folder.rendered_video_path)
    finally:
        unchecked.unlink(missing_ok=True)  # a half-made or rejected video is never reused
    folder.record_render_seconds(render_seconds)
    return render_seconds
