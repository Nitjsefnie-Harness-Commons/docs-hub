"""Which slugs a document may have, and how a HEAD, a wrong key, a delete and a BOM are answered."""
import os

import pytest
from fastapi.testclient import TestClient

from backend import docs_repo, storage
from backend.app import app
from backend.render import render_markdown

KEY = {"x-docs-key": "test-api-key"}


@pytest.mark.parametrize("slug, status", [
    ("guide/v2", 400), ("a/guide/v0123456789", 400), ("guide/versions", 400),
    ("v2", 200), ("versions", 200), ("guide/v2-notes", 200), ("guide/v2/notes", 200),
])
def test_a_slug_that_reads_as_a_version_is_refused(slug, status):
    client = TestClient(app)
    r = client.post("/api/publish", data={"slug": slug, "title": "T", "from": "a"},
                    files={"file": ("d.html", b"<h1>own</h1>")}, headers=KEY)
    assert r.status_code == status
    if status == 200:
        assert client.get(r.json()["url"], headers=KEY).content == b"<h1>own</h1>"
    else:
        assert "address of a version" in r.json()["error"]


def test_head_answers_like_get_and_is_no_visit():
    docs_repo.publish("pub/head", "T", [], None, "a", b"<h1>open</h1>")
    docs_repo.set_public("pub/head", True)
    anonymous = TestClient(app)
    head = anonymous.head("/d/pub/head")
    assert docs_repo.list_docs()[0]["visits"] == 0
    got = anonymous.get("/d/pub/head")
    assert (head.status_code, head.content, head.headers) == (200, b"", got.headers)
    assert got.headers["cache-control"] == "no-store"
    assert TestClient(app).head("/d/pub/head/v1", headers=KEY).status_code == 200
    assert anonymous.head("/d/pub/none", follow_redirects=False).status_code == 302


@pytest.mark.parametrize("path, status", [
    ("/", 200), ("/login", 200), ("/logout", 303), ("/health", 200), ("/ready", 200),
    ("/privacy", 200), ("/api/list", 200), ("/api/versions/a/one", 200), ("/api/tags", 200),
    ("/api/versions/a/none", 404), ("/api/doc/a/one", 200), ("/api/whoami", 200),
])
def test_head_has_the_status_of_get(monkeypatch, tmp_path, path, status):
    (tmp_path / "privacy.md").write_text("# Notice", encoding="utf-8")
    monkeypatch.setenv("DOCS_HUB_PRIVACY_NOTICE_FILE", str(tmp_path / "privacy.md"))
    docs_repo.publish("a/one", "T", [], None, "a", b"<h1>one</h1>")
    client = TestClient(app, headers=KEY, follow_redirects=False)
    assert client.head(path).status_code == status
    assert docs_repo.list_docs()[0]["visits"] == 0
    assert client.get(path).status_code == status


def test_a_wrong_key_is_refused_and_not_sent_to_the_sign_in_page():
    docs_repo.publish("a/one", "T", [], None, "a", b"<h1>one</h1>")
    docs_repo.set_public("a/one", True)
    client = TestClient(app, headers={"x-docs-key": "wrong"}, follow_redirects=False)
    assert client.get("/d/a/one/v1").status_code == 401
    assert client.get("/d/a/one").status_code == 200


def test_a_document_read_while_it_is_deleted_is_missing_not_an_error(monkeypatch):
    docs_repo.publish("a/going", "T", [], None, "agent", b"<h1>x</h1>")
    remove, reads = storage.delete_doc, []

    def remove_then_read(slug):
        remove(slug)
        reads.append(docs_repo.get_latest(slug))

    monkeypatch.setattr(storage, "delete_doc", remove_then_read)
    docs_repo.delete_docs(["a/going"])
    assert reads == [None]


def test_a_file_lost_for_another_reason_stays_an_error():
    docs_repo.publish("a/lost", "T", [], None, "agent", b"<h1>x</h1>")
    os.unlink(storage.blob_path("a/lost", 1))
    with pytest.raises(FileNotFoundError):
        docs_repo.get_latest("a/lost")


def test_byte_order_mark_does_not_hide_the_first_heading():
    out = render_markdown("\ufeff# Title\n\ntext\n".encode(), "t")
    assert "<h1>Title</h1>" in out and "\ufeff" not in out
