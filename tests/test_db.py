import os
import subprocess

import psycopg
import pytest
from fastapi.testclient import TestClient

from backend import db, docs_repo
from backend.app import app


def test_starting_on_an_empty_database_names_the_schema_file(monkeypatch):
    subprocess.run(["createdb", "docs_empty"], check=True)
    db.close_pools()
    monkeypatch.setenv("DOCS_HUB_DATABASE_URL_DOCS", "postgresql:///docs_empty")
    try:
        with pytest.raises(RuntimeError, match=r"run backend/schema\.sql"), TestClient(app):
            pass
    finally:
        db.close_pools()
        subprocess.run(["dropdb", "docs_empty"], check=True)


def test_load_dotenv_sets_missing_keys(tmp_path):
    env = tmp_path / ".env"
    env.write_text("FOO_DOCS_TEST=bar\n# comment\n\n", encoding="utf-8")
    os.environ.pop("FOO_DOCS_TEST", None)
    db.load_dotenv(str(env))
    assert os.environ["FOO_DOCS_TEST"] == "bar"


def test_load_dotenv_does_not_overwrite(tmp_path):
    env = tmp_path / ".env"
    env.write_text("FOO_DOCS_TEST2=fromfile\n", encoding="utf-8")
    os.environ["FOO_DOCS_TEST2"] = "preset"
    db.load_dotenv(str(env))
    assert os.environ["FOO_DOCS_TEST2"] == "preset"


def test_close_pools_closes_both_and_allows_reopening():
    """Pool threads stall interpreter shutdown 5s each and open connections block DROP DATABASE."""
    docs, auth = db.docs_pool(), db.auth_pool()
    assert not docs.closed and not auth.closed

    db.close_pools()

    assert docs.closed and auth.closed
    with db.docs_conn() as c:
        assert c.execute("SELECT 1").fetchone()[0] == 1
        c.commit()


def test_close_pools_is_idempotent():
    """Teardown calls it even when no pool was opened."""
    db.close_pools()
    db.close_pools()


def test_pool_construction_emits_no_deprecation_warning():
    """psycopg_pool is changing the default of 'open'; relying on it would silently stop opening
    pools."""
    import warnings

    db.close_pools()
    with warnings.catch_warnings():
        warnings.simplefilter("error", DeprecationWarning)
        # The warning fires on the first checkout, not at construction.
        with db.docs_conn() as c:
            c.execute("SELECT 1")
        with db.auth_conn() as c:
            c.execute("SELECT 1")


def test_app_lifespan_closes_pools_on_shutdown():
    """The lifespan shutdown is the only hook that closes the pools on SIGTERM."""
    from fastapi.testclient import TestClient
    from backend.app import app

    with TestClient(app):
        docs = db.docs_pool()
        assert not docs.closed

    assert docs.closed


def _kill_pooled_backends() -> int:
    """Terminate every docs-pool backend server-side, as a Postgres restart does."""
    db.docs_pool()  # ensure the pool exists and has opened at least one conn
    with db.docs_conn() as c:
        c.execute("SELECT 1").fetchone()
        c.commit()
    with psycopg.connect(os.environ["DOCS_HUB_DATABASE_URL_DOCS"], autocommit=True) as k:
        return k.execute(
            "SELECT count(pg_terminate_backend(pid)) FROM pg_stat_activity "
            "WHERE datname = current_database() AND pid <> pg_backend_pid()"
        ).fetchone()[0]


def test_docs_conn_survives_server_side_disconnect():
    _kill_pooled_backends()
    with db.docs_conn() as c:
        assert c.execute("SELECT 1").fetchone()[0] == 1
        c.commit()


def test_publish_survives_server_side_disconnect():
    """After a Postgres restart the first pooled query died and publish returned HTTP 500."""
    _kill_pooled_backends()
    res = docs_repo.publish("t/reconnect", "Reconnect", [], None,
                            "tester", b"<p>hi</p>")
    assert res["version"] == 1


