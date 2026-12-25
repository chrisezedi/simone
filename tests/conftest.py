"""Shared fixtures. Database fixtures only ever touch the ``simone_test`` database."""

import os
from collections.abc import Iterator
from pathlib import Path
from urllib.parse import urlsplit

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from sqlmodel import Session

from agents.publisher import temporary_video_link
from core.config import read_env_value
from core.db.connection import make_engine

TEST_DATABASE_NAME = "simone_test"
ALEMBIC_INI = Path(__file__).resolve().parent.parent / "alembic.ini"


def make_alembic_config(url: str) -> Config:
    """Alembic config pointing at ``url``; ``%`` is doubled because ini values are interpolated."""
    config = Config(str(ALEMBIC_INI))
    config.set_main_option("sqlalchemy.url", url.replace("%", "%%"))
    return config


def reset_schema(engine: sa.Engine) -> None:
    """Drop and recreate the public schema (types, tables, everything)."""
    with engine.begin() as connection:
        connection.execute(sa.text("DROP SCHEMA IF EXISTS public CASCADE"))
        connection.execute(sa.text("CREATE SCHEMA public"))


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    """Tests marked ``live`` hit real services; they run only with SIMONE_LIVE=1."""
    if os.environ.get("SIMONE_LIVE") == "1":
        return
    skip_live = pytest.mark.skip(reason="live test: set SIMONE_LIVE=1 to run")
    for item in items:
        if "live" in item.keywords:
            item.add_marker(skip_live)


@pytest.fixture(scope="session")
def test_database_url() -> str:
    url = read_env_value("TEST_DATABASE_URL") or ""
    if not url:
        pytest.fail(
            "TEST_DATABASE_URL is not set. Database tests need it, pointing at the "
            f"'{TEST_DATABASE_NAME}' database (set it in .env).",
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
def engine(test_database_url: str) -> Iterator[sa.Engine]:
    test_engine = make_engine(test_database_url)
    yield test_engine
    test_engine.dispose()


@pytest.fixture(scope="session")
def alembic_config(test_database_url: str) -> Config:
    return make_alembic_config(test_database_url)


@pytest.fixture(scope="session")
def migrated_engine(engine: sa.Engine, alembic_config: Config) -> sa.Engine:
    """Reset the test database's public schema once and run ``alembic upgrade head``."""
    reset_schema(engine)
    command.upgrade(alembic_config, "head")
    return engine


@pytest.fixture
def session(migrated_engine: sa.Engine) -> Iterator[Session]:
    """Session on the migrated test database, with data tables emptied."""
    with migrated_engine.begin() as connection:
        connection.execute(
            sa.text(
                "TRUNCATE briefs, verdicts, brief_events, connected_accounts "
                "RESTART IDENTITY CASCADE"
            )
        )
    with Session(migrated_engine) as db_session:
        yield db_session


@pytest.fixture
def blank_engine(engine: sa.Engine, alembic_config: Config) -> Iterator[sa.Engine]:
    """Engine on a schema with nothing in it; the migrated schema is restored afterwards."""
    reset_schema(engine)
    yield engine
    reset_schema(engine)
    command.upgrade(alembic_config, "head")


@pytest.fixture(autouse=True)
def never_open_a_public_link(monkeypatch: pytest.MonkeyPatch) -> None:
    """No test may put a video on the internet, whatever is installed on this computer."""
    monkeypatch.setattr(temporary_video_link, "CLOUDFLARED", "cloudflared-is-off-in-tests")
