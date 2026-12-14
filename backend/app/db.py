"""PostgreSQL access: one connection pool, one transaction per `with transaction()` block.

We use plain SQL through psycopg 3 instead of an ORM: the concurrency guarantees in this
app (row locks, conditional updates, unique constraints) are easiest to reason about and
explain when the SQL is visible.
"""
from __future__ import annotations

import logging
import time
from contextlib import contextmanager
from typing import Iterator

import psycopg
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from .config import settings

log = logging.getLogger("returndesk.db")

_pool: ConnectionPool | None = None


def wait_for_database(timeout_seconds: float = 60.0) -> None:
    """Block until PostgreSQL accepts connections (compose healthcheck is the first line of defence)."""
    deadline = time.monotonic() + timeout_seconds
    while True:
        try:
            with psycopg.connect(settings.database_url, connect_timeout=3):
                return
        except psycopg.OperationalError as exc:
            if time.monotonic() > deadline:
                raise
            log.info("Waiting for database: %s", exc)
            time.sleep(1)


def init_pool() -> None:
    global _pool
    if _pool is None:
        _pool = ConnectionPool(
            settings.database_url,
            min_size=2,
            max_size=20,
            kwargs={"row_factory": dict_row},
            open=True,
        )
        _pool.wait(timeout=30)


def close_pool() -> None:
    global _pool
    if _pool is not None:
        _pool.close()
        _pool = None


@contextmanager
def transaction() -> Iterator[psycopg.Connection]:
    """Borrow a connection; COMMIT when the block exits normally, ROLLBACK on any exception."""
    if _pool is None:
        raise RuntimeError("Database pool is not initialised")
    with _pool.connection() as conn:
        yield conn

