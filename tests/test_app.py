import errno
import logging
import os
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from backend.app import app
from backend import db, docs_repo, session, storage, views

KEY = {"x-docs-key": "test-api-key"}


def _client():
    return TestClient(app)


def test_health_open():
    assert _client().get("/health").json() == {"ok": True}


def test_publish_requires_key():
    c = _client()
    r = c.post("/api/publish", data={"slug": "a/b", "title": "T", "from": "analyst"},
               files={"file": ("d.html", b"<h1>x</h1>", "text/html")})
    assert r.status_code == 401


def test_publish_then_read_roundtrip():
    c = _client()
    r = c.post("/api/publish",
               data={"slug": "analyst/demo", "title": "Demo", "tags": "x,y",
                     "project": "p", "from": "analyst"},
               files={"file": ("d.html", b"<h1>hello</h1>", "text/html")},
               headers=KEY)
    assert r.status_code == 200, r.text
    assert r.json()["version"] == 1
    got = c.get("/api/doc/analyst/demo", headers=KEY)
    assert got.status_code == 200
    assert got.content == b"<h1>hello</h1>"
    rendered = c.get("/d/analyst/demo", headers=KEY)
    assert rendered.content == b"<h1>hello</h1>"


def test_republish_and_version_history():
    c = _client()
    for body in (b"<h1>1</h1>", b"<h1>2</h1>"):
        c.post("/api/publish",
               data={"slug": "analyst/v", "title": "V", "from": "analyst"},
               files={"file": ("d.html", body, "text/html")}, headers=KEY)
    assert c.get("/d/analyst/v", headers=KEY).content == b"<h1>2</h1>"
    assert c.get("/d/analyst/v/v1", headers=KEY).content == b"<h1>1</h1>"
    vs = c.get("/api/versions/analyst/v", headers=KEY).json()
    assert [v["version"] for v in vs["versions"]] == [2, 1]


def test_no_auth_redirects_to_login():
    c = _client()
    r = c.get("/", follow_redirects=False)
    assert r.status_code == 302
    assert r.headers["location"] == "/login"


def test_bad_login_rejected():
    c = _client()
    r = c.post("/login", data={"user_id": "999999999", "password": "nope"},
               follow_redirects=False)
    assert r.status_code == 401


def _publish(c, slug, project="p", author="analyst", tags="", body=b"<h1>x</h1>"):
    return c.post("/api/publish",
                  data={"slug": slug, "title": slug, "tags": tags,
                        "project": project, "from": author},
                  files={"file": ("d.html", body, "text/html")}, headers=KEY)


def test_delete_requires_a_filter():
    r = _client().post("/api/delete", json={}, headers=KEY)
    assert r.status_code == 400


def test_delete_requires_auth():
    r = _client().post("/api/delete", json={"project": "analyst"})
    assert r.status_code == 401


def test_delete_preview_then_confirm():
    c = _client()
    _publish(c, "analyst/d1", project="analyst")
    _publish(c, "analyst/d2", project="analyst")
    prev = c.post("/api/delete", json={"project": "analyst"}, headers=KEY)
    assert prev.status_code == 200, prev.text
    pj = prev.json()
    assert pj["preview"] is True and pj["count"] == 2
    assert docs_repo.get_latest("analyst/d1") is not None
    conf = c.post("/api/delete",
                  json={"project": "analyst", "confirm_token": pj["confirm_token"]},
                  headers=KEY)
    assert conf.status_code == 200, conf.text
    assert conf.json() == {"ok": True, "preview": False, "deleted": 2}
    assert docs_repo.get_latest("analyst/d1") is None


def test_delete_reports_partial_failure_and_keeps_row(monkeypatch, caplog):
    c = _client()
    slugs = ["failure/d1", "failure/d2", "failure/d3"]
    for slug in slugs:
        assert _publish(c, slug).status_code == 200
        assert docs_repo.get_latest(slug) is not None
    path = storage.blob_path("failure/d2", 1)
    assert os.path.isfile(path)
    prev = c.post("/api/delete", json={"project": "p"}, headers=KEY)
    assert prev.status_code == 200
    assert prev.json()["count"] == 3
    remove = storage.delete_doc

    def fail_one(slug):
        if slug == "failure/d2":
            raise OSError(errno.EACCES, "Permission denied", path)
        remove(slug)

    monkeypatch.setattr(storage, "delete_doc", fail_one)
    with caplog.at_level(logging.ERROR, logger="backend.docs_repo"):
        conf = c.post("/api/delete", headers=KEY,
                      json={"project": "p", "confirm_token": prev.json()["confirm_token"]})
    assert conf.status_code == 500
    assert conf.json() == {
        "ok": False, "error": "failed to remove stored files",
        "deleted": 2, "failed": ["failure/d2"],
    }
    assert docs_repo.get_latest("failure/d2")["html"] == b"<h1>x</h1>"
    assert storage.read_blob(path) == b"<h1>x</h1>"
    assert docs_repo.get_latest("failure/d1") is None
    assert docs_repo.get_latest("failure/d3") is None
    assert [d["slug"] for d in docs_repo.list_docs()] == ["failure/d2"]
    records = [r for r in caplog.records if r.name == "backend.docs_repo"]
    assert len(records) == 1
    assert records[0].levelno == logging.ERROR
    assert "for 'failure/d2' at " in records[0].getMessage()
    assert f"at {os.path.dirname(path)!r}:" in records[0].getMessage()
    assert path in records[0].getMessage()
    assert "[Errno 13] Permission denied" in records[0].getMessage()


