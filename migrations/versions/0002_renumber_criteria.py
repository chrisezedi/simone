"""renumber criteria: the quote check is M2 (was M3).

The rubric's codes were renumbered on 2026-11-26 so they run in order (M3 -> M2, M4 -> M3,
M5 -> M4, M7 -> M5). Only M1 and the old M3 are stored in ``verdicts``, so only M3 changes here.

Revision ID: 0002
Revises: 0001
Create Date: 2026-11-26 10:00:00.000000

"""

from collections.abc import Sequence

from alembic import op

revision: str = "0002"
down_revision: str | Sequence[str] | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.drop_constraint("ck_verdicts_criterion", "verdicts", type_="check")
    op.execute("UPDATE verdicts SET criterion = 'M2' WHERE criterion = 'M3'")
    op.create_check_constraint("ck_verdicts_criterion", "verdicts", "criterion IN ('M1','M2')")


def downgrade() -> None:
    op.drop_constraint("ck_verdicts_criterion", "verdicts", type_="check")
    op.execute("UPDATE verdicts SET criterion = 'M3' WHERE criterion = 'M2'")
    op.create_check_constraint("ck_verdicts_criterion", "verdicts", "criterion IN ('M1','M3')")
