"""The HyperFrames page: full-screen pictures at their focal points, the voice, no text."""

import re
from pathlib import Path

from simone.video.frame_pictures import FramePicture
from simone.video.frame_timing import FrameTime, FrameTimings
from simone.video.render_page import build_render_page, prepare_render_project
from simone.video.video_working_folder import VideoWorkingFolder


def picture(number: int, focal_x: float = 0.5, focal_y: float = 0.5) -> FramePicture:
    return FramePicture(
        frame_number=number,
        file_name=f"frame-{number:02d}.jpg",
        kind="photo",
        focal_x=focal_x,
        focal_y=focal_y,
        credit=None,
        ai_model=None,
        search_phrases=[],
    )


TIMINGS = FrameTimings(
    frames=[FrameTime(start=0.0, duration=2.5), FrameTime(start=2.5, duration=3.0)],
    total_seconds=5.5,
)


def test_each_frame_is_a_timed_clip_cropped_at_its_focal_point() -> None:
    page = build_render_page([picture(1, 0.25, 0.75), picture(2)], TIMINGS)
    assert 'data-composition-id="main"' in page
    assert 'data-duration="5.5"' in page
    assert (
        '<div id="f1" class="clip picture" data-start="0.0" data-duration="2.5" '
        'data-track-index="1">'
    ) in page
    assert 'src="assets/frame-01.jpg"' in page
    assert "object-position: 25.0% 75.0%; transform-origin: 25.0% 75.0%" in page
    assert 'data-start="2.5" data-duration="3.0"' in page
    assert '<audio id="voice" class="clip" data-start="0"' in page
    assert 'window.__timelines["main"] = tl;' in page
    assert "object-fit: cover" in page


def test_every_frame_zooms_slowly() -> None:
    page = build_render_page([picture(1), picture(2)], TIMINGS)
    assert 'tl.fromTo("#f1-img", {scale: 1.0}, {scale: 1.08, duration: 2.5' in page
    assert 'tl.fromTo("#f2-img", {scale: 1.08}, {scale: 1.0, duration: 3.0' in page


def test_there_is_no_text_on_screen() -> None:
    page = build_render_page([picture(1), picture(2)], TIMINGS)
    body = page.split("<body>", 1)[1].split("<script>", 1)[0]
    assert re.sub(r"<[^>]+>", "", body).strip() == ""


def test_the_project_holds_the_page_pictures_and_voice(tmp_path: Path) -> None:
    folder = VideoWorkingFolder(tmp_path)
    folder.pictures_dir.mkdir()
    for number in (1, 2):
        (folder.pictures_dir / f"frame-{number:02d}.jpg").write_bytes(b"jpg")
    folder.voice_path.write_bytes(b"mp3")

    project = prepare_render_project(folder, [picture(1), picture(2)], TIMINGS)

    assert sorted(p.name for p in (project / "assets").iterdir()) == [
        "frame-01.jpg",
        "frame-02.jpg",
        "voice.mp3",
    ]
    assert (project / "index.html").read_text().startswith("<!doctype html>")
