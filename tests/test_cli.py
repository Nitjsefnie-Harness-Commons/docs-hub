"""End-to-end: the real CLI, as a subprocess, against a real server."""
# Pytest requests fixtures by parameter name; cli_server is used for its lifecycle.
# pylint: disable=redefined-outer-name,unused-argument
import json
import os
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from pathlib import Path

import pytest
import uvicorn

_REPO = Path(__file__).resolve().parent.parent
# `python -m docs_hub_cli.cli` rather than a path to cli.py: run as a plain
# script the relative import of ._settings has no package to resolve against.
CLI = [sys.executable, "-m", "docs_hub_cli.cli"]

_PORT = 8099
_URL = f"http://127.0.0.1:{_PORT}"


@pytest.fixture(scope="module")
def cli_server() -> Iterator[str]:
    # Module cleanup precedes _test_env's pool close/dropdb; the alive-check is the control.
    from backend.app import app
    cfg = uvicorn.Config(app, host="127.0.0.1", port=_PORT, log_level="error")
    server = uvicorn.Server(cfg)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    try:
        for _ in range(50):
            time.sleep(0.1)
            if server.started:
                break
        else:
            raise RuntimeError("server did not start")
        yield _URL
    finally:
        server.should_exit = True
        thread.join(timeout=10)
        assert not thread.is_alive(), "CLI Uvicorn server thread on port 8099 survived teardown"


def _env():
    # DOCS_HUB_URL is read at import into `_DEFAULT_URL`, so it must be in the environment up front.
    # Without it `_settings` falls back to ~/.agent-bundle/settings.json, which names production.
    return {**os.environ,
            "DOCS_HUB_URL": _URL,
            "DOCS_HUB_API_KEY": "test-api-key",
            "PYTHONPATH": str(_REPO)}


def _run(*args, check=False):
    return subprocess.run([*CLI, *args], capture_output=True, text=True,
                          env=_env(), cwd=str(_REPO), check=check)


def test_cli_publish_get_list(tmp_path, cli_server):
    doc = tmp_path / "d.html"
    doc.write_text("<h1>cli</h1>", encoding="utf-8")
    pub = _run("publish", str(doc), "--slug", "cli/demo",
               "--title", "CLI Demo", "--from", "analyst")
    assert pub.returncode == 0, pub.stderr
    assert "cli/demo" in pub.stdout
    out = tmp_path / "got.html"
    get = _run("get", "cli/demo", "-o", str(out))
    assert get.returncode == 0, get.stderr
    assert out.read_text(encoding="utf-8") == "<h1>cli</h1>"
    lst = _run("list")
    assert "cli/demo" in lst.stdout


def test_cli_publish_with_a_ttl_reports_and_lists_the_expiry(tmp_path, cli_server):
    # The expiry is the server's clock, so only the suffix shape is asserted.
    doc = tmp_path / "d.html"
    doc.write_text("<h1>ttl</h1>", encoding="utf-8")
    pub = _run("publish", str(doc), "--slug", "cli/ttl", "--title", "CLI Ttl",
               "--from", "analyst", "--ttl", "1h")
    assert pub.returncode == 0, pub.stderr
    assert "(expires " in pub.stdout, pub.stdout
    lst = _run("list")
    row = [ln for ln in lst.stdout.splitlines() if ln.startswith("cli/ttl ")]
    assert len(row) == 1, lst.stdout
    assert " expires " in row[0], row[0]


def test_cli_publishes_and_reads_back_markdown(tmp_path, cli_server):
    # `get --text-only` must return Markdown byte-for-byte: the HTML stripper must not run on it.
    source = "# Title\n\nA line with <b>angle brackets</b> & an entity.\n"
    doc = tmp_path / "d.md"
    doc.write_text(source, encoding="utf-8")
    pub = _run("publish", str(doc), "--slug", "cli/md", "--title", "CLI Md",
               "--from", "analyst")
    assert pub.returncode == 0, pub.stderr
    assert pub.stdout.rstrip("\n").endswith(" [markdown]"), pub.stdout
    got = _run("get", "cli/md", "--text-only")
    assert got.returncode == 0, got.stderr
    assert got.stdout == source


def test_cli_tags(tmp_path, cli_server):
    doc = tmp_path / "d.html"
    doc.write_text("<h1>t</h1>", encoding="utf-8")
    for slug, tags in (("cli/a", "spec,draft"), ("cli/b", "spec")):
        _run("publish", str(doc), "--slug", slug, "--title", slug,
             "--tags", tags, "--from", "analyst", check=True)
    out = _run("tags")
    assert out.returncode == 0, out.stderr
    lines = [ln.strip() for ln in out.stdout.strip().splitlines()]
    assert lines[0].endswith("spec") and lines[0].startswith("2")
    assert any(ln.endswith("draft") and ln.startswith("1") for ln in lines)


