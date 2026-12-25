"""Tests for the Alembic migrations, run against the real test database."""

from decimal import Decimal

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from sqlmodel import SQLModel

import core.db.models  # noqa: F401  (registers the tables on SQLModel.metadata)

TABLES = {
    "briefs",
    "verdicts",
    "brief_events",
    "source_pages",
    "scripts",
    "videos",
    "connected_accounts",
    "posts",
    "post_deliveries",
    "alembic_version",
}
ENUMS = {
    "brief_status",
    "topic_type",
    "brief_origin",
    "script_status",
    "video_status",
    "video_step",
    "video_style",
    "social_platform",
    "post_draft_status",
    "post_privacy",
    "delivery_platform",
    "delivery_status",
}
CHECKS = {
    "briefs": {
        "ck_briefs_topic_length",
        "ck_briefs_passed_iff_complete",
        "ck_briefs_brief_iff_complete",
        "ck_briefs_running_has_heartbeat",
        "ck_briefs_step_only_while_running",
        "ck_briefs_running_not_finished",
        "ck_briefs_angle_source",
        "ck_briefs_angle_attempt",
    },
    "verdicts": {
        "ck_verdicts_criterion",
        "ck_verdicts_source",
        "ck_verdicts_verdict",
        "ck_verdicts_outcome",
        "ck_verdicts_judge_rows_complete",
    },
    "brief_events": {"ck_brief_events_kind"},
    "scripts": {
        "ck_scripts_script_iff_ready",
        "ck_scripts_reason_iff_failed",
        "ck_scripts_finished_iff_not_writing",
        "ck_scripts_ready_has_prompt_and_model",
    },
    "videos": {
        "ck_videos_step_iff_making",
        "ck_videos_failed_fields_iff_failed",
        "ck_videos_outputs_iff_ready",
        "ck_videos_finished_iff_done",
        "ck_videos_chapters",
        "ck_videos_costs",
    },
    "posts": {
        "ck_posts_failure_reason_iff_draft_failed",
        "ck_posts_title_length",
        "ck_posts_description_length",
        "ck_posts_draft_cost_not_negative",
    },
    "post_deliveries": {
        "ck_post_deliveries_reason_iff_failed",
        "ck_post_deliveries_address_and_time_iff_posted",
        "ck_post_deliveries_container_has_account",
        "ck_post_deliveries_not_unsure_when_posted",
    },
}
INDEXES = {
    "idx_briefs_status",
    "idx_briefs_updated_at",
    "idx_verdicts_brief",
    "idx_events_brief",
    "ux_videos_one_making",
}


def table_names(engine: sa.Engine) -> set[str]:
    return set(sa.inspect(engine).get_table_names(schema="public"))


def enum_names(engine: sa.Engine) -> set[str]:
    with engine.connect() as connection:
        rows = connection.execute(
            sa.text(
                "SELECT t.typname FROM pg_type t JOIN pg_namespace n ON n.oid = t.typnamespace "
                "WHERE t.typtype = 'e' AND n.nspname = 'public'"
            )
        )
        return {str(row[0]) for row in rows}


def check_names(engine: sa.Engine, table: str) -> set[str]:
    inspector = sa.inspect(engine)
    return {str(check["name"]) for check in inspector.get_check_constraints(table)}


def index_names(engine: sa.Engine) -> set[str]:
    inspector = sa.inspect(engine)
    names: set[str] = set()
    for table in ("briefs", "verdicts", "brief_events", "videos"):
        names |= {str(index["name"]) for index in inspector.get_indexes(table)}
    return names


def test_upgrade_head_creates_the_expected_schema(
    blank_engine: sa.Engine, alembic_config: Config
) -> None:
    command.upgrade(alembic_config, "head")

    assert table_names(blank_engine) == TABLES
    assert enum_names(blank_engine) == ENUMS
    for table, expected in CHECKS.items():
        assert check_names(blank_engine, table) == expected
    assert index_names(blank_engine) >= INDEXES


