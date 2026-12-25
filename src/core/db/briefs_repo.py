"""Persistence for briefs, verdicts and events.

Every write is one unit of work: it commits when the function returns and rolls the session back
if anything raises. Status changes are guarded (``WHERE status = 'running'``) so a late writer can
never overwrite a finished brief.
"""

import os
import secrets
import threading
import time
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Literal

import sqlalchemy as sa
from pydantic import BaseModel, Field, JsonValue
from sqlmodel import Session, col, insert, select, update

from agents.research.pipeline.schemas import (
    GATED_QUESTION_SCHEMA_VERSION,
    GATED_SCHEMA_VERSION,
    QUESTION_SCHEMA_VERSION,
    SCHEMA_VERSION,
    AngleSource,
    Brief,
    GatedBrief,
)
from core.db.models import (
    BriefEventRow,
    BriefRow,
    PostDeliveryRow,
    PostRow,
    ScriptRow,
    SourcePageRow,
    VerdictRecordRow,
    VideoRow,
)
from core.db.post_deliveries_repo import (
    DeliveryRecord,
    list_deliveries_of_briefs,
    read_deliveries_of_brief,
)
from core.db.scripts_repo import ScriptStatus, insert_writing_script_without_commit
from core.db.videos_repo import VideoStatus, VideoStep

TopicType = Literal["evergreen", "current"]
Origin = Literal["api", "experiment"]
Status = Literal["running", "complete", "insufficient", "error"]
FinalStatus = Literal["complete", "insufficient", "error"]

_CROCKFORD = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
_RANDOM_BITS = 80
_id_lock = threading.Lock()
_last_ms = -1
_last_random = 0


def _encode_base32(value: int, length: int) -> str:
    chars: list[str] = []
    for _ in range(length):
        chars.append(_CROCKFORD[value & 31])
        value >>= 5
    return "".join(reversed(chars))


def new_brief_id() -> str:
    """Return ``b_`` plus a 26-character ULID (48-bit ms timestamp, 80 random bits).

    Monotonic within a process: IDs created in the same millisecond still sort in creation
    order, because the random part is incremented instead of redrawn.
    """
    global _last_ms, _last_random
    with _id_lock:
        now_ms = time.time_ns() // 1_000_000
        if now_ms > _last_ms:
            _last_ms = now_ms
            _last_random = int.from_bytes(os.urandom(10), "big") >> 1  # headroom for increments
        else:
            _last_random += 1 + secrets.randbelow(1 << 16)
            if _last_random >= 1 << _RANDOM_BITS:
                _last_ms += 1
                _last_random = 0
        return "b_" + _encode_base32((_last_ms << _RANDOM_BITS) | _last_random, 26)


ReasoningEffort = Literal["none", "low", "medium", "high"]


class StepPin(BaseModel):
    model: str
    provider: str
    reasoning_effort: ReasoningEffort = "low"


class Pins(BaseModel):
    """What produced a brief: model + provider per step, embedding model, Exa settings."""

    steps: dict[str, StepPin]
    embedding_model: str | None = None
    exa: dict[str, str | int | float | bool] = Field(default_factory=dict)


Outcome = Literal["kept", "unsure", "removed"]


class VerdictRow(BaseModel):
    """One verdict: the M1 format check (code), or one judge's verdict on one fact (M2, M3) or on
    the main answer's sentence (``claim_id`` "answer", which is never counted as a fact)."""

    criterion: Literal["M1", "M2", "M3"]
    source: Literal["code", "judge"]
    claim_id: str | None
    verdict: Literal["pass", "fail", "unsure"] | None  # None on a judge row: refused or cut off
    reason: str | None
    rulebook_version: int
    # Judge rows only (NULL on code rows):
    judge_model: str | None = None
    judge_provider: str | None = None  # None for Jev
    prompt_version: str | None = None  # e.g. "simone/judge-true@1"; None for Jev
    judge_sources: JsonValue | None = None
    outcome: Outcome | None = None  # None only on an error brief, or on the answer's own rows
    fact: JsonValue | None = None  # snapshot of the fact as judged