def test_delete_bad_token_rejected():
    c = _client()
    _publish(c, "analyst/d1", project="analyst")
    r = c.post("/api/delete",
               json={"project": "analyst", "confirm_token": "1.deadbeef"},
               headers=KEY)
    assert r.status_code == 409
    assert docs_repo.get_latest("analyst/d1") is not None


def test_delete_token_bound_to_filters():
    c = _client()
    _publish(c, "analyst/d1", project="analyst")
    _publish(c, "beta/d2", project="beta")
    prev = c.post("/api/delete", json={"project": "analyst"}, headers=KEY)
    token = prev.json()["confirm_token"]
    r = c.post("/api/delete",
               json={"project": "beta", "confirm_token": token}, headers=KEY)
    assert r.status_code == 409


def test_delete_accepts_human_cookie():
    c = _client()
    _publish(c, "analyst/d1", project="analyst")
    c.cookies.set("session", session.make_session_token(1))
    r = c.post("/api/delete", json={"project": "analyst"})
    assert r.status_code == 200
    assert r.json()["preview"] is True


def test_whoami_agent():
    r = _client().get("/api/whoami", headers=KEY)
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True and body["principal"] == "agent"


def test_root_serves_spa_when_authed():
    c = _client()
    c.cookies.set("session", session.make_session_token(1))
    r = c.get("/")
    assert r.status_code == 200
    assert '<div id="app"' in r.text


def test_static_assets_served_when_authed():
    c = _client()
    c.cookies.set("session", session.make_session_token(1))
    assert c.get("/app.js").status_code == 200
    assert c.get("/styles.css").status_code == 200


def test_served_spa_iframe_has_no_same_origin_authority():
    r = _client().get("/app.js", headers=KEY)
    assert r.status_code == 200
    assert 'sandbox="allow-scripts allow-downloads" allow="clipboard-write"' in r.text
    assert "allow-same-origin" not in r.text


def test_index_stamps_asset_mtime():
    c = _client()
    c.cookies.set("session", session.make_session_token(1))
    r = c.get("/")
    assert r.status_code == 200
    assert "styles.css?v=" in r.text
    assert "app.js?v=" in r.text
    assert 'href="styles.css"' not in r.text
    assert 'src="app.js"' not in r.text


def test_api_tags():
    c = _client()
    _publish(c, "alpha/x", tags="spec,draft")
    _publish(c, "alpha/y", tags="spec")
    _publish(c, "beta/z", project="beta", tags="report")
    r = c.get("/api/tags", headers=KEY)
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True
    by = {t["tag"]: t["count"] for t in body["tags"]}
    assert by == {"spec": 2, "draft": 1, "report": 1}
    assert body["tags"][0]["tag"] == "spec" and body["tags"][0]["count"] == 2
    r2 = c.get("/api/tags?project=beta", headers=KEY)
    assert r2.json()["tags"] == [{"tag": "report", "count": 1}]


def test_api_tags_requires_auth():
    assert _client().get("/api/tags").status_code == 401


def test_api_list_serialises_expires_at():
    # JSONResponse cannot dump the datetime list_docs returns, so /api/list renders an ISO string.
    c = _client()
    _publish(c, "exp/soon")
    _publish(c, "exp/never")
    with db.docs_conn() as conn:
        conn.execute("UPDATE docs SET expires_at = now() + interval '1 hour' "
                     "WHERE slug=%s", ("exp/soon",))
        conn.commit()
    r = c.get("/api/list", headers=KEY)
    assert r.status_code == 200, r.text
    by = {d["slug"]: d["expires_at"] for d in r.json()["docs"]}
    assert by["exp/never"] is None
    assert isinstance(by["exp/soon"], str)
    assert datetime.fromisoformat(by["exp/soon"]) > datetime.now(timezone.utc)


