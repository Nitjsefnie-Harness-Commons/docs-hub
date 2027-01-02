"""/api/* routes."""
from __future__ import annotations

import hashlib

from fastapi import APIRouter, Body, Form, Request, UploadFile
from fastapi.exceptions import RequestValidationError
from pydantic import BaseModel, Field, ValidationError
from starlette.responses import HTMLResponse, JSONResponse, Response

from backend import docs_repo, session
from backend.ttl import parse_ttl
from backend.views import ARTIFACT_CSP
from backend.workers import run_db

router = APIRouter(prefix="/api")


def _require_agent(request: Request) -> JSONResponse | None:
    if not session.has_valid_api_key(request):
        return JSONResponse({"ok": False, "error": "API key required"},
                            status_code=401)
    return None


def _unless_current(request: Request, content: dict) -> Response:
    """The JSON answer, or an empty 304 when the caller's copy is the same."""
    answer = JSONResponse(content)
    # Weak, because a proxy that compresses the answer makes it weak anyway.
    etag = f'W/"{hashlib.sha256(answer.body).hexdigest()}"'
    headers = {"ETag": etag, "Cache-Control": "private, no-cache"}
    if etag in request.headers.get("if-none-match", ""):
        return Response(status_code=304, headers=headers)
    answer.headers.update(headers)
    return answer


def _given(tags: str, project: str, clear: str) -> tuple[list[str] | None, str | None]:
    """The tags and project a publish sets; None keeps what the document has."""
    # A blank field is one the client did not set, so clearing needs its own.
    cleared = {c.strip() for c in clear.split(",") if c.strip()}
    if not cleared <= {"tags", "project"}:
        raise ValueError("clear takes tags and project")
    tag_list = [t.strip() for t in tags.split(",") if t.strip()]
    return (tag_list if tags.strip() or "tags" in cleared else None,
            project if project.strip() else "" if "project" in cleared else None)


@router.post("/publish")
async def publish(request: Request, file: UploadFile,
                  slug: str = Form(...), title: str = Form(...),
                  tags: str = Form(""), project: str = Form(""),
                  clear: str = Form(""),
                  ttl: str = Form(""), fmt: str = Form("", alias="format"),
                  from_: str = Form(..., alias="from")) -> Response:
    denied = _require_agent(request)
    if denied is not None:
        return denied
    html = await file.read()
    if not html:
        return JSONResponse({"ok": False, "error": "empty file"}, status_code=400)
    # Clients that send no `format` field keep publishing HTML.
    if fmt.strip():
        fmt = fmt.strip().lower()
        if fmt not in docs_repo.FORMATS:
            return JSONResponse({"ok": False, "error": f"invalid format: {fmt!r}"},
                                status_code=400)
    else:
        name = (file.filename or "").lower()
        fmt = "markdown" if name.endswith((".md", ".markdown")) else "html"
    try:
        tag_list, new_project = _given(tags, project, clear)
        ttl_seconds = parse_ttl(ttl) if ttl.strip() else None
        res = await run_db(
            docs_repo.publish, slug, title, tag_list, new_project,
            from_, html, ttl_seconds, fmt)
    except ValueError as e:
        return JSONResponse({"ok": False, "error": str(e)}, status_code=400)
    return JSONResponse({
        "ok": True, "slug": res["slug"], "version": res["version"],
        "url": f"/d/{res['slug']}", "format": res["format"],
        "expires_at": (res["expires_at"].isoformat()
                       if res["expires_at"] is not None else None),
    })


@router.api_route("/doc/{slug:path}", methods=["GET", "HEAD"])
async def get_doc(request: Request, slug: str) -> Response:
    doc = await run_db(docs_repo.get_latest, slug)
    if doc is None:
        return JSONResponse({"ok": False, "error": "not found"}, status_code=404)
    if request.method != "HEAD":
        await run_db(docs_repo.record_visit, slug, doc["doc_id"], doc["version"])
    if doc["format"] == "markdown":
        # nosniff: a browser must never sniff agent-authored markdown into HTML.
        return Response(doc["html"], media_type="text/markdown; charset=utf-8",
                        headers={"X-Content-Type-Options": "nosniff"})
    return HTMLResponse(doc["html"], headers={"Content-Security-Policy": ARTIFACT_CSP})