class BriefSummary(BaseModel):
    id: str
    topic: str
    origin: Origin
    topic_type: TopicType | None
    status: Status
    passed: bool | None
    error_detail: str | None
    schema_version: int
    rulebook_version: int | None
    created_at: datetime
    updated_at: datetime
    finished_at: datetime | None = None  # when the run ended; None: running, or unknown
    judged_with: dict[str, JsonValue] | None = None  # None: the facts were not judged
    current_step: str | None = None  # the board step key while running; else None
    fact_count: int | None = None  # facts in the stored brief; None when there is none
    script_status: ScriptStatus | None = None  # None: the brief has no script
    script_failure_reason: str | None = None  # plain words, when the script failed
    script_started_at: datetime | None = None
    script_finished_at: datetime | None = None  # None while it is being written
    # The brief's video, when it has one (``videos_repo``); all None otherwise.
    video_status: VideoStatus | None = None
    video_step: VideoStep | None = None  # the step it is on, while making
    video_chapters_done: int | None = None
    video_chapter_count: int | None = None
    video_failure_reason: str | None = None  # plain words, when it failed
    video_path: str | None = None  # the saved file, once ready
    video_stop_requested: bool | None = None  # the owner pressed Stop while it was being made
    video_started_at: datetime | None = None  # the latest try's
    video_finished_at: datetime | None = None  # None while it waits or is being made
    video_earlier_tries_seconds: float | None = None
    video_cost_usd: Decimal | None = None  # every try of the video alone, in dollars; no drafts
    # The video's post (``posts_repo``): what its drafts cost so far (None: no post), whether a
    # draft is being written right now, and how sending it to each platform is going.
    post_draft_cost_usd: Decimal | None = None
    is_writing_post: bool = False
    post_deliveries: tuple[DeliveryRecord, ...] = ()
    # The question the brief answers, once known (``set_angle``); None on old briefs.
    angle_question: str | None = None
    angle_source: AngleSource | None = None
    angle_attempt: int | None = None  # 1, or 2 for Simone's second angle
    first_angle_question: str | None = None  # set when a second angle was tried
    first_angle_failure: str | None = None  # plain words: why the first angle didn't work
    # The board's Issues column and the owner's note (``move_brief_to_issues``,
    # ``save_owner_note``): None when the card is not in Issues, or has no note.
    moved_to_issues_at: datetime | None = None
    owner_note: str | None = None
    owner_note_addressed: bool = False


class BriefRecord(BriefSummary):
    pins: Pins | None
    brief: GatedBrief | None  # every v1 document is also a valid v2 one
    verdicts: list[VerdictRow] = Field(default_factory=list)


@dataclass(frozen=True)
class Judged:
    """What the judges gate adds to a final save, written in the same transaction."""

    verdicts: list[VerdictRow]  # one judge row per fact per judge, then the main answer's own
    event: dict[str, JsonValue]  # the ``judged`` event's detail
    judged_with: dict[str, JsonValue]  # the judge versions, stored on the brief


@dataclass(frozen=True)
class Page[T]:
    items: list[T]
    next_cursor: str | None


@contextmanager
def _unit_of_work(session: Session) -> Iterator[None]:
    """Commit when the block succeeds; roll the session back and re-raise when it does not."""
    try:
        yield
        session.commit()
    except BaseException:
        session.rollback()
        raise


def create_running_brief(session: Session, *, topic: str, origin: Origin, forced: bool) -> str:
    """Insert a ``running`` brief and its ``created`` event; return the new ID.

    ``forced`` is accepted for the final contract but not stored: the ``forced`` column arrives
    with feature 8.
    """
    del forced
    with _unit_of_work(session):
        brief_id = insert_running_brief_without_commit(session, topic=topic, origin=origin)
    return brief_id


def insert_running_brief_without_commit(session: Session, *, topic: str, origin: Origin) -> str:
    """Insert a ``running`` brief and its ``created`` event without committing; return its ID.
    The caller's transaction commits it."""
    brief_id = new_brief_id()
    session.execute(
        insert(BriefRow).values(
            id=brief_id,
            topic=topic,
            origin=origin,
            status="running",
            schema_version=SCHEMA_VERSION,
            heartbeat_at=sa.func.now(),
        )
    )
    session.execute(insert(BriefEventRow).values(brief_id=brief_id, kind="created"))
    return brief_id


RetryResearchOutcome = Literal[
    "started",  # a new running brief took the failed one's place; the caller submits its run
    "no_such_brief",
    "experiment_brief",  # made by an experiment, not shown on the board
    "still_running",  # its research hasn't finished yet
    "brief_passed",  # it passed its checks, so there is nothing to retry
    "already_retried",  # an earlier Retry already replaced it
]


@dataclass(frozen=True)
class RetryResearchResult:
    """What happened when the board's Retry asked to research a failed brief again: ``started``
    (with the new brief's id and topic) or why it was refused."""

    outcome: RetryResearchOutcome
    new_brief_id: str | None = None  # only when ``started``
    topic: str | None = None  # only when ``started``


