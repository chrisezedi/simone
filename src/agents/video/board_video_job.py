"""One board video, run by the server's video lane: the card video job (the editorial-stack
look), with its progress and cost written to the brief's ``videos`` row as it goes, so the board
can show them.

1. The waiting row is claimed (``waiting`` -> ``making``). A row no longer waiting (stopped or
   swept meanwhile) is left alone.
2. The brief's ready script and its brief document (for the fact check) are read.
3. ``make_card_video`` runs. Each step and every paid call's cost are written to the row. The
   job stops when the row stops being ``making`` or the owner asks it to stop (read at most
   every ``STOP_CHECK_SECONDS``), or when the server shuts down.
4. The outcome is recorded: ``ready`` with the paths, credits, notes and costs, or ``failed``
   with the step and plain-words reason. A video stopped by the server's shutdown reads
   "Interrupted".

It never raises: a crash marks the video failed ("Something went wrong") and is logged. A
database write that fails while the video is being made is logged and the video carries on; the
final write is what the board relies on.
"""

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field, replace

from pydantic import JsonValue, ValidationError

from agents.scriptwriter.script_form import ScriptForm
from agents.video.cards.make_card_video_job import (
    STOPPED_REASON,
    CardVideoJobDeps,
    make_card_video,
)
from agents.video.video_outcome import VideoOutcome
from agents.video.video_steps import VideoStep
from core.db.briefs_repo import get_stored_brief_document
from core.db.connection import SessionFactory
from core.db.videos_repo import (
    VIDEO_INTERRUPTED_REASON,
    VIDEO_STOPPED_REASON,
    AnotherVideoIsMakingError,
    claim_waiting_video,
    fail_video,
    finish_video,
    get_script_to_film,
    record_video_cost,
    record_video_step,
    video_should_stop,
)

__all__ = [
    "STOP_CHECK_SECONDS",
    "UNREADABLE_SCRIPT_REASON",
    "WENT_WRONG_REASON",
    "BoardVideoJobDeps",
    "make_board_video",
]

logger = logging.getLogger(__name__)

STOP_CHECK_SECONDS = 2.0  # how often the row is read for a stop, at most
WENT_WRONG_REASON = "Something went wrong"
UNREADABLE_SCRIPT_REASON = "This brief's script couldn't be read"


@dataclass(frozen=True)
class BoardVideoJobDeps:
    sessions: SessionFactory
    job_deps: CardVideoJobDeps  # the card job's services, limit and folders
    server_is_stopping: Callable[[], bool]
    clock: Callable[[], float] = time.monotonic


def make_board_video(brief_id: str, deps: BoardVideoJobDeps) -> None:
    """Make one waiting video and record how it went (see the module docstring)."""
    try:
        with deps.sessions() as session:
            if not claim_waiting_video(session, brief_id):
                return  # stopped or swept while it waited
    except AnotherVideoIsMakingError:
        logger.error("video %s couldn't start: another video is being made", brief_id)
        _fail(deps, brief_id, WENT_WRONG_REASON, step=None)
        return
    except Exception:
        logger.exception("video %s couldn't be claimed", brief_id)
        return
    try:
        _make_claimed_video(brief_id, deps)
    except Exception:
        logger.exception("video job for brief %s crashed", brief_id)
        _fail(deps, brief_id, WENT_WRONG_REASON, step=None)


def _make_claimed_video(brief_id: str, deps: BoardVideoJobDeps) -> None:
    with deps.sessions() as session:
        found = get_script_to_film(session, brief_id)
        brief_document = get_stored_brief_document(session, brief_id)
    if found is None:
        _fail(deps, brief_id, UNREADABLE_SCRIPT_REASON, step="voicing")
        return
    try:
        script = ScriptForm.model_validate(found.script)
    except ValidationError:
        _fail(deps, brief_id, UNREADABLE_SCRIPT_REASON, step="voicing")
        return
    row = _RowWriter(brief_id, deps)
    outcome = make_card_video(
        brief_id=brief_id,
        topic=found.topic,
        script=script,
        brief_text=text_of_json(brief_document.brief_json) if brief_document else "",
        deps=_with_cost_writes(deps.job_deps, row),
        progress=row,
        should_stop=row.should_stop,
    )
    _record_outcome(deps, brief_id, outcome)