def _backdate(slug):
    with db.docs_conn() as c:
        c.execute("UPDATE docs SET expires_at = now() - interval '1 second' "
                  "WHERE slug=%s", (slug,))
        c.commit()


def test_expired_publish_removal_failure_returns_500(monkeypatch, caplog):
    c = TestClient(app, raise_server_exceptions=False)
    slug = "failure/api-publish"
    assert _publish(c, slug, body=b"old").status_code == 200
    assert docs_repo.get_latest(slug)["html"] == b"old"
    _backdate(slug)
    path = storage.blob_path(slug, 1)
    assert storage.read_blob(path) == b"old"
    with db.docs_conn() as conn:
        before = conn.execute(
            "SELECT d.id, d.expires_at, d.latest_version, v.version "
            "FROM docs d JOIN doc_versions v ON v.doc_id=d.id WHERE d.slug=%s",
            (slug,)).fetchall()
    assert len(before) == 1

    def fail_remove(_slug):
        raise OSError(errno.EACCES, "Permission denied", path)

    monkeypatch.setattr(storage, "delete_doc", fail_remove)
    with caplog.at_level(logging.ERROR, logger="backend.docs_repo"):
        response = _publish(c, slug, body=b"new")
    assert response.status_code == 500
    with db.docs_conn() as conn:
        assert conn.execute(
            "SELECT d.id, d.expires_at, d.latest_version, v.version "
            "FROM docs d JOIN doc_versions v ON v.doc_id=d.id WHERE d.slug=%s",
            (slug,)).fetchall() == before
    assert storage.read_blob(path) == b"old"
    assert os.listdir(os.path.dirname(path)) == ["v1.html"]
    records = [r for r in caplog.records if r.name == "backend.docs_repo"]
    assert len(records) == 1
    assert records[0].levelno == logging.ERROR
    assert f"for {slug!r} at " in records[0].getMessage()
    assert f"at {os.path.dirname(path)!r}:" in records[0].getMessage()
    assert path in records[0].getMessage()
    assert "[Errno 13] Permission denied" in records[0].getMessage()


def test_publish_with_ttl_returns_expires_at():
    c = _client()
    r = c.post("/api/publish",
               data={"slug": "ttl/one", "title": "T", "from": "analyst",
                     "ttl": "2h"},
               files={"file": ("d.html", b"<h1>x</h1>", "text/html")},
               headers=KEY)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["ok"] is True
    assert body["expires_at"] is not None
    exp = datetime.fromisoformat(body["expires_at"])
    assert exp > datetime.now(timezone.utc) + timedelta(minutes=110)
    listed = c.get("/api/list", headers=KEY).json()["docs"]
    d = next(x for x in listed if x["slug"] == "ttl/one")
    assert d["expires_at"] == body["expires_at"]


def test_publish_without_ttl_reports_null_expiry():
    c = _client()
    r = _publish(c, "ttl/none")
    assert r.json()["expires_at"] is None
    listed = c.get("/api/list", headers=KEY).json()["docs"]
    assert next(x for x in listed if x["slug"] == "ttl/none")["expires_at"] is None
    # A whitespace-only ttl means "no ttl", not a parse error.
    blank = c.post("/api/publish",
                   data={"slug": "ttl/blank", "title": "T", "from": "analyst",
                         "ttl": "  "},
                   files={"file": ("d.html", b"<h1>x</h1>", "text/html")},
                   headers=KEY)
    assert blank.status_code == 200, blank.text
    assert blank.json()["expires_at"] is None


def test_publish_rejects_a_bad_ttl():
    c = _client()
    r = c.post("/api/publish",
               data={"slug": "ttl/bad", "title": "T", "from": "analyst",
                     "ttl": "soon"},
               files={"file": ("d.html", b"<h1>x</h1>", "text/html")},
               headers=KEY)
    assert r.status_code == 400
    assert r.json()["error"].startswith("invalid ttl")
    assert c.get("/api/doc/ttl/bad", headers=KEY).status_code == 404


def test_expired_doc_is_404_everywhere():
    c = _client()
    c.post("/api/publish",
           data={"slug": "ttl/exp", "title": "T", "from": "analyst", "ttl": "1h"},
           files={"file": ("d.html", b"<h1>x</h1>", "text/html")}, headers=KEY)
    _backdate("ttl/exp")
    assert c.get("/api/doc/ttl/exp", headers=KEY).status_code == 404
    assert c.get("/d/ttl/exp", headers=KEY).status_code == 404
    assert c.get("/d/ttl/exp/v1", headers=KEY).status_code == 404
    assert c.get("/api/versions/ttl/exp", headers=KEY).status_code == 404
    assert all(d["slug"] != "ttl/exp"
               for d in c.get("/api/list", headers=KEY).json()["docs"])