def test_cli_versions_and_text_only(tmp_path, cli_server):
    # --text-only is the only path where the CLI transforms the server's bytes.
    doc = tmp_path / "d.html"
    for body in ("<h1>one</h1>", "<h1>two</h1><script>ignore()</script>"):
        doc.write_text(body, encoding="utf-8")
        _run("publish", str(doc), "--slug", "cli/vers", "--title", "Versions",
             "--from", "analyst", check=True)
    vers = _run("versions", "cli/vers")
    assert vers.returncode == 0, vers.stderr
    lines = vers.stdout.strip().splitlines()
    assert [ln.split()[0] for ln in lines] == ["v2", "v1"]
    assert all(ln.endswith("bytes") and "analyst" in ln for ln in lines)
    text = _run("get", "cli/vers", "--text-only")
    assert text.returncode == 0, text.stderr
    assert text.stdout.strip() == "# two"


def test_cli_rejects_a_missing_api_key(tmp_path, cli_server):
    # A blank key alone would still fall back to ~/.agent-bundle/settings.json, so HOME is emptied
    # too.
    env = {**_env(), "DOCS_HUB_API_KEY": "", "HOME": str(tmp_path)}
    got = subprocess.run([*CLI, "list"], capture_output=True, text=True,
                         env=env, cwd=str(_REPO), check=False)
    assert got.returncode == 2
    assert "DOCS_HUB_API_KEY not set" in got.stderr


def test_cli_delete_previews_then_confirms_against_the_real_endpoint(tmp_path, cli_server):
    doc = tmp_path / "d.html"
    doc.write_text("<h1>gone</h1>", encoding="utf-8")
    _run("publish", str(doc), "--slug", "cli/gone", "--title", "Gone",
         "--from", "analyst", check=True)
    preview = _run("delete", "--slug", "cli/gone")
    assert preview.returncode == 0, preview.stderr
    assert "cli/gone" in preview.stdout
    assert "cli/gone" in _run("list").stdout, "a preview deletes nothing"
    token = preview.stdout.split("confirm token: ")[1].split()[0]
    confirm = _run("delete", "--slug", "cli/gone", "--confirm", token)
    assert confirm.returncode == 0, confirm.stderr
    assert confirm.stdout == "deleted 1 document(s)\n"
    assert "cli/gone" not in _run("list").stdout


def test_cli_delete_states_the_backend_token_lifetime(cli_server):
    from backend.session import DELETE_TOKEN_TTL
    stated = f"valid for {DELETE_TOKEN_TTL // 60} minutes"
    preview = _run("delete", "--slug", "cli/nothing-matches")
    assert preview.returncode == 0, preview.stderr
    assert stated in preview.stdout
    assert stated in " ".join(_run("delete", "--help").stdout.split())


def test_cli_delete_options_send_exactly_the_endpoint_filter_keys(monkeypatch):
    # The server ignores an unknown key, so a drift would drop a filter and widen the delete.
    from backend.api import _FILTER_KEYS
    from docs_hub_cli import cli
    sent = []

    def request(_method, _path, *, data, headers):
        sent.append(json.loads(data))
        return 200, b'{"matched": [], "confirm_token": "t"}', headers["Content-Type"]

    monkeypatch.setattr(cli, "_request", request)
    argv = ["docs-hub", "delete"] + [f"--{key.replace('_', '-')}=x" for key in _FILTER_KEYS]
    monkeypatch.setattr(sys, "argv", argv)
    assert cli.main() == 0
    assert len(sent) == 1 and set(sent[0]) == set(_FILTER_KEYS)


def test_cli_republish_keeps_tags_and_project_until_told_to_clear_them(tmp_path, cli_server):
    doc = tmp_path / "d.html"
    doc.write_text("<h1>kept</h1>", encoding="utf-8")
    publish = ["publish", str(doc), "--slug", "cli/kept", "--title", "Kept", "--from", "analyst"]
    _run(*publish, "--tags", "spec,draft", "--project", "hub", check=True)
    _run(*publish, check=True)
    assert "v2" in _run("list", "--project", "hub").stdout
    assert "[spec,draft]" in _run("list").stdout
    _run(*publish, "--tags", "", "--project", "", check=True)
    assert _run("list", "--project", "hub").stdout == ""
    assert "[-]" in _run("list", "--untagged").stdout