def retry_failed_research(session: Session, failed_brief_id: str) -> RetryResearchResult:
    """The board's Retry on a research card that didn't pass: insert a new running brief on the
    same topic and point the failed brief at it (``retried_as_brief_id``), which takes the
    failed brief off the board. The failed brief is kept, with its verdicts. Only board briefs
    that finished without passing can be retried, and only once.

    One transaction. The failed brief's row is locked first, so two presses of Retry run one
    after the other and the second sees ``already_retried``.
    """
    with _unit_of_work(session):
        failed_brief_row = session.execute(
            sa.select(
                col(BriefRow.topic),
                col(BriefRow.origin),
                col(BriefRow.status),
                col(BriefRow.passed),
                col(BriefRow.retried_as_brief_id),
                col(BriefRow.moved_to_issues_at),
                col(BriefRow.owner_note),
                col(BriefRow.owner_note_addressed),
            )
            .where(col(BriefRow.id) == failed_brief_id)
            .with_for_update()
        ).first()
        if failed_brief_row is None:
            return RetryResearchResult("no_such_brief")
        (
            topic,
            origin,
            status,
            passed,
            already_retried_as,
            moved_to_issues_at,
            owner_note,
            owner_note_addressed,
        ) = failed_brief_row
        if origin != "api":
            return RetryResearchResult("experiment_brief")
        if status == "running":
            return RetryResearchResult("still_running")
        if passed is True:
            return RetryResearchResult("brief_passed")
        if already_retried_as is not None:
            return RetryResearchResult("already_retried")
        new_brief_id = insert_running_brief_without_commit(session, topic=topic, origin="api")
        _carry_issues_flag_and_note_to_retried_brief(
            session,
            new_brief_id,
            moved_to_issues_at=moved_to_issues_at,
            owner_note=owner_note,
            owner_note_addressed=owner_note_addressed,
        )
        session.execute(
            update(BriefRow)
            .where(col(BriefRow.id) == failed_brief_id)
            .values(retried_as_brief_id=new_brief_id, updated_at=sa.func.now())
        )
    return RetryResearchResult("started", new_brief_id=new_brief_id, topic=topic)


def _carry_issues_flag_and_note_to_retried_brief(
    session: Session,
    new_brief_id: str,
    *,
    moved_to_issues_at: datetime | None,
    owner_note: str | None,
    owner_note_addressed: bool,
) -> None:
    """Give the new run's brief the failed brief's Issues flag and owner's note. The new card
    takes the failed card's place, so without this Retry would lose the note and take the card
    out of Issues. Runs inside the caller's transaction."""
    session.execute(
        update(BriefRow)
        .where(col(BriefRow.id) == new_brief_id)
        .values(
            moved_to_issues_at=moved_to_issues_at,
            owner_note=owner_note,
            owner_note_addressed=owner_note_addressed,
        )
    )


def move_brief_to_issues(session: Session, brief_id: str) -> bool:
    """The board's Move to Issues: put the brief's card in the Issues column, where it stays.
    Pressing it again keeps the first time it was moved. ``False`` when there is no such
    brief."""
    stmt = (
        update(BriefRow)
        .where(col(BriefRow.id) == brief_id)
        .values(
            moved_to_issues_at=sa.func.coalesce(col(BriefRow.moved_to_issues_at), sa.func.now()),
            updated_at=sa.func.now(),
        )
        .returning(col(BriefRow.id))
    )
    with _unit_of_work(session):
        moved: str | None = session.execute(stmt).scalar_one_or_none()
    return moved is not None


def save_owner_note(session: Session, brief_id: str, *, text: str, addressed: bool) -> bool:
    """Save the owner's one note on a brief's card and whether it was addressed. The text is
    trimmed; an empty note clears the note, and a cleared note can't be addressed. ``False``
    when there is no such brief."""
    note = text.strip() or None
    stmt = (
        update(BriefRow)
        .where(col(BriefRow.id) == brief_id)
        .values(
            owner_note=note,
            owner_note_addressed=addressed and note is not None,
            updated_at=sa.func.now(),
        )
        .returning(col(BriefRow.id))
    )
    with _unit_of_work(session):
        saved: str | None = session.execute(stmt).scalar_one_or_none()
    return saved is not None


def set_topic_type(session: Session, brief_id: str, topic_type: TopicType) -> bool:
    """Set the planned topic type; ``False`` when the brief is not running."""
    stmt = (
        update(BriefRow)
        .where(col(BriefRow.id) == brief_id, col(BriefRow.status) == "running")
        .values(topic_type=topic_type, updated_at=sa.func.now())
        .returning(col(BriefRow.id))
    )
    with _unit_of_work(session):
        updated: str | None = session.execute(stmt).scalar_one_or_none()
    return updated is not None


