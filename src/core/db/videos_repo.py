"""Persistence for board videos: one ``videos`` row per board brief (ADRs 0034-0038, 3D
videos spec).

A video's life: ``waiting`` (its turn in the one-worker video lane) -> ``making`` (on one of the
eight 3D steps) -> ``ready`` (saved in the video library) or ``failed`` (with the failed step and a
plain-words reason). A failed video is queued again by Retry, keeping its working folder and its
cost so far. Every write while a video runs is guarded on the row still being ``making``, so a
late write after it was stopped or swept changes nothing.

Only one video may be ``making`` at a time. The database enforces it with a partial unique
index (``ux_videos_one_making``); a clash on it raises ``AnotherVideoIsMakingError``.
"""

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Literal

import psycopg.errors
import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, col, insert, select, update

from core.db.models import BriefRow, ScriptRow, VideoRow, video_step

__all__ = [
    "ONE_MAKING_INDEX_NAME",
    "VIDEO_INTERRUPTED_REASON",
    "VIDEO_STEPS_IN_ORDER",
    "VIDEO_STOPPED_REASON",
    "AnotherVideoIsMakingError",
    "ReadyVideoFile",
    "ScriptToFilm",
    "VideoRecord",
    "VideoRequestOutcome",
    "VideoStatus",
    "VideoStep",
    "VideoStopOutcome",
    "VideoStyle",
    "claim_waiting_video",
    "fail_video",
    "find_making_video_brief_id",
    "finish_video",
    "get_script_to_film",
    "get_video_for_brief",
    "interrupt_unfinished_videos",
    "list_ready_video_files",
    "queue_new_video",
    "record_chapters",
    "record_moved_video_file",
    "record_video_cost",
    "record_video_step",
    "request_video_stop",
    "requeue_failed_video",
    "start_video_on_request",
    "video_should_stop",
]

VideoStatus = Literal["waiting", "making", "ready", "failed"]
VideoStyle = Literal["photo", "3d", "editorial"]
VideoStep = Literal[
    "voicing",
    "timing",
    "planning",
    "making_pictures",
    "writing_chapters",
    "checking",
    "rendering",
    "saving",
]
VIDEO_STEPS_IN_ORDER: tuple[VideoStep, ...] = (
    "voicing",
    "timing",
    "planning",
    "making_pictures",
    "writing_chapters",
    "checking",
    "rendering",
    "saving",
)

# The reason a video cut off by a restart or a shutdown shows.
VIDEO_INTERRUPTED_REASON = "Interrupted"
VIDEO_STOPPED_REASON = "Video stopped"  # the owner pressed Stop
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
    style: VideoStyle
    current_step: VideoStep | None
    failed_step: VideoStep | None
    failure_reason: str | None
    working_dir: str
    folder_path: str | None
    video_path: str | None
    credits: list[object] | None
    notes: list[object] | None
    part_names: list[object] | None
    chapter_count: int | None
    chapters_done: int | None
    cost_usd: Decimal | None
    cost_anthropic_usd: Decimal
    cost_openrouter_usd: Decimal
    cost_limit_usd: Decimal
    stop_requested: bool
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
        style=_VIDEO_STYLE_BY_NAME[row.style],
        current_step=_step_or_none(row.current_step),
        failed_step=_step_or_none(row.failed_step),
        failure_reason=row.failure_reason,
        working_dir=row.working_dir,
        folder_path=row.folder_path,
        video_path=row.video_path,
        credits=row.credits,
        notes=row.notes,
        part_names=row.part_names,
        chapter_count=row.chapter_count,
        chapters_done=row.chapters_done,
        cost_usd=row.cost_usd,
        cost_anthropic_usd=row.cost_anthropic_usd,
        cost_openrouter_usd=row.cost_openrouter_usd,
        cost_limit_usd=row.cost_limit_usd,
        stop_requested=row.stop_requested,
        render_seconds=row.render_seconds,
        file_bytes=row.file_bytes,
        langfuse_trace_id=row.langfuse_trace_id,
        started_at=row.started_at,
        finished_at=row.finished_at,
    )


@dataclass(frozen=True)
class ReadyVideoFile:
    """Where a finished video's file is, for moving it into the video library."""

    brief_id: str
    topic: str
    style: VideoStyle
    working_dir: str
    video_path: str
    file_bytes: int | None
    credits: list[object] | None
    finished_at: datetime | None


