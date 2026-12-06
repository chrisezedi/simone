"""Make one board brief's video from the terminal.

    uv run make_video <brief_id>

What it does, in order:
1. checks the video tools (Node 22+, npx, FFmpeg, FFprobe, HyperFrames' Chrome, and that the
   videos and working folders can be written to), printing each with a tick or a cross and how
   to install what is missing; the music library is optional (a circle, and how to add it);
2. starts the video, or refuses plainly: the brief has no ready script, another video is being
   made, or the brief already has a video whose file still exists. A video that failed before
   picks up where it stopped; one whose file was moved or deleted is made again from scratch;
3. makes it in the foreground, printing each step (and each frame's picture) as it goes;
4. prints the folder it was saved to, what it cost, how long the render took, and notes: how
   the frames were timed (exactly or roughly), the music used and the final loudness.

Ctrl+C stops it cleanly (the render's Chrome is stopped too); running the same command again
picks up where it stopped.

Exit codes: 0 the video was made (or --help was shown); 1 it failed or was stopped (run it
again to resume); 2 refused or bad input (missing tools, no ready script, another video
making, bad settings).
"""

import argparse
import logging
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from sqlalchemy.exc import SQLAlchemyError

from simone.config import (
    HYPERFRAMES_VERSION,
    VIDEO_AI_PICTURE_MODEL,
    VIDEO_PICKING_PINS,
    VIDEO_VOICE,
    ConfigError,
    Settings,
    load_settings_from_env,
)
from simone.db.connection import SessionFactory, make_engine, session_factory
from simone.llm.client import LLMClient
from simone.tracing import LangfuseVideoTracer
from simone.video.audio_mix import FFmpegAudioMixer
from simone.video.finding_pictures import PictureFindingTools
from simone.video.frame_pictures import FramePicture, PhotoSource
from simone.video.hyperframes_render import HyperFramesRenderer, hyperframes_command
from simone.video.make_video_job import (
    VideoAgentTools,
    VideoJobDeps,
    VideoJobOutcome,
    make_video,
)
from simone.video.media_checks import probe_media
from simone.video.openrouter_media_client import OpenRouterMediaClient
from simone.video.openverse_client import OpenverseClient
from simone.video.picture_chooser import ModelPictureChooser
from simone.video.start_video import VideoStart, start_video
from simone.video.video_steps import STEP_LABELS, VIDEO_STEPS_IN_ORDER, VideoStep, step_number
from simone.video.video_tools_check import VideoToolCheck, check_video_tools
from simone.video.wikimedia_client import WikimediaClient

EXIT_MADE = 0
EXIT_FAILED = 1
EXIT_REFUSED = 2
RESUME_HINT = "Run the same command again to pick up where it stopped."

PHOTO_SOURCE_NAMES: dict[PhotoSource, str] = {
    "wikimedia": "Wikimedia Commons",
    "openverse": "Openverse",
}


@dataclass(frozen=True)
class MakeVideoConnections:
    """The database and every service the video job uses. Tests build this from fakes."""

    sessions: SessionFactory
    job_deps: VideoJobDeps
    # The Langfuse client sends traces in the background; this sends any still waiting.
    send_pending_traces_to_langfuse: Callable[[], None]


def connect_to_services(settings: Settings) -> MakeVideoConnections:
    """Build the database connection and the clients. Makes no network call."""
    picking_model = LLMClient(settings, VIDEO_PICKING_PINS, tracing_enabled=True)
    sessions = session_factory(make_engine(settings.database_url))
    tools = VideoAgentTools(
        pictures=PictureFindingTools(
            library=OpenverseClient(),
            commons=WikimediaClient(),
            chooser=ModelPictureChooser(picking_model),
            picture_maker=OpenRouterMediaClient(settings.openrouter_api_key),
            ai_picture_model=VIDEO_AI_PICTURE_MODEL,
            probe=probe_media,
        ),
        narrator=OpenRouterMediaClient(settings.openrouter_api_key),
        transcriber=OpenRouterMediaClient(settings.openrouter_api_key),
        renderer=HyperFramesRenderer(
            hyperframes_command(HYPERFRAMES_VERSION),
            time_limit_seconds=settings.render_time_limit_seconds,
        ),
        audio_mixer=FFmpegAudioMixer(),
        probe=probe_media,
    )
    job_deps = VideoJobDeps(
        sessions=sessions,
        tools=tools,
        tracer=LangfuseVideoTracer(picking_model.langfuse),
        voice=VIDEO_VOICE,
        videos_dir=settings.videos_dir,
        music_dir=settings.music_dir,
    )
    return MakeVideoConnections(
        sessions=sessions,
        job_deps=job_deps,
        send_pending_traces_to_langfuse=picking_model.flush,
    )


