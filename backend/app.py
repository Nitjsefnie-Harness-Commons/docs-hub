"""FastAPI entrypoint."""
from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager, suppress
from pathlib import Path

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from backend import api, db, login, privacy, reaper, session, views

_REPO_ROOT = Path(__file__).resolve().parent.parent
db.load_dotenv(str(_REPO_ROOT / ".env"))
# Without this the root WARNING default swallows the reaper's INFO line. Bare
# on purpose: basicConfig is a no-op once the root logger has handlers, so a
# uvicorn or test harness keeps its own configuration.
logging.basicConfig(level=logging.INFO)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    purge_task: asyncio.Task | None = None
    try:
        # In the try: a failure closes the pools. First: it names schema.sql.
        db.schema_check()
        db.migrate()
        purge_task = reaper.start()
        yield
    finally:
        # Startup can fail before the task exists (bad
        # DOCS_HUB_PURGE_INTERVAL_SECONDS, failed schema check).
        if purge_task is not None:
            purge_task.cancel()
            with suppress(asyncio.CancelledError):
                await purge_task
        db.close_pools()


app = FastAPI(title="docs-hub", docs_url=None, redoc_url=None, lifespan=lifespan)
app.middleware("http")(session.auth_middleware)
app.include_router(login.router)
app.include_router(api.router)
app.include_router(views.router)
app.include_router(privacy.router)

_PUBLIC_DIR = _REPO_ROOT / "public"


@app.api_route("/health", methods=["GET", "HEAD"])
async def health() -> dict:
    return {"ok": True}


@app.api_route("/ready", methods=["GET", "HEAD"])
def ready() -> dict:
    db.ping()
    return {"ok": True}


app.mount("/", StaticFiles(directory=str(_PUBLIC_DIR), html=True), name="spa")