def test_downgrade_base_removes_tables_and_enum_types(
    blank_engine: sa.Engine, alembic_config: Config
) -> None:
    command.upgrade(alembic_config, "head")

    command.downgrade(alembic_config, "base")

    assert table_names(blank_engine) <= {"alembic_version"}
    assert enum_names(blank_engine) == set()


def test_upgrade_again_after_downgrade_is_clean(
    blank_engine: sa.Engine, alembic_config: Config
) -> None:
    command.upgrade(alembic_config, "head")
    command.downgrade(alembic_config, "base")

    command.upgrade(alembic_config, "head")
    command.upgrade(alembic_config, "head")  # already at head: a no-op

    assert table_names(blank_engine) == TABLES
    assert enum_names(blank_engine) == ENUMS


def _criteria(engine: sa.Engine) -> list[str]:
    with engine.connect() as connection:
        rows = connection.execute(sa.text("SELECT criterion FROM verdicts ORDER BY id"))
        return [str(row[0]) for row in rows]


def test_0002_renumbers_saved_quote_checks_and_back(
    blank_engine: sa.Engine, alembic_config: Config
) -> None:
    command.upgrade(alembic_config, "0001")
    with blank_engine.begin() as connection:
        connection.execute(
            sa.text(
                "INSERT INTO briefs (id, topic, origin, status, schema_version) "
                "VALUES ('b1', 'Why is the sky blue?', 'api', 'error', 1)"
            )
        )
        connection.execute(
            sa.text(
                "INSERT INTO verdicts (brief_id, criterion, source, verdict, rulebook_version) "
                "VALUES ('b1', 'M1', 'code', 'pass', 2), ('b1', 'M3', 'code', 'fail', 2)"
            )
        )

    command.upgrade(alembic_config, "0002")
    assert _criteria(blank_engine) == ["M1", "M2"]

    command.downgrade(alembic_config, "0001")
    assert _criteria(blank_engine) == ["M1", "M3"]


def test_models_match_migrated_database(blank_engine: sa.Engine, alembic_config: Config) -> None:
    command.upgrade(alembic_config, "head")

    with blank_engine.connect() as connection:
        context = MigrationContext.configure(connection, opts={"compare_type": True})
        diff = compare_metadata(context, SQLModel.metadata)

    assert diff == []


def test_0004_keeps_old_rows_and_downgrade_drops_judge_rows_first(
    blank_engine: sa.Engine, alembic_config: Config
) -> None:
    command.upgrade(alembic_config, "0003")
    with blank_engine.begin() as connection:
        connection.execute(
            sa.text(
                "INSERT INTO briefs (id, topic, origin, status, schema_version) "
                "VALUES ('b1', 'Why is the sky blue?', 'api', 'error', 1)"
            )
        )
        connection.execute(
            sa.text(
                "INSERT INTO verdicts (brief_id, criterion, source, verdict, rulebook_version) "
                "VALUES ('b1', 'M1', 'code', 'pass', 2)"
            )
        )

    command.upgrade(alembic_config, "0004")
    with blank_engine.begin() as connection:
        old = connection.execute(
            sa.text("SELECT outcome, fact, judge_model FROM verdicts WHERE criterion = 'M1'")
        ).one()
        assert tuple(old) == (None, None, None)
        connection.execute(
            sa.text(
                "INSERT INTO verdicts (brief_id, criterion, source, claim_id, verdict, "
                "rulebook_version, judge_model, fact, outcome) "
                "VALUES ('b1', 'M3', 'judge', 'C1', NULL, 2, 'm', '{}', 'removed')"
            )
        )
        connection.execute(
            sa.text("INSERT INTO brief_events (brief_id, kind) VALUES ('b1', 'judged')")
        )

    command.downgrade(alembic_config, "0003")
    assert _criteria(blank_engine) == ["M1"]
    with blank_engine.connect() as connection:
        kinds = connection.execute(sa.text("SELECT kind FROM brief_events")).scalars().all()
    assert kinds == []


