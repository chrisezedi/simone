"""Persistence for board videos: one ``videos`` row per board brief (ADRs 0034-0038).

A video's life: ``making`` (on one of five steps) -> ``ready`` (saved to Downloads) or
``failed`` (with the failed step and a plain-words reason). Every write is guarded on the row
still being ``making``, as script writes are guarded on ``writing``, so a late write after the
video was stopped changes nothing.

Only one video may be ``making`` at a time. The database enforces it with a partial unique
index (``ux_videos_one_making``); a clash on it, from any path, raises
``AnotherVideoIsMakingError`` so callers can refuse plainly.

How a video starts:
- ``start_new_video``: the brief has no video yet;
- ``resume_failed_video``: Retry; the working folder is kept, so finished steps are skipped;
- ``remake_missing_video``: "Make video again" after the saved file was moved or deleted.
"""

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Literal

import psycopg.errors
import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, col, insert, select, update

from simone.db.models import BriefRow, ScriptRow, VideoRow

__all__ = [
    "ONE_MAKING_INDEX_NAME",
    "VIDEO_INTERRUPTED_REASON",
    "VIDEO_STEPS_IN_ORDER",
    "AnotherVideoIsMakingError",
    "ScriptToFilm",
    "VideoRecord",
    "VideoStatus",
    "VideoStep",
    "fail_video",
    "find_making_video_brief_id",
    "finish_video",
    "get_script_to_film",
    "get_video_for_brief",
    "interrupt_making_videos",
    "record_saved_folder",
    "record_video_step",
    "remake_missing_video",
    "resume_failed_video",
    "start_new_video",
]

VideoStatus = Literal["making", "ready", "failed"]
VideoStep = Literal["finding_pictures", "voicing", "timing", "rendering", "saving"]
VIDEO_STEPS_IN_ORDER: tuple[VideoStep, ...] = (
    "finding_pictures",
    "voicing",
    "timing",
    "rendering",
    "saving",
)

# The reason a video cut off by a restart, a shutdown or Ctrl+C shows.
VIDEO_INTERRUPTED_REASON = "Interrupted"
ONE_MAKING_INDEX_NAME = "ux_videos_one_making"


class AnotherVideoIsMakingError(Exception):
    """Another video is already being made: only one is made at a time (ADR 0034)."""

    def __init__(self) -> None:
        super().__init__("Another video is being made")


@dataclass(frozen=True)
class ScriptToFilm:
    """A brief's ready script, with what the video agent needs to film it."""

    brief_id: str
    script_id: int
    topic: str
    script: dict[str, object]  # the ScriptForm as JSON


@dataclass(frozen=True)
class VideoRecord:
    """One brief's video row, as stored."""

    brief_id: str
    script_id: int
    status: VideoStatus
    current_step: VideoStep | None
    failed_step: VideoStep | None
    failure_reason: str | None
    working_dir: str
    saved_folder_path: str | None
    folder_path: str | None
    video_path: str | None
    credits: list[object] | None
    notes: list[object] | None
    cost_usd: Decimal | None
    render_seconds: float | None
    file_bytes: int | None
    langfuse_trace_id: str | None
    started_at: datetime
    finished_at: datetime | None


# --- reading --------------------------------------------------------------------------------


def get_script_to_film(session: Session, brief_id: str) -> ScriptToFilm | None:
    """The brief's script when it is ``ready``; ``None`` when there is no ready script."""
    found = session.execute(
        sa.select(col(ScriptRow.id), col(BriefRow.topic), col(ScriptRow.script))
        .join(BriefRow, col(BriefRow.id) == col(ScriptRow.brief_id))
        .where(col(ScriptRow.brief_id) == brief_id, col(ScriptRow.status) == "ready")
    ).first()
    if found is None:
        return None
    script_id, topic, script = found
    if not isinstance(script, dict):
        return (
            None  # the CHECK makes a ready script non-null; JSON other than an object is unusable
        )
    return ScriptToFilm(
        brief_id=brief_id,
        script_id=int(script_id),
        topic=str(topic),
        script={str(key): value for key, value in script.items()},
    )