def set_angle(
    session: Session, brief_id: str, question: str, source: AngleSource, attempt: int
) -> bool:
    """Save the question the brief is researched to answer, who asked it and which attempt it
    is, as soon as it is known; ``False`` when the brief is not running."""
    stmt = (
        update(BriefRow)
        .where(col(BriefRow.id) == brief_id, col(BriefRow.status) == "running")
        .values(
            angle_question=question,
            angle_source=source,
            angle_attempt=attempt,
            updated_at=sa.func.now(),
        )
        .returning(col(BriefRow.id))
    )
    with _unit_of_work(session):
        updated: str | None = session.execute(stmt).scalar_one_or_none()
    return updated is not None


def set_second_angle(
    session: Session, brief_id: str, question: str, first_question: str, first_failure: str
) -> bool:
    """Save Simone's second angle (ADR 0042) in one update: the new question (Simone's, attempt
    2) and the first question with why it didn't work, in plain words, so the board can show
    both. ``False`` when the brief is not running."""
    stmt = (
        update(BriefRow)
        .where(col(BriefRow.id) == brief_id, col(BriefRow.status) == "running")
        .values(
            angle_question=question,
            angle_source="simone",
            angle_attempt=2,
            first_angle_question=first_question,
            first_angle_failure=first_failure,
            updated_at=sa.func.now(),
        )
        .returning(col(BriefRow.id))
    )
    with _unit_of_work(session):
        updated: str | None = session.execute(stmt).scalar_one_or_none()
    return updated is not None


def set_langfuse_trace_id(session: Session, brief_id: str, trace_id: str) -> bool:
    """Record the run's Langfuse trace id; ``False`` when the brief is not running."""
    stmt = (
        update(BriefRow)
        .where(col(BriefRow.id) == brief_id, col(BriefRow.status) == "running")
        .values(langfuse_trace_id=trace_id, updated_at=sa.func.now())
        .returning(col(BriefRow.id))
    )
    with _unit_of_work(session):
        updated: str | None = session.execute(stmt).scalar_one_or_none()
    return updated is not None


def set_current_step(session: Session, brief_id: str, step: str) -> bool:
    """Record the board step the run has started (``agents.research.pipeline.steps``); ``False``
    when the brief is not running."""
    stmt = (
        update(BriefRow)
        .where(col(BriefRow.id) == brief_id, col(BriefRow.status) == "running")
        .values(current_step=step, updated_at=sa.func.now())
        .returning(col(BriefRow.id))
    )
    with _unit_of_work(session):
        updated: str | None = session.execute(stmt).scalar_one_or_none()
    return updated is not None


def finish_brief(
    session: Session,
    brief_id: str,
    *,
    status: FinalStatus,
    passed: bool | None,
    brief: Brief | None,
    error_detail: str | None,
    rulebook_version: int | None,
    pins: Pins,
    judged: Judged | None = None,
    verdicts: Sequence[VerdictRow] = (),
) -> bool:
    """Finish a running brief and write its ``status_changed`` event in one transaction.

    With ``judged`` (the gate ran), its judge rows, ``judged`` event and ``judged_with`` go in the
    same transaction. ``verdicts`` are rows saved without that: the facts were not judged, but the
    main answer was. Returns ``False`` (writing nothing) when the brief is not running. A
    database CHECK violation (e.g. ``complete`` without ``passed``/``brief``) raises
    ``IntegrityError`` and rolls everything back.
    """
    stmt = (
        update(BriefRow)
        .where(col(BriefRow.id) == brief_id, col(BriefRow.status) == "running")
        .values(
            status=status,
            passed=passed,
            brief=brief.model_dump(mode="json") if brief is not None else None,
            error_detail=error_detail,
            rulebook_version=rulebook_version,
            pins=pins.model_dump(mode="json"),
            judged_with=judged.judged_with if judged is not None else None,
            heartbeat_at=None,
            current_step=None,
            finished_at=sa.func.now(),  # once: the update is guarded to running briefs
            updated_at=sa.func.now(),
        )
        .returning(col(BriefRow.id))
    )
    with _unit_of_work(session):
        updated: str | None = session.execute(stmt).scalar_one_or_none()
        if updated is None:
            return False
        _insert_verdict_rows(session, brief_id, list(verdicts))
        _insert_judged(session, brief_id, judged)
        session.execute(
            insert(BriefEventRow).values(
                brief_id=brief_id, kind="status_changed", detail={"from": "running", "to": status}
            )
        )
    return True


INTERRUPTED = "interrupted"


