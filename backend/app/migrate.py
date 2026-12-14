"""Tiny forward-only migration runner.

Applies backend/app/migrations/NNN_name.sql files in order, records each in
schema_migrations, and holds a PostgreSQL advisory lock so two API processes booting
at the same time cannot run the same migration twice.
"""
from __future__ import annotations

import logging
from pathlib import Path

import psycopg

from .config import settings

log = logging.getLogger("returndesk.migrate")

MIGRATIONS_DIR = Path(__file__).parent / "migrations"
_LOCK_ID = 727_001  # arbitrary app-wide advisory lock id


def run_migrations() -> None:
    with psycopg.connect(settings.database_url, autocommit=True) as conn:
        conn.execute("SELECT pg_advisory_lock(%s)", (_LOCK_ID,))
        try:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS schema_migrations ("
                " version TEXT PRIMARY KEY,"
                " applied_at TIMESTAMPTZ NOT NULL DEFAULT now())"
            )
            applied = {row[0] for row in conn.execute("SELECT version FROM schema_migrations")}
            for path in sorted(MIGRATIONS_DIR.glob("*.sql")):
                if path.stem in applied:
                    continue
                log.info("Applying migration %s", path.name)
                # Each migration runs in its own transaction: all of it, or none of it.
                with conn.transaction():
                    conn.execute(path.read_text(encoding="utf-8"))
                    conn.execute("INSERT INTO schema_migrations (version) VALUES (%s)", (path.stem,))
        finally:
            conn.execute("SELECT pg_advisory_unlock(%s)", (_LOCK_ID,))