def get_video_for_brief(session: Session, brief_id: str) -> VideoRecord | None:
    """The brief's video row, or ``None`` when it has none."""
    row = session.exec(
        select(VideoRow)
        .where(col(VideoRow.brief_id) == brief_id)
        .execution_options(populate_existing=True)
    ).one_or_none()
    if row is None:
        return None
    return VideoRecord(
        brief_id=row.brief_id,
        script_id=row.script_id,
        status=_VIDEO_STATUS_BY_NAME[row.status],  # the database enum allows only these
        current_step=_step_or_none(row.current_step),
        failed_step=_step_or_none(row.failed_step),
        failure_reason=row.failure_reason,
        working_dir=row.working_dir,
        saved_folder_path=row.saved_folder_path,
        folder_path=row.folder_path,
        video_path=row.video_path,
        credits=row.credits,
        notes=row.notes,
        cost_usd=row.cost_usd,
        render_seconds=row.render_seconds,
        file_bytes=row.file_bytes,
        langfuse_trace_id=row.langfuse_trace_id,
        started_at=row.started_at,
        finished_at=row.finished_at,
    )


def find_making_video_brief_id(session: Session) -> str | None:
    """The brief whose video is being made right now, if any."""
    found = session.execute(
        sa.select(col(VideoRow.brief_id)).where(col(VideoRow.status) == "making")
    ).first()
    return None if found is None else str(found[0])


_VIDEO_STATUS_BY_NAME: dict[str, VideoStatus] = {
    "making": "making",
    "ready": "ready",
    "failed": "failed",
}
_VIDEO_STEP_BY_NAME: dict[str, VideoStep] = {step: step for step in VIDEO_STEPS_IN_ORDER}


def _step_or_none(value: str | None) -> VideoStep | None:
    return None if value is None else _VIDEO_STEP_BY_NAME[value]


# --- starting -------------------------------------------------------------------------------


def start_new_video(session: Session, brief_id: str, *, script_id: int, working_dir: str) -> None:
    """Add a ``making`` video for a brief that has none, at its first step.

    Raises ``AnotherVideoIsMakingError`` when another video is being made."""
    statement = insert(VideoRow).values(
        brief_id=brief_id,
        script_id=script_id,
        status="making",
        current_step=VIDEO_STEPS_IN_ORDER[0],
        working_dir=working_dir,
    )
    _commit_start(session, statement)


def resume_failed_video(session: Session, brief_id: str) -> bool:
    """Retry: put a failed video back to ``making`` at the step it failed on, keeping its saved
    folder and the cost already spent. ``False`` when the video isn't failed.

    Raises ``AnotherVideoIsMakingError`` when another video is being made."""
    statement = (
        update(VideoRow)
        .where(col(VideoRow.brief_id) == brief_id, col(VideoRow.status) == "failed")
        .values(
            status="making",
            current_step=col(VideoRow.failed_step),
            failed_step=None,
            failure_reason=None,
            finished_at=None,
            updated_at=sa.func.now(),
        )
    )
    return _commit_start(session, statement)


def remake_missing_video(session: Session, brief_id: str) -> bool:
    """ "Make video again": a ready video whose file is gone starts again from the first step,
    with its outputs cleared. ``False`` when the video isn't ready. The caller empties the
    working folder.

    Raises ``AnotherVideoIsMakingError`` when another video is being made."""
    statement = (
        update(VideoRow)
        .where(col(VideoRow.brief_id) == brief_id, col(VideoRow.status) == "ready")
        .values(
            status="making",
            current_step=VIDEO_STEPS_IN_ORDER[0],
            saved_folder_path=None,
            folder_path=None,
            video_path=None,
            credits=None,
            notes=None,
            word_timings=None,
            cost_usd=None,
            render_seconds=None,
            file_bytes=None,
            langfuse_trace_id=None,
            started_at=sa.func.now(),
            finished_at=None,
            updated_at=sa.func.now(),
        )
    )
    return _commit_start(session, statement)


def _commit_start(session: Session, statement: sa.Insert | sa.Update) -> bool:
    try:
        result = session.execute(statement.returning(col(VideoRow.id)))
        changed = result.first() is not None
        session.commit()
    except IntegrityError as clash:
        session.rollback()
        if _is_one_making_clash(clash):
            raise AnotherVideoIsMakingError from None
        raise
    except BaseException:
        session.rollback()
        raise
    return changed


