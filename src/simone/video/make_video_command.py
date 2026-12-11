"""Make a board brief's video from the terminal, through the running server.

    uv run make_video <brief id>

It asks the server for the video (``POST /briefs/{id}/video``, as the board's Make video and
Retry buttons do), then reads the brief every few seconds and prints each step as it changes,
until the video is ready or failed. The server makes it, one video at a time; stopping this
command (Ctrl+C) only stops watching.

The server's address is ``http://127.0.0.1:<SIMONE_PORT>`` (8000 unless set).

Exit codes: 0 the video was made; 1 it failed, or watching was stopped; 2 refused (no brief id,
the server isn't running, or the server said no, e.g. no ready script).
"""

import os
import sys
import time
from collections.abc import Callable, Mapping, Sequence

import httpx2
from pydantic import BaseModel, ValidationError

from simone.config import DEFAULT_PORT
from simone.video.cards.card_steps import CARD_STEP_LABELS, CARD_STEPS_IN_ORDER, card_step_number
from simone.video.video_steps import VideoStep

__all__ = ["EXIT_FAILED", "EXIT_MADE", "EXIT_REFUSED", "POLL_SECONDS", "main", "run"]

EXIT_MADE = 0
EXIT_FAILED = 1
EXIT_REFUSED = 2
POLL_SECONDS = 3.0
REQUEST_TIMEOUT_SECONDS = 30.0
START_THE_SERVER = "Start it first: uv run simone"


class _Step(BaseModel):
    number: int
    total: int
    label: str


class _Video(BaseModel):
    """The part of ``GET /briefs/{id}``'s video the command prints."""

    status: str
    step: _Step | None = None
    failed_step: VideoStep | None = None
    reason: str | None = None
    video_path: str | None = None


class _Brief(BaseModel):
    video: _Video | None = None


class _Error(BaseModel):
    error: str


def main(
    argv: Sequence[str] | None = None,
    *,
    http: httpx2.Client | None = None,
    print_line: Callable[[str], None] = lambda line: print(line, flush=True),
    sleep: Callable[[float], None] = time.sleep,
    environ: Mapping[str, str] | None = None,
) -> int:
    """Run the command and return its exit code (see the module docstring)."""
    arguments = list(sys.argv[1:] if argv is None else argv)
    if len(arguments) != 1 or arguments[0].startswith("-"):
        print_line("Usage: uv run make_video <brief id>")
        return EXIT_REFUSED
    brief_id = arguments[0]
    server = _server_address(os.environ if environ is None else environ)
    client = http or httpx2.Client(timeout=REQUEST_TIMEOUT_SECONDS)
    try:
        refused = _ask_for_the_video(client, server, brief_id)
        if refused is not None:
            print_line(refused)
            return EXIT_REFUSED
        print_line(f"Asked Simone's server to make the video of brief {brief_id}.")
        return _watch(client, server, brief_id, print_line, sleep)
    except httpx2.TransportError:
        print_line(f"Couldn't reach Simone's server at {server}. {START_THE_SERVER}")
        return EXIT_REFUSED
    except KeyboardInterrupt:
        print_line("Stopped watching. The server carries on making the video; see the board.")
        return EXIT_FAILED


def _server_address(environ: Mapping[str, str]) -> str:
    port = environ.get("SIMONE_PORT", "").strip() or str(DEFAULT_PORT)
    return f"http://127.0.0.1:{port}"


def _ask_for_the_video(client: httpx2.Client, server: str, brief_id: str) -> str | None:
    """``None`` when the server took it; else the refusal to print."""
    response = client.post(f"{server}/briefs/{brief_id}/video")
    if response.status_code == 202:
        return None
    try:
        message = _Error.model_validate_json(response.content).error
    except ValidationError:
        message = f"the server answered {response.status_code}"
    return f"Couldn't start: {message}"


def _watch(
    client: httpx2.Client,
    server: str,
    brief_id: str,
    print_line: Callable[[str], None],
    sleep: Callable[[float], None],
) -> int:
    last_line: str | None = None
    while True:
        video = _read_video(client, server, brief_id)
        if video is not None and video.status == "ready":
            print_line(f"Done: {video.video_path}")
            return EXIT_MADE
        if video is not None and video.status == "failed":
            print_line(_failure_line(video))
            print_line(
                "Run the same command again (or Retry on the board) to continue; it allows $4 more."
            )
            return EXIT_FAILED
        line = _progress_line(video)
        if line is not None and line != last_line:
            print_line(line)
            last_line = line
        sleep(POLL_SECONDS)


def _read_video(client: httpx2.Client, server: str, brief_id: str) -> _Video | None:
    response = client.get(f"{server}/briefs/{brief_id}")
    if response.status_code != 200:
        return None
    try:
        return _Brief.model_validate_json(response.content).video
    except ValidationError:
        return None


def _progress_line(video: _Video | None) -> str | None:
    if video is None:
        return None
    if video.status == "waiting":
        return "Waiting for another video to finish…"
    if video.step is not None:
        return f"Step {video.step.number} of {video.step.total}: {video.step.label}"
    return None


def _failure_line(video: _Video) -> str:
    where = ""
    if video.failed_step is not None:
        where = (
            f" at step {card_step_number(video.failed_step)} of {len(CARD_STEPS_IN_ORDER)} "
            f"({CARD_STEP_LABELS[video.failed_step]})"
        )
    return f"Couldn't make the video{where}: {video.reason or 'Something went wrong'}"


def run() -> None:
    """The ``make_video`` console script."""
    raise SystemExit(main())
