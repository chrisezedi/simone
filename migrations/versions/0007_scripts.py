"""scripts: one script per board brief, written by the scriptwriter (ADRs 0033, 0039).

A script is a job with its own status (``writing`` -> ``ready`` or ``failed``), so the
``briefs`` table and its rows are unchanged. Existing ready briefs get no row: the board shows
them a "Write script" button, so nothing is filled in.

Hand-written, then checked against the models (``test_models_match_migrated_database``). The
enum type is created by ``create_table`` and dropped explicitly in ``downgrade``.

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-03 12:00:00.000000

"""

from collections.abc import Sequence
from datetime import datetime

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0007"
down_revision: str | Sequence[str] | None = "0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SCRIPT_STATUS = postgresql.ENUM("writing", "ready", "failed", name="script_status")


def _timestamp(name: str) -> sa.Column[datetime]:
    return sa.Column(
        name, sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
    )


def upgrade() -> None:
    op.create_table(
        "scripts",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("brief_id", sa.Text(), nullable=False),
        sa.Column("status", SCRIPT_STATUS, nullable=False),
        sa.Column("script", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("storyboard_markdown", sa.Text(), nullable=True),
        sa.Column("prompt_name", sa.Text(), nullable=False),
        sa.Column("prompt_version", sa.Integer(), nullable=True),
        sa.Column("model", sa.Text(), nullable=True),
        sa.Column("failure_reason", sa.Text(), nullable=True),
        sa.Column("cost_usd", sa.Numeric(), nullable=True),
        sa.Column("duration_seconds", sa.Float(), nullable=True),
        sa.Column("langfuse_trace_id", sa.Text(), nullable=True),
        _timestamp("started_at"),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        _timestamp("created_at"),
        _timestamp("updated_at"),
        sa.CheckConstraint(
            "(status = 'ready') = (script IS NOT NULL) "
            "AND (status = 'ready') = (storyboard_markdown IS NOT NULL)",
            name="ck_scripts_script_iff_ready",
        ),
        sa.CheckConstraint(
            "(status = 'failed') = (failure_reason IS NOT NULL)",
            name="ck_scripts_reason_iff_failed",
        ),
        sa.CheckConstraint(
            "(status <> 'writing') = (finished_at IS NOT NULL)",
            name="ck_scripts_finished_iff_not_writing",
        ),
        sa.CheckConstraint(
            "status <> 'ready' OR (prompt_version IS NOT NULL AND model IS NOT NULL)",
            name="ck_scripts_ready_has_prompt_and_model",
        ),
        sa.ForeignKeyConstraint(["brief_id"], ["briefs.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("brief_id", name="uq_scripts_brief_id"),
    )


def downgrade() -> None:
    op.drop_table("scripts")
    SCRIPT_STATUS.drop(op.get_bind(), checkfirst=False)
