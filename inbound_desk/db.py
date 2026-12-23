"""Pooled PostgreSQL access. Every block is one transaction."""
import os
from contextlib import contextmanager
from threading import Lock

import psycopg
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from .config import PACKAGE

POOL_SIZE = 8
_pools = {}
_lock = Lock()


def _pool(url):
    with _lock:
        if url not in _pools:
            # Prepared statements stay off so a transaction-mode pooler such as Supabase's works.
            _pools[url] = ConnectionPool(url, min_size=1, max_size=POOL_SIZE, timeout=5, open=True,
                                         check=ConnectionPool.check_connection,
                                         kwargs={"connect_timeout": 5, "row_factory": dict_row,
                                                 "prepare_threshold": None})
        return _pools[url]


def _url():
    url = os.getenv("DATABASE_URL")
    if not url:
        raise psycopg.OperationalError("database unavailable")
    return url


@contextmanager
def database(*, readonly=False):
    with _pool(_url()).connection() as conn:
        if readonly:
            # Set per transaction so the mode never leaks to the next user of a pooled connection.
            conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        conn.execute("SET LOCAL statement_timeout = '5s'; SET LOCAL lock_timeout = '2s'; SET LOCAL timezone = 'UTC'")
        yield conn


def close_pools():
    with _lock:
        while _pools:
            _pools.popitem()[1].close()


def migrate():
    """Apply the additive, repeatable schema under a lock so concurrent deploys are safe."""
    with psycopg.connect(_url(), connect_timeout=5) as conn:
        conn.execute("SELECT pg_advisory_xact_lock(21439, 1)")
        conn.execute((PACKAGE / "schema.sql").read_text(encoding="utf-8"))