def interrupt_running_api_briefs(session: Session, *, pins: Pins) -> list[str]:
    """Mark every ``api`` brief still ``running`` as ``error: interrupted``, each with its
    ``status_changed`` event, in one transaction. Returns their ids, oldest first.

    For API startup only: API runs live inside the server process, so a starting server is
    running none of them. Experiment briefs are left alone (their scripts may be running).
    """
    stmt = (
        update(BriefRow)
        .where(col(BriefRow.origin) == "api", col(BriefRow.status) == "running")
        .values(
            status="error",
            passed=None,
            brief=None,
            error_detail=INTERRUPTED,
            rulebook_version=None,
            pins=pins.model_dump(mode="json"),
            judged_with=None,
            heartbeat_at=None,
            current_step=None,
            finished_at=sa.func.now(),  # once: the update is guarded to running briefs
            updated_at=sa.func.now(),
        )
        .returning(col(BriefRow.id))
    )
    with _unit_of_work(session):
        interrupted = sorted(str(r[0]) for r in session.execute(stmt).all())
        if interrupted:
            session.execute(
                insert(BriefEventRow),
                [
                    {
                        "brief_id": brief_id,
                        "kind": "status_changed",
                        "detail": {"from": "running", "to": "error"},
                    }
                    for brief_id in interrupted
                ],
            )
    return interrupted


def _insert_verdict_rows(session: Session, brief_id: str, verdicts: list[VerdictRow]) -> None:
    if not verdicts:
        return
    session.execute(
        insert(VerdictRecordRow),
        [
            {
                "brief_id": brief_id,
                "criterion": v.criterion,
                "source": v.source,
                "claim_id": v.claim_id,
                "verdict": v.verdict,
                "reason": v.reason,
                "rulebook_version": v.rulebook_version,
                "judge_model": v.judge_model,
                "judge_provider": v.judge_provider,
                "prompt_version": v.prompt_version,
                "judge_sources": v.judge_sources,
                "outcome": v.outcome,
                "fact": v.fact,
            }
            for v in verdicts
        ],
    )


def _insert_judged(session: Session, brief_id: str, judged: Judged | None) -> None:
    """The gate's judge rows and its ``judged`` event (nothing when the gate did not run)."""
    if judged is None:
        return
    _insert_verdict_rows(session, brief_id, judged.verdicts)
    session.execute(
        insert(BriefEventRow).values(brief_id=brief_id, kind="judged", detail=judged.event)
    )


def insert_verdicts(session: Session, brief_id: str, verdicts: list[VerdictRow]) -> None:
    """Insert verdict rows for a brief in one transaction."""
    with _unit_of_work(session):
        _insert_verdict_rows(session, brief_id, verdicts)


def stored_schema_version(brief: Brief | GatedBrief) -> int:
    """1 or 2 for a brief without a question (ungated, gated), as before; 3 or 4 for one that
    answers a question (ungated: experiments; gated: the board)."""
    gated = isinstance(brief, GatedBrief)
    if brief.angle_question is None:
        return GATED_SCHEMA_VERSION if gated else SCHEMA_VERSION
    return GATED_QUESTION_SCHEMA_VERSION if gated else QUESTION_SCHEMA_VERSION


def complete_brief(
    session: Session,
    brief_id: str,
    *,
    brief: Brief | GatedBrief,
    passed: bool,
    verdicts: list[VerdictRow],
    rulebook_version: int,
    pins: Pins,
    judged: Judged | None = None,
) -> bool:
    """Complete a running brief: status update, verdict rows and event in one transaction.

    The stored schema version says whether the brief was gated and whether it answers a
    question (``stored_schema_version``). With ``judged`` (the gate ran),
    its judge rows, ``judged`` event and ``judged_with`` go in the same transaction. A passed
    board brief (origin ``api``) also gets its ``writing`` script row in that transaction, so it
    never looks as if it has no script (ADR 0039); the server submits the script job after the
    run returns. Returns ``False`` (writing nothing) when the brief is not running. Any database
    failure rolls everything back and re-raises.
    """
    schema_version = stored_schema_version(brief)
    stmt = (
        update(BriefRow)
        .where(col(BriefRow.id) == brief_id, col(BriefRow.status) == "running")
        .values(
            status="complete",
            passed=passed,
            brief=brief.model_dump(mode="json"),
            schema_version=schema_version,
            error_detail=None,
            rulebook_version=rulebook_version,
            pins=pins.model_dump(mode="json"),
            judged_with=judged.judged_with if judged is not None else None,
            heartbeat_at=None,
            current_step=None,
            finished_at=sa.func.now(),  # once: the update is guarded to running briefs
            updated_at=sa.func.now(),
        )
        .returning(col(BriefRow.origin))
    )
    with _unit_of_work(session):
        origin: str | None = session.execute(stmt).scalar_one_or_none()
        if origin is None:
            return False
        _insert_verdict_rows(session, brief_id, verdicts)
        _insert_judged(session, brief_id, judged)
        if origin == "api" and passed:
            insert_writing_script_without_commit(session, brief_id)
        session.execute(
            insert(BriefEventRow).values(
                brief_id=brief_id,
                kind="status_changed",
                detail={"from": "running", "to": "complete"},
            )
        )
    return True


