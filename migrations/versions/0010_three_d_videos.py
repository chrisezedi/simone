"""3D videos: the video lane's columns, on the ``videos`` table (3D videos spec, Schema Changes).

- ``style``: how a video was made. The rows already there are photo videos.
- ``video_status`` gains ``waiting``: a video waits its turn in the one-worker video lane.
- ``video_step`` holds the 3D steps. A failed photo row stopped at ``finding_pictures`` (a step
  that no longer exists) records ``voicing``, the first step it would run again.
- ``chapter_count`` / ``chapters_done``: progress inside "Writing chapters".
- The cost split by who pays (``cost_anthropic_usd``, ``cost_openrouter_usd``; ``cost_usd`` stays
  their total) and ``cost_limit_usd``, raised by $3 on every Retry.
- ``stop_requested``: the board's Stop button, read by the running job.

Both enums are recreated (rename the old, create the new, convert the columns, drop the old)
because a value added with ``ALTER TYPE ... ADD VALUE`` can't be used by a CHECK in the same
transaction. The CHECKs and the one-making index are dropped and recreated around that. The
downgrade refuses while a row is waiting or on a 3D-only step, since the old enums can't hold it.

Revision ID: 0010
Revises: 0009
Create Date: 2026-12-06 18:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0010"
down_revision: str | Sequence[str] | None = "0009"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

NEW_STEPS = (
    "voicing",
    "timing",
    "planning",
    "making_pictures",
    "writing_chapters",
    "checking",
    "rendering",
    "saving",
)
OLD_STEPS = ("finding_pictures", "voicing", "timing", "rendering", "saving")
NEW_STATUSES = ("making", "ready", "failed", "waiting")
OLD_STATUSES = ("making", "ready", "failed")

OLD_CHECKS = {
    "ck_videos_finished_iff_not_making": "(status <> 'making') = (finished_at IS NOT NULL)",
}
NEW_CHECKS = {
    # A video is finished once it is ready or failed; a waiting or making one isn't.
    "ck_videos_finished_iff_done": ("(status IN ('ready', 'failed')) = (finished_at IS NOT NULL)"),
    "ck_videos_chapters": (
        "chapters_done IS NULL OR (chapters_done >= 0 AND chapter_count IS NOT NULL "
        "AND chapters_done <= chapter_count)"
    ),
    "ck_videos_costs": (
        "cost_anthropic_usd >= 0 AND cost_openrouter_usd >= 0 AND cost_limit_usd > 0"
    ),
}
# Unchanged, but they name the enum columns, so they go while the enums are recreated.
KEPT_CHECKS = {
    "ck_videos_step_iff_making": "(status = 'making') = (current_step IS NOT NULL)",
    "ck_videos_failed_fields_iff_failed": (
        "(status = 'failed') = (failed_step IS NOT NULL) "
        "AND (status = 'failed') = (failure_reason IS NOT NULL)"
    ),
    "ck_videos_outputs_iff_ready": (
        "(status = 'ready') = (folder_path IS NOT NULL) "
        "AND (status = 'ready') = (video_path IS NOT NULL) "
        "AND (status = 'ready') = (credits IS NOT NULL)"
    ),
}


def _quoted(values: Sequence[str]) -> str:
    return ", ".join(f"'{value}'" for value in values)


def _drop_checks_and_index(names: Sequence[str]) -> None:
    op.drop_index("ux_videos_one_making", table_name="videos")
    for name in names:
        op.drop_constraint(name, "videos", type_="check")


def _create_checks_and_index(checks: dict[str, str]) -> None:
    for name, condition in checks.items():
        op.create_check_constraint(name, "videos", condition)
    op.create_index(
        "ux_videos_one_making",
        "videos",
        [sa.text("(true)")],
        unique=True,
        postgresql_where=sa.text("status = 'making'"),
    )


def _recreate_enums(
    statuses: Sequence[str], steps: Sequence[str], step_mapping: dict[str, str]
) -> None:
    """Swap both enums for new ones holding ``statuses`` and ``steps``. A stored step named in
    ``step_mapping`` becomes its mapped value."""
    op.execute("ALTER TYPE video_status RENAME TO video_status_old")
    op.execute("ALTER TYPE video_step RENAME TO video_step_old")
    op.execute(f"CREATE TYPE video_status AS ENUM ({_quoted(statuses)})")
    op.execute(f"CREATE TYPE video_step AS ENUM ({_quoted(steps)})")
    op.execute(
        "ALTER TABLE videos ALTER COLUMN status TYPE video_status USING status::text::video_status"
    )
    mapped = " ".join(f"WHEN '{old}' THEN '{new}'" for old, new in step_mapping.items())
    for column in ("current_step", "failed_step"):
        cast = (
            f"(CASE {column}::text {mapped} ELSE {column}::text END)::video_step"
            if mapped
            else f"{column}::text::video_step"
        )
        op.execute(f"ALTER TABLE videos ALTER COLUMN {column} TYPE video_step USING {cast}")
    op.execute("DROP TYPE video_status_old")
    op.execute("DROP TYPE video_step_old")


def upgrade() -> None:
    _drop_checks_and_index([*OLD_CHECKS, *KEPT_CHECKS])
    _recreate_enums(NEW_STATUSES, NEW_STEPS, {"finding_pictures": "voicing"})
    op.execute("CREATE TYPE video_style AS ENUM ('photo', '3d')")
    op.add_column(
        "videos",
        sa.Column(
            "style",
            sa.Enum("photo", "3d", name="video_style", create_type=False),
            server_default="3d",
            nullable=False,
        ),
    )
    op.execute("UPDATE videos SET style = 'photo'")  # every row so far is a photo video
    op.add_column("videos", sa.Column("chapter_count", sa.Integer(), nullable=True))
    op.add_column("videos", sa.Column("chapters_done", sa.Integer(), nullable=True))
    for name, default in (
        ("cost_anthropic_usd", "0"),
        ("cost_openrouter_usd", "0"),
        ("cost_limit_usd", "3"),
    ):
        op.add_column(
            "videos",
            sa.Column(name, sa.Numeric(10, 4), server_default=default, nullable=False),
        )
    # A photo video's cost was all OpenRouter.
    op.execute("UPDATE videos SET cost_openrouter_usd = cost_usd WHERE cost_usd IS NOT NULL")
    op.add_column(
        "videos",
        sa.Column("stop_requested", sa.Boolean(), server_default=sa.false(), nullable=False),
    )
    _create_checks_and_index({**KEPT_CHECKS, **NEW_CHECKS})


def downgrade() -> None:
    blocking = (
        op.get_bind()
        .execute(
            sa.text(
                "SELECT count(*) FROM videos WHERE status = 'waiting' "
                f"OR current_step::text NOT IN ({_quoted(OLD_STEPS)}) "
                f"OR failed_step::text NOT IN ({_quoted(OLD_STEPS)})"
            )
        )
        .scalar_one()
    )
    if blocking:
        raise RuntimeError(
            f"{blocking} video(s) are waiting or on a 3D step; "
            "finish or delete them before downgrading"
        )
    _drop_checks_and_index([*NEW_CHECKS, *KEPT_CHECKS])
    for column in (
        "stop_requested",
        "cost_limit_usd",
        "cost_openrouter_usd",
        "cost_anthropic_usd",
        "chapters_done",
        "chapter_count",
        "style",
    ):
        op.drop_column("videos", column)
    op.execute("DROP TYPE video_style")
    _recreate_enums(OLD_STATUSES, OLD_STEPS, {})
    _create_checks_and_index({**KEPT_CHECKS, **OLD_CHECKS})