def _briefs_columns(engine: sa.Engine) -> set[str]:
    return {str(c["name"]) for c in sa.inspect(engine).get_columns("briefs")}


def test_0005_adds_current_step_keeping_old_rows_and_downgrade_removes_it(
    blank_engine: sa.Engine, alembic_config: Config
) -> None:
    command.upgrade(alembic_config, "0004")
    with blank_engine.begin() as connection:
        connection.execute(
            sa.text(
                "INSERT INTO briefs (id, topic, origin, status, schema_version, heartbeat_at) "
                "VALUES ('b1', 'Why is the sky blue?', 'api', 'running', 1, now()), "
                "('b2', 'Why is grass green?', 'api', 'error', 1, NULL)"
            )
        )

    command.upgrade(alembic_config, "0005")
    assert "current_step" in _briefs_columns(blank_engine)
    assert "ck_briefs_step_only_while_running" in check_names(blank_engine, "briefs")
    with blank_engine.begin() as connection:
        steps = connection.execute(sa.text("SELECT current_step FROM briefs")).scalars().all()
        assert steps == [None, None]
        connection.execute(sa.text("UPDATE briefs SET current_step = 'planning' WHERE id = 'b1'"))

    command.downgrade(alembic_config, "0004")
    assert "current_step" not in _briefs_columns(blank_engine)
    assert "ck_briefs_step_only_while_running" not in check_names(blank_engine, "briefs")
    with blank_engine.connect() as connection:
        ids = connection.execute(sa.text("SELECT id FROM briefs ORDER BY id")).scalars().all()
    assert ids == ["b1", "b2"]


def test_0006_fills_finished_at_from_the_first_running_event_and_downgrade_removes_it(
    blank_engine: sa.Engine, alembic_config: Config
) -> None:
    command.upgrade(alembic_config, "0005")
    with blank_engine.begin() as connection:
        connection.execute(
            sa.text(
                "INSERT INTO briefs (id, topic, origin, status, passed, brief, schema_version, "
                "heartbeat_at) VALUES "
                "('b1', 'finished', 'api', 'error', NULL, NULL, 1, NULL), "
                "('b2', 'retired later', 'api', 'complete', false, '{}', 1, NULL), "
                "('b3', 'no event', 'experiment', 'insufficient', NULL, NULL, 1, NULL), "
                "('b4', 'still running', 'api', 'running', NULL, NULL, 1, now())"
            )
        )
        connection.execute(
            sa.text(
                "INSERT INTO brief_events (brief_id, kind, detail, created_at) VALUES "
                "('b1', 'created', NULL, '2026-11-29 14:00:00+00'), "
                '(\'b1\', \'status_changed\', \'{"from": "running", "to": "error"}\', '
                "'2026-11-29 14:36:00+00'), "
                '(\'b2\', \'status_changed\', \'{"from": "running", "to": "complete"}\', '
                "'2026-11-28 09:10:00+00'), "
                '(\'b2\', \'status_changed\', \'{"from": "complete", "to": "complete"}\', '
                "'2026-11-29 20:00:00+00'), "
                "('b3', 'created', NULL, '2026-11-27 08:00:00+00'), "
                "('b4', 'created', NULL, '2026-11-30 08:00:00+00')"
            )
        )

    command.upgrade(alembic_config, "0006")
    assert "finished_at" in _briefs_columns(blank_engine)
    assert "ck_briefs_running_not_finished" in check_names(blank_engine, "briefs")
    with blank_engine.begin() as connection:
        rows = connection.execute(
            sa.text(
                "SELECT id, to_char(finished_at AT TIME ZONE 'UTC', 'YYYY-MM-DD HH24:MI') "
                "FROM briefs ORDER BY id"
            )
        ).all()
        assert [tuple(r) for r in rows] == [
            ("b1", "2026-11-29 14:36"),
            ("b2", "2026-11-28 09:10"),  # the first ending, not the later retirement
            ("b3", None),  # no event: unknown
            ("b4", None),  # still running
        ]
        with pytest.raises(sa.exc.IntegrityError), connection.begin_nested():
            connection.execute(sa.text("UPDATE briefs SET finished_at = now() WHERE id = 'b4'"))

    command.downgrade(alembic_config, "0005")
    assert "finished_at" not in _briefs_columns(blank_engine)
    assert "ck_briefs_running_not_finished" not in check_names(blank_engine, "briefs")
    with blank_engine.connect() as connection:
        ids = connection.execute(sa.text("SELECT id FROM briefs ORDER BY id")).scalars().all()
    assert ids == ["b1", "b2", "b3", "b4"]