def list_ready_video_files(session: Session) -> list[ReadyVideoFile]:
    """Every finished video with a saved file, oldest first."""
    rows = session.execute(
        sa.select(
            col(VideoRow.brief_id),
            col(BriefRow.topic),
            col(VideoRow.style),
            col(VideoRow.working_dir),
            col(VideoRow.video_path),
            col(VideoRow.file_bytes),
            col(VideoRow.credits),
            col(VideoRow.finished_at),
        )
        .join(BriefRow, col(BriefRow.id) == col(VideoRow.brief_id))
        .where(col(VideoRow.status) == "ready", col(VideoRow.video_path).is_not(None))
        .order_by(col(VideoRow.id))
    ).all()
    return [
        ReadyVideoFile(
            brief_id=row.brief_id,
            topic=row.topic,
            style=_VIDEO_STYLE_BY_NAME[row.style],
            working_dir=row.working_dir,
            video_path=row.video_path,
            file_bytes=row.file_bytes,
            credits=row.credits,
            finished_at=row.finished_at,
        )
        for row in rows
    ]


def record_moved_video_file(
    session: Session, brief_id: str, *, folder_path: str, video_path: str
) -> bool:
    """A finished video's file now lives at ``video_path``; only a ``ready`` video is changed."""
    statement = (
        update(VideoRow)
        .where(col(VideoRow.brief_id) == brief_id, col(VideoRow.status) == "ready")
        .values(folder_path=folder_path, video_path=video_path, updated_at=sa.func.now())
    )
    return _run_and_commit(session, statement)


def find_making_video_brief_id(session: Session) -> str | None:
    """The brief whose video is being made right now, if any."""
    found = session.execute(
        sa.select(col(VideoRow.brief_id)).where(col(VideoRow.status) == "making")
    ).first()
    return None if found is None else str(found[0])


def video_should_stop(session: Session, brief_id: str) -> bool:
    """The running job stops when its video is no longer ``making`` (swept, or failed by
    another path) or the owner asked it to stop."""
    found = session.execute(
        sa.select(col(VideoRow.status), col(VideoRow.stop_requested)).where(
            col(VideoRow.brief_id) == brief_id
        )
    ).first()
    if found is None:
        return True
    status, stop_requested = found
    return status != "making" or bool(stop_requested)


_VIDEO_STATUS_BY_NAME: dict[str, VideoStatus] = {
    "waiting": "waiting",
    "making": "making",
    "ready": "ready",
    "failed": "failed",
}
_VIDEO_STYLE_BY_NAME: dict[str, VideoStyle] = {
    "photo": "photo",
    "3d": "3d",
    "editorial": "editorial",
}
_VIDEO_STEP_BY_NAME: dict[str, VideoStep] = {step: step for step in VIDEO_STEPS_IN_ORDER}


def _step_or_none(value: str | None) -> VideoStep | None:
    return None if value is None else _VIDEO_STEP_BY_NAME[value]


# --- queueing and claiming ------------------------------------------------------------------


def queue_new_video(
    session: Session,
    brief_id: str,
    *,
    script_id: int,
    working_dir: str,
    cost_limit_usd: float,
) -> None:
    """Add a ``waiting`` 3D video for a brief that has none. Raises ``IntegrityError`` when the
    brief already has a video (one per brief)."""
    statement = insert(VideoRow).values(
        brief_id=brief_id,
        script_id=script_id,
        status="waiting",
        style="editorial",
        working_dir=working_dir,
        cost_limit_usd=cost_limit_usd,
    )
    _run_and_commit(session, statement)


def requeue_failed_video(session: Session, brief_id: str, *, more_usd: float) -> bool:
    """Retry: a failed video waits its turn again, keeping its working folder and cost so far.
    Its limit becomes what it has spent plus ``more_usd``, as the job allows. ``False`` when the
    video isn't failed."""
    return _run_and_commit(session, _requeue_statement(brief_id, more_usd))


def _requeue_statement(brief_id: str, more_usd: float) -> sa.Update:
    spent = col(VideoRow.cost_anthropic_usd) + col(VideoRow.cost_openrouter_usd)
    last_try_seconds = sa.func.coalesce(
        sa.extract("epoch", col(VideoRow.finished_at) - col(VideoRow.started_at)), 0.0
    )
    return (
        update(VideoRow)
        .where(col(VideoRow.brief_id) == brief_id, col(VideoRow.status) == "failed")
        .values(
            status="waiting",
            failed_step=None,
            failure_reason=None,
            earlier_tries_seconds=col(VideoRow.earlier_tries_seconds) + last_try_seconds,
            started_at=sa.func.now(),
            finished_at=None,
            stop_requested=False,
            style="editorial",  # an old failed video is made again in the card look
            cost_limit_usd=spent + more_usd,
            updated_at=sa.func.now(),
        )
    )


