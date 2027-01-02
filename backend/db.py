"""Postgres pools and a tiny dotenv loader."""
from __future__ import annotations

import os
from contextlib import contextmanager

from psycopg_pool import ConnectionPool

from backend.settings import required

_DOCS: ConnectionPool | None = None
_AUTH: ConnectionPool | None = None


def load_dotenv(path: str = ".env") -> None:
    # Quotes are NOT stripped from values.
    if not os.path.isfile(path):
        return
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip())


# Seconds of growing delays between attempts; after them the next request tries at once.
_RECONNECT = 5


# check_connection: after a Postgres restart idle pooled connections are dead
# and would raise OperationalError instead of reconnecting.
def docs_pool() -> ConnectionPool:
    global _DOCS
    if _DOCS is None:
        _DOCS = ConnectionPool(
            required("DATABASE_URL_DOCS"),
            min_size=1, max_size=8, timeout=10, reconnect_timeout=_RECONNECT, open=True,
            check=ConnectionPool.check_connection,
            kwargs={"autocommit": False},
        )
    return _DOCS


def auth_pool() -> ConnectionPool:
    global _AUTH
    if _AUTH is None:
        _AUTH = ConnectionPool(
            required("DATABASE_URL_AUTH"),
            min_size=1, max_size=4, timeout=10, reconnect_timeout=_RECONNECT, open=True,
            check=ConnectionPool.check_connection,
            kwargs={"autocommit": True},
        )
    return _AUTH


def close_pools() -> None:
    # Pool workers are daemon threads (psycopg_pool 3.3.3, _acompat.py:113-123),
    # so they do not stall exit; their open connections block dropping the database.
    global _DOCS, _AUTH
    for pool in (_DOCS, _AUTH):
        if pool is not None:
            pool.close()
    _DOCS = _AUTH = None


@contextmanager
def docs_conn():
    with docs_pool().connection() as conn:
        yield conn


@contextmanager
def auth_conn():
    with auth_pool().connection() as conn:
        yield conn


def ping() -> None:
    for pool in (docs_pool(), auth_pool()):
        with pool.connection(timeout=2):
            pass


def migrate() -> None:
    with docs_conn() as c:
        c.execute(
            "ALTER TABLE docs ADD COLUMN IF NOT EXISTS "
            "public boolean NOT NULL DEFAULT false"
        )
        c.execute(
            "ALTER TABLE docs ADD COLUMN IF NOT EXISTS expires_at timestamptz"
        )
        c.execute(
            "ALTER TABLE doc_versions ADD COLUMN IF NOT EXISTS "
            "format text NOT NULL DEFAULT 'html'"
        )
        c.execute(
            "CREATE INDEX IF NOT EXISTS idx_docs_expires_at ON docs(expires_at) "
            "WHERE expires_at IS NOT NULL"
        )
        c.execute(
            "CREATE TABLE IF NOT EXISTS doc_visits ("
            "id bigserial PRIMARY KEY, "
            "doc_id int NOT NULL REFERENCES docs(id) ON DELETE CASCADE, "
            "version int NOT NULL, "
            "visited_at timestamptz NOT NULL DEFAULT now())"
        )
        c.execute(
            "CREATE INDEX IF NOT EXISTS idx_doc_visits_doc_id_visited_at "
            "ON doc_visits(doc_id, visited_at)"
        )
        c.commit()


def schema_check() -> None:
    with docs_conn() as c:
        row = c.execute("SELECT to_regclass('public.doc_versions')").fetchone()
        if row is None or row[0] is None:
            raise RuntimeError("docs.doc_versions missing — run backend/schema.sql")
    with auth_conn() as c:
        row = c.execute(
            "SELECT data_type FROM information_schema.columns "
            "WHERE table_schema='public' AND table_name='users' "
            "AND column_name='config'"
        ).fetchone()
        if row is None or row[0] != "jsonb":
            raise RuntimeError("auth DB users.config (jsonb) missing — "
                               "see README, First installation")
