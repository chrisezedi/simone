"""angle question: the question a brief is researched to answer, on the ``briefs`` row.

The question is written as soon as it is known (at once for an owner's question, at the end of
planning for Simone's own angle), so the board can show it while the brief is still running:
the brief document itself is NULL until the brief completes. ``first_angle_question`` and
``first_angle_failure`` stay unused until Simone's second angle (ADR 0042) arrives; they are
added now so the angle columns come in one migration.

All columns are nullable with no backfill: old briefs stay NULL and show no question.

Revision ID: 0009
Revises: 0008
Create Date: 2026-12-04 12:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0009"
down_revision: str | Sequence[str] | None = "0008"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("briefs", sa.Column("angle_question", sa.Text(), nullable=True))
    op.add_column("briefs", sa.Column("angle_source", sa.Text(), nullable=True))
    op.add_column("briefs", sa.Column("angle_attempt", sa.Integer(), nullable=True))
    op.add_column("briefs", sa.Column("first_angle_question", sa.Text(), nullable=True))
    op.add_column("briefs", sa.Column("first_angle_failure", sa.Text(), nullable=True))
    op.create_check_constraint(
        "ck_briefs_angle_source", "briefs", "angle_source IN ('owner', 'simone')"
    )
    op.create_check_constraint("ck_briefs_angle_attempt", "briefs", "angle_attempt IN (1, 2)")


def downgrade() -> None:
    op.drop_constraint("ck_briefs_angle_attempt", "briefs", type_="check")
    op.drop_constraint("ck_briefs_angle_source", "briefs", type_="check")
    op.drop_column("briefs", "first_angle_failure")
    op.drop_column("briefs", "first_angle_question")
    op.drop_column("briefs", "angle_attempt")
    op.drop_column("briefs", "angle_source")
    op.drop_column("briefs", "angle_question")
