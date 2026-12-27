"""Visit recording: the repository calls and the routes that make them."""
import logging
from datetime import datetime

import pytest
from fastapi.testclient import TestClient

from backend import db, docs_repo, session
from backend.app import app

KEY = {"x-docs-key": "test-api-key"}


def _client():
    return TestClient(app)


def _publish(c, slug, body=b"<h1>x</h1>", name="d.html"):
    return c.post("/api/publish",
                  data={"slug": slug, "title": slug, "from": "analyst"},
                  files={"file": (name, body)}, headers=KEY)


def _backdate(slug):
    with db.docs_conn() as c:
        c.execute("UPDATE docs SET expires_at = now() - interval '1 second' "
                  "WHERE slug=%s", (slug,))
        c.commit()


def _visits():
    with db.docs_conn() as c:
        return c.execute(
            "SELECT d.slug, w.version FROM doc_visits w "
            "JOIN docs d ON d.id=w.doc_id ORDER BY w.id").fetchall()


def test_list_docs_counts_visits_over_all_versions_without_multiplying_rows():
    for body in (b"1", b"2"):
        docs_repo.publish("v/seen", "Seen", [], None, "analyst", body)
    docs_repo.publish("v/unseen", "Unseen", [], None, "analyst", b"x")
    for version in (1, 2, 2):
        doc = docs_repo.get_version("v/seen", version)
        docs_repo.record_visit("v/seen", doc["doc_id"], version)
    assert _visits() == [("v/seen", 1), ("v/seen", 2), ("v/seen", 2)]

    docs = docs_repo.list_docs()
    assert sorted(d["slug"] for d in docs) == ["v/seen", "v/unseen"]
    by = {d["slug"]: d for d in docs}
    assert by["v/seen"]["visits"] == 3
    with db.docs_conn() as c:
        newest = c.execute("SELECT max(visited_at) FROM doc_visits").fetchone()[0]
    assert by["v/seen"]["last_visited_at"] == newest
    assert by["v/unseen"]["visits"] == 0
    assert by["v/unseen"]["last_visited_at"] is None


def test_republish_of_expired_slug_starts_at_zero_visits():
    docs_repo.publish("v/again", "A", [], None, "analyst", b"old", ttl_seconds=60)
    old = docs_repo.get_latest("v/again")
    docs_repo.record_visit("v/again", old["doc_id"], 1)
    _backdate("v/again")
    docs_repo.publish("v/again", "A", [], None, "analyst", b"new")
    # A read that started before the purge must not count for the new document.
    docs_repo.record_visit("v/again", old["doc_id"], 1)
    assert docs_repo.list_docs()[0]["visits"] == 0


def test_record_visit_logs_a_database_error_and_returns(caplog):
    docs_repo.record_visit("v/gone\r\nforged", 999999, 1)
    records = [r for r in caplog.records if r.name == "backend.docs_repo"]
    assert len(records) == 1
    assert records[0].levelno == logging.ERROR
    message = records[0].getMessage()
    assert "'v/goneforged'" in message
    assert "\n" not in message and "\\n" not in message
    assert _visits() == []


@pytest.mark.parametrize("path, version", [
    ("/d/n/doc", 2), ("/d/n/doc/v1", 1), ("/api/doc/n/doc", 2)])
def test_each_read_route_records_the_served_version(path, version):
    c = _client()
    _publish(c, "n/doc")
    _publish(c, "n/doc")
    assert c.get(path, headers=KEY).status_code == 200
    assert _visits() == [("n/doc", version)]


def test_signed_in_and_markdown_reads_are_recorded():
    c = _client()
    _publish(c, "n/md", body=b"# hi", name="d.md")
    c.cookies.set("session", session.make_session_token(1))
    assert c.get("/d/n/md").status_code == 200
    assert c.get("/api/doc/n/md").status_code == 200
    assert _visits() == [("n/md", 1), ("n/md", 1)]


def test_requests_that_serve_no_document_record_nothing():
    c = _client()
    _publish(c, "n/doc")
    _publish(c, "n/expired")
    _backdate("n/expired")
    for path in ("/d/n/missing", "/d/n/doc/v9", "/api/doc/n/missing",
                 "/d/n/expired", "/api/doc/n/expired"):
        assert c.get(path, headers=KEY).status_code == 404, path
    anon = _client()
    for path in ("/d/n/doc", "/d/n/doc/v1"):
        assert anon.get(path, follow_redirects=False).status_code == 302
    assert anon.get("/api/doc/n/doc").status_code == 401
    assert c.get("/api/list", headers=KEY).status_code == 200
    assert c.get("/api/versions/n/doc", headers=KEY).status_code == 200
    assert _visits() == []


def test_api_list_carries_visits_and_last_visit():
    c = _client()
    _publish(c, "n/seen")
    _publish(c, "n/unseen")
    assert c.get("/d/n/seen", headers=KEY).status_code == 200
    r = c.get("/api/list", headers=KEY)
    assert r.status_code == 200, r.text
    by = {d["slug"]: d for d in r.json()["docs"]}
    assert by["n/seen"]["visits"] == 1
    assert datetime.fromisoformat(by["n/seen"]["last_visited_at"]).tzinfo is not None
    assert by["n/unseen"]["visits"] == 0
    assert by["n/unseen"]["last_visited_at"] is None


@pytest.mark.parametrize("path", ["/d/n/doc", "/d/n/doc/v1", "/api/doc/n/doc"])
def test_a_failing_visit_insert_still_serves_the_document(path, caplog):
    c = _client()
    _publish(c, "n/doc", body=b"<h1>kept</h1>")
    with db.docs_conn() as conn:
        conn.execute("ALTER TABLE doc_visits ADD CONSTRAINT refuse_all "
                     "CHECK (false) NOT VALID")
        conn.commit()
    try:
        r = c.get(path, headers=KEY)
    finally:
        with db.docs_conn() as conn:
            conn.execute("ALTER TABLE doc_visits DROP CONSTRAINT refuse_all")
            conn.commit()
    assert r.status_code == 200
    assert r.content == b"<h1>kept</h1>"
    assert any(rec.name == "backend.docs_repo" and "refuse_all" in rec.getMessage()
               for rec in caplog.records)
    assert _visits() == []
