"""Database engine and sessions: one engine per process, one short-lived session per unit."""

from typing import Protocol

import sqlalchemy as sa
from sqlmodel import Session


class SessionFactory(Protocol):
    """Opens a new session each time it is called."""

    def __call__(self) -> Session: ...


def make_engine(url: str) -> sa.Engine:
    """Create an engine for a Postgres URL, using psycopg 3 (the ``postgresql://`` form is fine)."""
    parsed = sa.make_url(url)
    if parsed.drivername == "postgresql":
        parsed = parsed.set(drivername="postgresql+psycopg")
    # pre-ping: a connection the server dropped while idle is replaced instead of failing a save.
    return sa.create_engine(parsed, pool_pre_ping=True)


def session_factory(engine: sa.Engine) -> SessionFactory:
    """Bind an engine into a factory that opens sessions on demand."""

    def factory() -> Session:
        return Session(engine)

    return factory
