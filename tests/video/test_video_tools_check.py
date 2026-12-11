"""The video tools check, with every program faked."""

from collections.abc import Sequence
from pathlib import Path

from agents.video.video_tools_check import (
    CommandResult,
    check_video_tools,
    doctor_chrome_check,
    node_major_version,
)
from tests.video.test_music import LIBRARY, write_library

DOCTOR_OK = (
    '{"ok": false, "checks": [{"name": "Node.js", "ok": true}, '
    '{"name": "whisper-cpp", "ok": false, "hint": "brew install whisper-cpp"}, '
    '{"name": "Chrome", "ok": true, "detail": "cache: chrome-headless-shell"}]}'
)


class FakeRun:
    def __init__(self, outputs: dict[str, CommandResult | None]) -> None:
        self.outputs = outputs
        self.commands: list[list[str]] = []

    def __call__(self, arguments: Sequence[str], time_limit_seconds: float) -> CommandResult | None:
        self.commands.append(list(arguments))
        return self.outputs.get(arguments[0] if arguments[0] != "npx" else "doctor")


ALL_GOOD = {
    "node": CommandResult(0, "v24.14.0\n"),
    "ffmpeg": CommandResult(0, "ffmpeg version 9.0.2\n..."),
    "ffprobe": CommandResult(0, "ffprobe version 9.0.2\n..."),
    "doctor": CommandResult(1, DOCTOR_OK),  # doctor's overall ok is false: that's fine
}


def test_everything_installed_passes(tmp_path: Path) -> None:
    run = FakeRun(dict(ALL_GOOD))
    checks = check_video_tools(
        videos_dir=tmp_path / "videos",
        video_work_dir=tmp_path / "work",
        hyperframes_version="0.9.58",
        run=run,
        find_program=lambda name: f"/usr/bin/{name}",
    )
    assert [(c.tool, c.ok) for c in checks] == [
        ("Node", True),
        ("npx", True),
        ("FFmpeg", True),
        ("FFprobe", True),
        ("HyperFrames' Chrome", True),
        ("Videos folder", True),
        ("Working folder", True),
    ]
    assert ["npx", "--yes", "hyperframes@0.9.58", "doctor", "--json"] in run.commands
    assert (tmp_path / "videos").is_dir()
    assert list((tmp_path / "videos").iterdir()) == []  # the write check cleans up


def test_old_node_and_missing_ffmpeg_say_how_to_fix_them(tmp_path: Path) -> None:
    run = FakeRun({**ALL_GOOD, "node": CommandResult(0, "v20.1.0"), "ffmpeg": None})
    checks = {
        c.tool: c
        for c in check_video_tools(
            videos_dir=tmp_path,
            video_work_dir=tmp_path,
            hyperframes_version="0.9.58",
            run=run,
            find_program=lambda name: None,
        )
    }
    assert not checks["Node"].ok
    assert "too old" in checks["Node"].detail
    assert not checks["npx"].ok
    assert (checks["FFmpeg"].ok, checks["FFmpeg"].install_hint) == (False, "brew install ffmpeg")
    chrome = checks["HyperFrames' Chrome"]
    assert not chrome.ok
    assert chrome.install_hint == "npx --yes hyperframes@0.9.58 browser ensure"


def test_a_folder_that_cant_be_written_to_fails(tmp_path: Path) -> None:
    blocked = tmp_path / "blocked"
    blocked.write_text("a file, not a folder")
    checks = check_video_tools(
        videos_dir=blocked,
        video_work_dir=tmp_path,
        hyperframes_version="0.9.58",
        run=FakeRun(dict(ALL_GOOD)),
        find_program=lambda name: name,
    )
    videos = next(c for c in checks if c.tool == "Videos folder")
    assert not videos.ok
    assert "SIMONE_VIDEOS_DIR" in videos.install_hint


def test_reading_node_versions_and_doctors_chrome() -> None:
    assert node_major_version("v22.19.0\n") == 22
    assert node_major_version("nonsense") is None
    assert doctor_chrome_check(DOCTOR_OK) == (True, "cache: chrome-headless-shell")
    assert doctor_chrome_check('{"checks": [{"name": "Chrome", "ok": false}]}') == (False, "")
    assert doctor_chrome_check("not json") is None


def test_the_music_library_is_optional_and_says_how_to_add_it(tmp_path: Path) -> None:
    checks = check_video_tools(
        videos_dir=tmp_path,
        video_work_dir=tmp_path,
        hyperframes_version="0.9.58",
        music_dir=tmp_path / "music",
        run=FakeRun(dict(ALL_GOOD)),
        find_program=lambda name: name,
    )
    music = checks[-1]
    assert (music.tool, music.ok, music.required) == ("Music library", False, False)
    assert "videos are made without music" in music.detail
    assert "tracks.json" in music.install_hint and "SIMONE_MUSIC_DIR" in music.install_hint
    assert all(check.required for check in checks[:-1])  # FFmpeg and the rest stay required


def test_a_music_library_with_tracks_passes(tmp_path: Path) -> None:
    write_library(tmp_path / "music", LIBRARY)
    checks = check_video_tools(
        videos_dir=tmp_path,
        video_work_dir=tmp_path,
        hyperframes_version="0.9.58",
        music_dir=tmp_path / "music",
        run=FakeRun(dict(ALL_GOOD)),
        find_program=lambda name: name,
    )
    assert (checks[-1].ok, checks[-1].detail) == (True, f"3 tracks in {tmp_path / 'music'}")
