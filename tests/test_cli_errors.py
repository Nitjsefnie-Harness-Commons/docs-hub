"""CLI failures stay readable for bad output paths and malformed replies."""
# redefined-outer-name: pytest fixtures are requested by parameter name.
# pylint: disable=redefined-outer-name
import errno
import json
import os
import sys

import pytest

from docs_hub_cli import __version__, cli

pytestmark = pytest.mark.portable


@pytest.fixture
def run_cli(monkeypatch):
    def run(*argv, body=b"<h1>doc</h1>"):
        monkeypatch.setattr(cli, "_request", lambda *_args, **_kwargs: (200, body, "text/html"))
        monkeypatch.setattr(sys, "argv", ["docs-hub", *argv])
        return cli.main()

    return run


@pytest.mark.parametrize("target, error_number", [
    ("missing/got.html", errno.ENOENT),
    # Windows refuses to open a directory for writing with EACCES, not EISDIR.
    (".", errno.EACCES if sys.platform == "win32" else errno.EISDIR),
])
def test_get_reports_an_unwritable_output_path(
        tmp_path, run_cli, capsys, target, error_number):
    out = tmp_path / target
    assert run_cli("get", "a/b", "-o", str(out)) == 1
    assert capsys.readouterr() == (
        "", f"ERROR: cannot write {out}: {os.strerror(error_number)}\n")


def test_get_reports_permission_denied_for_the_output_path(tmp_path, monkeypatch, run_cli, capsys):
    out = tmp_path / "denied.html"

    def denied_open(*_args, **_kwargs):
        raise PermissionError(errno.EACCES, os.strerror(errno.EACCES), str(out))

    # chmod cannot deny writes to root, so inject the OS failure at open.
    monkeypatch.setattr(cli, "open", denied_open, raising=False)
    assert run_cli("get", "a/b", "-o", str(out)) == 1
    assert capsys.readouterr() == (
        "", f"ERROR: cannot write {out}: {os.strerror(errno.EACCES)}\n")
    assert not out.exists()


def _assert_invalid(run_cli, capsys, argv, body, preview=None):
    assert run_cli(*argv, body=body) == 1
    line = f"ERROR: HTTP 200: invalid response: {preview or body.decode()}\n"
    assert capsys.readouterr() == ("", line)


@pytest.mark.parametrize("argv", [("list",), ("versions", "a/b"), ("tags",)])
@pytest.mark.parametrize("body, preview", [
    (b"<html>Bad gateway</html>", "<html>Bad gateway</html>"),
    (b"{}", "{}"),
    (b"[]", "[]"),
    (b"null", "null"),
    (b"x" * 199 + "é".encode() + b"hidden", "x" * 199 + "�"),
    (b"<html>\r\nbad\nreply</html>", r"<html>\r\nbad\nreply</html>"),
    (b"\x1b[2J\x1b[Hforged message\x00\t\x7f\xc2\x85",
     r"\x1b[2J\x1b[Hforged message\x00\t\x7f\x85"),
    ("bad\u202ereply\u200b".encode(), r"bad\u202ereply\u200b"),
    (b"x" * 199 + b"\x1bhidden", "x" * 199 + r"\x1b"),
])
def test_read_commands_report_malformed_replies(run_cli, capsys, argv, body, preview):
    _assert_invalid(run_cli, capsys, argv, body, preview)


_READ_COMMANDS = [
    (("list",), "docs", {"slug": "a/b", "latest_version": 2,
                         "posted_by": "writer", "tags": [], "title": "Doc"}),
    (("versions", "a/b"), "versions", {"version": 2, "created_at": "2026-10-23",
                                       "posted_by": "writer", "byte_size": 12}),
    (("tags",), "tags", {"tag": "audit", "count": 3}),
]


