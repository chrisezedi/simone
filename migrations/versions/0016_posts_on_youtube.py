"""posts: what posting to YouTube needs (publisher agent).

Adds the video's id on YouTube, when it was posted, and why the last try to post failed. Only
adds columns; nothing stored is changed.

Revision ID: 0016
Revises: 0015
Create Date: 2026-12-15 22:30:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0016"
down_revision: str | Sequence[str] | None = "0015"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("posts", sa.Column("youtube_video_id", sa.Text(), nullable=True))
    op.add_column("posts", sa.Column("posted_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("posts", sa.Column("posting_failure_reason", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column("posts", "posting_failure_reason")
    op.drop_column("posts", "posted_at")
    op.drop_column("posts", "youtube_video_id")
