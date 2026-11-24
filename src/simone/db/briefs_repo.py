"""Persistence for briefs, verdicts and events.

Every write that must be atomic runs in ``with conn.transaction():``. Status changes are guarded
(``WHERE status = 'running'``) so a late writer can never overwrite a finished brief.
"""

import os
import secrets
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from psycopg.rows import class_row
from psycopg.types.json import Jsonb
from pydantic import BaseModel, Field

from simone.db.connection import Conn
from simone.pipeline.schemas import SCHEMA_VERSION, Brief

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


class StepPin(BaseModel):
    model: str
    provider: str


class Pins(BaseModel):
    """What produced a brief: model + provider per step, embedding model, Exa settings."""

    steps: dict[str, StepPin]
    embedding_model: str | None = None
    exa: dict[str, str | int | float | bool] = Field(default_factory=dict)


class VerdictRow(BaseModel):
    criterion: Literal["M1", "M3"]
    source: Literal["code"]
    claim_id: str | None
    verdict: Literal["pass", "fail"]
    reason: str | None
    rulebook_version: int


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


class BriefRecord(BriefSummary):
    pins: Pins | None
    brief: Brief | None
    verdicts: list[VerdictRow] = Field(default_factory=list)


@dataclass(frozen=True)
class Page[T]:
    items: list[T]
    next_cursor: str | None


def create_running_brief(conn: Conn, *, topic: str, origin: Origin, forced: bool) -> str:
    """Insert a ``running`` brief and its ``created`` event; return the new ID.

    ``forced`` is accepted for the final contract but not stored: the ``forced`` column arrives
    with feature 8.
    """
    del forced
    brief_id = new_brief_id()
    with conn.transaction():
        conn.execute(
            "INSERT INTO briefs (id, topic, origin, status, schema_version, heartbeat_at) "
            "VALUES (%s, %s, %s, 'running', %s, now())",
            (brief_id, topic, origin, SCHEMA_VERSION),
        )
        conn.execute(
            "INSERT INTO brief_events (brief_id, kind) VALUES (%s, 'created')", (brief_id,)
        )
    return brief_id


def set_topic_type(conn: Conn, brief_id: str, topic_type: TopicType) -> bool:
    """Set the planned topic type; ``False`` when the brief is not running."""
    cur = conn.execute(
        "UPDATE briefs SET topic_type = %s, updated_at = now() "
        "WHERE id = %s AND status = 'running'",
        (topic_type, brief_id),
    )
    return cur.rowcount == 1


def finish_brief(
    conn: Conn,
    brief_id: str,
    *,
    status: FinalStatus,
    passed: bool | None,
    brief: Brief | None,
    error_detail: str | None,
    rulebook_version: int | None,
    pins: Pins,
) -> bool:
    """Finish a running brief and write its ``status_changed`` event in one transaction.

    Returns ``False`` (writing nothing) when the brief is not running. A database CHECK violation
    (e.g. ``complete`` without ``passed``/``brief``) raises and rolls everything back.
    """
    brief_json = Jsonb(brief.model_dump(mode="json")) if brief is not None else None
    with conn.transaction():
        cur = conn.execute(
            "UPDATE briefs SET status = %s, passed = %s, brief = %s, error_detail = %s, "
            "rulebook_version = %s, pins = %s, heartbeat_at = NULL, updated_at = now() "
            "WHERE id = %s AND status = 'running'",
            (
                status,
                passed,
                brief_json,
                error_detail,
                rulebook_version,
                Jsonb(pins.model_dump(mode="json")),
                brief_id,
            ),
        )
        if cur.rowcount != 1:
            return False
        conn.execute(
            "INSERT INTO brief_events (brief_id, kind, detail) VALUES (%s, 'status_changed', %s)",
            (brief_id, Jsonb({"from": "running", "to": status})),
        )
    return True


def insert_verdicts(conn: Conn, brief_id: str, verdicts: list[VerdictRow]) -> None:
    """Insert verdict rows for a brief in one transaction."""
    with conn.transaction(), conn.cursor() as cur:
        cur.executemany(
            "INSERT INTO verdicts (brief_id, criterion, source, claim_id, verdict, reason, "
            "rulebook_version) VALUES (%s, %s, %s, %s, %s, %s, %s)",
            [
                (
                    brief_id,
                    v.criterion,
                    v.source,
                    v.claim_id,
                    v.verdict,
                    v.reason,
                    v.rulebook_version,
                )
                for v in verdicts
            ],
        )


def get_brief(conn: Conn, brief_id: str) -> BriefRecord | None:
    """Fetch one brief with its verdicts, or ``None``."""
    with conn.cursor(row_factory=class_row(BriefRecord)) as cur:
        cur.execute(
            "SELECT id, topic, origin::text AS origin, topic_type::text AS topic_type, "
            "status::text AS status, passed, error_detail, schema_version, rulebook_version, "
            "created_at, updated_at, pins, brief "
            "FROM briefs WHERE id = %s",
            (brief_id,),
        )
        record = cur.fetchone()
    if record is None:
        return None
    with conn.cursor(row_factory=class_row(VerdictRow)) as cur:
        cur.execute(
            "SELECT criterion, source, claim_id, verdict, reason, rulebook_version "
            "FROM verdicts WHERE brief_id = %s ORDER BY id",
            (brief_id,),
        )
        record.verdicts = cur.fetchall()
    return record


def list_briefs(
    conn: Conn,
    *,
    status: Status | None = None,
    passed: bool | None = None,
    origin: Origin = "api",
    limit: int = 50,
    cursor: str | None = None,
) -> Page[BriefSummary]:
    """List briefs newest first. ``cursor`` is the ``next_cursor`` of the previous page."""
    with conn.cursor(row_factory=class_row(BriefSummary)) as cur:
        cur.execute(
            "SELECT id, topic, origin::text AS origin, topic_type::text AS topic_type, "
            "status::text AS status, passed, error_detail, schema_version, rulebook_version, "
            "created_at, updated_at FROM briefs "
            "WHERE origin = %(origin)s "
            "AND (%(status)s::text IS NULL OR status::text = %(status)s::text) "
            "AND (%(passed)s::boolean IS NULL OR passed = %(passed)s::boolean) "
            "AND (%(cursor)s::text IS NULL OR id < %(cursor)s::text) "
            "ORDER BY id DESC LIMIT %(fetch)s",
            {
                "origin": origin,
                "status": status,
                "passed": passed,
                "cursor": cursor,
                "fetch": limit + 1,
            },
        )
        rows = cur.fetchall()
    items = rows[:limit]
    next_cursor = items[-1].id if len(rows) > limit and items else None
    return Page(items=items, next_cursor=next_cursor)
