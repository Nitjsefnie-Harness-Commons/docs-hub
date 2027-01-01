from fastapi.testclient import TestClient

from backend.app import app
from backend.views import ARTIFACT_CSP
from backend import session

KEY = {"x-docs-key": "test-api-key"}


def _client():
    return TestClient(app)


def _publish(c, slug, body=b"<h1>x</h1>"):
    return c.post("/api/publish",
                  data={"slug": slug, "title": slug, "from": "analyst"},
                  files={"file": ("d.html", body, "text/html")}, headers=KEY)


# KEY is never mutated; a None sentinel is impossible because `headers=None` means an
# unauthenticated request.
# pylint: disable-next=dangerous-default-value
def _set_public(c, slug, public, headers=KEY):
    return c.post(f"/api/doc/{slug}/public",
                  json={"public": public}, headers=headers)


def test_anonymous_read_public_doc():
    c = _client()
    _publish(c, "pub/doc1", body=b"<h1>open</h1>")
    r = _set_public(c, "pub/doc1", True)
    assert r.status_code == 200, r.text
    assert r.json() == {"ok": True, "slug": "pub/doc1", "public": True}
    anon = _client()  # no key, no cookie
    r = anon.get("/d/pub/doc1")
    assert r.status_code == 200
    assert r.content == b"<h1>open</h1>"


def test_public_latest_has_artifact_sandbox():
    c = _client()
    assert _publish(c, "pub/sandbox").status_code == 200
    assert _set_public(c, "pub/sandbox", True).status_code == 200
    r = _client().get("/d/pub/sandbox")
    assert r.status_code == 200
    assert r.headers.get("content-security-policy") == ARTIFACT_CSP


def test_version_has_artifact_sandbox():
    c = _client()
    assert _publish(c, "priv/sandbox").status_code == 200
    r = c.get("/d/priv/sandbox/v1", headers=KEY)
    assert r.headers.get("content-security-policy") == ARTIFACT_CSP


def test_html_api_has_artifact_sandbox_with_human_cookie():
    c = _client()
    body = b"<!doctype html><h1>raw</h1><script>ok()</script>\n"
    assert _publish(c, "priv/api-sandbox", body=body).status_code == 200
    c.cookies.set("session", session.make_session_token(1))
    r = c.get("/api/doc/priv/api-sandbox")
    assert r.status_code == 200
    assert r.content == body
    assert r.headers["content-type"].startswith("text/html")
    assert r.headers.get("content-security-policy") == ARTIFACT_CSP
    assert _set_public(c, "priv/api-sandbox", True, headers=None).status_code == 200
    assert _client().get("/api/doc/priv/api-sandbox").status_code == 401


def test_served_spa_iframe_has_no_same_origin_authority():
    r = _client().get("/app.js", headers=KEY)
    assert r.status_code == 200
    # A browser grants only what both the frame and the document's own policy allow.
    frame = r.text.split('sandbox="')[1].split('"')[0].split()
    assert ["sandbox", *frame] == ARTIFACT_CSP.split()
    assert {"allow-modals", "allow-popups-to-escape-sandbox",
            "allow-top-navigation-by-user-activation"} < set(frame)
    assert "allow-same-origin" not in r.text


def test_only_a_framed_document_gets_the_link_script():
    c = _client()
    _publish(c, "docs/linked", body=b'<a href="https://example.com/">out</a>')
    for path in ("/d/docs/linked", "/d/docs/linked/v1"):
        framed = c.get(path, headers={**KEY, "Sec-Fetch-Dest": "iframe"}).content
        assert framed.startswith(b'<a href="https://example.com/">out</a>\n<script>')
        alone = c.get(path, headers={**KEY, "Sec-Fetch-Dest": "document"}).content
        assert alone == b'<a href="https://example.com/">out</a>'


def test_public_flag_survives_republish():
    c = _client()
    _publish(c, "pub/sticky", body=b"<h1>v1</h1>")
    _set_public(c, "pub/sticky", True)
    _publish(c, "pub/sticky", body=b"<h1>v2</h1>")
    anon = _client()
    r = anon.get("/d/pub/sticky")
    assert r.status_code == 200
    assert r.content == b"<h1>v2</h1>"


def test_toggle_back_to_private():
    c = _client()
    _publish(c, "pub/back", body=b"<h1>b</h1>")
    _set_public(c, "pub/back", True)
    assert _client().get("/d/pub/back").status_code == 200
    r = _set_public(c, "pub/back", False)
    assert r.json()["public"] is False
    r = _client().get("/d/pub/back", follow_redirects=False)
    assert r.status_code == 302


def test_opaque_origin_artifact_cannot_make_victim_public():
    c = _client()
    assert _publish(c, "priv/victim").status_code == 200
    # A sandboxed artifact request carries no cookie authority.
    anon = _client()
    r = anon.post("/api/doc/priv/victim/public", json={"public": True},
                  headers={"Origin": "null"})
    assert r.status_code == 401
    assert "access-control-allow-origin" not in r.headers
    r = anon.get("/d/priv/victim", follow_redirects=False)
    assert r.status_code == 302
    assert r.headers["location"].split("?")[0] == "/login"


def test_toggle_unknown_slug_404():
    r = _set_public(_client(), "nope/nada", True)
    assert r.status_code == 404