def claim_waiting_video(session: Session, brief_id: str) -> bool:
    """The lane starts a waiting video: ``waiting`` -> ``making`` at its first step. ``False``
    when it isn't waiting (stopped or swept meanwhile).

    Raises ``AnotherVideoIsMakingError`` when another video is being made."""
    statement = (
        update(VideoRow)
        .where(col(VideoRow.brief_id) == brief_id, col(VideoRow.status) == "waiting")
        .values(
            status="making",
            current_step=VIDEO_STEPS_IN_ORDER[0],
            started_at=sa.func.now(),
            updated_at=sa.func.now(),
        )
    )
    return _run_and_commit(session, statement)


def _run_and_commit(session: Session, statement: sa.Insert | sa.Update) -> bool:
    """Run one write and commit; ``True`` when it changed a row. A clash on the one-making index
    raises ``AnotherVideoIsMakingError``."""
    try:
        changed = session.execute(statement.returning(col(VideoRow.id))).first() is not None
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


def record_video_step(session: Session, brief_id: str, step: VideoStep) -> bool:
    """Record the step the video is on; ``False`` when it is no longer making."""
    statement = (
        update(VideoRow)
        .where(*_is_making(brief_id))
        .values(current_step=step, updated_at=sa.func.now())
    )
    return _run_and_commit(session, statement)


def record_chapters(session: Session, brief_id: str, *, done: int, count: int) -> bool:
    """Record "Writing chapter <done + 1> of <count>" progress."""
    statement = (
        update(VideoRow)
        .where(*_is_making(brief_id))
        .values(chapters_done=done, chapter_count=count, updated_at=sa.func.now())
    )
    return _run_and_commit(session, statement)


def record_video_cost(
    session: Session, brief_id: str, *, anthropic_usd: float, openrouter_usd: float
) -> bool:
    """Record the cost so far across every attempt, split by who pays. Written after every paid
    call, so a crash never loses it."""
    statement = (
        update(VideoRow)
        .where(*_is_making(brief_id))
        .values(
            cost_anthropic_usd=anthropic_usd,
            cost_openrouter_usd=openrouter_usd,
            cost_usd=anthropic_usd + openrouter_usd,
            updated_at=sa.func.now(),
        )
    )
    return _run_and_commit(session, statement)


def finish_video(
    session: Session,
    brief_id: str,
    *,
    folder_path: str,
    video_path: str,
    credits: list[object],
    notes: list[object],
    part_names: list[str],
    anthropic_usd: float,
    openrouter_usd: float,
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
            part_names=part_names,
            cost_anthropic_usd=anthropic_usd,
            cost_openrouter_usd=openrouter_usd,
            cost_usd=anthropic_usd + openrouter_usd,
            render_seconds=render_seconds,
            file_bytes=file_bytes,
            langfuse_trace_id=langfuse_trace_id,
            finished_at=sa.func.now(),
            updated_at=sa.func.now(),
        )
    )
    return _run_and_commit(session, statement)


def fail_video(
    session: Session,
    brief_id: str,
    *,
    reason: str,
    step: VideoStep | None = None,
    anthropic_usd: float | None = None,
    openrouter_usd: float | None = None,
    langfuse_trace_id: str | None = None,
    only_if_waiting: bool = False,
    ended_when_last_updated: bool = False,
) -> bool:
    """Mark a waiting or making video ``failed`` with a plain-words reason (only a waiting one
    with ``only_if_waiting``). The failed step is ``step``, else the step it was on, else (still
    waiting) the first step. ``False`` when it was neither. Costs or a trace id left out keep the
    stored values. ``ended_when_last_updated`` ends it at its last sign of work, for a server that
    was off for hours before it noticed."""
    values: dict[str, object] = {
        "status": "failed",
        "failed_step": sa.func.coalesce(
            sa.cast(step, video_step) if step is not None else None,
            col(VideoRow.current_step),
            sa.cast(VIDEO_STEPS_IN_ORDER[0], video_step),
        ),
        "current_step": None,
        "failure_reason": reason,
        "finished_at": col(VideoRow.updated_at) if ended_when_last_updated else sa.func.now(),
        "updated_at": sa.func.now(),
    }
    if anthropic_usd is not None and openrouter_usd is not None:
        values["cost_anthropic_usd"] = anthropic_usd
        values["cost_openrouter_usd"] = openrouter_usd
        values["cost_usd"] = anthropic_usd + openrouter_usd
    if langfuse_trace_id is not None:
        values["langfuse_trace_id"] = langfuse_trace_id
    statement = (
        update(VideoRow)
        .where(
            col(VideoRow.brief_id) == brief_id,
            col(VideoRow.status).in_(("waiting",) if only_if_waiting else ("waiting", "making")),
        )
        .values(values)
    )
    return _run_and_commit(session, statement)


