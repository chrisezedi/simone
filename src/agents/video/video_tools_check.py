"""Checks the programs and folders a video needs, before any paid step runs.

- Node 22 or newer, and ``npx`` (HyperFrames runs through it);
- FFmpeg and FFprobe;
- HyperFrames' own Chrome: read from the "Chrome" check of ``hyperframes doctor --json``, not
  its overall ``ok``, which fails on optional tools Simone doesn't use;
- that ``videos_dir`` and ``video_work_dir`` can be written to (macOS may block a folder like
  ``~/Downloads`` for a program without access, which would otherwise only show at Saving);
- the music library (optional): when it is missing the check fails but isn't ``required``, so
  videos are still made, without music, and the hint says how to add it.

Each check says plainly how to fix it. The ``make_video`` command runs these first; the server
will run them at startup for the board's banner.
"""

import os
import re
import shutil
import subprocess
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

from pydantic import BaseModel, ValidationError

from agents.video.music import TRACKS_FILE_NAME, load_music_library
from agents.video.video_program_environment import environment_for_video_programs
from core.config import HYPERFRAMES_VERSION, Settings

MIN_NODE_MAJOR_VERSION = 22
DOCTOR_TIME_LIMIT_SECONDS = 180
VERSION_TIME_LIMIT_SECONDS = 30


@dataclass(frozen=True)
class VideoToolCheck:
    tool: str
    ok: bool
    detail: str
    install_hint: str
    required: bool = True  # False: a video can be made without it (the music library)


@dataclass(frozen=True)
class CommandResult:
    exit_code: int
    output: str


