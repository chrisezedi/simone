"""Live check that psycopg connects to both databases and whether pgvector is available.

Run (free; needs `docker compose up -d postgres` first):

    uv run --env-file .env python -m scripts.live.verify_postgres

Connects with psycopg 3 to DATABASE_URL and TEST_DATABASE_URL, runs ``select version()`` and
lists ``pg_available_extensions`` (reporting whether ``vector`` is AVAILABLE and INSTALLED; it
never runs CREATE EXTENSION). Saves ``docs/research/live/2026-11-24-postgres.json``. Connection
URLs are never saved, only host, port and database name; the passwords are also redacted.
"""

import os
import sys
from urllib.parse import urlsplit

import psycopg

from scripts.live._common import (
    LIVE_DIR,
    JSONValue,
    load_secrets,
    redact,
    write_capture,
)

CONNECT_TIMEOUT_SECONDS = 10
DATABASE_ENV_VARS = ("DATABASE_URL", "TEST_DATABASE_URL")


def check_database(url: str) -> dict[str, JSONValue]:
    parts = urlsplit(url)
    result: dict[str, JSONValue] = {
        "host": parts.hostname,
        "port": parts.port,
        "dbname": parts.path.lstrip("/"),
        "user": parts.username,
    }
    try:
        with (
            psycopg.connect(url, connect_timeout=CONNECT_TIMEOUT_SECONDS) as conn,
            conn.cursor() as cur,
        ):
            cur.execute("select version()")
            row = cur.fetchone()
            result["version"] = row[0] if row and isinstance(row[0], str) else None
            cur.execute(
                "select name, default_version, installed_version, comment "
                "from pg_available_extensions order by name"
            )
            extensions: list[JSONValue] = []
            for name, default_version, installed_version, comment in cur.fetchall():
                extensions.append(
                    {
                        "name": name,
                        "default_version": default_version,
                        "installed_version": installed_version,
                        "comment": comment,
                    }
                )
            result["connected"] = True
            result["available_extensions"] = extensions
            vector = [e for e in extensions if isinstance(e, dict) and e.get("name") == "vector"]
            result["vector_available"] = bool(vector)
            result["vector_installed_version"] = (
                vector[0].get("installed_version") if vector else None
            )
    except psycopg.Error as exc:
        result["connected"] = False
        result["error"] = f"{type(exc).__name__}: {exc}"
    return result


def main() -> int:
    secrets = load_secrets()
    report: dict[str, JSONValue] = {}
    for env_name in DATABASE_ENV_VARS:
        url = os.environ.get(env_name, "")
        if not url:
            report[env_name] = {"connected": False, "error": f"{env_name} is not set"}
            continue
        password = urlsplit(url).password
        if password:
            secrets.append(password)
        report[env_name] = check_database(url)

    path = write_capture("postgres", redact(report, secrets), LIVE_DIR)

    print(f"Saved: {path}")
    all_ok = True
    for env_name, entry in report.items():
        if not isinstance(entry, dict):
            continue
        print(f"--- {env_name}: {entry.get('host')}:{entry.get('port')}/{entry.get('dbname')}")
        if entry.get("connected") is not True:
            all_ok = False
            print(f"  NOT CONNECTED: {entry.get('error')}")
            continue
        extensions = entry.get("available_extensions")
        count = len(extensions) if isinstance(extensions, list) else 0
        print(f"  version: {entry.get('version')}")
        print(f"  available extensions: {count}")
        print(f"  vector available: {entry.get('vector_available')}")
        print(f"  vector installed version: {entry.get('vector_installed_version')}")
    return 0 if all_ok else 1


if __name__ == "__main__":
    sys.exit(main())
