"""videos: how long a video's earlier tries worked.

``started_at`` is the latest try's, so without this a retried video's time would count only its
last try. Only adds a column; videos made before it count their latest try.

Revision ID: 0017
Revises: 0016
Create Date: 2026-12-17 14:55:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0017"
down_revision: str | Sequence[str] | None = "0016"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "videos",
        sa.Column("earlier_tries_seconds", sa.Float(), server_default="0", nullable=False),
    )


def downgrade() -> None:
    op.drop_column("videos", "earlier_tries_seconds")