def test_keyed_v_tail_slug_renders_latest_not_422():
    """`a/vx` is a latest slug, not the version route's 422 int_parsing."""
    c = _client()
    body = b"<h1>v-tail latest</h1>"
    assert _publish(c, "a/vx", body=body).status_code == 200
    r = c.get("/d/a/vx", headers=KEY)
    assert r.status_code == 200
    assert r.content == body


def test_mid_path_v_segment_slug_renders_latest():
    """A mid-slug `/v<digits>` segment is slug text, not a version tail."""
    c = _client()
    body = b"<h1>mid-path v</h1>"
    assert _publish(c, "a/v123/b", body=body).status_code == 200
    r = c.get("/d/a/v123/b", headers=KEY)
    assert r.status_code == 200
    assert r.content == body


def test_oversized_version_tail_is_404_not_500():
    c = _client()
    _publish(c, "cap/big", body=b"<h1>big</h1>")
    r = c.get(f"/d/cap/big/v{'9' * 4301}", headers=KEY)
    assert r.status_code == 404, r.text


def test_version_above_int4_max_is_404_not_500():
    c = _client()
    _publish(c, "cap/one", body=b"<h1>one</h1>")
    r = c.get(f"/d/cap/one/v{2147483647 + 1}", headers=KEY)
    assert r.status_code == 404, r.text


def test_version_at_2_to_the_63_is_404_not_500():
    c = _client()
    _publish(c, "cap/two", body=b"<h1>two</h1>")
    r = c.get(f"/d/cap/two/v{2 ** 63}", headers=KEY)
    assert r.status_code == 404, r.text


def test_anonymous_oversized_version_tail_stays_gated():
    """The gate runs before routing."""
    c = _client()
    _publish(c, "cap/pub", body=b"<h1>pub</h1>")
    assert _set_public(c, "cap/pub", True).status_code == 200
    r = _client().get(f"/d/cap/pub/v{'9' * 4301}", follow_redirects=False)
    assert r.status_code == 302
    assert r.headers["location"].split("?")[0] == "/login"


def test_public_v_digit_slug_past_the_cap_stays_gated():
    """The gate's digit rule has no cap."""
    c = _client()
    slug = "cap/v" + "9" * 11
    _publish(c, slug, body=b"<h1>digit slug</h1>")
    assert _set_public(c, slug, True).status_code == 200
    r = _client().get(f"/d/{slug}", follow_redirects=False)
    assert r.status_code == 302
    assert r.headers["location"].split("?")[0] == "/login"


def test_keyed_eleven_digit_tail_renders_its_own_slug_latest():
    """An 11-digit tail is slug text even when a doc owns the slug; a wider cap would match the
    version route and 404."""
    c = _client()
    slug = "cap/x/v" + "9" * 11
    body = b"<h1>digit tail slug</h1>"
    assert _publish(c, slug, body=body).status_code == 200
    _publish(c, "cap/other", body=b"<h1>other</h1>")
    r = c.get(f"/d/{slug}", headers=KEY)
    assert r.status_code == 200, r.text
    assert r.content == body


def test_private_v_tail_slug_still_gated_anonymously():
    c = _client()
    _publish(c, "a/vx")
    anon = _client()
    r = anon.get("/d/a/vx", follow_redirects=False)
    assert r.status_code == 302
    assert r.headers["location"].split("?")[0] == "/login"


def test_anonymous_api_doc_path_still_gated():
    c = _client()
    _publish(c, "pub/apidoc")
    _set_public(c, "pub/apidoc", True)
    anon = _client()
    assert anon.get("/api/doc/pub/apidoc").status_code == 401
    assert anon.get("/api/list").status_code == 401
    assert anon.get("/api/versions/pub/apidoc").status_code == 401


def test_list_includes_public_flag():
    c = _client()
    _publish(c, "pub/listed")
    docs = c.get("/api/list", headers=KEY).json()["docs"]
    d = next(x for x in docs if x["slug"] == "pub/listed")
    assert d["public"] is False
    _set_public(c, "pub/listed", True)
    docs = c.get("/api/list", headers=KEY).json()["docs"]
    d = next(x for x in docs if x["slug"] == "pub/listed")
    assert d["public"] is True


def test_expired_public_doc_is_not_served_anonymously():
    c = _client()
    c.post("/api/publish",
           data={"slug": "pub/ttl", "title": "T", "from": "analyst", "ttl": "1h"},
           files={"file": ("d.html", b"<h1>x</h1>", "text/html")}, headers=KEY)
    _set_public(c, "pub/ttl", True)
    assert _client().get("/d/pub/ttl").status_code == 200
    from backend import db
    with db.docs_conn() as conn:
        conn.execute("UPDATE docs SET expires_at = now() - interval '1 second' "
                     "WHERE slug=%s", ("pub/ttl",))
        conn.commit()
    r = _client().get("/d/pub/ttl", follow_redirects=False)
    assert r.status_code == 302
    assert r.headers["location"].split("?")[0] == "/login"


def test_anonymous_read_of_a_public_doc_counts():
    c = _client()
    _publish(c, "pub/counted", body=b"<h1>open</h1>")
    _set_public(c, "pub/counted", True)
    r = _client().get("/d/pub/counted")
    assert r.status_code == 200
    assert r.content == b"<h1>open</h1>"
    d = c.get("/api/list", headers=KEY).json()["docs"][0]
    assert d["visits"] == 1
    assert d["last_visited_at"] is not None
