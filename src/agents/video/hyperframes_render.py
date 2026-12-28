"""Runs HyperFrames to render the page to an MP4, as a separate program.

    npx --yes hyperframes@<version> render <project> --quality looks --json -o <file>

- It is fetched by npx at the pinned version (cached after the first run), never installed.
- ``HYPERFRAMES_NO_TELEMETRY=1`` turns its telemetry off, and it is never given Simone's keys
  (``video_program_environment``); stdin is empty.
- It runs in its own process group (``start_new_session=True``), so stopping it kills npx,
  node and every Chrome worker together. The group is killed on every way out: the time limit,
  a stop request, Ctrl+C, or any error, so no Chrome is left running. (Its own process group
  also means Ctrl+C in the terminal doesn't reach it directly.)
- Success is exit 0 with the file present. Any other exit is "Couldn't render", with
  HyperFrames' own JSON error message when it printed one.
"""

import contextlib
import logging
import os
import signal
import subprocess
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Protocol

from pydantic import BaseModel, ValidationError

from agents.video.video_program_environment import environment_for_video_programs
from agents.video.video_steps import VideoStepError, VideoStoppedError

logger = logging.getLogger(__name__)

POLL_SECONDS = 0.5
SECONDS_TO_STOP_POLITELY = 5.0
MESSAGE_LIMIT = 200
OUTPUT_FILE_NAME = "render-output.json"  # what HyperFrames printed (its JSON error, if any)
LOG_FILE_NAME = "render.log"  # what it wrote to stderr


class VideoRenderer(Protocol):
    """Renders a HyperFrames project (``HyperFramesRenderer``); tests pass a fake."""

    def render(
        self, project_dir: Path, output_path: Path, should_stop: Callable[[], bool]
    ) -> None: ...


class _Lenient(BaseModel):
    model_config = {"extra": "ignore"}


class _RenderError(_Lenient):
    code: str | None = None
    message: str | None = None


class _RenderOutput(_Lenient):
    ok: bool | None = None
    error: _RenderError | None = None


def hyperframes_command(version: str) -> list[str]:
    return ["npx", "--yes", f"hyperframes@{version}"]


def _error_message(printed: str) -> str | None:
    """HyperFrames' JSON error message, from what it printed, if there is one."""
    for line in reversed(printed.strip().splitlines()):
        try:
            output = _RenderOutput.model_validate_json(line)
        except ValidationError:
            continue
        if output.error is not None and output.error.message:
            return output.error.message[:MESSAGE_LIMIT]
    return None


def stop_process_group(process: "subprocess.Popen[bytes]") -> None:
    """Stop the program and everything it started: politely, then by force."""
    for stop_signal, wait_seconds in (
        (signal.SIGTERM, SECONDS_TO_STOP_POLITELY),
        (signal.SIGKILL, SECONDS_TO_STOP_POLITELY),
    ):
        try:
            os.killpg(process.pid, stop_signal)
        except (ProcessLookupError, PermissionError):
            return  # the whole group has already gone
        try:
            process.wait(timeout=wait_seconds)
        except subprocess.TimeoutExpired:
            continue
        if stop_signal == signal.SIGTERM:
            # The leader ended; make sure no Chrome worker outlived it.
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.killpg(process.pid, signal.SIGKILL)
        return


class HyperFramesRenderer:
    """Renders one HyperFrames project. ``command`` is the program and its first arguments
    (``hyperframes_command(version)``); tests pass a stand-in."""

    def __init__(
        self,
        command: Sequence[str],
        *,
        time_limit_seconds: float,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._command = list(command)
        self._time_limit_seconds = time_limit_seconds
        self._clock = clock

    def render(self, project_dir: Path, output_path: Path, should_stop: Callable[[], bool]) -> None:
        """Render ``project_dir`` to ``output_path``. Raises ``VideoStepError`` when it fails
        or runs out of time, and ``VideoStoppedError`` when asked to stop."""
        arguments = [
            *self._command,
            "render",
            str(project_dir),
            "--quality",
            "looks",
            "--json",
            "-o",
            str(output_path),
        ]
        environment = environment_for_video_programs(os.environ)
        printed_path = project_dir / OUTPUT_FILE_NAME
        with printed_path.open("wb") as printed, (project_dir / LOG_FILE_NAME).open("wb") as log:
            try:
                process = subprocess.Popen(
                    arguments,
                    stdin=subprocess.DEVNULL,
                    stdout=printed,
                    stderr=log,
                    env=environment,
                    cwd=project_dir,
                    start_new_session=True,
                )
            except OSError as error:
                logger.error("couldn't start HyperFrames: %s", error)
                raise VideoStepError(
                    "rendering",
                    "Couldn't render: HyperFrames couldn't be started (is npx installed?)",
                ) from None
            try:
                exit_code = self._wait(process, should_stop)
            finally:
                stop_process_group(process)  # every way out, so no Chrome is left running
        if exit_code != 0:
            message = _error_message(printed_path.read_text(errors="replace"))
            logger.error("HyperFrames exited %s: %s", exit_code, message)
            reason = f"Couldn't render: {message}" if message else "Couldn't render"
            raise VideoStepError("rendering", reason, output_path)
        if not output_path.is_file():
            raise VideoStepError(
                "rendering", "Couldn't render: HyperFrames finished without making the video"
            )

    def _wait(self, process: "subprocess.Popen[bytes]", should_stop: Callable[[], bool]) -> int:
        deadline = self._clock() + self._time_limit_seconds
        while True:
            try:
                return process.wait(timeout=POLL_SECONDS)
            except subprocess.TimeoutExpired:
                pass
            if should_stop():
                raise VideoStoppedError
            if self._clock() > deadline:
                minutes = self._time_limit_seconds / 60
                limit = (
                    f"{minutes:g} minutes" if minutes >= 1 else f"{self._time_limit_seconds:g} s"
                )
                raise VideoStepError("rendering", f"Couldn't render: it took longer than {limit}")
