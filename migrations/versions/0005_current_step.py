"""current step: ``briefs.current_step``, the board step a running brief is on.

Set by the pipeline as each step starts and cleared when the run ends; a CHECK keeps it NULL on
every brief that is not running. Existing rows are untouched (NULL).

Revision ID: 0005
Revises: 0004
Create Date: 2026-11-29 18:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0005"
down_revision: str | Sequence[str] | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("briefs", sa.Column("current_step", sa.Text(), nullable=True))
    op.create_check_constraint(
        "ck_briefs_step_only_while_running",
        "briefs",
        "status = 'running' OR current_step IS NULL",
    )


def downgrade() -> None:
    op.drop_constraint("ck_briefs_step_only_while_running", "briefs", type_="check")
    op.drop_column("briefs", "current_step")