def test_0007_adds_the_scripts_table_keeping_briefs_and_downgrade_removes_it(
    blank_engine: sa.Engine, alembic_config: Config
) -> None:
    command.upgrade(alembic_config, "0006")
    with blank_engine.begin() as connection:
        connection.execute(
            sa.text(
                "INSERT INTO briefs (id, topic, origin, status, passed, brief, schema_version) "
                "VALUES ('b1', 'Why is the sky blue?', 'api', 'complete', true, '{}', 2)"
            )
        )

    command.upgrade(alembic_config, "0007")
    assert "scripts" in table_names(blank_engine)
    assert "script_status" in enum_names(blank_engine)
    with blank_engine.begin() as connection:
        connection.execute(
            sa.text(
                "INSERT INTO scripts (brief_id, status, prompt_name) "
                "VALUES ('b1', 'writing', 'scriptwriter/write_script')"
            )
        )

    command.downgrade(alembic_config, "0006")
    assert "scripts" not in table_names(blank_engine)
    assert "script_status" not in enum_names(blank_engine)
    with blank_engine.connect() as connection:
        ids = connection.execute(sa.text("SELECT id FROM briefs")).scalars().all()
    assert ids == ["b1"]


def test_0008_adds_the_videos_table_keeping_scripts_and_downgrade_removes_it(
    blank_engine: sa.Engine, alembic_config: Config
) -> None:
    command.upgrade(alembic_config, "0007")
    with blank_engine.begin() as connection:
        connection.execute(
            sa.text(
                "INSERT INTO briefs (id, topic, origin, status, passed, brief, schema_version) "
                "VALUES ('b1', 'Why is the sky blue?', 'api', 'complete', true, '{}', 2)"
            )
        )

    command.upgrade(alembic_config, "0008")
    assert "videos" in table_names(blank_engine)
    assert {"video_status", "video_step"} <= enum_names(blank_engine)
    with blank_engine.begin() as connection:
        script_id = connection.execute(
            sa.text("SELECT id FROM scripts WHERE brief_id = 'b1'")
        ).scalar_one_or_none()
        if script_id is None:
            script_id = connection.execute(
                sa.text(
                    "INSERT INTO scripts (brief_id, status, prompt_name) "
                    "VALUES ('b1', 'writing', 'scriptwriter/write_script') RETURNING id"
                )
            ).scalar_one()
        connection.execute(
            sa.text(
                "INSERT INTO videos (brief_id, script_id, status, current_step, working_dir) "
                "VALUES ('b1', :script_id, 'making', 'finding_pictures', '/tmp/w')"
            ),
            {"script_id": script_id},
        )

    command.downgrade(alembic_config, "0007")
    assert "videos" not in table_names(blank_engine)
    assert not {"video_status", "video_step"} & enum_names(blank_engine)
    with blank_engine.connect() as connection:
        scripts = connection.execute(sa.text("SELECT brief_id FROM scripts")).scalars().all()
    assert scripts == ["b1"]


ANGLE_COLUMNS = {
    "angle_question",
    "angle_source",
    "angle_attempt",
    "first_angle_question",
    "first_angle_failure",
}


