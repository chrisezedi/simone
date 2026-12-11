"""The HyperFrames runner, with a small Python program standing in for npx hyperframes."""

import os
import sys
import time
from pathlib import Path

import pytest

from agents.video.hyperframes_render import HyperFramesRenderer, hyperframes_command
from agents.video.video_steps import VideoStepError, VideoStoppedError

# Each stand-in gets HyperFrames' arguments: render <dir> --quality looks --json -o <file>
MAKES_THE_VIDEO = """
import os, sys
assert os.environ["HYPERFRAMES_NO_TELEMETRY"] == "1"
assert sys.stdin.read() == ""
args = sys.argv[1:]
assert args[:2] == ["render", args[1]] and args[2:6] == ["--quality", "looks", "--json", "-o"]
open(args[6], "wb").write(b"mp4")
"""
FAILS_WITH_JSON = """
import sys
print('{"ok":false,"error":{"code":"runtime_error","message":"No composition found"}}')
sys.exit(1)
"""
EXITS_0_WITHOUT_A_FILE = "pass"
STARTS_A_CHILD_AND_HANGS = """
import subprocess, sys, time
child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
open(sys.argv[2] + "/child.pid", "w").write(str(child.pid))
time.sleep(60)
"""


def renderer(program: str, time_limit_seconds: float = 30) -> HyperFramesRenderer:
    return HyperFramesRenderer(
        [sys.executable, "-c", program], time_limit_seconds=time_limit_seconds
    )


def is_running(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def test_the_command_pins_the_version() -> None:
    assert hyperframes_command("0.9.58") == ["npx", "--yes", "hyperframes@0.9.58"]


def test_success_is_exit_0_with_the_file(tmp_path: Path) -> None:
    output = tmp_path / ".video.partial.mp4"
    renderer(MAKES_THE_VIDEO).render(tmp_path, output, lambda: False)
    assert output.read_bytes() == b"mp4"


def test_a_failure_shows_hyperframes_own_message(tmp_path: Path) -> None:
    with pytest.raises(VideoStepError) as caught:
        renderer(FAILS_WITH_JSON).render(tmp_path, tmp_path / "v.mp4", lambda: False)
    assert (caught.value.step, caught.value.reason) == (
        "rendering",
        "Couldn't render: No composition found",
    )


def test_exit_0_without_the_file_is_a_failure(tmp_path: Path) -> None:
    with pytest.raises(VideoStepError) as caught:
        renderer(EXITS_0_WITHOUT_A_FILE).render(tmp_path, tmp_path / "v.mp4", lambda: False)
    assert "without making the video" in caught.value.reason


def test_the_time_limit_kills_the_whole_process_group(tmp_path: Path) -> None:
    with pytest.raises(VideoStepError) as caught:
        renderer(STARTS_A_CHILD_AND_HANGS, time_limit_seconds=2).render(
            tmp_path, tmp_path / "v.mp4", lambda: False
        )
    assert caught.value.reason == "Couldn't render: it took longer than 2 s"
    child_pid = int((tmp_path / "child.pid").read_text())
    deadline = time.monotonic() + 5
    while is_running(child_pid) and time.monotonic() < deadline:
        time.sleep(0.1)
    assert not is_running(child_pid)


def test_a_stop_request_kills_it_too(tmp_path: Path) -> None:
    started = time.monotonic()
    with pytest.raises(VideoStoppedError):
        renderer(STARTS_A_CHILD_AND_HANGS).render(
            tmp_path, tmp_path / "v.mp4", lambda: time.monotonic() - started > 1
        )
    child_pid = int((tmp_path / "child.pid").read_text())
    deadline = time.monotonic() + 5
    while is_running(child_pid) and time.monotonic() < deadline:
        time.sleep(0.1)
    assert not is_running(child_pid)
