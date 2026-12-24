"""Persistence for board scripts: one ``scripts`` row per board brief (ADRs 0033, 0039).

A script's life: ``writing`` -> ``ready`` (the script is saved) or ``failed`` (with a plain-words
reason). Every write is guarded on the row still being ``writing``, as brief writes are guarded on
``running``, so a late write after shutdown changes nothing.

A script row is created two ways:
- by ``complete_brief``, in the same transaction that saves a passed board brief
  (``insert_writing_script_without_commit``), so a passed board brief never looks scriptless;
- by ``start_script_on_request``, for the board's "Write script" and Retry buttons.
"""

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Literal

import sqlalchemy as sa
from sqlmodel import Session, col, insert, select, update

from agents.scriptwriter.script_prompt import SCRIPT_RULES_PROMPT_NAME
from core.db.models import BriefRow, ScriptRow

__all__ = [
    "SCRIPT_INTERRUPTED_REASON",
    "ScriptRecord",
    "ScriptRequestOutcome",
    "ScriptStatus",
    "fail_script",
    "finish_script",
    "get_script_for_brief",
    "has_writing_script",
    "insert_writing_script_without_commit",
    "interrupt_writing_scripts",
    "record_script_prompt_and_model",
    "start_script_on_request",
]

ScriptStatus = Literal["writing", "ready", "failed"]

# The reason a script cut off by a restart or shutdown shows on its card.
SCRIPT_INTERRUPTED_REASON = "Interrupted"


@dataclass(frozen=True)
class ScriptRecord:
    """One brief's script row, as stored."""

    brief_id: str
    status: ScriptStatus
    script: dict[str, object] | None  # the ScriptForm as JSON; set only when ready
    storyboard_markdown: str | None
    prompt_name: str
    prompt_version: int | None
    model: str | None
    failure_reason: str | None
    cost_usd: Decimal | None
    duration_seconds: float | None
    langfuse_trace_id: str | None
    started_at: datetime
    finished_at: datetime | None


def _is_writing(brief_id: str) -> list[sa.ColumnElement[bool]]:
    return [col(ScriptRow.brief_id) == brief_id, col(ScriptRow.status) == "writing"]


def _run_guarded_update(session: Session, statement: sa.Update) -> bool:
    """Run one guarded update and commit; ``True`` when it changed the row."""
    try:
        changed = session.execute(statement.returning(col(ScriptRow.id))).first() is not None
        session.commit()
    except BaseException:
        session.rollback()
        raise
    return changed


def insert_writing_script_without_commit(session: Session, brief_id: str) -> None:
    """Add a ``writing`` script for a brief to the caller's open transaction (no commit)."""
    session.execute(
        insert(ScriptRow).values(
            brief_id=brief_id, status="writing", prompt_name=SCRIPT_RULES_PROMPT_NAME
        )
    )


def record_script_prompt_and_model(
    session: Session, brief_id: str, *, prompt_name: str, prompt_version: int, model: str
) -> bool:
    """Record the prompt and model the job writes with; ``False`` when not writing."""
    statement = (
        update(ScriptRow)
        .where(*_is_writing(brief_id))
        .values(
            prompt_name=prompt_name,
            prompt_version=prompt_version,
            model=model,
            updated_at=sa.func.now(),
        )
    )
    return _run_guarded_update(session, statement)


def finish_script(
    session: Session,
    brief_id: str,
    *,
    script: dict[str, object],
    storyboard_markdown: str,
    cost_usd: float | None,
    duration_seconds: float | None,
    langfuse_trace_id: str | None,
) -> bool:
    """Save the written script and mark it ``ready``; ``False`` when it was no longer writing."""
    statement = (
        update(ScriptRow)
        .where(*_is_writing(brief_id))
        .values(
            status="ready",
            script=script,
            storyboard_markdown=storyboard_markdown,
            cost_usd=cost_usd,
            duration_seconds=duration_seconds,
            langfuse_trace_id=langfuse_trace_id,
            finished_at=sa.func.now(),
            updated_at=sa.func.now(),
        )
    )
    return _run_guarded_update(session, statement)


def fail_script(
    session: Session,
    brief_id: str,
    *,
    reason: str,
    cost_usd: float | None = None,
    duration_seconds: float | None = None,
    langfuse_trace_id: str | None = None,
) -> bool:
    """Mark a writing script ``failed`` with a plain-words reason; ``False`` when not writing."""
    statement = (
        update(ScriptRow)
        .where(*_is_writing(brief_id))
        .values(
            status="failed",
            failure_reason=reason,
            cost_usd=cost_usd,
            duration_seconds=duration_seconds,
            langfuse_trace_id=langfuse_trace_id,
            finished_at=sa.func.now(),
            updated_at=sa.func.now(),
        )
    )
    return _run_guarded_update(session, statement)


