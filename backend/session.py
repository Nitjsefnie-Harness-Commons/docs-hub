"""HMAC session cookie and the auth middleware."""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import time
from urllib.parse import urlsplit

from psycopg import OperationalError
from starlette.requests import Request
from starlette.responses import JSONResponse, RedirectResponse, Response

from backend import docs_repo
from backend.settings import required
from backend.workers import run_db

_LOG = logging.getLogger(__name__)

SESSION_COOKIE_NAME = "session"
SESSION_COOKIE_MAX_AGE = 7 * 24 * 3600

_PUBLIC_PATHS = {"/health", "/ready", "/login", "/logout", "/privacy"}

# /d/<slug>/v<n> stays auth-gated even for public docs.
_VERSION_PATH = re.compile(r"^/d/.+/v\d+$")

# Where a sign-in may lead: a document's own address, with a section, or its page in the SPA.
_NEXT = re.compile(r"/#/d/[a-z0-9_/-]+|/d/[a-z0-9_/-]+(?:#[!-~]*)?")


def safe_next(path: str) -> str:
    return path if _NEXT.fullmatch(path) else "/"


def _from_elsewhere(request: Request) -> bool:
    """A change that another origin or a sandboxed document asks for with the
    reader's cookie. A browser that sends no Sec-Fetch-Site still sends Origin."""
    if request.method in ("GET", "HEAD"):
        return False
    site = request.headers.get("sec-fetch-site")
    if site is not None:
        return site not in ("same-origin", "none")
    origin = request.headers.get("origin")
    return origin is not None and urlsplit(origin).netloc != request.headers.get("host")


def _secret() -> bytes:
    return required("SESSION_SECRET").encode("utf-8")


def make_session_token(user_id: int) -> str:
    issued_at = int(time.time())
    nonce = secrets.token_urlsafe(10)
    payload = f"{user_id}.{issued_at}.{nonce}"
    sig = hmac.new(_secret(), payload.encode("utf-8"), hashlib.sha256).hexdigest()
    return f"{payload}.{sig}"


def verify_session_token(token: str) -> int | None:
    parts = token.split(".")
    if len(parts) != 4:
        return None
    raw_uid, raw_ts, nonce, sig = parts
    try:
        user_id = int(raw_uid)
        issued_at = int(raw_ts)
    except ValueError:
        return None
    now = int(time.time())
    if issued_at > now + 60 or now - issued_at > SESSION_COOKIE_MAX_AGE:
        return None
    payload = f"{raw_uid}.{raw_ts}.{nonce}"
    expected = hmac.new(_secret(), payload.encode("utf-8"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, sig):
        return None
    return user_id


def request_api_key(request: Request) -> str:
    bearer = request.headers.get("authorization", "")
    if bearer.lower().startswith("bearer "):
        return bearer[7:].strip()
    return request.headers.get("x-docs-key", "").strip()


def has_valid_api_key(request: Request) -> bool:
    expected = os.environ.get("DOCS_HUB_API_KEY", "")
    got = request_api_key(request)
    return bool(expected) and bool(got) and hmac.compare_digest(got, expected)


def _unauthorized(request: Request) -> Response:
    path = request.url.path
    # A client with a key is no browser: it would take the sign-in page for the document.
    if path.startswith("/api/") or request_api_key(request):
        return JSONResponse({"ok": False, "error": "Unauthorized"}, status_code=401)
    target = safe_next(path)
    return RedirectResponse("/login" if target == "/" else f"/login?next={target}",
                            status_code=302)


async def auth_middleware(request: Request, call_next):
    try:
        return await _admit(request, call_next)
    except OperationalError as e:
        _LOG.error("database unavailable: %s", e)
        return JSONResponse({"ok": False, "error": "the database is unavailable, try again"},
                            status_code=503)


async def _admit(request: Request, call_next) -> Response:
    path = request.url.path
    if path in _PUBLIC_PATHS:
        return await call_next(request)

    if has_valid_api_key(request):
        request.state.principal = "agent"
        request.state.user_id = None
        return await call_next(request)

    cookie = request.cookies.get(SESSION_COOKIE_NAME, "")
    user_id = verify_session_token(cookie) if cookie else None
    if user_id is not None:
        if _from_elsewhere(request):
            return JSONResponse({"ok": False, "error": "cross-site request refused"},
                                status_code=403)
        request.state.principal = "human"
        request.state.user_id = user_id
        return await call_next(request)

    # Anonymous read of a public doc: only /d/<slug> (latest) opens.
    if path.startswith("/d/") and not _VERSION_PATH.match(path):
        if await run_db(docs_repo.is_public, path[len("/d/"):]):
            request.state.principal = "anonymous"
            request.state.user_id = None
            return await call_next(request)

    return _unauthorized(request)


DELETE_TOKEN_TTL = 300  # seconds


def _canonical_filters(filters: dict) -> str:
    # `confirm_token` is excluded so a confirm body matches its preview.
    items = sorted(
        (k, str(v).strip())
        for k, v in filters.items()
        if k != "confirm_token" and str(v).strip()
    )
    return "&".join(f"{k}={v}" for k, v in items)


def _updated_us(doc: dict) -> int:
    return round(doc["updated_at"].timestamp() * 1_000_000)


def _delete_signature(issued_at: int, newest: int, filters: dict, docs: list[dict]) -> str:
    listed = json.dumps(sorted([d["slug"], d["latest_version"]] for d in docs))
    payload = f"{issued_at}.{newest}.{listed}.{_canonical_filters(filters)}"
    return hmac.new(_secret(), payload.encode("utf-8"), hashlib.sha256).hexdigest()


def make_delete_token(filters: dict, docs: list[dict]) -> str:
    issued_at = int(time.time())
    newest = max(map(_updated_us, docs), default=0)
    return f"{issued_at}.{newest}.{_delete_signature(issued_at, newest, filters, docs)}"


def confirmed_docs(token: str, filters: dict, matched: list[dict]) -> list[dict] | None:
    """The documents the token's preview listed, or None when the token does not
    hold or one of them changed. `matched` is what the filters match now; what
    was published after the newest listed document is left out."""
    try:
        issued_at, newest = map(int, token.split(".")[:2])
    except ValueError:
        return None
    now = int(time.time())
    if issued_at > now + 60 or now - issued_at > DELETE_TOKEN_TTL:
        return None
    listed = [d for d in matched if _updated_us(d) <= newest]
    expected = f"{issued_at}.{newest}.{_delete_signature(issued_at, newest, filters, listed)}"
    return listed if hmac.compare_digest(expected.encode(), token.encode()) else None
