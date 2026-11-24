"""Shared fixtures. Database fixtures only ever touch the ``simone_test`` database."""

import os
from collections.abc import Iterator
from urllib.parse import urlsplit

import psycopg
import pytest
from psycopg.rows import TupleRow

from simone.db.connection import connect
from simone.db.migrate import apply_migrations

TEST_DATABASE_NAME = "simone_test"


def reset_schema(conn: psycopg.Connection[TupleRow]) -> None:
    """Drop and recreate the public schema (types, tables, everything)."""
    conn.execute("DROP SCHEMA IF EXISTS public CASCADE")
    conn.execute("CREATE SCHEMA public")


@pytest.fixture(scope="session")
def test_database_url() -> str:
    url = os.environ.get("TEST_DATABASE_URL", "")
    if not url:
        pytest.fail(
            "TEST_DATABASE_URL is not set. Database tests need it, pointing at the "
            f"'{TEST_DATABASE_NAME}' database (run with `uv run --env-file .env pytest`).",
            pytrace=False,
        )
    name = urlsplit(url).path.lstrip("/")
    if name != TEST_DATABASE_NAME:
        pytest.fail(
            f"Refusing to run: TEST_DATABASE_URL points at database '{name}', "
            f"but the schema is dropped on every run so it must be '{TEST_DATABASE_NAME}'.",
            pytrace=False,
        )
    return url


@pytest.fixture(scope="session")
def migrated_database_url(test_database_url: str) -> str:
    """Reset the test database's public schema once and apply every migration."""
    with connect(test_database_url) as conn:
        reset_schema(conn)
        apply_migrations(conn)
    return test_database_url


@pytest.fixture
def conn(migrated_database_url: str) -> Iterator[psycopg.Connection[TupleRow]]:
    """Autocommit connection to the migrated test database, with data tables emptied."""
    with connect(migrated_database_url) as connection:
        connection.execute("TRUNCATE briefs, verdicts, brief_events RESTART IDENTITY CASCADE")
        yield connection


@pytest.fixture
def blank_conn(migrated_database_url: str) -> Iterator[psycopg.Connection[TupleRow]]:
    """Connection to a schema with nothing in it; the real migrations are restored afterwards."""
    with connect(migrated_database_url) as connection:
        reset_schema(connection)
        yield connection
        reset_schema(connection)
        apply_migrations(connection)