def interrupt_writing_scripts(session: Session) -> list[str]:
    """At server startup: every script still ``writing`` died with an earlier server, because
    script jobs live inside the server process. Marks them failed ("Interrupted") and returns
    their brief ids, oldest first. Nothing restarts by itself: the owner presses Retry."""
    statement = (
        update(ScriptRow)
        .where(col(ScriptRow.status) == "writing")
        .values(
            status="failed",
            failure_reason=SCRIPT_INTERRUPTED_REASON,
            finished_at=sa.func.now(),
            updated_at=sa.func.now(),
        )
        .returning(col(ScriptRow.brief_id))
    )
    try:
        interrupted = sorted(str(row[0]) for row in session.execute(statement).all())
        session.commit()
    except BaseException:
        session.rollback()
        raise
    return interrupted


def get_script_for_brief(session: Session, brief_id: str) -> ScriptRecord | None:
    """The brief's script row, or ``None`` when it has none."""
    row = session.exec(
        select(ScriptRow)
        .where(col(ScriptRow.brief_id) == brief_id)
        .execution_options(populate_existing=True)
    ).one_or_none()
    if row is None:
        return None
    return ScriptRecord(
        brief_id=row.brief_id,
        status=_script_status(row.status),
        script=row.script,
        storyboard_markdown=row.storyboard_markdown,
        prompt_name=row.prompt_name,
        prompt_version=row.prompt_version,
        model=row.model,
        failure_reason=row.failure_reason,
        cost_usd=row.cost_usd,
        duration_seconds=row.duration_seconds,
        langfuse_trace_id=row.langfuse_trace_id,
        started_at=row.started_at,
        finished_at=row.finished_at,
    )


_SCRIPT_STATUS_BY_NAME: dict[str, ScriptStatus] = {
    "writing": "writing",
    "ready": "ready",
    "failed": "failed",
}


def _script_status(value: str) -> ScriptStatus:
    return _SCRIPT_STATUS_BY_NAME[value]  # the database enum allows only these


def has_writing_script(session: Session, brief_id: str) -> bool:
    """Whether the brief has a script waiting to be written (or being written)."""
    found = session.execute(sa.select(col(ScriptRow.id)).where(*_is_writing(brief_id))).first()
    return found is not None


# --- "Write script" and Retry ----------------------------------------------------------------

ScriptRequestOutcome = Literal[
    "started",  # a script row is now writing; the caller submits the job
    "no_such_brief",
    "experiment_brief",  # only board briefs get scripts
    "brief_not_finished",
    "brief_not_passed",
    "already_writing",
    "already_written",  # rewriting a script isn't in this version
]


def start_script_on_request(session: Session, brief_id: str) -> ScriptRequestOutcome:
    """Start writing a script for a passed board brief that has none, or whose script failed.

    One transaction. The brief's row is locked first, so two requests for the same brief run
    one after the other and the second sees the first's ``writing`` row. A failed script is
    reset to ``writing`` with its earlier results cleared (one row per brief, no history).
    """
    try:
        outcome = _start_script(session, brief_id)
        session.commit()
    except BaseException:
        session.rollback()
        raise
    return outcome


def _start_script(session: Session, brief_id: str) -> ScriptRequestOutcome:
    brief = session.execute(
        sa.select(col(BriefRow.origin), col(BriefRow.status), col(BriefRow.passed))
        .where(col(BriefRow.id) == brief_id)
        .with_for_update()
    ).first()
    if brief is None:
        return "no_such_brief"
    origin, status, passed = brief
    if origin != "api":
        return "experiment_brief"
    if status != "complete":
        return "brief_not_finished"
    if passed is not True:
        return "brief_not_passed"
    existing_status = session.execute(
        sa.select(col(ScriptRow.status)).where(col(ScriptRow.brief_id) == brief_id)
    ).scalar_one_or_none()
    if existing_status == "writing":
        return "already_writing"
    if existing_status == "ready":
        return "already_written"
    if existing_status == "failed":
        session.execute(_reset_failed_script_to_writing(brief_id))
        return "started"
    insert_writing_script_without_commit(session, brief_id)
    return "started"


def _reset_failed_script_to_writing(brief_id: str) -> sa.Update:
    return (
        update(ScriptRow)
        .where(col(ScriptRow.brief_id) == brief_id, col(ScriptRow.status) == "failed")
        .values(
            status="writing",
            script=None,
            storyboard_markdown=None,
            prompt_name=SCRIPT_RULES_PROMPT_NAME,
            prompt_version=None,
            model=None,
            failure_reason=None,
            cost_usd=None,
            duration_seconds=None,
            langfuse_trace_id=None,
            started_at=sa.func.now(),
            finished_at=None,
            updated_at=sa.func.now(),
        )
    )
