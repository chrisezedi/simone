"""Apply numbered SQL migrations in order, recording each in ``schema_migrations``.

Run against ``DATABASE_URL`` with ``uv run --env-file .env python -m simone.db.migrate``.
"""

import os
import sys
from pathlib import Path

from simone.db.connection import Conn, connect

MIGRATIONS_DIR = Path(__file__).parent / "migrations"

_CREATE_TRACKING_TABLE = """
CREATE TABLE IF NOT EXISTS schema_migrations (
  version     TEXT PRIMARY KEY,
  applied_at  TIMESTAMPTZ NOT NULL DEFAULT now()
)
"""


def _version_of(path: Path) -> str:
    return path.stem


def apply_migrations(conn: Conn, migrations_dir: Path = MIGRATIONS_DIR) -> list[str]:
    """Apply every unapplied ``NNNN_*.sql`` file, lowest number first.

    Each file runs in its own transaction together with its ``schema_migrations`` row, so a
    failure rolls back that file only and earlier ones stay applied. Returns the versions applied
    by this call (empty when already up to date).
    """
    conn.execute(_CREATE_TRACKING_TABLE)
    done = {str(row[0]) for row in conn.execute("SELECT version FROM schema_migrations")}
    files = sorted(
        (p for p in migrations_dir.glob("*.sql") if p.stem.split("_", 1)[0].isdigit()),
        key=lambda p: (int(p.stem.split("_", 1)[0]), p.name),
    )
    applied: list[str] = []
    for path in files:
        version = _version_of(path)
        if version in done:
            continue
        # psycopg only types literal strings as queries; file contents are passed as bytes.
        sql = path.read_bytes()
        with conn.transaction():
            conn.execute(sql)
            conn.execute("INSERT INTO schema_migrations (version) VALUES (%s)", (version,))
        applied.append(version)
    return applied


def main() -> int:
    url = os.environ.get("DATABASE_URL", "")
    if not url:
        print("DATABASE_URL is not set", file=sys.stderr)
        return 1
    with connect(url) as conn:
        applied = apply_migrations(conn)
    print(f"Applied: {', '.join(applied) if applied else 'nothing (up to date)'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
