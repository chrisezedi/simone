"""briefs: the board's Issues column and the owner's note on a card.

``moved_to_issues_at`` is when the owner pressed Move to Issues (NULL: the card is not in
Issues). ``owner_note`` is the owner's one note on the card (NULL: no note; never empty), and
``owner_note_addressed`` whether they ticked it Addressed. Only adds columns; every existing
brief starts outside Issues with no note.

Revision ID: 0018
Revises: 0017
Create Date: 2026-12-23 10:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0018"
down_revision: str | Sequence[str] | None = "0017"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("briefs", sa.Column("moved_to_issues_at", sa.DateTime(timezone=True)))
    op.add_column("briefs", sa.Column("owner_note", sa.Text()))
    op.add_column(
        "briefs",
        sa.Column("owner_note_addressed", sa.Boolean(), server_default="false", nullable=False),
    )


def downgrade() -> None:
    op.drop_column("briefs", "owner_note_addressed")
    op.drop_column("briefs", "owner_note")
    op.drop_column("briefs", "moved_to_issues_at")
