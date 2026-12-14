"""Adds ``briefs.retried_as_brief_id``: when the board's Retry researches a failed brief again, the
failed brief points at the new brief that replaced it.

A retried brief leaves the board (``list_briefs`` skips it) but stays in the database with its
verdicts, which are real failures for judge calibration. NULL on every existing brief.

Revision ID: 0013
Revises: 0012
Create Date: 2026-12-14 13:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0013"
down_revision: str | Sequence[str] | None = "0012"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "briefs",
        sa.Column(
            "retried_as_brief_id",
            sa.Text(),
            sa.ForeignKey("briefs.id", ondelete="SET NULL"),
            nullable=True,
        ),
    )


def downgrade() -> None:
    op.drop_column("briefs", "retried_as_brief_id")