def check_tools_for(settings: Settings) -> list[VideoToolCheck]:
    return check_video_tools(
        videos_dir=settings.videos_dir,
        video_work_dir=settings.video_work_dir,
        hyperframes_version=HYPERFRAMES_VERSION,
        music_dir=settings.music_dir,
    )


def print_now(line: str) -> None:
    print(line, flush=True)


def main(
    argv: Sequence[str] | None = None,
    *,
    load_settings: Callable[[], Settings] = load_settings_from_env,
    check_tools: Callable[[Settings], list[VideoToolCheck]] = check_tools_for,
    connect: Callable[[Settings], MakeVideoConnections] = connect_to_services,
    print_line: Callable[[str], None] = print_now,
) -> int:
    """Run the command and return its exit code (see the module docstring)."""
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")
    try:
        brief_id = read_brief_id(argv)
    except HelpShownError:
        return EXIT_MADE
    if brief_id is None:
        return EXIT_REFUSED
    try:
        settings = load_settings()
    except ConfigError as config_error:
        print_line(f"Couldn't start: {config_error}")
        return EXIT_REFUSED
    print_line("Checking the video tools")
    checks = check_tools(settings)
    for line in describe_tool_checks(checks):
        print_line(line)
    if not all(check.ok for check in checks if check.required):
        print_line("Videos can't be made until what is marked ✗ is installed or fixed.")
        return EXIT_REFUSED
    connections = connect(settings)
    try:
        return start_and_make(brief_id, settings, connections, print_line)
    finally:
        connections.send_pending_traces_to_langfuse()


class HelpShownError(Exception):
    """--help was asked for and shown: the command ends successfully."""


def read_brief_id(argv: Sequence[str] | None) -> str | None:
    """The brief id argument, or ``None`` after a bad argument. Raises ``HelpShownError``
    after --help."""
    parser = argparse.ArgumentParser(
        prog="make_video", description="Make a board brief's video from its script."
    )
    parser.add_argument("brief_id", help="the brief's id, e.g. b_01M8Y96KNQCY3Y6WSDE9TYH7Q0")
    try:
        parsed = parser.parse_args(argv)
    except SystemExit as argparse_stop:  # argparse printed help or the problem
        if argparse_stop.code == 0:
            raise HelpShownError from None
        return None
    brief_id: str = parsed.brief_id
    return brief_id.strip() or None


def start_and_make(
    brief_id: str,
    settings: Settings,
    connections: MakeVideoConnections,
    print_line: Callable[[str], None],
) -> int:
    try:
        with connections.sessions() as session:
            started = start_video(session, brief_id, settings.video_work_dir)
    except SQLAlchemyError as database_error:
        logging.getLogger(__name__).debug("start_video failed", exc_info=database_error)
        print_line(
            "Couldn't start: the database couldn't be read. Is it running, and up to date "
            "(uv run alembic upgrade head)?"
        )
        return EXIT_REFUSED
    refusal = describe_refusal(brief_id, started)
    if refusal is not None:
        print_line(refusal)
        return EXIT_REFUSED
    print_line(describe_start(brief_id, started))
    try:
        outcome = make_video(brief_id, connections.job_deps, progress=PrintedProgress(print_line))
    except KeyboardInterrupt:
        print_line(f"Stopped. {RESUME_HINT}")
        return EXIT_FAILED
    for line in describe_outcome(outcome):
        print_line(line)
    return EXIT_MADE if outcome.status == "ready" else EXIT_FAILED


class PrintedProgress:
    """Prints each step, and each frame's picture, as the job goes."""

    def __init__(self, print_line: Callable[[str], None]) -> None:
        self._print_line = print_line

    def step_started(self, step: VideoStep) -> None:
        self._print_line(_step_heading(step))

    def step_skipped(self, step: VideoStep) -> None:
        self._print_line(f"{_step_heading(step)} (already done)")

    def frame_has_picture(self, picture: FramePicture, frame_count: int) -> None:
        label = describe_frame_picture(picture)
        self._print_line(f"  Frame {picture.frame_number} of {frame_count}: {label}")


def _step_heading(step: VideoStep) -> str:
    return f"Step {step_number(step)} of {len(VIDEO_STEPS_IN_ORDER)}: {STEP_LABELS[step]}"


