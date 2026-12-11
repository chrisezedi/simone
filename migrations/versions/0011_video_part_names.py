"""A video's part-name labels (3D videos spec, "API and board"): the names of the parts and steps
the video shows on screen, e.g. "Connecting rod", listed in the panel for the owner to check.
Saved when a 3D video is made; null on the photo rows and on videos not made yet.

Revision ID: 0011
Revises: 0010
Create Date: 2026-12-06 21:30:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0011"
down_revision: str | Sequence[str] | None = "0010"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("videos", sa.Column("part_names", postgresql.JSONB(), nullable=True))


def downgrade() -> None:
    op.drop_column("videos", "part_names")