@pytest.mark.parametrize("argv, key, _valid_row", _READ_COMMANDS)
@pytest.mark.parametrize("rows", [None, {}, "", "bad", 7, False, [{}], [None], [[]], ["bad"]])
def test_read_commands_reject_invalid_containers_and_rows(
        run_cli, capsys, argv, key, _valid_row, rows):
    body = json.dumps({key: rows}).encode()
    _assert_invalid(run_cli, capsys, argv, body)


@pytest.mark.parametrize("argv, key, valid_row", _READ_COMMANDS)
@pytest.mark.parametrize("invalid_row", [{}, None, [], "bad"])
def test_read_commands_validate_all_rows_before_printing(
        run_cli, capsys, argv, key, valid_row, invalid_row):
    body = json.dumps({key: [valid_row, invalid_row]}).encode()
    _assert_invalid(run_cli, capsys, argv, body)


@pytest.mark.parametrize("argv, key, _valid_row", _READ_COMMANDS)
def test_read_commands_accept_empty_lists(run_cli, capsys, argv, key, _valid_row):
    assert run_cli(*argv, body=json.dumps({key: []}).encode()) == 0
    assert capsys.readouterr() == ("", "")


@pytest.mark.parametrize("argv, status, line", [
    (("get", "no/such-doc"), 404, "ERROR: HTTP 404: document no/such-doc not found "
                                  "(try 'docs-hub list' for available documents)\n"),
    (("get", "a/b", "--version", "9"), 404, "ERROR: HTTP 404: version 9 of document a/b not "
     "found (try 'docs-hub versions a/b' for its versions)\n"),
    (("versions", "a/b"), 401, "ERROR: HTTP 401: refused while fetching document a/b "
                               "(check DOCS_HUB_API_KEY)\n"),
    (("list",), 403, "ERROR: HTTP 403: refused while fetching document list "
                     "(check DOCS_HUB_API_KEY)\n"),
    (("tags",), 500, "ERROR: HTTP 500\n"),
])
def test_read_commands_name_the_document_on_http_error(monkeypatch, capsys, argv, status, line):
    monkeypatch.setattr(cli, "_request", lambda *_args, **_kwargs: (status, b"", "text/html"))
    monkeypatch.setattr(sys, "argv", ["docs-hub", *argv])
    assert cli.main() == 1
    assert capsys.readouterr() == ("", line)


@pytest.mark.parametrize("argv, key, valid_row", _READ_COMMANDS)
def test_read_commands_reject_unformattable_rows(run_cli, capsys, argv, key, valid_row):
    field = {"docs": "slug", "versions": "version", "tags": "count"}[key]
    body = json.dumps({key: [{**valid_row, field: []}]}).encode()
    _assert_invalid(run_cli, capsys, argv, body)


def test_list_validates_filtered_rows_before_printing(run_cli, capsys):
    body = b'{"docs": [{"tags": ["hidden"]}]}'
    _assert_invalid(run_cli, capsys, ("list", "--untagged"), body)


@pytest.mark.parametrize("argv, parts", [
    (("get", "--help"), ("heading", "#–######", "**bold**")),
    (("--help",), ("list the documents", "print or save a document")),
    (("--version",), (f"docs-hub {__version__}",)),
])
def test_help_and_version_say_what_is_there(run_cli, capsys, argv, parts):
    with pytest.raises(SystemExit) as exc:
        run_cli(*argv)
    assert exc.value.code == 0
    text = " ".join(capsys.readouterr().out.split())
    assert all(part in text for part in parts), text


def test_a_hub_address_without_a_scheme_is_an_error_line(monkeypatch, capsys):
    monkeypatch.setattr(cli, "_DEFAULT_URL", "docs.example.com")
    monkeypatch.setattr(sys, "argv", ["docs-hub", "list"])
    with pytest.raises(SystemExit) as stopped:
        cli.main()
    assert stopped.value.code == 2
    assert capsys.readouterr() == ("", "ERROR: DOCS_HUB_URL must start with https:// or http://, "
                                       "got docs.example.com\n")
