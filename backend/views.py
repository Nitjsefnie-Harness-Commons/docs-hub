"""Browser-facing routes: the SPA shell and per-version artifact rendering."""
from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, Request
from starlette.convertors import IntegerConvertor, register_url_convertor
from starlette.responses import HTMLResponse, Response

from backend import docs_repo, privacy, render
from backend.workers import run_db

router = APIRouter()

# The frame in public/app.js has the same flags.
ARTIFACT_CSP = ("sandbox allow-scripts allow-modals allow-downloads allow-popups "
                "allow-popups-to-escape-sandbox allow-top-navigation-by-user-activation")

_PUBLIC_DIR = Path(__file__).resolve().parent.parent / "public"
_FRAME_LINKS = b"\n<script>\n" + (_PUBLIC_DIR / "frame-links.js").read_bytes() + b"</script>\n"


@router.api_route("/", methods=["GET", "HEAD"])
async def index() -> HTMLResponse:
    """The SPA shell, with each asset reference stamped with the file's
    mtime (`styles.css?v=<mtime>`) so a redeploy busts the CDN edge cache."""
    html = (_PUBLIC_DIR / "index.html").read_text()
    for asset in ("styles.css", "format.js", "api.js", "filter.js", "focus.js", "app.js"):
        mtime = int((_PUBLIC_DIR / asset).stat().st_mtime)
        html = html.replace(f'"{asset}"', f'"{asset}?v={mtime}"')
    return HTMLResponse(html, headers={"Cache-Control": "no-cache"})


def _serve(request: Request, slug: str, doc: dict) -> HTMLResponse:
    # The sandbox allows scripts, but not with the viewer's session; no-store makes Back ask again.
    headers = {"Content-Security-Policy": ARTIFACT_CSP, "Cache-Control": "no-store"}
    body = doc["html"]
    if doc["format"] == "markdown":
        body = render.render_markdown(body, doc["title"]).encode()
    if request.headers.get("sec-fetch-dest") == "iframe":
        body = bytes(body) + _FRAME_LINKS
    resp = HTMLResponse(body, headers=headers)
    if request.method != "HEAD":
        docs_repo.record_visit(slug, doc["doc_id"], doc["version"])
    return resp


class _Int10Convertor(IntegerConvertor):
    # At most 10 digits; a longer tail is slug text.
    regex = "[0-9]{1,10}"


register_url_convertor("int10", _Int10Convertor())


@router.api_route("/d/{slug:path}/v{version:int10}", methods=["GET", "HEAD"])
async def render_version(request: Request, slug: str, version: int) -> Response:
    doc = await run_db(docs_repo.get_version, slug, version)
    if doc is None:
        return Response("Not found", status_code=404, media_type="text/plain")
    return await run_db(_serve, request, slug, doc)


@router.api_route("/d/{slug:path}", methods=["GET", "HEAD"])
async def render_latest(request: Request, slug: str) -> Response:
    doc = await run_db(docs_repo.get_latest, slug)
    if doc is None:
        return Response("Not found", status_code=404, media_type="text/plain")
    resp = await run_db(_serve, request, slug, doc)
    if getattr(request.state, "principal", None) == "anonymous":
        # body may be a memoryview.
        resp.body = privacy.inject_link(bytes(resp.body))
        resp.headers["content-length"] = str(len(resp.body))
    return resp
