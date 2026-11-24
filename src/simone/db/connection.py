"""Database connections: one short-lived psycopg connection per unit of work."""

from typing import Protocol

import psycopg
from psycopg.rows import TupleRow

type Conn = psycopg.Connection[TupleRow]


class ConnectionFactory(Protocol):
    """Opens a new connection each time it is called."""

    def __call__(self) -> Conn: ...


def connect(url: str) -> Conn:
    """Open an autocommit connection.

    Autocommit means nothing is ever left idle in an open transaction; every write that must be
    atomic wraps itself in ``with conn.transaction():``.
    """
    return psycopg.Connection.connect(url, autocommit=True)


def connection_factory(url: str) -> ConnectionFactory:
    """Bind a database URL into a factory that opens connections on demand."""

    def factory() -> Conn:
        return connect(url)

    return factory
