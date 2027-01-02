"""/login and /logout."""
from __future__ import annotations

import html
import time
from threading import Lock
from typing import Annotated

from fastapi import APIRouter, Form, Query, Request
from starlette.responses import HTMLResponse, RedirectResponse, Response

from backend import auth, db, privacy, session, settings
from backend.workers import run_db

router = APIRouter()

_FAILURES: dict[str, list[float]] = {}
# Five recorded failures within 300 s per IP block login; in-flight attempts are not reserved.
_FAILURES_LOCK = Lock()
_MAX_FAILURES = 5
_WINDOW = 300


def _rate_limited(ip: str) -> bool:
    with _FAILURES_LOCK:
        now = time.time()
        attempts = [t for t in _FAILURES.get(ip, []) if now - t < _WINDOW]
        _FAILURES[ip] = attempts
        return len(attempts) >= _MAX_FAILURES


def _record_failure(ip: str) -> None:
    with _FAILURES_LOCK:
        _FAILURES.setdefault(ip, []).append(time.time())


def _load_user_config(user_id: int) -> dict | None:
    with db.auth_conn() as c:
        row = c.execute("SELECT config FROM users WHERE user_id=%s",
                        (user_id,)).fetchone()
    return row[0] if row else None


def _verify_credentials(user_id: int, password: str) -> bool:
    config = _load_user_config(user_id)
    return bool(config and auth.has_web_password(config)
                and auth.verify_web_password(config, password))


_LOGIN_HTML = """<!DOCTYPE html>
<html lang="en"><head><meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>Sign in - docs</title>
<style>
 body{{background:#0b0d10;color:#dde;font-family:sans-serif;display:flex;
   align-items:center;justify-content:center;min-height:calc(100vh/var(--zoom,1));margin:0}}
 @media (max-device-width:600px) and (min-width:900px){{html{{--zoom:2.4;zoom:var(--zoom)}}}}
 @media (max-device-width:385px) and (min-width:900px){{html{{--zoom:2.7}}}}
 form{{background:#14181d;padding:24px 28px;border:1px solid #25303c;
   border-radius:8px;box-sizing:border-box;width:min(378px,100%)}}
 h1{{margin:0 0 16px;font-size:18px;color:#9bd}}
 label{{display:block;margin:10px 0 4px;font-size:12px;color:#8aa}}
 input{{width:100%;box-sizing:border-box;padding:8px 10px;font-size:16px;background:#0e1216;
   color:#dde;border:1px solid #62707f;border-radius:4px}}
 button{{margin-top:18px;width:100%;padding:10px;background:#1f6f9c;color:#fff;
   border:0;border-radius:4px;font-weight:600;cursor:pointer}}
 .err{{color:#e76;font-size:12px;min-height:16px;margin-top:8px}}
 a.priv{{display:block;margin-top:12px;font-size:12px;color:#8aa}}
</style></head><body>
<form method="post" action="/login">
 <input type="hidden" name="next" value="{next}">
 <h1>{site}</h1>
 <label for="user_id">User ID</label>
 <input id="user_id" name="user_id" required inputmode="numeric" pattern="[0-9]+">
 <label for="password">Password</label>
 <input id="password" name="password" type="password" required>
 <button type="submit">Sign in</button>
 <div class="err">{err}</div>
{privacy}</form>
<script>
 // Only the browser sees what follows the #: a page of the viewer, or a section of the document.
 const next = document.forms[0].elements.next, hash = location.hash;
 next.value = hash.startsWith("#/d/") ? "/" + hash : next.value + hash;
</script></body></html>
"""


def _login_page(request: Request, err: str, next_: str,
                status_code: int = 200) -> HTMLResponse:
    # The {privacy} slot fills only when the operator configured the notice.
    return HTMLResponse(
        _LOGIN_HTML.format(site=html.escape(request.url.netloc), err=err,
                           privacy=privacy.link("priv"),
                           next=html.escape(session.safe_next(next_))),
        status_code=status_code)


@router.api_route("/login", methods=["GET", "HEAD"])
def login_page(request: Request,
               next_: Annotated[str, Query(alias="next")] = "") -> HTMLResponse:
    return _login_page(request, "", next_)


@router.post("/login")
async def login_post(request: Request, user_id: str = Form(""),
                     password: str = Form(""),
                     next_: Annotated[str, Form(alias="next")] = "") -> Response:
    ip = request.client.host if request.client else "unknown"
    if _rate_limited(ip):
        return _login_page(request, "Too many attempts.", next_, status_code=429)
    try:
        uid = int(user_id.strip())
    except ValueError:
        uid = 0
    if uid <= 0 or not await run_db(_verify_credentials, uid, password):
        _record_failure(ip)
        return _login_page(request, "Invalid credentials.", next_, status_code=401)
    token = session.make_session_token(uid)
    resp = RedirectResponse(session.safe_next(next_), status_code=303)
    resp.set_cookie(
        session.SESSION_COOKIE_NAME, token, httponly=True,
        secure=settings.setting("COOKIE_SECURE", "1") == "1",
        samesite="lax", max_age=session.SESSION_COOKIE_MAX_AGE, path="/",
    )
    return resp


@router.api_route("/logout", methods=["GET", "HEAD"])
def logout() -> Response:
    resp = RedirectResponse("/login", status_code=303)
    resp.delete_cookie(session.SESSION_COOKIE_NAME, path="/")
    return resp
