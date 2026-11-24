"""Tests for the SQL migration runner."""

from pathlib import Path

import psycopg
import pytest
from psycopg.rows import TupleRow

from simone.db.migrate import MIGRATIONS_DIR, apply_migrations

Conn = psycopg.Connection[TupleRow]


def write(directory: Path, name: str, sql: str) -> None:
    (directory / name).write_text(sql)


def recorded_versions(conn: Conn) -> list[str]:
    rows = conn.execute("SELECT version FROM schema_migrations ORDER BY version").fetchall()
    return [str(row[0]) for row in rows]


def table_exists(conn: Conn, name: str) -> bool:
    row = conn.execute("SELECT to_regclass(%s) IS NOT NULL", (f"public.{name}",)).fetchone()
    return row is not None and row[0] is True


def test_applies_real_migrations_to_blank_database(blank_conn: Conn) -> None:
    applied = apply_migrations(blank_conn)

    assert applied == ["0001_initial"]
    assert recorded_versions(blank_conn) == ["0001_initial"]
    for table in ("briefs", "verdicts", "brief_events", "schema_migrations"):
        assert table_exists(blank_conn, table)
    for table in ("topic_embeddings", "overrides", "labels", "experiment_runs"):
        assert not table_exists(blank_conn, table)


def test_default_migrations_dir_holds_the_initial_file() -> None:
    assert (MIGRATIONS_DIR / "0001_initial.sql").is_file()


def test_running_twice_is_a_no_op(blank_conn: Conn) -> None:
    first = apply_migrations(blank_conn)
    second = apply_migrations(blank_conn)

    assert first == ["0001_initial"]
    assert second == []
    assert recorded_versions(blank_conn) == ["0001_initial"]


def test_applies_files_in_numeric_order(blank_conn: Conn, tmp_path: Path) -> None:
    write(tmp_path, "0010_third.sql", "INSERT INTO log (n) VALUES (3);")
    write(tmp_path, "0002_second.sql", "INSERT INTO log (n) VALUES (2);")
    write(tmp_path, "0001_first.sql", "CREATE TABLE log (id serial PRIMARY KEY, n int);")
    write(tmp_path, "notes.txt", "not a migration")

    applied = apply_migrations(blank_conn, tmp_path)

    assert applied == ["0001_first", "0002_second", "0010_third"]
    rows = blank_conn.execute("SELECT n FROM log ORDER BY id").fetchall()
    assert [row[0] for row in rows] == [2, 3]


def test_only_new_files_are_applied_on_a_later_run(blank_conn: Conn, tmp_path: Path) -> None:
    write(tmp_path, "0001_first.sql", "CREATE TABLE one (id int);")
    apply_migrations(blank_conn, tmp_path)
    write(tmp_path, "0002_second.sql", "CREATE TABLE two (id int);")

    assert apply_migrations(blank_conn, tmp_path) == ["0002_second"]
    assert recorded_versions(blank_conn) == ["0001_first", "0002_second"]


def test_failing_migration_rolls_back_and_keeps_earlier_ones(
    blank_conn: Conn, tmp_path: Path
) -> None:
    write(tmp_path, "0001_ok.sql", "CREATE TABLE kept (id int);")
    write(tmp_path, "0002_bad.sql", "CREATE TABLE half_done (id int); SELECT * FROM missing_table;")
    write(tmp_path, "0003_never.sql", "CREATE TABLE never (id int);")

    with pytest.raises(psycopg.Error):
        apply_migrations(blank_conn, tmp_path)

    assert recorded_versions(blank_conn) == ["0001_ok"]
    assert table_exists(blank_conn, "kept")
    assert not table_exists(blank_conn, "half_done")
    assert not table_exists(blank_conn, "never")