def _column(table: str, column: str):
    """(data_type, column_default, is_nullable), or None."""
    with db.docs_conn() as c:
        return c.execute(
            "SELECT data_type, column_default, is_nullable "
            "FROM information_schema.columns "
            "WHERE table_schema='public' AND table_name=%s AND column_name=%s",
            (table, column),
        ).fetchone()


# The two tests below drop a column; _clean_tables truncates rows, not schema,
# so each test restores it with migrate() in a finally.


def test_migrate_backfills_format_on_a_table_that_already_has_rows():
    """schema.sql already has `format`, so only a table with rows and no column tests the NOT NULL
    DEFAULT backfill to HTML."""
    with db.docs_conn() as c:
        c.execute("ALTER TABLE doc_versions DROP COLUMN format")
        c.commit()
    try:
        # Raw SQL: publish() writes `format`, which the pre-migration table lacks.
        with db.docs_conn() as c:
            doc_id = c.execute(
                "INSERT INTO docs (slug, title, latest_version) "
                "VALUES ('m/legacy', 'Legacy', 1) RETURNING id").fetchone()[0]
            c.execute(
                "INSERT INTO doc_versions "
                "(doc_id, version, posted_by, file_path, byte_size, sha256) "
                "VALUES (%s, 1, 'analyst', '/store/m/legacy/v1.html', 3, "
                "'abc123')",
                (doc_id,))
            c.commit()
    finally:
        # Twice: migrate() re-runs at every startup.
        db.migrate()
        db.migrate()

    assert _column("doc_versions", "format") == ("text", "'html'::text", "NO")
    with db.docs_conn() as c:
        row = c.execute("SELECT format FROM doc_versions WHERE doc_id=%s",
                        (doc_id,)).fetchone()
    assert row is not None and row[0] == "html"


def test_migrate_adds_expires_at_to_a_table_that_already_has_rows():
    """A row that predates expires_at must come out permanent (NULL); a non-NULL backfill would let
    the reaper delete it."""
    with db.docs_conn() as c:
        c.execute("ALTER TABLE docs DROP COLUMN expires_at")
        c.commit()
    try:
        with db.docs_conn() as c:
            doc_id = c.execute(
                "INSERT INTO docs (slug, title, latest_version) "
                "VALUES ('m/preexisting', 'Preexisting', 0) RETURNING id"
            ).fetchone()[0]
            c.commit()
    finally:
        # Twice: migrate() re-runs at every startup.
        db.migrate()
        db.migrate()

    assert _column("docs", "expires_at") == (
        "timestamp with time zone", None, "YES")
    with db.docs_conn() as c:
        row = c.execute("SELECT expires_at FROM docs WHERE id=%s",
                        (doc_id,)).fetchone()
    assert row is not None and row[0] is None
    # DROP COLUMN drops the partial index, so this is where CREATE INDEX IF NOT EXISTS actually
    # runs.
    with db.docs_conn() as c:
        idx = c.execute(
            "SELECT indexname FROM pg_indexes WHERE schemaname='public' "
            "AND tablename='docs' AND indexname='idx_docs_expires_at'"
        ).fetchone()
    assert idx is not None


def test_migrate_creates_doc_visits_on_a_database_that_lacks_it():
    with db.docs_conn() as c:
        c.execute("DROP TABLE IF EXISTS doc_visits")
        c.commit()
    try:
        # Twice: migrate() re-runs at every startup.
        db.migrate()
        db.migrate()
    finally:
        db.migrate()

    assert _column("doc_visits", "visited_at") == (
        "timestamp with time zone", "now()", "NO")
    with db.docs_conn() as c:
        idx = c.execute(
            "SELECT indexdef FROM pg_indexes WHERE schemaname='public' "
            "AND indexname='idx_doc_visits_doc_id_visited_at'"
        ).fetchone()
        fk = c.execute(
            "SELECT confdeltype FROM pg_constraint "
            "WHERE conrelid='doc_visits'::regclass AND contype='f'"
        ).fetchone()
    assert idx is not None and "(doc_id, visited_at)" in idx[0]
    assert fk is not None and fk[0] == "c"
