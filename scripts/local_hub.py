"""Run a throwaway hub: `python -m scripts.local_hub` prints its address and a user's password.

It starts a PostgreSQL cluster of its own, publishes sample documents, and removes all of it when
it ends (Ctrl-C).
"""
from __future__ import annotations

import argparse
import glob
import os
import secrets
import shutil
import signal
import subprocess
import sys
import tempfile
from pathlib import Path

import psycopg
import uvicorn
from psycopg.types.json import Jsonb

from backend import auth, docs_repo
from backend.app import app

_REPO = Path(__file__).resolve().parent.parent
_USERS = "CREATE TABLE users (user_id bigint PRIMARY KEY, config jsonb NOT NULL DEFAULT '{}')"


def _binary(name: str) -> str:
    # Debian and Ubuntu keep the server's programs out of PATH.
    debian = sorted(glob.glob("/usr/lib/postgresql/*/bin"), reverse=True)
    found = shutil.which(name, path=os.pathsep.join([os.environ.get("PATH", ""), *debian]))
    if found is None:
        sys.exit(f"ERROR: {name} not found; install the PostgreSQL server")
    return found


def _postgres(where: Path, *command: str, check: bool = True) -> None:
    # PostgreSQL refuses to run as root.
    user = "postgres" if os.geteuid() == 0 else None
    subprocess.run(command, cwd=where, user=user, group=user, extra_groups=[] if user else None,
                   stdout=subprocess.DEVNULL, check=check)


def _markdown(title: str, version: int) -> str:
    steps = "\n".join(f"{n}. Step {n} with [a link](https://example.com/{n})" for n in range(1, 13))
    return (f"# {title}\n\nVersion {version}.\n\n## Steps\n\n{steps}\n\n## Costs\n\n"
            "| Item | Cost |\n|---|---|\n| Servers | 10 |\n| People | 20 |\n\n"
            "```python\nprint('hello')\n```\n\n" + "A longer paragraph of text. " * 60 + "\n")


def _html(title: str, version: int) -> str:
    parts = "".join(f"<h2>Part {n}</h2><p>{'A longer paragraph. ' * 30}</p>" for n in range(1, 9))
    return (f'<!doctype html><html lang="en"><head><title>{title}</title></head>'
            f"<body><h1>{title}</h1><p>Version {version}.</p>{parts}</body></html>")


def _publish_samples() -> None:
    for slug, title, tags, versions, fmt in (
            ("plans/release", "Release plan", ["plan", "release"], 3, "markdown"),
            ("plans/migration", "Database migration plan", ["plan"], 1, "html"),
            ("reviews/cache", "Cache review", ["review"], 2, "html"),
            ("reviews/sign-in", "Sign-in review", ["review", "security"], 1, "markdown"),
            ("reports/queue", "Queue report, public", ["report"], 2, "html"),
            ("reports/load-test", "Load test, expires in an hour", [], 1, "markdown")):
        body = _markdown if fmt == "markdown" else _html
        for version in range(1, versions + 1):
            docs_repo.publish(slug, title, tags, slug.partition("/")[0], f"agent-{version}",
                              body(title, version).encode(),
                              3600 if slug == "reports/load-test" else None, fmt)
    docs_repo.set_public("reports/queue", True)


def _serve(where: Path, port: int) -> None:
    cluster, store = where / "postgres", where / "store"
    for directory in (cluster, store):
        directory.mkdir()
    if os.geteuid() == 0:
        where.chmod(0o711)
        shutil.chown(cluster, "postgres")
    pg_ctl = _binary("pg_ctl")
    _postgres(cluster, _binary("initdb"), "-D", "data", "-U", "postgres", "-A", "trust",
              "-E", "UTF8", "--locale=C", "--no-sync")
    try:
        _postgres(cluster, pg_ctl, "-D", "data", "-l", "log", "-w",
                  "-o", f"-k '{cluster}' -p 5432 -c listen_addresses= -c fsync=off", "start")
        url = f"postgresql://postgres@/postgres?host={cluster}&port=5432"
        password, key = secrets.token_urlsafe(9), secrets.token_urlsafe(9)
        os.environ.update(
            DOCS_HUB_DATABASE_URL_DOCS=url, DOCS_HUB_DATABASE_URL_AUTH=url,
            DOCS_HUB_STORE_ROOT=str(store), DOCS_HUB_SESSION_SECRET=secrets.token_urlsafe(32),
            DOCS_HUB_API_KEY=key, DOCS_HUB_COOKIE_SECURE="0")
        config: dict[str, str] = {}
        auth.set_web_password(config, password)
        with psycopg.connect(url) as conn:
            conn.execute((_REPO / "backend" / "schema.sql").read_bytes())
            conn.execute(_USERS)
            conn.execute("INSERT INTO users VALUES (1, %s)", (Jsonb(config),))
        _publish_samples()
        print(f"http://127.0.0.1:{port}  user ID 1, password {password}, API key {key}", flush=True)
        uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")
    finally:
        _postgres(cluster, pg_ctl, "-D", "data", "-m", "immediate", "-w", "stop", check=False)


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m scripts.local_hub", description=__doc__)
    parser.add_argument("--port", type=int, default=8085)
    port = parser.parse_args().port
    for number in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(number, lambda *_: sys.exit(1))
    with tempfile.TemporaryDirectory(prefix="docs-hub-") as where:
        _serve(Path(where), port)


if __name__ == "__main__":
    main()
