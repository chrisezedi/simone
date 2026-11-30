"""SQLModel tables: the Feature 1 subset of the target schema (docs/specs, "Schema Changes").

Alembic autogenerates migrations from ``SQLModel.metadata``. Every CHECK constraint is named, and
CHECKs are reviewed by hand in the revision because autogenerate does not detect them.
"""

from datetime import datetime

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import ENUM, JSONB
from sqlmodel import Field, SQLModel

brief_status = ENUM("running", "complete", "insufficient", "error", name="brief_status")
topic_type = ENUM("evergreen", "current", name="topic_type")
brief_origin = ENUM("api", "experiment", name="brief_origin")


def _timestamp() -> sa.Column[datetime]:
    return sa.Column(sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now())


class BriefRow(SQLModel, table=True):
    __tablename__ = "briefs"
    __table_args__ = (
        sa.CheckConstraint("char_length(topic) BETWEEN 1 AND 200", name="ck_briefs_topic_length"),
        sa.CheckConstraint(
            "(status = 'complete') = (passed IS NOT NULL)", name="ck_briefs_passed_iff_complete"
        ),
        sa.CheckConstraint(
            "(status = 'complete') = (brief IS NOT NULL)", name="ck_briefs_brief_iff_complete"
        ),
        sa.CheckConstraint(
            "status <> 'running' OR heartbeat_at IS NOT NULL",
            name="ck_briefs_running_has_heartbeat",
        ),
        sa.CheckConstraint(
            "status = 'running' OR current_step IS NULL",
            name="ck_briefs_step_only_while_running",
        ),
        # One-way: a finished brief may have NULL (an old row whose finish time is unknown).
        sa.CheckConstraint(
            "status <> 'running' OR finished_at IS NULL",
            name="ck_briefs_running_not_finished",
        ),
        sa.Index("idx_briefs_status", "origin", "status", "passed"),
        sa.Index("idx_briefs_updated_at", "updated_at"),
    )

    id: str = Field(primary_key=True, sa_type=sa.Text)  # "b_<ulid>"
    topic: str = Field(sa_type=sa.Text)  # trimmed
    origin: str = Field(sa_column=sa.Column(brief_origin, nullable=False))
    topic_type: str | None = Field(default=None, sa_column=sa.Column(topic_type))
    status: str = Field(sa_column=sa.Column(brief_status, nullable=False))
    passed: bool | None = None  # only when status = 'complete'
    error_detail: str | None = Field(default=None, sa_type=sa.Text)
    brief: dict[str, object] | None = Field(
        default=None, sa_column=sa.Column(JSONB(none_as_null=True))
    )
    schema_version: int
    rulebook_version: int | None = None
    pins: dict[str, object] | None = Field(
        default=None, sa_column=sa.Column(JSONB(none_as_null=True))
    )
    # NULL = the facts were not judged; else the judge versions: {"M2": {...}, "M3": {...}}.
    judged_with: dict[str, object] | None = Field(
        default=None, sa_column=sa.Column(JSONB(none_as_null=True))
    )
    langfuse_trace_id: str | None = Field(default=None, sa_type=sa.Text)
    heartbeat_at: datetime | None = Field(
        default=None, sa_column=sa.Column(sa.DateTime(timezone=True))
    )  # liveness; null unless running
    # The board step a running brief is on (simone.pipeline.steps); NULL once the run ends.
    current_step: str | None = Field(default=None, sa_type=sa.Text)
    # When the run ended: set once with its ending, never changed after; NULL while running or
    # when unknown (an old brief with no ending event).
    finished_at: datetime | None = Field(
        default=None, sa_column=sa.Column(sa.DateTime(timezone=True))
    )
    created_at: datetime = Field(sa_column=_timestamp())
    updated_at: datetime = Field(sa_column=_timestamp())


