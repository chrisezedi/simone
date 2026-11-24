"""Alembic environment (online mode only).

The database URL comes from, in order: the ``sqlalchemy.url`` config option (tests set it),
an ``-x url=...`` command-line argument, then the ``DATABASE_URL`` environment variable.
"""

from alembic import context
from sqlmodel import SQLModel

import simone.db.models  # noqa: F401  (registers the tables on SQLModel.metadata)
from simone.config import read_env_value
from simone.db.connection import make_engine

config = context.config
target_metadata = SQLModel.metadata


def database_url() -> str:
    url = (
        config.get_main_option("sqlalchemy.url")
        or context.get_x_argument(as_dictionary=True).get("url")
        or read_env_value("DATABASE_URL")
    )
    if not url:
        raise RuntimeError("No database URL: set DATABASE_URL in .env (or pass -x url=...).")
    return url


def run_migrations_online() -> None:
    engine = make_engine(database_url())
    with engine.connect() as connection:
        context.configure(connection=connection, target_metadata=target_metadata, compare_type=True)
        with context.begin_transaction():
            context.run_migrations()
    engine.dispose()


if context.is_offline_mode():
    raise RuntimeError("Offline mode is not supported; run against a database.")
run_migrations_online()
