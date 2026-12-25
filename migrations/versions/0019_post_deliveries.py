"""post_deliveries: one post can go to several platforms, so each platform keeps its own result.

``posts`` keeps the text, one row per video. How posting went leaves it for the new table: one
row per post and platform, with the id and link there, why it failed, and (Instagram) the id of
the container Simone was about to publish. The upgrade copies every YouTube result; a video
that was being uploaded stays ``posting``, so the server's start-up says it stopped, as before.

The old table had one place for "the video may already be there": the sentence that says to check
the channel. The upgrade turns it into ``may_already_be_posted``. This is the only place the
sentence is read.

The downgrade puts YouTube's results back. The old table has no place for Instagram's, so those
rows are lost.

Revision ID: 0019
Revises: 0018
Create Date: 2026-12-25 12:00:00.000000

"""

from collections.abc import Sequence
from datetime import datetime

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0019"
down_revision: str | Sequence[str] | None = "0018"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

DELIVERY_PLATFORM = postgresql.ENUM("youtube", "instagram", name="delivery_platform")
DELIVERY_STATUS = postgresql.ENUM("posting", "posted", "failed", name="delivery_status")
OLD_POST_STATUS = postgresql.ENUM(
    "draft", "waiting", "posting", "posted", "failed", "unsure", name="post_status"
)
SOCIAL_PLATFORM_ALREADY_THERE = postgresql.ENUM(
    "youtube", name="social_platform", create_type=False
)


def _timestamp(name: str) -> sa.Column[datetime]:
    return sa.Column(
        name, sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
    )


def upgrade() -> None:
    _refuse_results_that_cannot_be_copied()
    _create_post_deliveries()
    _copy_youtube_results_into_deliveries()
    op.drop_constraint("uq_posts_video_id_platform", "posts", type_="unique")
    op.create_unique_constraint("uq_posts_video_id", "posts", ["video_id"])
    for column_name in (
        "platform",
        "status",
        "youtube_video_id",
        "posted_at",
        "posting_failure_reason",
    ):
        op.drop_column("posts", column_name)
    OLD_POST_STATUS.drop(op.get_bind(), checkfirst=False)


def _refuse_results_that_cannot_be_copied() -> None:
    """Simone never wrote these, so there is no right way to copy them; losing them silently
    could post a video twice."""
    unexpected_posts = (
        op.get_bind()
        .execute(
            sa.text(
                "SELECT count(*) FROM posts WHERE status NOT IN ('draft', 'posting', 'posted') "
                "OR (status = 'posted') <> (youtube_video_id IS NOT NULL)"
            )
        )
        .scalar_one()
    )
    if unexpected_posts:
        raise RuntimeError(
            f"{unexpected_posts} posts have a status Simone never used, or a YouTube id that "
            "doesn't match their status; settle them by hand before upgrading"
        )


def _create_post_deliveries() -> None:
    op.create_table(
        "post_deliveries",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("post_id", sa.BigInteger(), nullable=False),
        sa.Column("platform", DELIVERY_PLATFORM, nullable=False),
        sa.Column("status", DELIVERY_STATUS, nullable=False),
        sa.Column("platform_post_id", sa.Text(), nullable=True),
        sa.Column("address", sa.Text(), nullable=True),
        sa.Column("instagram_container_id", sa.Text(), nullable=True),
        sa.Column("instagram_container_account_id", sa.Text(), nullable=True),
        sa.Column("failure_reason", sa.Text(), nullable=True),
        sa.Column("may_already_be_posted", sa.Boolean(), server_default=sa.false(), nullable=False),
        _timestamp("started_at"),
        sa.Column("posted_at", sa.DateTime(timezone=True), nullable=True),
        _timestamp("created_at"),
        _timestamp("updated_at"),
        sa.CheckConstraint(
            "(status = 'failed') = (failure_reason IS NOT NULL)",
            name="ck_post_deliveries_reason_iff_failed",
        ),
        sa.CheckConstraint(
            "(status = 'posted') = (address IS NOT NULL) "
            "AND (status = 'posted') = (posted_at IS NOT NULL)",
            name="ck_post_deliveries_address_and_time_iff_posted",
        ),
        sa.CheckConstraint(
            "(instagram_container_id IS NULL) = (instagram_container_account_id IS NULL)",
            name="ck_post_deliveries_container_has_account",
        ),
        sa.CheckConstraint(
            "status <> 'posted' OR NOT may_already_be_posted",
            name="ck_post_deliveries_not_unsure_when_posted",
        ),
        sa.ForeignKeyConstraint(["post_id"], ["posts.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("post_id", "platform", name="uq_post_deliveries_post_id_platform"),
    )


def _copy_youtube_results_into_deliveries() -> None:
    """A draft that was never sent anywhere gets no delivery."""
    op.execute(
        """
        INSERT INTO post_deliveries (
            post_id, platform, status, platform_post_id, address, failure_reason,
            may_already_be_posted, started_at, posted_at, created_at, updated_at
        )
        SELECT
            id,
            'youtube',
            CASE status WHEN 'posted' THEN 'posted' WHEN 'posting' THEN 'posting'
                ELSE 'failed' END::delivery_status,
            youtube_video_id,
            'https://www.youtube.com/shorts/' || youtube_video_id,
            CASE WHEN status = 'draft' THEN posting_failure_reason END,
            status = 'draft'
                AND posting_failure_reason LIKE '%Check your channel before posting again%',
            updated_at,
            CASE WHEN status = 'posted' THEN coalesce(posted_at, updated_at) END,
            updated_at,
            updated_at
        FROM posts
        WHERE status <> 'draft' OR posting_failure_reason IS NOT NULL
        """
    )


def downgrade() -> None:
    OLD_POST_STATUS.create(op.get_bind(), checkfirst=False)
    op.add_column(
        "posts",
        sa.Column(
            "platform", SOCIAL_PLATFORM_ALREADY_THERE, server_default="youtube", nullable=False
        ),
    )
    op.alter_column("posts", "platform", server_default=None)
    op.add_column(
        "posts",
        sa.Column(
            "status",
            postgresql.ENUM(name="post_status", create_type=False),
            server_default="draft",
            nullable=False,
        ),
    )
    op.add_column("posts", sa.Column("youtube_video_id", sa.Text(), nullable=True))
    op.add_column("posts", sa.Column("posted_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("posts", sa.Column("posting_failure_reason", sa.Text(), nullable=True))
    op.drop_constraint("uq_posts_video_id", "posts", type_="unique")
    op.create_unique_constraint("uq_posts_video_id_platform", "posts", ["video_id", "platform"])
    _put_youtube_results_back_on_posts()
    op.drop_table("post_deliveries")
    DELIVERY_STATUS.drop(op.get_bind(), checkfirst=False)
    DELIVERY_PLATFORM.drop(op.get_bind(), checkfirst=False)


def _put_youtube_results_back_on_posts() -> None:
    """A failed upload made the post a draft again, with the reason."""
    op.execute(
        """
        UPDATE posts SET
            status = CASE delivery.status WHEN 'posted' THEN 'posted' WHEN 'posting' THEN 'posting'
                ELSE 'draft' END::post_status,
            youtube_video_id = delivery.platform_post_id,
            posted_at = delivery.posted_at,
            posting_failure_reason = delivery.failure_reason
        FROM post_deliveries AS delivery
        WHERE delivery.post_id = posts.id AND delivery.platform = 'youtube'
        """
    )