def get_brief(session: Session, brief_id: str) -> BriefRecord | None:
    """Fetch one brief with its verdicts, or ``None``."""
    # populate_existing: always read the database's current row, never a stale session copy.
    row = session.exec(
        select(BriefRow)
        .where(col(BriefRow.id) == brief_id)
        .execution_options(populate_existing=True)
    ).one_or_none()
    if row is None:
        return None
    record = BriefRecord.model_validate(row, from_attributes=True)
    record.fact_count = len(record.brief.claims) if record.brief is not None else None
    verdict_rows = session.exec(
        select(VerdictRecordRow)
        .where(col(VerdictRecordRow.brief_id) == brief_id)
        .order_by(col(VerdictRecordRow.id))
        .execution_options(populate_existing=True)
    ).all()
    record.verdicts = [VerdictRow.model_validate(v, from_attributes=True) for v in verdict_rows]
    script = session.execute(
        sa.select(*_script_columns()).where(col(ScriptRow.brief_id) == brief_id)
    ).first()
    if script is not None:
        record = record.model_copy(update=dict(script._mapping))
    video = session.execute(
        sa.select(*_video_columns()).where(col(VideoRow.brief_id) == brief_id)
    ).first()
    if video is not None:
        record = record.model_copy(update=dict(video._mapping))
    post = session.execute(
        sa.select(*_post_columns())
        .select_from(VideoRow)
        .join(PostRow, col(PostRow.video_id) == col(VideoRow.id))
        .where(col(VideoRow.brief_id) == brief_id)
    ).first()
    if post is not None:
        record = record.model_copy(update=dict(post._mapping))
    record.post_deliveries = read_deliveries_of_brief(session, brief_id)
    return record


def _post_columns() -> tuple[sa.Label[Decimal], sa.Label[bool]]:
    """The post's columns a brief's card needs, named as ``BriefSummary``'s fields. They need the
    post joined in through its video."""
    return (
        col(PostRow.draft_cost_usd).label("post_draft_cost_usd"),
        sa.func.coalesce(col(PostRow.draft_status) == "writing", False).label("is_writing_post"),
    )


def _script_columns() -> list[sa.Label[object]]:
    """The script's columns a brief's card needs, named as ``BriefSummary``'s fields."""
    return [
        col(ScriptRow.status).label("script_status"),
        col(ScriptRow.failure_reason).label("script_failure_reason"),
        col(ScriptRow.started_at).label("script_started_at"),
        col(ScriptRow.finished_at).label("script_finished_at"),
    ]


def _video_columns() -> list[sa.Label[object]]:
    """The video's columns a brief's card needs, named as ``BriefSummary``'s fields."""
    return [
        col(VideoRow.status).label("video_status"),
        col(VideoRow.current_step).label("video_step"),
        col(VideoRow.chapters_done).label("video_chapters_done"),
        col(VideoRow.chapter_count).label("video_chapter_count"),
        col(VideoRow.failure_reason).label("video_failure_reason"),
        col(VideoRow.video_path).label("video_path"),
        col(VideoRow.stop_requested).label("video_stop_requested"),
        col(VideoRow.cost_usd).label("video_cost_usd"),
        col(VideoRow.started_at).label("video_started_at"),
        col(VideoRow.finished_at).label("video_finished_at"),
        col(VideoRow.earlier_tries_seconds).label("video_earlier_tries_seconds"),
    ]


@dataclass(frozen=True)
class StoredBriefDocument:
    """A brief's topic and its document exactly as stored (JSON data, not a ``GatedBrief``)."""

    topic: str
    brief_json: JsonValue


def get_stored_brief_document(session: Session, brief_id: str) -> StoredBriefDocument | None:
    """The brief's stored JSON, for the scriptwriter, which validates it itself; ``None`` when
    there is no such brief or it has no document."""
    row = session.execute(
        sa.select(col(BriefRow.topic), col(BriefRow.brief)).where(col(BriefRow.id) == brief_id)
    ).first()
    if row is None or row[1] is None:
        return None
    return StoredBriefDocument(topic=str(row[0]), brief_json=row[1])