# --- what is printed ------------------------------------------------------------------------------


def describe_tool_checks(checks: Sequence[VideoToolCheck]) -> list[str]:
    lines: list[str] = []
    for check in checks:
        if check.ok:
            lines.append(f"  ✓ {check.tool}: {check.detail}")
        elif not check.required:
            lines.append(f"  ○ {check.tool}: {check.detail}. To add: {check.install_hint}")
        else:
            lines.append(f"  ✗ {check.tool}: {check.detail}. To fix: {check.install_hint}")
    return lines


def describe_refusal(brief_id: str, started: VideoStart) -> str | None:
    """The plain refusal, or ``None`` when the video started."""
    if started.outcome == "no_such_brief":
        return f"There is no brief with the id {brief_id}."
    if started.outcome == "no_ready_script":
        return "This brief has no ready script yet. Write its script on the board first."
    if started.outcome == "another_video_making":
        return (
            f"Another video is being made (brief {started.making_brief_id}). Only one is made "
            "at a time. If nothing is making it (the command was killed), start the server "
            "once: it marks unfinished videos as interrupted, and this command then resumes it."
        )
    if started.outcome == "already_made":
        return f"This brief already has a video: {started.existing_video_path}"
    return None


def describe_start(brief_id: str, started: VideoStart) -> str:
    if started.outcome == "resumed":
        where = STEP_LABELS[started.failed_step] if started.failed_step else "where it stopped"
        return (
            f'Picking up the video of "{started.topic}" at {where} '
            f"(last time: {started.failure_reason})"
        )
    if started.outcome == "remade":
        return f'Making the video of "{started.topic}" again: its file was moved or deleted'
    return f'Making a video of "{started.topic}" (brief {brief_id})'


def describe_outcome(outcome: VideoJobOutcome) -> list[str]:
    if outcome.status == "failed" or outcome.saved is None:
        where = (
            f" at step {step_number(outcome.failed_step)} of {len(VIDEO_STEPS_IN_ORDER)} "
            f"({STEP_LABELS[outcome.failed_step]})"
            if outcome.failed_step
            else ""
        )
        lines = [f"Couldn't make the video{where}: {outcome.reason}"]
        if outcome.file is not None:
            lines.append(f"  File: {outcome.file}")
        lines.append(RESUME_HINT)
        return lines
    saved = outcome.saved
    lines = [
        f"Done: {saved.folder}",
        f"  Video: {saved.video_path.name} ({saved.file_bytes / 1_000_000:.1f} MB)",
        f"  Credits: {saved.credits_path.name}",
        f"  Pictures: {describe_picture_kinds(outcome.pictures)}",
        f"  Cost: {_dollars(outcome.cost_usd)}",
        f"  Render time: {_seconds(outcome.render_seconds)}",
    ]
    lines.extend(f"  Note: {note}" for note in outcome.notes)
    return lines


def describe_frame_picture(picture: FramePicture) -> str:
    """E.g. "real photo (Wikimedia Commons)", "AI picture"."""
    source = picture.credit.source if picture.credit is not None else "openverse"
    if picture.kind == "photo":
        return f"real photo ({PHOTO_SOURCE_NAMES[source]})"
    if picture.kind == "closest_photo":
        return "closest real photo (not a perfect fit)"
    if picture.kind == "reused":
        return f"frame {picture.reused_from_frame}'s picture again (nothing fitted)"
    return "AI picture"


def describe_picture_kinds(pictures: Sequence[FramePicture]) -> str:
    """How many frames came from each source. A closest photo is an Openverse photo; its note
    says it isn't a perfect fit."""
    real_photos = [p for p in pictures if p.kind in ("photo", "closest_photo") and p.credit]
    wikimedia = sum(1 for p in real_photos if p.credit and p.credit.source == "wikimedia")
    openverse = len(real_photos) - wikimedia
    ai = sum(1 for p in pictures if p.kind == "ai")
    reused = sum(1 for p in pictures if p.kind == "reused")
    return (
        f"{wikimedia} Wikimedia photos, {openverse} Openverse photos, {ai} AI pictures, "
        f"{reused} reused"
    )


def _dollars(amount: float | None) -> str:
    return "unknown" if amount is None else f"${amount:.2f}"


def _seconds(seconds: float | None) -> str:
    return "unknown" if seconds is None else f"{seconds:.0f} s"


def run() -> None:
    """The ``make_video`` console script."""
    sys.exit(main())


if __name__ == "__main__":
    run()
