"""The HyperFrames page: full-screen moving pictures, the audio, and word-by-word captions."""

import re
from pathlib import Path

from simone.video.captions import CaptionGroup, CaptionWord
from simone.video.frame_pictures import FramePicture
from simone.video.frame_timing import FrameTime, FrameTimings
from simone.video.picture_motion import motion_for_frame
from simone.video.render_page import build_render_page, prepare_render_project
from simone.video.video_working_folder import VideoWorkingFolder
from simone.video.word_timing import TimedScriptWord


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


def test_odd_frames_push_in_and_even_frames_drift() -> None:
    page = build_render_page([picture(1, 0.25, 0.75), picture(2)], TIMINGS)
    assert (
        'tl.fromTo("#f1-img", {scale: 1.0, x: 0.0}, {scale: 1.08, x: 0.0, duration: 2.5, '
        'ease: "sine.inOut", transformOrigin: "25.0% 75.0%"}, 0.0);'
    ) in page
    drift = motion_for_frame(picture(2), 3.0)
    assert (
        f'tl.fromTo("#f2-img", {{scale: 1.06, x: {drift.x_from_px}}}, '
        f"{{scale: 1.06, x: {drift.x_to_px}, duration: 3.0"
    ) in page


def test_without_captions_there_is_no_text_on_screen() -> None:
    page = build_render_page([picture(1), picture(2)], TIMINGS)
    body = page.split("<body>", 1)[1].split("<script>", 1)[0]
    assert re.sub(r"<[^>]+>", "", body).strip() == ""


def caption_group() -> CaptionGroup:
    spoken = [
        TimedScriptWord(frame_number=1, text=t, start=s, end=s + 0.3, heard="exactly")
        for t, s in (("In", 0.2), ("2023,", 0.5))
    ]
    return CaptionGroup(
        frame_number=1,
        words=[
            CaptionWord(text="In", show_at=0.32, highlight_until=0.62, emphasis=False),
            CaptionWord(text="2023,", show_at=0.62, highlight_until=1.1, emphasis=True),
        ],
        spoken_words=spoken,
        show_at=0.32,
        hide_at=1.1,
        placement="low",
        font_px=80,
    )


def test_a_caption_group_is_a_timed_clip_whose_words_appear_only_as_spoken() -> None:
    page = build_render_page([picture(1), picture(2)], TIMINGS, captions=[caption_group()])
    assert (
        '<div id="c1" class="clip caption-group caption-low" data-start="0.32" '
        'data-duration="0.78" data-track-index="3" style="font-size: 80px">'
    ) in page
    assert '<span id="c1-w1" class="caption-word">In</span>' in page
    assert '<span id="c1-w2" class="caption-word caption-emphasis">2023,</span>' in page
    assert ".caption-word { display: inline-block; opacity: 0;" in page  # hidden until spoken
    assert 'tl.set("#c1-w1", {opacity: 1}, 0.32);' in page
    assert 'tl.set("#c1-w2", {opacity: 1}, 0.62);' in page
    # the spoken word is highlighted, then settles when the next word shows
    assert 'tl.to("#c1-w1", {scale: 1.08, duration: 0.08, ease: "power2.out"}, 0.32);' in page
    assert "margin: 0 0.1em" in page  # a highlighted word never covers the space beside it
    assert 'tl.to("#c1-w1", {scale: 1.0, duration: 0.12, ease: "power2.out"}, 0.62);' in page
    assert "font-weight: 900" in page and "Inter" in page


def test_caption_text_is_escaped() -> None:
    group = caption_group()
    group.words[0] = group.words[0].model_copy(update={"text": "<b>&"})
    page = build_render_page([picture(1), picture(2)], TIMINGS, captions=[group])
    assert "&lt;b&gt;&amp;" in page


def test_the_project_holds_the_page_pictures_and_the_mixed_audio(tmp_path: Path) -> None:
    folder = VideoWorkingFolder(tmp_path)
    folder.pictures_dir.mkdir()
    for number in (1, 2):
        (folder.pictures_dir / f"frame-{number:02d}.jpg").write_bytes(b"jpg")
    folder.mixed_audio_path.write_bytes(b"wav")

    project = prepare_render_project(
        folder, [picture(1), picture(2)], TIMINGS, audio_path=folder.mixed_audio_path
    )

    assert "mixed-audio.wav" in {p.name for p in (project / "assets").iterdir()}
    assert 'src="assets/mixed-audio.wav"' in (project / "index.html").read_text()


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
