"""Tests for the Alembic migrations, run against the real test database."""

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from sqlmodel import SQLModel

import simone.db.models  # noqa: F401  (registers the tables on SQLModel.metadata)

TABLES = {"briefs", "verdicts", "brief_events", "source_pages", "alembic_version"}
ENUMS = {"brief_status", "topic_type", "brief_origin"}
CHECKS = {
    "briefs": {
        "ck_briefs_topic_length",
        "ck_briefs_passed_iff_complete",
        "ck_briefs_brief_iff_complete",
        "ck_briefs_running_has_heartbeat",
        "ck_briefs_step_only_while_running",
        "ck_briefs_running_not_finished",
    },
    "verdicts": {
        "ck_verdicts_criterion",
        "ck_verdicts_source",
        "ck_verdicts_verdict",
        "ck_verdicts_outcome",
        "ck_verdicts_judge_rows_complete",
    },
    "brief_events": {"ck_brief_events_kind"},
}
INDEXES = {"idx_briefs_status", "idx_briefs_updated_at", "idx_verdicts_brief", "idx_events_brief"}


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
    for table in ("briefs", "verdicts", "brief_events"):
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