@dataclass(frozen=True)
class SourcePage:
    """One source's page text, as Simone read it."""

    source_id: str
    url: str
    text: str


def save_source_pages(session: Session, brief_id: str, pages: list[SourcePage]) -> None:
    """Save the page text of each source of a run, replacing any saved earlier for it."""
    with _unit_of_work(session):
        session.execute(sa.delete(SourcePageRow).where(col(SourcePageRow.brief_id) == brief_id))
        if pages:
            session.execute(
                insert(SourcePageRow).values(
                    [
                        {
                            "brief_id": brief_id,
                            "source_id": p.source_id,
                            "url": p.url,
                            "text": p.text,
                        }
                        for p in pages
                    ]
                )
            )


def add_source_pages(session: Session, brief_id: str, pages: list[SourcePage]) -> None:
    """Add more sources' page text to a run, keeping the pages already saved (the second
    research continues the first research's source numbers, so no id clashes)."""
    if not pages:
        return
    with _unit_of_work(session):
        session.execute(
            insert(SourcePageRow).values(
                [
                    {"brief_id": brief_id, "source_id": p.source_id, "url": p.url, "text": p.text}
                    for p in pages
                ]
            )
        )


def get_source_pages(session: Session, brief_id: str) -> dict[str, SourcePage]:
    """The saved page text of a run, by source id (empty when none was saved)."""
    rows = session.exec(select(SourcePageRow).where(col(SourcePageRow.brief_id) == brief_id)).all()
    return {r.source_id: SourcePage(r.source_id, r.url, r.text) for r in rows}


def get_source_urls(session: Session, brief_id: str) -> dict[str, str]:
    """The URL of each source of a run, by source id, without its page text."""
    rows = session.execute(
        sa.select(col(SourcePageRow.source_id), col(SourcePageRow.url)).where(
            col(SourcePageRow.brief_id) == brief_id
        )
    ).all()
    return {str(r[0]): str(r[1]) for r in rows}


def get_brief_by_langfuse_trace_id(session: Session, trace_id: str) -> BriefRecord | None:
    """The brief whose run has this Langfuse trace id, or ``None``.

    An experiment item's output holds the brief, not its id, so the stress dataset builder finds
    each topic's brief through the trace the item ran in.
    """
    brief_id = session.exec(
        select(BriefRow.id).where(col(BriefRow.langfuse_trace_id) == trace_id)
    ).first()
    return None if brief_id is None else get_brief(session, brief_id)


def get_source_pages_for_trace(session: Session, trace_id: str) -> dict[str, SourcePage]:
    """The saved page text of the run with this Langfuse trace id (empty when none was saved)."""
    brief_id = session.exec(
        select(BriefRow.id).where(col(BriefRow.langfuse_trace_id) == trace_id)
    ).first()
    return {} if brief_id is None else get_source_pages(session, brief_id)


def _is_being_posted_to_any_platform() -> sa.ColumnElement[bool]:
    """Needs the post joined in. ``EXISTS``, not a join: two deliveries must not make two cards."""
    return sa.exists().where(
        col(PostDeliveryRow.post_id) == col(PostRow.id),
        col(PostDeliveryRow.status) == "posting",
    )