def _with_cost_writes(job_deps: CardVideoJobDeps, row: "_RowWriter") -> CardVideoJobDeps:
    return replace(job_deps, on_cost_added=row.cost_added)


def _record_outcome(deps: BoardVideoJobDeps, brief_id: str, outcome: VideoOutcome) -> None:
    with deps.sessions() as session:
        if outcome.status == "ready" and outcome.video_path is not None:
            finish_video(
                session,
                brief_id,
                folder_path=str(outcome.video_path.parent),
                video_path=str(outcome.video_path),
                credits=list(outcome.credits),
                notes=list(outcome.notes),
                part_names=list(outcome.part_names),
                anthropic_usd=outcome.anthropic_usd,
                openrouter_usd=outcome.openrouter_usd,
                render_seconds=outcome.render_seconds,
                file_bytes=outcome.file_bytes or 0,
                langfuse_trace_id=None,
            )
            return
        reason = outcome.reason or WENT_WRONG_REASON
        if reason == STOPPED_REASON:  # a shutdown, or the owner's Stop button
            reason = VIDEO_INTERRUPTED_REASON if deps.server_is_stopping() else VIDEO_STOPPED_REASON
        fail_video(
            session,
            brief_id,
            reason=reason,
            step=outcome.failed_step,
            anthropic_usd=outcome.anthropic_usd,
            openrouter_usd=outcome.openrouter_usd,
        )


def _fail(deps: BoardVideoJobDeps, brief_id: str, reason: str, step: VideoStep | None) -> None:
    try:
        with deps.sessions() as session:
            fail_video(session, brief_id, reason=reason, step=step)
    except Exception:
        logger.exception("couldn't mark video %s failed", brief_id)


@dataclass
class _RowWriter:
    """The card job's progress and cost, written to the video's row; and whether it should
    stop."""

    brief_id: str
    deps: BoardVideoJobDeps
    _last_stop_check: float = field(default=float("-inf"))
    _stop_seen: bool = False

    def _write(self, what: str, write: Callable[[SessionFactory], object]) -> None:
        try:
            write(self.deps.sessions)
        except Exception:
            logger.exception("couldn't record %s for video %s", what, self.brief_id)

    def should_stop(self) -> bool:
        if self.deps.server_is_stopping() or self._stop_seen:
            return True
        now = self.deps.clock()
        if now - self._last_stop_check < STOP_CHECK_SECONDS:
            return False
        self._last_stop_check = now
        try:
            with self.deps.sessions() as session:
                self._stop_seen = video_should_stop(session, self.brief_id)
        except Exception:
            logger.exception("couldn't read whether video %s should stop", self.brief_id)
        return self._stop_seen

    def cost_added(self, anthropic_usd: float, openrouter_usd: float) -> None:
        def write(sessions: SessionFactory) -> None:
            with sessions() as session:
                record_video_cost(
                    session,
                    self.brief_id,
                    anthropic_usd=anthropic_usd,
                    openrouter_usd=openrouter_usd,
                )

        self._write("the cost", write)

    def _step(self, step: VideoStep) -> None:
        def write(sessions: SessionFactory) -> None:
            with sessions() as session:
                record_video_step(session, self.brief_id, step)

        self._write("the step", write)

    # CardVideoProgress
    def step_started(self, step: VideoStep) -> None:
        self._step(step)

    def step_skipped(self, step: VideoStep) -> None:
        self._step(step)

    def picture_made(self, line: str) -> None:
        return None


def text_of_json(value: JsonValue) -> str:
    """Every piece of text in a stored JSON document, one per line (the brief's facts, for the
    checks that labels come from the script or brief)."""
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        return "\n".join(text_of_json(item) for item in value.values())
    if isinstance(value, list):
        return "\n".join(text_of_json(item) for item in value)
    return "" if value is None or isinstance(value, bool) else str(value)
