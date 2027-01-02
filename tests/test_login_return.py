"""Where a sign-in leads, and what the session cookie may be used for."""
import html
import re

import pytest
from fastapi.testclient import TestClient

from backend import login, session
from backend.app import app


@pytest.fixture(name="client")
def _client(monkeypatch):
    monkeypatch.setattr(login, "_FAILURES", {})
    monkeypatch.setattr(login, "_verify_credentials", lambda uid, password: password == "right")
    return TestClient(app)


def _next_field(page: str) -> str:
    return html.unescape(re.findall(r'<input type="hidden" name="next" value="([^"]*)">', page)[0])


@pytest.mark.parametrize("path", ["/d/plans/q4", "/d/plans/q4/v2"])
def test_sign_in_returns_to_the_document_that_asked_for_it(client, path):
    asked = client.get(path)
    assert 'name="password"' in asked.text and _next_field(asked.text) == path
    again = client.post("/login", data={"user_id": "1", "password": "no", "next": path})
    assert again.status_code == 401 and _next_field(again.text) == path
    r = client.post("/login", data={"user_id": "1", "password": "right", "next": path},
                    follow_redirects=False)
    assert (r.status_code, r.headers["location"]) == (303, path)
    # Strict keeps the cookie out of every navigation another site starts.
    assert "samesite=lax" in r.headers["set-cookie"].lower()


@pytest.mark.parametrize("asked, leads_to", [
    ("/#/d/plans/q4/versions", "/#/d/plans/q4/versions"), ("", "/"),
    ("/d/plans/q4#a&lt;%C3%A1", "/d/plans/q4#a&lt;%C3%A1"), ("/d/x#s\r\nX-Y: z", "/"), ("/#s", "/"),
    ("//evil.example/d/x", "/"),
    ("https://evil.example/d/x", "/"), ("/\\evil.example", "/"), ("/d/x\r\nX-Y: z", "/"),
    ("/d/x\n", "/"), ('/d/"><script>', "/"), ("/logout", "/"),
])
def test_sign_in_never_leads_out_of_the_hub(client, asked, leads_to):
    assert _next_field(client.get("/login", params={"next": asked}).text) == leads_to
    r = client.post("/login", data={"user_id": "1", "password": "right", "next": asked},
                    follow_redirects=False)
    assert r.headers["location"] == leads_to


@pytest.mark.parametrize("headers, status", [
    ({"Sec-Fetch-Site": "cross-site"}, 403), ({"Sec-Fetch-Site": "same-site"}, 403),
    ({"Sec-Fetch-Site": "same-origin", "Origin": "http://proxy"}, 404), ({"Origin": "null"}, 403),
    ({"Origin": "https://evil.example"}, 403), ({"Origin": "http://testserver"}, 404), ({}, 404),
])
def test_a_change_with_the_session_has_to_come_from_the_hub(client, headers, status):
    client.cookies.set("session", session.make_session_token(1))
    r = client.post("/api/doc/no/such/public", json={"public": True}, headers=headers)
    assert r.status_code == status
    assert client.get("/api/whoami", headers=headers).status_code == 200
