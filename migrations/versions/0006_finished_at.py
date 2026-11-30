"""finished at: ``briefs.finished_at``, when a run ended.

Set once, in the same transaction as the run's ending (and its ``status_changed`` event from
``running``); nothing else changes it. Existing finished briefs are filled from the first such
event; a brief with none stays NULL (finish time unknown).

The CHECK is one-way on purpose: a running brief has no finish time, but a finished brief may have
NULL, because old rows whose fill-in finds no event must stay valid.

Revision ID: 0006
Revises: 0005
Create Date: 2026-11-30 10:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0006"
down_revision: str | Sequence[str] | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("briefs", sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True))
    op.execute(
        """
        UPDATE briefs b
        SET finished_at = e.first_ended
        FROM (
            SELECT brief_id, min(created_at) AS first_ended
            FROM brief_events
            WHERE kind = 'status_changed' AND detail->>'from' = 'running'
            GROUP BY brief_id
        ) e
        WHERE e.brief_id = b.id AND b.status <> 'running'
        """
    )
    op.create_check_constraint(
        "ck_briefs_running_not_finished",
        "briefs",
        "status <> 'running' OR finished_at IS NULL",
    )


def downgrade() -> None:
    op.drop_constraint("ck_briefs_running_not_finished", "briefs", type_="check")
    op.drop_column("briefs", "finished_at")
