import time
from datetime import datetime, timezone

import pytest

from backend import session


def test_mint_then_verify():
    tok = session.make_session_token(42)
    assert session.verify_session_token(tok) == 42


def test_tampered_token_rejected():
    tok = session.make_session_token(42)
    bad = tok[:-1] + ("0" if tok[-1] != "0" else "1")
    assert session.verify_session_token(bad) is None


def test_expired_token_rejected(monkeypatch):
    old = int(time.time()) - session.SESSION_COOKIE_MAX_AGE - 10
    monkeypatch.setattr(time, "time", lambda: old)
    tok = session.make_session_token(42)
    monkeypatch.undo()
    assert session.verify_session_token(tok) is None


def test_garbage_token_rejected():
    assert session.verify_session_token("not.a.token") is None


_DOCS = [{"slug": slug, "latest_version": 1, "updated_at": datetime.fromtimestamp(ts, timezone.utc)}
         for slug, ts in (("a", 1.000002), ("b", 1.000001))]


def test_delete_token_filter_order_insensitive():
    tok = session.make_delete_token({"project": "p", "author": "a"}, _DOCS)
    assert session.confirmed_docs(tok, {"author": "a", "project": "p"}, _DOCS[::-1]) == _DOCS[::-1]


@pytest.mark.parametrize("token, filters, docs", [
    ("{}", {"project": "beta"}, _DOCS),
    ("{}", {"project": "p"}, _DOCS[1:]),
    ("{}", {"project": "p"}, [*_DOCS, {**_DOCS[1], "slug": "c"}]),
    ("{}", {"project": "p"}, [{**_DOCS[0], "latest_version": 2}, _DOCS[1]]),
    ("{}0", {"project": "p"}, _DOCS),
    ("not-a-token", {"project": "p"}, _DOCS),
])
def test_delete_token_rejects_what_the_preview_did_not_show(token, filters, docs):
    tok = session.make_delete_token({"project": "p"}, _DOCS)
    assert session.confirmed_docs(token.format(tok), filters, docs) is None


def test_delete_token_rejects_expired(monkeypatch):
    old = int(time.time()) - session.DELETE_TOKEN_TTL - 10
    monkeypatch.setattr(time, "time", lambda: old)
    tok = session.make_delete_token({"project": "p"}, [])
    monkeypatch.undo()
    assert session.confirmed_docs(tok, {"project": "p"}, []) is None