def _publish_md(c, slug, body=b"# hello\n\n<script>x</script>\n", **extra):
    return c.post("/api/publish",
                  data={"slug": slug, "title": slug, "from": "analyst", **extra},
                  files={"file": ("d.md", body, "text/markdown")}, headers=KEY)


def test_publish_infers_markdown_from_filename():
    c = _client()
    r = _publish_md(c, "md/infer")
    assert r.status_code == 200, r.text
    assert r.json()["format"] == "markdown"
    raw = c.get("/api/doc/md/infer", headers=KEY)
    assert raw.status_code == 200
    assert raw.headers["content-type"].startswith("text/markdown")
    # A browser must never sniff agent-authored bytes on this route into HTML.
    assert raw.headers["x-content-type-options"] == "nosniff"
    assert raw.content == b"# hello\n\n<script>x</script>\n"


def test_markdown_api_with_human_cookie_keeps_raw_non_html_response():
    c = _client()
    body = b"# raw\n\n<script>ok()</script>\n"
    assert _publish_md(c, "md/raw-cookie", body=body).status_code == 200
    c.cookies.set("session", session.make_session_token(1))
    r = c.get("/api/doc/md/raw-cookie")
    assert r.status_code == 200
    assert r.content == body
    assert r.headers["content-type"] == "text/markdown; charset=utf-8"
    assert r.headers["x-content-type-options"] == "nosniff"
    assert "content-security-policy" not in r.headers


def test_explicit_format_overrides_filename():
    c = _client()
    r = c.post("/api/publish",
               data={"slug": "md/explicit", "title": "E", "from": "analyst",
                     "format": "markdown"},
               files={"file": ("d.html", b"# md in html name\n", "text/html")},
               headers=KEY)
    assert r.status_code == 200, r.text
    assert r.json()["format"] == "markdown"


def test_publish_rejects_unknown_format():
    c = _client()
    r = _publish_md(c, "md/bad", format="rtf")
    assert r.status_code == 400
    assert r.json()["error"] == "invalid format: 'rtf'"


def test_browser_routes_render_markdown_and_escape_html():
    c = _client()
    _publish_md(c, "md/render")
    for path in ("/d/md/render", "/d/md/render/v1"):
        r = c.get(path, headers=KEY)
        assert r.status_code == 200
        assert r.headers.get("content-security-policy") == views.ARTIFACT_CSP
        assert r.headers["content-type"].startswith("text/html")
        assert "<h1>hello</h1>" in r.text
        assert "<script>" not in r.text
        assert "&lt;script&gt;" in r.text
        assert "<title>md/render</title>" in r.text


def test_html_docs_are_still_served_verbatim():
    c = _client()
    _publish(c, "md/html", body=b"<h1>raw</h1><script>ok()</script>")
    r = c.get("/d/md/html", headers=KEY)
    assert r.content == b"<h1>raw</h1><script>ok()</script>"
    assert c.get("/api/doc/md/html",
                 headers=KEY).headers["content-type"].startswith("text/html")


def test_list_and_versions_carry_format():
    c = _client()
    _publish(c, "md/fmt", body=b"<h1>1</h1>")
    _publish_md(c, "md/fmt")
    docs = c.get("/api/list", headers=KEY).json()["docs"]
    assert next(d for d in docs if d["slug"] == "md/fmt")["format"] == "markdown"
    vs = c.get("/api/versions/md/fmt", headers=KEY).json()["versions"]
    assert [(v["version"], v["format"]) for v in vs] == [(2, "markdown"), (1, "html")]


def test_format_inference_edge_cases():
    c = _client()
    cases = [
        ("md/up", "README.MD", {}, "markdown"),
        ("md/long", "notes.Markdown", {}, "markdown"),
        ("md/upper-explicit", "notes.md", {"format": "HTML"}, "html"),
        ("md/noext", "body", {}, "html"),
    ]
    for slug, filename, extra, expected in cases:
        r = c.post("/api/publish",
                   data={"slug": slug, "title": slug, "from": "analyst", **extra},
                   files={"file": (filename, b"<h1>x</h1>", "text/html")},
                   headers=KEY)
        assert r.status_code == 200, (filename, r.text)
        assert r.json()["format"] == expected, (filename, extra)


def _visits():
    with db.docs_conn() as c:
        return c.execute(
            "SELECT d.slug, w.version FROM doc_visits w "
            "JOIN docs d ON d.id=w.doc_id ORDER BY w.id").fetchall()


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
    _publish_md(c, "n/md")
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