def test_0009_adds_the_angle_columns_keeping_old_rows_and_downgrade_removes_them(
    blank_engine: sa.Engine, alembic_config: Config
) -> None:
    command.upgrade(alembic_config, "0008")
    with blank_engine.begin() as connection:
        connection.execute(
            sa.text(
                "INSERT INTO briefs (id, topic, origin, status, passed, brief, schema_version) "
                "VALUES ('b1', 'Why is the sky blue?', 'api', 'complete', true, '{}', 2)"
            )
        )

    command.upgrade(alembic_config, "0009")
    assert _briefs_columns(blank_engine) >= ANGLE_COLUMNS
    assert {"ck_briefs_angle_source", "ck_briefs_angle_attempt"} <= check_names(
        blank_engine, "briefs"
    )
    with blank_engine.begin() as connection:
        old = connection.execute(
            sa.text(
                "SELECT angle_question, angle_source, angle_attempt, first_angle_question, "
                "first_angle_failure FROM briefs"
            )
        ).one()
        assert tuple(old) == (None, None, None, None, None)  # no backfill: old briefs show none
        connection.execute(
            sa.text(
                "UPDATE briefs SET angle_question = 'Q', angle_source = 'owner', angle_attempt = 1"
            )
        )

    command.downgrade(alembic_config, "0008")
    assert not ANGLE_COLUMNS & _briefs_columns(blank_engine)
    assert not {"ck_briefs_angle_source", "ck_briefs_angle_attempt"} & check_names(
        blank_engine, "briefs"
    )
    with blank_engine.connect() as connection:
        ids = connection.execute(sa.text("SELECT id FROM briefs")).scalars().all()
    assert ids == ["b1"]


VIDEO_3D_COLUMNS = {
    "style",
    "chapter_count",
    "chapters_done",
    "cost_anthropic_usd",
    "cost_openrouter_usd",
    "cost_limit_usd",
    "stop_requested",
}


def _videos_columns(engine: sa.Engine) -> set[str]:
    return {str(column["name"]) for column in sa.inspect(engine).get_columns("videos")}


def _photo_video_rows(engine: sa.Engine) -> None:
    """A ready and a failed photo video, as 0008 stored them."""
    with engine.begin() as connection:
        for brief_id in ("b1", "b2"):
            connection.execute(
                sa.text(
                    "INSERT INTO briefs (id, topic, origin, status, passed, brief, schema_version)"
                    " VALUES (:id, 'Why is the sky blue?', 'api', 'complete', true, '{}', 2)"
                ),
                {"id": brief_id},
            )
            connection.execute(
                sa.text(
                    "INSERT INTO scripts (brief_id, status, prompt_name) "
                    "VALUES (:id, 'writing', 'scriptwriter/write_script')"
                ),
                {"id": brief_id},
            )
        connection.execute(
            sa.text(
                "INSERT INTO videos (brief_id, script_id, status, working_dir, folder_path, "
                "video_path, credits, cost_usd, finished_at) SELECT 'b1', id, 'ready', '/w/b1', "
                "'/v', '/v/video.mp4', '[]', 0.40, now() FROM scripts WHERE brief_id = 'b1'"
            )
        )
        connection.execute(
            sa.text(
                "INSERT INTO videos (brief_id, script_id, status, failed_step, failure_reason, "
                "working_dir, finished_at) SELECT 'b2', id, 'failed', 'finding_pictures', "
                "'Interrupted', '/w/b2', now() FROM scripts WHERE brief_id = 'b2'"
            )
        )