class VerdictRecordRow(SQLModel, table=True):
    """A stored verdict (the repo's ``VerdictRow`` is the input shape)."""

    __tablename__ = "verdicts"
    __table_args__ = (
        sa.CheckConstraint("criterion IN ('M1','M2','M3')", name="ck_verdicts_criterion"),
        sa.CheckConstraint("source IN ('code','judge')", name="ck_verdicts_source"),
        sa.CheckConstraint("verdict IN ('pass','fail','unsure')", name="ck_verdicts_verdict"),
        sa.CheckConstraint(
            "outcome IS NULL OR outcome IN ('kept','unsure','removed')",
            name="ck_verdicts_outcome",
        ),
        # Outcome may be NULL only on an error brief, for facts judged before the failure.
        sa.CheckConstraint(
            "source <> 'judge' OR (claim_id IS NOT NULL AND judge_model IS NOT NULL "
            "AND fact IS NOT NULL)",
            name="ck_verdicts_judge_rows_complete",
        ),
        sa.Index("idx_verdicts_brief", "brief_id", "criterion", "source", "claim_id", "created_at"),
    )

    id: int | None = Field(
        default=None,
        sa_column=sa.Column(sa.BigInteger, sa.Identity(always=True), primary_key=True),
    )
    brief_id: str = Field(
        sa_column=sa.Column(sa.Text, sa.ForeignKey("briefs.id", ondelete="CASCADE"), nullable=False)
    )
    criterion: str = Field(sa_type=sa.Text)
    source: str = Field(sa_type=sa.Text)
    claim_id: str | None = Field(default=None, sa_type=sa.Text)  # per-claim criteria; else NULL
    verdict: str | None = Field(default=None, sa_type=sa.Text)  # NULL judge row: refused/cut off
    reason: str | None = Field(default=None, sa_type=sa.Text)
    rulebook_version: int
    judge_model: str | None = Field(default=None, sa_type=sa.Text)
    judge_provider: str | None = Field(default=None, sa_type=sa.Text)  # NULL for Jev
    prompt_version: str | None = Field(default=None, sa_type=sa.Text)  # NULL for Jev
    judge_sources: list[object] | None = Field(
        default=None, sa_column=sa.Column(JSONB(none_as_null=True))
    )
    outcome: str | None = Field(default=None, sa_type=sa.Text)  # the fact's gate outcome
    fact: dict[str, object] | None = Field(
        default=None, sa_column=sa.Column(JSONB(none_as_null=True))
    )  # snapshot of the fact as judged
    created_at: datetime = Field(sa_column=_timestamp())


class BriefEventRow(SQLModel, table=True):
    __tablename__ = "brief_events"
    __table_args__ = (
        sa.CheckConstraint(
            "kind IN ('created','status_changed','judged')", name="ck_brief_events_kind"
        ),
        sa.Index("idx_events_brief", "brief_id", "created_at"),
    )

    id: int | None = Field(
        default=None,
        sa_column=sa.Column(sa.BigInteger, sa.Identity(always=True), primary_key=True),
    )
    brief_id: str = Field(
        sa_column=sa.Column(sa.Text, sa.ForeignKey("briefs.id", ondelete="CASCADE"), nullable=False)
    )
    kind: str = Field(sa_type=sa.Text)
    detail: dict[str, object] | None = Field(
        default=None, sa_column=sa.Column(JSONB(none_as_null=True))
    )
    created_at: datetime = Field(sa_column=_timestamp())


class SourcePageRow(SQLModel, table=True):
    """The page text Simone read for one source of a run, saved for the M2 eval to check quotes
    against exactly what Simone saw (owner, 2026-11-26). Saved right after search."""

    __tablename__ = "source_pages"

    brief_id: str = Field(
        sa_column=sa.Column(
            sa.Text, sa.ForeignKey("briefs.id", ondelete="CASCADE"), primary_key=True
        )
    )
    source_id: str = Field(sa_column=sa.Column(sa.Text, primary_key=True))
    url: str = Field(sa_type=sa.Text)
    text: str = Field(sa_type=sa.Text)
    saved_at: datetime = Field(sa_column=_timestamp())
