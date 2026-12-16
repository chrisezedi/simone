"""posts: the post Simone prepares for one finished video (publisher agent).

One row per video and platform. ``status`` has all six values the publisher will use, but only
``draft`` is used so far; ``draft_status`` is the life of the latest written draft. The
``social_platform`` enum already exists (0014). The three new enum types are created by
``create_table`` and dropped explicitly in ``downgrade``.

Revision ID: 0015
Revises: 0014
Create Date: 2026-12-15 14:00:00.000000

"""

from collections.abc import Sequence
from datetime import datetime

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0015"
down_revision: str | Sequence[str] | None = "0014"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SOCIAL_PLATFORM_ALREADY_THERE = postgresql.ENUM(
    "youtube", name="social_platform", create_type=False
)
POST_STATUS = postgresql.ENUM(
    "draft", "waiting", "posting", "posted", "failed", "unsure", name="post_status"
)
POST_DRAFT_STATUS = postgresql.ENUM("writing", "ready", "failed", name="post_draft_status")
POST_PRIVACY = postgresql.ENUM("public", "unlisted", "private", name="post_privacy")


def _timestamp(name: str) -> sa.Column[datetime]:
    return sa.Column(
        name, sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
    )


def upgrade() -> None:
    op.create_table(
        "posts",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("video_id", sa.BigInteger(), nullable=False),
        sa.Column("platform", SOCIAL_PLATFORM_ALREADY_THERE, nullable=False),
        sa.Column("status", POST_STATUS, server_default="draft", nullable=False),
        sa.Column("draft_status", POST_DRAFT_STATUS, nullable=False),
        sa.Column("draft_failure_reason", sa.Text(), nullable=True),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("credits_line", sa.Text(), nullable=True),
        sa.Column("edited_by_owner", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column("has_ai_content", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column(
            "numbers_to_check",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column("privacy", POST_PRIVACY, server_default="public", nullable=False),
        sa.Column("draft_cost_usd", sa.Numeric(10, 6), server_default="0", nullable=False),
        sa.Column("prompt_version", sa.Integer(), nullable=True),
        sa.Column("model", sa.Text(), nullable=True),
        sa.Column("langfuse_trace_id", sa.Text(), nullable=True),
        _timestamp("created_at"),
        _timestamp("updated_at"),
        sa.CheckConstraint(
            "(draft_status = 'failed') = (draft_failure_reason IS NOT NULL)",
            name="ck_posts_failure_reason_iff_draft_failed",
        ),
        sa.CheckConstraint("char_length(title) <= 100", name="ck_posts_title_length"),
        sa.CheckConstraint("char_length(description) <= 5000", name="ck_posts_description_length"),
        sa.CheckConstraint("draft_cost_usd >= 0", name="ck_posts_draft_cost_not_negative"),
        sa.ForeignKeyConstraint(["video_id"], ["videos.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("video_id", "platform", name="uq_posts_video_id_platform"),
    )


def downgrade() -> None:
    op.drop_table("posts")
    POST_PRIVACY.drop(op.get_bind(), checkfirst=False)
    POST_DRAFT_STATUS.drop(op.get_bind(), checkfirst=False)
    POST_STATUS.drop(op.get_bind(), checkfirst=False)
