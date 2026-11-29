"""judges gate: judge verdict rows, the ``judged`` event and ``briefs.judged_with``.

Widens the verdict CHECKs for M2/M3 judge rows and adds their columns (judge version, sources,
the fact's gate outcome and a snapshot of the fact). Existing rows are untouched: old M1 rows
leave the new columns NULL (docs/specs/2026-11-29-judges-gate-live-briefs-design.md).

Downgrade deletes judge rows and ``judged`` events first, because the narrower CHECKs would
reject them.

Revision ID: 0004
Revises: 0003
Create Date: 2026-11-29 12:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision: str = "0004"
down_revision: str | Sequence[str] | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _replace_check(name: str, table: str, condition: str) -> None:
    op.drop_constraint(name, table, type_="check")
    op.create_check_constraint(name, table, condition)


def upgrade() -> None:
    _replace_check("ck_verdicts_criterion", "verdicts", "criterion IN ('M1','M2','M3')")
    _replace_check("ck_verdicts_source", "verdicts", "source IN ('code','judge')")
    _replace_check("ck_verdicts_verdict", "verdicts", "verdict IN ('pass','fail','unsure')")
    op.add_column("verdicts", sa.Column("judge_model", sa.Text(), nullable=True))
    op.add_column("verdicts", sa.Column("judge_provider", sa.Text(), nullable=True))
    op.add_column("verdicts", sa.Column("prompt_version", sa.Text(), nullable=True))
    op.add_column("verdicts", sa.Column("judge_sources", JSONB(none_as_null=True), nullable=True))
    op.add_column("verdicts", sa.Column("outcome", sa.Text(), nullable=True))
    op.add_column("verdicts", sa.Column("fact", JSONB(none_as_null=True), nullable=True))
    op.create_check_constraint(
        "ck_verdicts_outcome",
        "verdicts",
        "outcome IS NULL OR outcome IN ('kept','unsure','removed')",
    )
    op.create_check_constraint(
        "ck_verdicts_judge_rows_complete",
        "verdicts",
        "source <> 'judge' OR (claim_id IS NOT NULL AND judge_model IS NOT NULL "
        "AND fact IS NOT NULL)",
    )
    _replace_check(
        "ck_brief_events_kind", "brief_events", "kind IN ('created','status_changed','judged')"
    )
    op.add_column("briefs", sa.Column("judged_with", JSONB(none_as_null=True), nullable=True))


def downgrade() -> None:
    op.drop_column("briefs", "judged_with")
    op.execute("DELETE FROM brief_events WHERE kind = 'judged'")
    _replace_check("ck_brief_events_kind", "brief_events", "kind IN ('created','status_changed')")
    op.execute("DELETE FROM verdicts WHERE source = 'judge'")
    op.drop_constraint("ck_verdicts_judge_rows_complete", "verdicts", type_="check")
    op.drop_constraint("ck_verdicts_outcome", "verdicts", type_="check")
    for column in (
        "fact",
        "outcome",
        "judge_sources",
        "prompt_version",
        "judge_provider",
        "judge_model",
    ):
        op.drop_column("verdicts", column)
    _replace_check("ck_verdicts_verdict", "verdicts", "verdict IN ('pass','fail')")
    _replace_check("ck_verdicts_source", "verdicts", "source IN ('code')")
    _replace_check("ck_verdicts_criterion", "verdicts", "criterion IN ('M1','M2')")
