"""Transactional, append-only migrations for a fresh demo database."""

import hashlib
from pathlib import Path

import psycopg

from service.config import database_url

FILES = sorted((Path(__file__).parent / "migrations").glob("[0-9][0-9][0-9]_*.sql"))


def manifest() -> list[tuple[str, str]]:
    return [(path.name, hashlib.sha256(path.read_bytes()).hexdigest()) for path in FILES]


def migrate(dsn: str) -> None:
    with psycopg.connect(dsn) as conn:
        if conn.execute("SELECT current_user").fetchone() != ("ps_migrate",):
            raise ValueError("Dedicated migration role required")
        conn.execute("SELECT pg_advisory_xact_lock(752114, 1)")
        conn.execute("REVOKE CREATE ON SCHEMA public FROM PUBLIC")
        conn.execute("CREATE SCHEMA IF NOT EXISTS ps AUTHORIZATION ps_migrate")
        conn.execute("REVOKE ALL ON SCHEMA ps FROM PUBLIC")
        conn.execute("ALTER DEFAULT PRIVILEGES REVOKE EXECUTE ON FUNCTIONS FROM PUBLIC")
        conn.execute("""CREATE TABLE IF NOT EXISTS ps.migrations (
            version text PRIMARY KEY, sha256 text NOT NULL,
            applied_at timestamptz NOT NULL DEFAULT clock_timestamp())""")
        applied = conn.execute(
            "SELECT version, sha256 FROM ps.migrations ORDER BY version"
        ).fetchall()
        expected = manifest()
        if not expected or applied != expected[: len(applied)]:
            raise ValueError("Migration history does not match this build")
        for path, entry in zip(FILES[len(applied) :], expected[len(applied) :], strict=True):
            script = path.read_bytes()
            if hashlib.sha256(script).hexdigest() != entry[1]:
                raise ValueError("Migration changed during startup")
            conn.execute(script)
            conn.execute("INSERT INTO ps.migrations (version, sha256) VALUES (%s, %s)", entry)


if __name__ == "__main__":
    migrate(database_url())