def test_0010_makes_videos_3d_keeping_photo_rows_and_downgrade_restores_them(
    blank_engine: sa.Engine, alembic_config: Config
) -> None:
    command.upgrade(alembic_config, "0009")
    _photo_video_rows(blank_engine)

    command.upgrade(alembic_config, "0010")
    assert _videos_columns(blank_engine) >= VIDEO_3D_COLUMNS
    with blank_engine.begin() as connection:
        rows = connection.execute(
            sa.text(
                "SELECT brief_id, style, status, failed_step, cost_anthropic_usd, "
                "cost_openrouter_usd, cost_limit_usd, stop_requested FROM videos ORDER BY brief_id"
            )
        ).all()
        assert [tuple(row) for row in rows] == [
            ("b1", "photo", "ready", None, 0, Decimal("0.4000"), Decimal("3.0000"), False),
            ("b2", "photo", "failed", "voicing", 0, 0, Decimal("3.0000"), False),
        ]
        # A 3D video can wait its turn, and is on one of the 3D steps while making.
        connection.execute(
            sa.text(
                "UPDATE videos SET status = 'waiting', failed_step = NULL, "
                "failure_reason = NULL, finished_at = NULL WHERE brief_id = 'b2'"
            )
        )
        connection.execute(
            sa.text(
                "UPDATE videos SET status = 'making', "
                "current_step = 'writing_chapters', chapter_count = 6, "
                "chapters_done = 2, folder_path = NULL, video_path = NULL, "
                "credits = NULL, finished_at = NULL WHERE brief_id = 'b1'"
            )
        )

    with pytest.raises(Exception, match="waiting or on a 3D step"):
        command.downgrade(alembic_config, "0009")
    with blank_engine.begin() as connection:
        connection.execute(sa.text("DELETE FROM videos WHERE brief_id = 'b1'"))
        connection.execute(
            sa.text(
                "UPDATE videos SET status = 'failed', failed_step = 'voicing', "
                "failure_reason = 'Interrupted', finished_at = now()"
            )
        )

    command.downgrade(alembic_config, "0009")
    assert not VIDEO_3D_COLUMNS & _videos_columns(blank_engine)
    with blank_engine.connect() as connection:
        kept = connection.execute(sa.text("SELECT brief_id, failed_step FROM videos")).all()
    assert [tuple(row) for row in kept] == [("b2", "voicing")]


def test_0011_adds_part_names_and_downgrade_removes_them(
    blank_engine: sa.Engine, alembic_config: Config
) -> None:
    command.upgrade(alembic_config, "0009")
    _photo_video_rows(blank_engine)
    command.upgrade(alembic_config, "0011")
    assert "part_names" in _videos_columns(blank_engine)
    with blank_engine.begin() as connection:
        assert connection.execute(sa.text("SELECT part_names FROM videos")).scalars().all() == [
            None,
            None,
        ]
    command.downgrade(alembic_config, "0010")
    assert "part_names" not in _videos_columns(blank_engine)


LOST_CONNECTION_REASON = (
    "The connection to YouTube was lost. Check your channel before posting again: the video may "
    "already be there."
)
# One post for each way posting could have ended before 0019: status, id on YouTube, when it was
# posted, and why the last try failed.
OLD_POSTS: dict[str, tuple[str, str | None, str | None, str | None]] = {
    "b_draft": ("draft", None, None, None),
    "b_failed": ("draft", None, None, "YouTube refused the video: no"),
    "b_lost": ("draft", None, None, LOST_CONNECTION_REASON),
    "b_posted": ("posted", "dQw4w9WgXcQ", "2026-12-16 09:30:00+00", None),
    "b_posting": ("posting", None, None, None),
}


