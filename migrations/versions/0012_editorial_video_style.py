"""Editorial stack videos (ADR 0056): ``video_style`` gains ``editorial``, and new rows default
to it. The steps are unchanged: the card look reuses the existing step names (spec, council
change 7). No CHECK uses ``video_style``, so the value is added in place (in its own committed
step, since the new default uses it).

The downgrade refuses while an editorial row exists, since the old enum can't hold it.

Revision ID: 0012
Revises: 0011
Create Date: 2026-12-09 17:30:00.000000

"""

from collections.abc import Sequence

from alembic import op
from sqlalchemy import text

revision: str = "0012"
down_revision: str | Sequence[str] | None = "0011"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # A new enum value must be committed before the default can use it.
    with op.get_context().autocommit_block():
        op.execute("ALTER TYPE video_style ADD VALUE IF NOT EXISTS 'editorial'")
    op.execute("ALTER TABLE videos ALTER COLUMN style SET DEFAULT 'editorial'")


def downgrade() -> None:
    editorial_rows = (
        op.get_bind()
        .execute(text("SELECT count(*) FROM videos WHERE style = 'editorial'"))
        .scalar_one()
    )
    if editorial_rows:
        raise RuntimeError(
            f"{editorial_rows} editorial videos exist; delete them before downgrading"
        )
    op.execute("ALTER TABLE videos ALTER COLUMN style SET DEFAULT '3d'")
    op.execute("ALTER TYPE video_style RENAME TO video_style_old")
    op.execute("CREATE TYPE video_style AS ENUM ('photo', '3d')")
    op.execute("ALTER TABLE videos ALTER COLUMN style DROP DEFAULT")
    op.execute(
        "ALTER TABLE videos ALTER COLUMN style TYPE video_style USING style::text::video_style"
    )
    op.execute("ALTER TABLE videos ALTER COLUMN style SET DEFAULT '3d'")
    op.execute("DROP TYPE video_style_old")
