"""connected_accounts: the login Simone holds for each social platform (publisher agent).

One row per platform (``youtube`` first). The refresh token is empty once Google refuses it, and
a channel may have no handle. The enum type is created by ``create_table`` and dropped explicitly
in ``downgrade``.

Revision ID: 0014
Revises: 0013
Create Date: 2026-12-15 10:00:00.000000

"""

from collections.abc import Sequence
from datetime import datetime

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0014"
down_revision: str | Sequence[str] | None = "0013"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SOCIAL_PLATFORM = postgresql.ENUM("youtube", name="social_platform")


def _timestamp(name: str) -> sa.Column[datetime]:
    return sa.Column(
        name, sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
    )


def upgrade() -> None:
    op.create_table(
        "connected_accounts",
        sa.Column("platform", SOCIAL_PLATFORM, nullable=False),
        sa.Column("channel_id", sa.Text(), nullable=False),
        sa.Column("channel_title", sa.Text(), nullable=False),
        sa.Column("channel_handle", sa.Text(), nullable=True),
        sa.Column("refresh_token", sa.Text(), nullable=True),
        sa.Column("login_expires_at", sa.DateTime(timezone=True), nullable=True),
        _timestamp("connected_at"),
        _timestamp("updated_at"),
        sa.PrimaryKeyConstraint("platform"),
    )


def downgrade() -> None:
    op.drop_table("connected_accounts")
    SOCIAL_PLATFORM.drop(op.get_bind(), checkfirst=False)