def _add_old_post(
    connection: sa.Connection, brief_id: str, post: tuple[str, str | None, str | None, str | None]
) -> None:
    """A brief with a script, a finished video and a post, as 0018 stored them."""
    ids = {"id": brief_id}
    for statement in (
        "INSERT INTO briefs (id, topic, origin, status, passed, brief, schema_version) "
        "VALUES (:id, 'Why is the sky blue?', 'api', 'complete', true, '{}', 2)",
        "INSERT INTO scripts (brief_id, status, prompt_name) "
        "VALUES (:id, 'writing', 'scriptwriter/write_script')",
        "INSERT INTO videos (brief_id, script_id, status, working_dir, folder_path, video_path, "
        "credits, finished_at) SELECT :id, id, 'ready', '/w', '/v', '/v/video.mp4', '[]', now() "
        "FROM scripts WHERE brief_id = :id",
    ):
        connection.execute(sa.text(statement), ids)
    status, youtube_video_id, posted_at, reason = post
    connection.execute(
        sa.text(
            "INSERT INTO posts (video_id, platform, status, draft_status, title, description, "
            "privacy, youtube_video_id, posted_at, posting_failure_reason, updated_at) "
            "SELECT id, 'youtube', CAST(:status AS post_status), 'ready', :id, 'Text', 'unlisted', "
            ":youtube_video_id, CAST(:posted_at AS timestamptz), :reason, "
            "'2026-12-16 10:00:00+00' FROM videos WHERE brief_id = :id"
        ),
        {
            "id": brief_id,
            "status": status,
            "youtube_video_id": youtube_video_id,
            "posted_at": posted_at,
            "reason": reason,
        },
    )


def _whole_posts(engine: sa.Engine) -> list[dict[str, object]]:
    with engine.connect() as connection:
        rows = connection.execute(sa.text("SELECT * FROM posts ORDER BY title")).mappings().all()
    return [dict(row) for row in rows]


def test_0019_moves_youtube_results_to_deliveries_and_downgrade_puts_every_one_back(
    blank_engine: sa.Engine, alembic_config: Config
) -> None:
    command.upgrade(alembic_config, "0018")
    with blank_engine.begin() as connection:
        for brief_id, post in OLD_POSTS.items():
            _add_old_post(connection, brief_id, post)
    before = _whole_posts(blank_engine)

    command.upgrade(alembic_config, "0019")

    with blank_engine.begin() as connection:
        deliveries = connection.execute(
            sa.text(
                "SELECT p.title, d.platform, d.status, d.platform_post_id, d.address, "
                "to_char(d.posted_at AT TIME ZONE 'UTC', 'YYYY-MM-DD HH24:MI'), "
                "d.failure_reason, d.may_already_be_posted "
                "FROM post_deliveries d JOIN posts p ON p.id = d.post_id ORDER BY p.title"
            )
        ).all()
        # Nothing about Instagram fits in the old table, so its rows go, and only they go.
        connection.execute(
            sa.text(
                "INSERT INTO post_deliveries (post_id, platform, status, address, posted_at) "
                "SELECT id, 'instagram', 'posted', 'https://www.instagram.com/x/', now() FROM posts"
            )
        )
    address = "https://www.youtube.com/shorts/dQw4w9WgXcQ"
    refused = "YouTube refused the video: no"
    assert [tuple(row) for row in deliveries] == [
        ("b_failed", "youtube", "failed", None, None, None, refused, False),
        ("b_lost", "youtube", "failed", None, None, None, LOST_CONNECTION_REASON, True),
        ("b_posted", "youtube", "posted", "dQw4w9WgXcQ", address, "2026-12-16 09:30", None, False),
        ("b_posting", "youtube", "posting", None, None, None, None, False),
    ]
    assert [post["title"] for post in _whole_posts(blank_engine)] == list(OLD_POSTS)

    command.downgrade(alembic_config, "0018")

    assert "post_deliveries" not in table_names(blank_engine)
    assert _whole_posts(blank_engine) == before


def test_0019_refuses_a_result_it_does_not_know_how_to_copy(
    blank_engine: sa.Engine, alembic_config: Config
) -> None:
    command.upgrade(alembic_config, "0018")
    with blank_engine.begin() as connection:
        _add_old_post(connection, "b_unsure", ("unsure", None, None, None))

    with pytest.raises(RuntimeError, match="1 posts have a status Simone never used"):
        command.upgrade(alembic_config, "0019")

    assert _whole_posts(blank_engine)[0]["status"] == "unsure"
