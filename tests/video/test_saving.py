"""Step 5, saving: the MP4 and credits.txt in the day's folder, reusing it on a retry."""

from datetime import date
from pathlib import Path

from simone.video.frame_pictures import FramePicture
from simone.video.saving import save_the_video
from simone.video.video_working_folder import VideoWorkingFolder

AI_FRAME = FramePicture(
    frame_number=1,
    file_name="frame-01.jpg",
    kind="ai",
    focal_x=0.5,
    focal_y=0.5,
    credit=None,
    ai_model="google/gemini-nano-banana-2.1",
    search_phrases=[],
)


def working_folder(tmp_path: Path) -> VideoWorkingFolder:
    folder = VideoWorkingFolder(tmp_path / "work")
    folder.render_dir.mkdir(parents=True)
    folder.rendered_video_path.write_bytes(b"mp4 bytes")
    return folder


def test_the_video_and_its_credits_are_saved_in_the_days_folder(tmp_path: Path) -> None:
    remembered: list[Path] = []
    saved = save_the_video(
        topic="Why cats?",
        pictures=[AI_FRAME],
        folder=working_folder(tmp_path),
        videos_dir=tmp_path / "Simone Videos",
        folder_from_an_earlier_try=None,
        remember_folder=remembered.append,
        voice_name="Qwen Audio 3.1 TTS Plus",
        music_credit='"Windswept" Kevin MacLeod (incompetech.com) Licensed under ...',
        today=date(2026, 12, 3),
    )
    expected_folder = tmp_path / "Simone Videos" / "2026-12-03 Why cats"
    assert saved.folder == expected_folder
    assert remembered == [expected_folder]
    assert saved.video_path == expected_folder / "Why cats.mp4"
    assert saved.video_path.read_bytes() == b"mp4 bytes"
    assert saved.file_bytes == 9
    assert sorted(p.name for p in expected_folder.iterdir()) == ["Why cats.mp4", "credits.txt"]
    credits = (expected_folder / "credits.txt").read_text()
    assert "AI-generated image" in credits
    assert 'Music: "Windswept" Kevin MacLeod' in credits


def test_a_retry_reuses_the_folder_it_made(tmp_path: Path) -> None:
    earlier = tmp_path / "Simone Videos" / "2026-12-03 Why cats"
    earlier.mkdir(parents=True)
    (earlier / "credits.txt").write_text("from the first try")
    remembered: list[Path] = []
    saved = save_the_video(
        topic="Why cats?",
        pictures=[AI_FRAME],
        folder=working_folder(tmp_path),
        videos_dir=tmp_path / "Simone Videos",
        folder_from_an_earlier_try=earlier,
        remember_folder=remembered.append,
        voice_name="Qwen",
        today=date(2026, 12, 4),
    )
    assert saved.folder == earlier  # no " (2)" folder, even on another day
    assert remembered == []
    assert [p.name for p in (tmp_path / "Simone Videos").iterdir()] == ["2026-12-03 Why cats"]
