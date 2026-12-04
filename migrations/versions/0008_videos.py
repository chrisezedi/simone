"""videos: one video per board brief, made by the video agent (ADRs 0034-0038).

A video is a job with its own status (``making`` -> ``ready`` or ``failed``) and the step it is
on, so the ``briefs`` and ``scripts`` tables are unchanged. Only one video may be ``making`` at
a time: a partial unique index on a constant allows a single ``making`` row (ADR 0034).

Hand-written, then checked against the models (``test_models_match_migrated_database``). The
enum types are created by ``create_table`` and dropped explicitly in ``downgrade``.

Revision ID: 0008
Revises: 0007
Create Date: 2026-12-03 18:00:00.000000

"""

from collections.abc import Sequence
from datetime import datetime

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0008"
down_revision: str | Sequence[str] | None = "0007"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

VIDEO_STATUS = postgresql.ENUM("making", "ready", "failed", name="video_status")
# Created once by hand, so the two columns that use it don't both try to create it.
VIDEO_STEP = postgresql.ENUM(
    "finding_pictures", "voicing", "timing", "rendering", "saving", name="video_step"
)
VIDEO_STEP_COLUMN_TYPE = postgresql.ENUM(name="video_step", create_type=False)


def _timestamp(name: str) -> sa.Column[datetime]:
    return sa.Column(
        name, sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
    )


def upgrade() -> None:
    VIDEO_STEP.create(op.get_bind(), checkfirst=False)
    op.create_table(
        "videos",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("brief_id", sa.Text(), nullable=False),
        sa.Column("script_id", sa.BigInteger(), nullable=False),
        sa.Column("status", VIDEO_STATUS, nullable=False),
        sa.Column("current_step", VIDEO_STEP_COLUMN_TYPE, nullable=True),
        sa.Column("failed_step", VIDEO_STEP_COLUMN_TYPE, nullable=True),
        sa.Column("failure_reason", sa.Text(), nullable=True),
        sa.Column("working_dir", sa.Text(), nullable=False),
        sa.Column("saved_folder_path", sa.Text(), nullable=True),
        sa.Column("folder_path", sa.Text(), nullable=True),
        sa.Column("video_path", sa.Text(), nullable=True),
        sa.Column("credits", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("notes", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("word_timings", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("cost_usd", sa.Numeric(), nullable=True),
        sa.Column("render_seconds", sa.Float(), nullable=True),
        sa.Column("file_bytes", sa.BigInteger(), nullable=True),
        sa.Column("langfuse_trace_id", sa.Text(), nullable=True),
        _timestamp("started_at"),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        _timestamp("created_at"),
        _timestamp("updated_at"),
        sa.CheckConstraint(
            "(status = 'making') = (current_step IS NOT NULL)",
            name="ck_videos_step_iff_making",
        ),
        sa.CheckConstraint(
            "(status = 'failed') = (failed_step IS NOT NULL) "
            "AND (status = 'failed') = (failure_reason IS NOT NULL)",
            name="ck_videos_failed_fields_iff_failed",
        ),
        sa.CheckConstraint(
            "(status = 'ready') = (folder_path IS NOT NULL) "
            "AND (status = 'ready') = (video_path IS NOT NULL) "
            "AND (status = 'ready') = (credits IS NOT NULL)",
            name="ck_videos_outputs_iff_ready",
        ),
        sa.CheckConstraint(
            "(status <> 'making') = (finished_at IS NOT NULL)",
            name="ck_videos_finished_iff_not_making",
        ),
        sa.ForeignKeyConstraint(["brief_id"], ["briefs.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["script_id"], ["scripts.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("brief_id", name="uq_videos_brief_id"),
    )
    op.create_index(
        "ux_videos_one_making",
        "videos",
        [sa.text("(true)")],
        unique=True,
        postgresql_where=sa.text("status = 'making'"),
    )


def downgrade() -> None:
    op.drop_index("ux_videos_one_making", table_name="videos")
    op.drop_table("videos")
    VIDEO_STATUS.drop(op.get_bind(), checkfirst=False)
    VIDEO_STEP.drop(op.get_bind(), checkfirst=False)