@router.post("/doc/{slug:path}/public")
async def set_doc_public(slug: str, body: dict = Body(...)) -> JSONResponse:
    """Flip a slug's public flag. Auth is enforced by the middleware (agent
    key or human cookie); an anonymous caller never reaches this handler.
    Public docs are readable by anyone at /d/<slug>; everything else stays
    gated."""
    public = body.get("public")
    if not isinstance(public, bool):
        return JSONResponse({"ok": False, "error": "public must be a boolean"},
                            status_code=400)
    if not await run_db(docs_repo.set_public, slug, public):
        return JSONResponse({"ok": False, "error": "not found"}, status_code=404)
    return JSONResponse({"ok": True, "slug": slug, "public": public})


@router.api_route("/list", methods=["GET", "HEAD"])
async def api_list(request: Request, project: str = "", agent: str = "") -> Response:
    docs = await run_db(docs_repo.list_docs, project or None, agent or None)
    for d in docs:
        d["updated_at"] = d["updated_at"].isoformat()
        if d["expires_at"] is not None:
            d["expires_at"] = d["expires_at"].isoformat()
        if d["last_visited_at"] is not None:
            d["last_visited_at"] = d["last_visited_at"].isoformat()
    return _unless_current(request, {"ok": True, "docs": docs})


class _Page(BaseModel):
    before: int | None = Field(None, ge=1, le=2147483647)
    limit: int | None = Field(None, ge=1, le=1000)


def _page(request: Request) -> tuple[int | None, int | None]:
    # Query() parameters cost every request, also one that gives none.
    if not request.scope["query_string"]:
        return None, None
    try:
        page = _Page.model_validate(dict(request.query_params))
    except ValidationError as e:
        raise RequestValidationError([{**error, "loc": ("query", *error["loc"])}
                                      for error in e.errors(include_url=False)]) from e
    return page.before, page.limit


@router.api_route("/versions/{slug:path}", methods=["GET", "HEAD"], openapi_extra={
    "parameters": [{"name": name, "in": "query", "required": False,
                    "schema": {"type": "integer", "minimum": 1, "maximum": most}}
                   for name, most in (("before", 2147483647), ("limit", 1000))]})
async def api_versions(request: Request, slug: str) -> Response:
    vs = await run_db(docs_repo.list_versions, slug, *_page(request))
    if not vs:
        return JSONResponse({"ok": False, "error": "not found"}, status_code=404)
    for v in vs:
        v["created_at"] = v["created_at"].isoformat()
    return _unless_current(request, {"ok": True, "slug": slug, "versions": vs})


_FILTER_KEYS = ("slug", "project", "author", "tag", "q",
                "updated_before", "updated_after")


@router.post("/delete")
async def delete(_request: Request,
                 body: dict = Body(default={})) -> JSONResponse:
    """Delete whole docs by filter. Two-step: a call with no `confirm_token`
    previews and returns a token; a call echoing a valid token executes.
    Accepts the agent API key or a human session cookie (the middleware has
    already admitted one of the two)."""
    filters = {
        k: str(body[k]).strip()
        for k in _FILTER_KEYS
        if body.get(k) is not None and str(body[k]).strip()
    }
    if not filters:
        return JSONResponse({"ok": False, "error": "at least one filter required"},
                            status_code=400)
    try:
        matched = await run_db(docs_repo.find_docs, filters)
    except ValueError as e:
        return JSONResponse({"ok": False, "error": str(e)}, status_code=400)
    token = body.get("confirm_token")
    if not token:
        return JSONResponse({
            "ok": True, "preview": True, "count": len(matched),
            "matched": [{**m, "updated_at": m["updated_at"].isoformat()} for m in matched],
            "confirm_token": session.make_delete_token(filters, matched),
        })
    listed = session.confirmed_docs(str(token), filters, matched)
    if listed is None:
        return JSONResponse(
            {"ok": False, "error": "confirm token invalid or expired, or a listed "
                                   "document changed since the preview"},
            status_code=409)
    deleted, failed = await run_db(docs_repo.delete_docs, [m["slug"] for m in listed])
    if failed:
        return JSONResponse({"ok": False, "error": "failed to remove stored files",
                             "deleted": deleted, "failed": failed}, status_code=500)
    return JSONResponse({"ok": True, "preview": False, "deleted": deleted})


@router.api_route("/whoami", methods=["GET", "HEAD"])
async def whoami(request: Request) -> JSONResponse:
    """Identify the current principal for the SPA top bar."""
    return JSONResponse({
        "ok": True,
        "principal": request.state.principal,
        "user_id": request.state.user_id,
    })


@router.api_route("/tags", methods=["GET", "HEAD"])
async def api_tags(project: str = "") -> JSONResponse:
    """Distinct tags in use with their counts (most-used first), so agents
    can pick from established tags instead of inventing new ones."""
    tags = await run_db(docs_repo.list_tags, project or None)
    return JSONResponse({"ok": True, "tags": tags})