def interrupt_unfinished_videos(session: Session) -> list[str]:
    """At server startup and shutdown: a video still waiting or making won't be finished by
    this server. Marks it failed ("Interrupted") at the step it was on (a waiting one at the
    first step) and returns the brief ids. Nothing restarts by itself: the owner retries."""
    ids = sorted(
        str(found[0])
        for found in session.execute(
            sa.select(col(VideoRow.brief_id)).where(col(VideoRow.status).in_(("waiting", "making")))
        ).all()
    )
    return [
        brief_id
        for brief_id in ids
        if fail_video(
            session, brief_id, reason=VIDEO_INTERRUPTED_REASON, ended_when_last_updated=True
        )
    ]


# --- starting on request (the Make video button, Retry and the terminal) --------------------

VideoStopOutcome = Literal["stopped", "stopping", "no_such_brief", "not_running"]


def request_video_stop(session: Session, brief_id: str) -> VideoStopOutcome:
    """The board's Stop button. A waiting video fails at once ("Video stopped"), so it never
    starts (``stopped``). A video being made is flagged, and its job stops at the next check,
    between paid calls (``stopping``; asking again changes nothing). ``not_running`` when the
    video is ready or failed, or the brief has none."""
    if session.get(BriefRow, brief_id) is None:
        return "no_such_brief"
    if fail_video(session, brief_id, reason=VIDEO_STOPPED_REASON, only_if_waiting=True):
        return "stopped"
    flagged = _run_and_commit(
        session,
        update(VideoRow)
        .where(*_is_making(brief_id))
        .values(stop_requested=True, updated_at=sa.func.now()),
    )
    return "stopping" if flagged else "not_running"


VideoRequestOutcome = Literal[
    "queued",
    "requeued",
    "no_such_brief",
    "experiment_brief",
    "no_ready_script",
    "already_queued",
    "already_made",
]


def start_video_on_request(
    session: Session, brief_id: str, *, working_dir: str, cost_limit_usd: float
) -> VideoRequestOutcome:
    """Queue a board brief's video: a new one when it has none, the same one again when it
    failed (allowing ``cost_limit_usd`` more), or say why not.

    One transaction. The brief's row is locked first, so two requests for the same brief run
    one after the other and the second sees the first's ``waiting`` row. Another brief's video
    never blocks this one: it waits its turn in the lane."""
    try:
        outcome = _start_video(session, brief_id, working_dir, cost_limit_usd)
        session.commit()
    except BaseException:
        session.rollback()
        raise
    return outcome


def _start_video(
    session: Session, brief_id: str, working_dir: str, cost_limit_usd: float
) -> VideoRequestOutcome:
    brief = session.execute(
        sa.select(col(BriefRow.origin)).where(col(BriefRow.id) == brief_id).with_for_update()
    ).first()
    if brief is None:
        return "no_such_brief"
    if brief[0] != "api":
        return "experiment_brief"
    existing = session.execute(
        sa.select(col(VideoRow.status)).where(col(VideoRow.brief_id) == brief_id)
    ).first()
    if existing is not None:
        status = existing[0]
        if status in ("waiting", "making"):
            return "already_queued"
        if status == "ready":
            return "already_made"
        session.execute(_requeue_statement(brief_id, cost_limit_usd))
        return "requeued"
    script = get_script_to_film(session, brief_id)
    if script is None:
        return "no_ready_script"
    session.execute(
        insert(VideoRow).values(
            brief_id=brief_id,
            script_id=script.script_id,
            status="waiting",
            style="editorial",
            working_dir=working_dir,
            cost_limit_usd=cost_limit_usd,
        )
    )
    return "queued"