def run_command(arguments: Sequence[str], time_limit_seconds: float) -> CommandResult | None:
    """Run a program and return what it printed; ``None`` when it can't be run at all."""
    try:
        finished = subprocess.run(
            list(arguments),
            capture_output=True,
            text=True,
            stdin=subprocess.DEVNULL,
            timeout=time_limit_seconds,
            env=environment_for_video_programs(os.environ),
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    return CommandResult(finished.returncode, finished.stdout)


def node_major_version(version_output: str) -> int | None:
    """22 from "v22.19.0"."""
    found = re.match(r"\s*v?(\d+)\.", version_output)
    return int(found.group(1)) if found else None


class _Lenient(BaseModel):
    model_config = {"extra": "ignore"}


class _DoctorCheck(_Lenient):
    name: str = ""
    ok: bool = False
    detail: str | None = None
    hint: str | None = None


class _DoctorReport(_Lenient):
    checks: list[_DoctorCheck] = []


def doctor_chrome_check(doctor_output: str) -> tuple[bool, str] | None:
    """Whether ``hyperframes doctor --json`` found its Chrome, and its detail; ``None`` when its
    output can't be read."""
    try:
        report = _DoctorReport.model_validate_json(doctor_output)
    except ValidationError:
        return None
    for check in report.checks:
        if check.name == "Chrome":
            return check.ok, check.detail or check.hint or ""
    return None


def folder_problem(folder: Path) -> str | None:
    """Why ``folder`` can't be written to, or ``None`` when a file can be made there."""
    probe_file = folder / f".simone-write-check-{uuid.uuid4().hex}"
    try:
        folder.mkdir(parents=True, exist_ok=True)
        probe_file.write_bytes(b"ok")
        probe_file.unlink()
    except OSError as error:
        return error.strerror or type(error).__name__
    return None


def check_video_tools(
    *,
    videos_dir: Path,
    video_work_dir: Path,
    hyperframes_version: str,
    music_dir: Path | None = None,
    run: Callable[[Sequence[str], float], CommandResult | None] = run_command,
    find_program: Callable[[str], str | None] = shutil.which,
) -> list[VideoToolCheck]:
    """Every check, in order; a video can be made only when every ``required`` one is ``ok``.
    The music library is checked when ``music_dir`` is given."""
    checks = [_check_node(run), _check_npx(find_program)]
    checks.append(_check_program("FFmpeg", ["ffmpeg", "-version"], "brew install ffmpeg", run))
    checks.append(
        _check_program(
            "FFprobe", ["ffprobe", "-version"], "brew install ffmpeg (FFprobe comes with it)", run
        )
    )
    if checks[0].ok and checks[1].ok:
        checks.append(_check_hyperframes_chrome(hyperframes_version, run))
    else:
        checks.append(
            VideoToolCheck(
                "HyperFrames' Chrome",
                False,
                "not checked: it needs Node and npx first",
                f"npx --yes hyperframes@{hyperframes_version} browser ensure",
            )
        )
    checks.append(
        _check_folder(
            "Videos folder",
            videos_dir,
            "Give your terminal access to it (System Settings > Privacy & Security > Files and "
            "Folders), or set SIMONE_VIDEOS_DIR to another folder",
        )
    )
    checks.append(
        _check_folder(
            "Working folder",
            video_work_dir,
            "Set SIMONE_VIDEO_WORK_DIR to a folder you can write to",
        )
    )
    if music_dir is not None:
        checks.append(_check_music_library(music_dir))
    return checks


def _check_music_library(music_dir: Path) -> VideoToolCheck:
    hint = (
        f"Put calm Incompetech tracks (CC BY 4.0) and a {TRACKS_FILE_NAME} listing them in "
        f"{music_dir}, or set SIMONE_MUSIC_DIR to the folder that has them"
    )
    tracks = load_music_library(music_dir)
    if tracks is None:
        detail = f"none at {music_dir} (optional: videos are made without music)"
        return VideoToolCheck("Music library", False, detail, hint, required=False)
    return VideoToolCheck(
        "Music library", True, f"{len(tracks)} tracks in {music_dir}", hint, required=False
    )


NODE_HINT = "brew install node (or: nvm install 22)"


def _check_node(run: Callable[[Sequence[str], float], CommandResult | None]) -> VideoToolCheck:
    result = run(["node", "--version"], VERSION_TIME_LIMIT_SECONDS)
    if result is None or result.exit_code != 0:
        return VideoToolCheck("Node", False, "not installed", NODE_HINT)
    major = node_major_version(result.output)
    version = result.output.strip()
    if major is None or major < MIN_NODE_MAJOR_VERSION:
        detail = f"{version} is too old; {MIN_NODE_MAJOR_VERSION} or newer is needed"
        return VideoToolCheck("Node", False, detail, NODE_HINT)
    return VideoToolCheck("Node", True, version, NODE_HINT)


def _check_npx(find_program: Callable[[str], str | None]) -> VideoToolCheck:
    location = find_program("npx")
    if location is None:
        return VideoToolCheck("npx", False, "not on the PATH", f"{NODE_HINT}; npx comes with it")
    return VideoToolCheck("npx", True, location, NODE_HINT)


def _check_program(
    tool: str,
    arguments: list[str],
    hint: str,
    run: Callable[[Sequence[str], float], CommandResult | None],
) -> VideoToolCheck:
    result = run(arguments, VERSION_TIME_LIMIT_SECONDS)
    if result is None or result.exit_code != 0:
        return VideoToolCheck(tool, False, "not installed", hint)
    first_line = result.output.strip().splitlines()[0] if result.output.strip() else "installed"
    return VideoToolCheck(tool, True, first_line, hint)


def _check_hyperframes_chrome(
    version: str, run: Callable[[Sequence[str], float], CommandResult | None]
) -> VideoToolCheck:
    hint = f"npx --yes hyperframes@{version} browser ensure"
    result = run(
        ["npx", "--yes", f"hyperframes@{version}", "doctor", "--json"], DOCTOR_TIME_LIMIT_SECONDS
    )
    chrome = doctor_chrome_check(result.output) if result is not None else None
    if chrome is None:
        return VideoToolCheck(
            "HyperFrames' Chrome", False, "hyperframes doctor couldn't be run or read", hint
        )
    ok, detail = chrome
    return VideoToolCheck("HyperFrames' Chrome", ok, detail if ok else "not installed", hint)


def _check_folder(tool: str, folder: Path, hint: str) -> VideoToolCheck:
    problem = folder_problem(folder)
    if problem is not None:
        return VideoToolCheck(tool, False, f"{folder} can't be written to ({problem})", hint)
    return VideoToolCheck(tool, True, str(folder), hint)


def describe_tool_checks(checks: Sequence[VideoToolCheck]) -> list[str]:
    """One line per tool: a tick, a circle (optional and missing) or a cross, with the fix."""
    lines: list[str] = []
    for check in checks:
        if check.ok:
            lines.append(f"  ✓ {check.tool}: {check.detail}")
        elif not check.required:
            lines.append(f"  ○ {check.tool}: {check.detail}. To add: {check.install_hint}")
        else:
            lines.append(f"  ✗ {check.tool}: {check.detail}. To fix: {check.install_hint}")
    return lines


def check_tools_for(settings: Settings) -> list[VideoToolCheck]:
    """Node, npx, FFmpeg, FFprobe, HyperFrames' Chrome, music, and writable folders."""
    return check_video_tools(
        videos_dir=settings.videos_dir,
        video_work_dir=settings.video_work_dir,
        hyperframes_version=HYPERFRAMES_VERSION,
        music_dir=settings.music_dir,
    )
