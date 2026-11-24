"""Engine construction."""

from simone.db.connection import make_engine


def test_engine_pings_connections_before_use() -> None:
    engine = make_engine("postgresql://u:p@127.0.0.1:1/none")
    assert engine.pool._pre_ping is True  # SQLAlchemy keeps the flag only on the pool