def _is_one_making_clash(clash: IntegrityError) -> bool:
    original = clash.orig
    if not isinstance(original, psycopg.errors.UniqueViolation):
        return False
    return original.diag.constraint_name == ONE_MAKING_INDEX_NAME


# --- guarded writes while making ------------------------------------------------------------


def _is_making(brief_id: str) -> list[sa.ColumnElement[bool]]:
    return [col(VideoRow.brief_id) == brief_id, col(VideoRow.status) == "making"]


def _run_guarded_update(session: Session, statement: sa.Update) -> bool:
    """Run one guarded update and commit; ``True`` when it changed the row."""
    try:
        changed = session.execute(statement.returning(col(VideoRow.id))).first() is not None
        session.commit()
    except BaseException:
        session.rollback()
        raise
    return changed


def record_video_step(session: Session, brief_id: str, step: VideoStep) -> bool:
    """Record the step the video is on; ``False`` when it is no longer making."""
    statement = (
        update(VideoRow)
        .where(*_is_making(brief_id))
        .values(current_step=step, updated_at=sa.func.now())
    )
    return _run_guarded_update(session, statement)


def record_saved_folder(session: Session, brief_id: str, folder_path: str) -> bool:
    """Record the Downloads folder the Saving step made, so a retry reuses it."""
    statement = (
        update(VideoRow)
        .where(*_is_making(brief_id))
        .values(saved_folder_path=folder_path, updated_at=sa.func.now())
    )
    return _run_guarded_update(session, statement)


def finish_video(
    session: Session,
    brief_id: str,
    *,
    folder_path: str,
    video_path: str,
    credits: list[object],
    notes: list[object],
    cost_usd: float | None,
    render_seconds: float | None,
    file_bytes: int,
    langfuse_trace_id: str | None,
) -> bool:
    """Save the finished video's paths and details and mark it ``ready``."""
    statement = (
        update(VideoRow)
        .where(*_is_making(brief_id))
        .values(
            status="ready",
            current_step=None,
            folder_path=folder_path,
            video_path=video_path,
            credits=credits,
            notes=notes,
            cost_usd=cost_usd,
            render_seconds=render_seconds,
            file_bytes=file_bytes,
            langfuse_trace_id=langfuse_trace_id,
            finished_at=sa.func.now(),
            updated_at=sa.func.now(),
        )
    )
    return _run_guarded_update(session, statement)


def fail_video(
    session: Session,
    brief_id: str,
    *,
    reason: str,
    step: VideoStep | None = None,
    cost_usd: float | None = None,
    langfuse_trace_id: str | None = None,
) -> bool:
    """Mark a making video ``failed`` with a plain-words reason. The failed step is ``step``,
    or the step the video was on. ``False`` when it was no longer making. A cost or trace id
    left out keeps the value already stored."""
    values: dict[str, object] = {
        "status": "failed",
        "failed_step": col(VideoRow.current_step) if step is None else step,
        "current_step": None,
        "failure_reason": reason,
        "finished_at": sa.func.now(),
        "updated_at": sa.func.now(),
    }
    if cost_usd is not None:
        values["cost_usd"] = cost_usd
    if langfuse_trace_id is not None:
        values["langfuse_trace_id"] = langfuse_trace_id
    statement = update(VideoRow).where(*_is_making(brief_id)).values(values)
    return _run_guarded_update(session, statement)


def interrupt_making_videos(session: Session) -> list[str]:
    """At server startup: a video still ``making`` died with an earlier server (or a stopped
    terminal command). Marks it failed ("Interrupted") at the step it was on and returns the
    brief ids. Nothing restarts by itself: the owner retries."""
    statement = (
        update(VideoRow)
        .where(col(VideoRow.status) == "making")
        .values(
            status="failed",
            failed_step=col(VideoRow.current_step),
            current_step=None,
            failure_reason=VIDEO_INTERRUPTED_REASON,
            finished_at=sa.func.now(),
            updated_at=sa.func.now(),
        )
        .returning(col(VideoRow.brief_id))
    )
    try:
        interrupted = sorted(str(row[0]) for row in session.execute(statement).all())
        session.commit()
    except BaseException:
        session.rollback()
        raise
    return interrupted