def list_briefs(
    session: Session,
    *,
    status: Status | None = None,
    passed: bool | None = None,
    origin: Origin = "api",
    limit: int = 50,
    cursor: str | None = None,
    active: bool = False,
) -> Page[BriefSummary]:
    """List briefs newest first, each with its script's and video's status. ``cursor`` is the
    ``next_cursor`` of the previous page. ``active`` keeps only the briefs with something in
    progress: research running, a script being written, a video waiting or being made, a post's
    draft being written, or a video being posted to any platform (what the board polls). Briefs
    that were retried (``retried_as_brief_id`` set) are left out: the new run's card takes their
    place."""
    # Summary columns only: the brief document and pins stay in the database (its facts are
    # counted there).
    claims = col(BriefRow.brief).op("->")("claims")
    fact_count = sa.case(
        (sa.func.jsonb_typeof(claims) == "array", sa.func.jsonb_array_length(claims)),
        else_=None,
    ).label("fact_count")
    stmt = sa.select(
        col(BriefRow.id),
        col(BriefRow.topic),
        col(BriefRow.origin),
        col(BriefRow.topic_type),
        col(BriefRow.status),
        col(BriefRow.passed),
        col(BriefRow.error_detail),
        col(BriefRow.schema_version),
        col(BriefRow.rulebook_version),
        col(BriefRow.created_at),
        col(BriefRow.updated_at),
        col(BriefRow.finished_at),
        col(BriefRow.judged_with),
        col(BriefRow.current_step),
        col(BriefRow.angle_question),
        col(BriefRow.angle_source),
        col(BriefRow.angle_attempt),
        col(BriefRow.first_angle_question),
        col(BriefRow.first_angle_failure),
        col(BriefRow.moved_to_issues_at),
        col(BriefRow.owner_note),
        col(BriefRow.owner_note_addressed),
        fact_count,
        *_script_columns(),
        *_video_columns(),
        *_post_columns(),
    )
    stmt = stmt.select_from(
        sa.outerjoin(BriefRow, ScriptRow, col(ScriptRow.brief_id) == col(BriefRow.id))
        .outerjoin(VideoRow, col(VideoRow.brief_id) == col(BriefRow.id))
        .outerjoin(PostRow, col(PostRow.video_id) == col(VideoRow.id))
    ).where(
        col(BriefRow.origin) == origin,
        col(BriefRow.retried_as_brief_id).is_(
            None
        ),  # skip retried briefs: their new run replaces them
    )
    if active:
        stmt = stmt.where(
            sa.or_(
                col(BriefRow.status) == "running",
                col(ScriptRow.status) == "writing",
                col(VideoRow.status).in_(("waiting", "making")),
                col(PostRow.draft_status) == "writing",
                _is_being_posted_to_any_platform(),
            )
        )
    if status is not None:
        stmt = stmt.where(col(BriefRow.status) == status)
    if passed is not None:
        stmt = stmt.where(col(BriefRow.passed) == passed)
    if cursor is not None:
        stmt = stmt.where(col(BriefRow.id) < cursor)
    rows = session.execute(stmt.order_by(col(BriefRow.id).desc()).limit(limit + 1)).all()
    items = [BriefSummary.model_validate(r._mapping) for r in rows[:limit]]
    deliveries_by_brief = list_deliveries_of_briefs(session, [item.id for item in items])
    for item in items:
        item.post_deliveries = deliveries_by_brief.get(item.id, ())
    next_cursor = items[-1].id if len(rows) > limit and items else None
    return Page(items=items, next_cursor=next_cursor)


# --- API briefs that passed before the judges gate existed ---------------------------------

PASSED_BEFORE_GATE = "passed before the gate existed"
# The reason a retired brief shows on the board (its card shows "Retired: ..." text as it is).
RETIRED_DETAIL = "Retired: made before fact-checking existed"


@dataclass(frozen=True)
class UngatedBrief:
    id: str
    topic: str


def _ungated_passed() -> list[sa.ColumnElement[bool]]:
    """An API brief that is complete and passed, but whose facts were never judged."""
    return [
        col(BriefRow.origin) == "api",
        col(BriefRow.status) == "complete",
        col(BriefRow.passed).is_(True),
        col(BriefRow.judged_with).is_(None),
    ]


def list_ungated_passed_briefs(session: Session) -> list[UngatedBrief]:
    """API briefs that passed before the gate existed (complete, passed, not judged), oldest
    first."""
    rows = session.execute(
        sa.select(col(BriefRow.id), col(BriefRow.topic))
        .where(*_ungated_passed())
        .order_by(col(BriefRow.id))
    ).all()
    return [UngatedBrief(str(r[0]), str(r[1])) for r in rows]


def unpass_ungated_briefs(
    session: Session, brief_ids: Sequence[str], *, reason: str
) -> list[UngatedBrief]:
    """Set ``passed = false`` and the retired reason (``RETIRED_DETAIL``) on those of
    ``brief_ids`` that are still ungated passed API briefs, each with a ``status_changed`` event,
    in one transaction. Returns the briefs changed
    (oldest first); any other id is left alone."""
    if not brief_ids:
        return []
    stmt = (
        update(BriefRow)
        .where(col(BriefRow.id).in_(list(brief_ids)), *_ungated_passed())
        .values(passed=False, error_detail=RETIRED_DETAIL, updated_at=sa.func.now())
        .returning(col(BriefRow.id), col(BriefRow.topic))
    )
    with _unit_of_work(session):
        changed = sorted(
            (UngatedBrief(str(r[0]), str(r[1])) for r in session.execute(stmt).all()),
            key=lambda b: b.id,
        )
        if changed:
            session.execute(
                insert(BriefEventRow),
                [
                    {
                        "brief_id": b.id,
                        "kind": "status_changed",
                        "detail": {
                            "from": "complete",
                            "to": "complete",
                            "passed": "true→false",
                            "reason": reason,
                        },
                    }
                    for b in changed
                ],
            )
    return changed
