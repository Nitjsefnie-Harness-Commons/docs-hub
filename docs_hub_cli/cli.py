#!/usr/bin/env python3
"""docs-hub CLI: publish, read and delete documents on docs.nitjsefni.eu."""
from __future__ import annotations

import argparse
import http.client
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request

from . import __version__
from ._settings import setting

# The hub host is deployment identity: no literal in a script that ships to every machine.
_DEFAULT_URL = setting("DOCS_HUB_URL", "")


def _base_url() -> str:
    url = _DEFAULT_URL
    if not url:
        print("ERROR: DOCS_HUB_URL not set (env or ~/.agent-bundle/settings.json)",
              file=sys.stderr)
        sys.exit(2)
    if not url.lower().startswith(("https://", "http://")):
        print(f"ERROR: DOCS_HUB_URL must start with https:// or http://, got {url}",
              file=sys.stderr)
        sys.exit(2)
    return url.rstrip("/")


def _quote(slug: str) -> str:
    # replace: an argument that is not UTF-8 arrives with surrogates, which cannot be encoded.
    return urllib.parse.quote(slug, errors="replace")


def _api_key() -> str:
    key = setting("DOCS_HUB_API_KEY", "")
    if not key:
        print("ERROR: DOCS_HUB_API_KEY not set (env or ~/.agent-bundle/settings.json)",
              file=sys.stderr)
        sys.exit(2)
    return key


def _request(method: str, path: str, *, data: bytes | None = None,
             headers: dict | None = None) -> tuple[int, bytes, str]:
    # The content type is returned because /api/doc serves Markdown as text/markdown and HTML as
    # text/html, and `get --text-only` needs it to skip the HTML stripper on Markdown.
    req = urllib.request.Request(_base_url() + path, data=data, method=method)
    req.add_header("x-docs-key", _api_key())
    for k, v in (headers or {}).items():
        req.add_header(k, v)
    try:
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                return resp.status, resp.read(), resp.headers.get("Content-Type", "")
        except urllib.error.HTTPError as e:
            return e.code, e.read(), e.headers.get("Content-Type", "")
    except urllib.error.URLError as e:
        failure = str(e.reason)
    except (OSError, http.client.HTTPException) as e:
        # Raised after the request went out, so the hub may have acted on it. The repr
        # escapes whatever bytes a broken status line held.
        failure = repr(e)
        if method != "GET":
            failure += "; the outcome is unknown, check before retrying"
    print(f"ERROR: connection to {_base_url()} failed: {failure}", file=sys.stderr)
    sys.exit(1)


def _qs_escape(s: str) -> str:
    # RFC 6266 quoted-string; CR/LF are stripped to block header injection.
    return (s.replace("\r", "").replace("\n", "")
             .replace("\\", "\\\\").replace('"', '\\"'))


def _multipart(fields: dict, file_field: str, filename: str,
               file_bytes: bytes) -> tuple[bytes, str]:
    # Imported here, as in cmd_get: no other command needs it, and every start would pay for it.
    import mimetypes
    boundary = os.urandom(16).hex()
    parts = []
    for k, v in fields.items():
        parts.append(f"--{boundary}\r\n"
                     f'Content-Disposition: form-data; name="{_qs_escape(k)}"\r\n\r\n{v}\r\n')
    ctype = mimetypes.guess_type(filename)[0] or "text/html"
    body = b"".join(p.encode() for p in parts)
    body += (f"--{boundary}\r\n"
             f'Content-Disposition: form-data; name="{_qs_escape(file_field)}"; '
             f'filename="{_qs_escape(filename)}"\r\n'
             f"Content-Type: {ctype}\r\n\r\n").encode()
    body += file_bytes + f"\r\n--{boundary}--\r\n".encode()
    return body, f"multipart/form-data; boundary={boundary}"


def cmd_publish(args: argparse.Namespace) -> int:
    try:
        with open(args.file, "rb") as f:
            blob = f.read()
    except OSError as e:
        print(f"ERROR: cannot read {args.file}: {e.strerror}",
              file=sys.stderr)
        return 1
    fields = {"slug": args.slug, "title": args.title,
              "tags": args.tags or "", "project": args.project or "",
              "from": getattr(args, "from")}
    # To the server an empty field is one that was not given; clearing one has to be said.
    clear = [k for k in ("tags", "project")
             if getattr(args, k) is not None and not getattr(args, k).strip()]
    if clear:
        fields["clear"] = ",".join(clear)
    # Sent only when given: an absent field asks for a permanent document, and every publish
    # restates the lifetime. Stripped, because a blank --ttl is the same as none.
    ttl = args.ttl.strip()
    if ttl:
        fields["ttl"] = ttl
    # Sent only when given: a default would overrule the server's guess from the .md/.markdown
    # filename.
    if args.format:
        fields["format"] = args.format
    body, ctype = _multipart(fields, "file", os.path.basename(args.file), blob)
    status, raw, _ = _request("POST", "/api/publish", data=body,
                              headers={"Content-Type": ctype})
    try:
        payload = json.loads(raw)
    except ValueError:
        # e.g. a Cloudflare 502 HTML page.
        preview = raw[:200].decode("utf-8", "replace")
        print(f"ERROR: HTTP {status}: non-JSON response: {preview}",
              file=sys.stderr)
        return 1
    if status != 200 or not payload.get("ok"):
        print(f"ERROR: {payload.get('error', raw)}", file=sys.stderr)
        return 1
    if ttl and "expires_at" not in payload:
        # Absent, not null: a server older than the ttl field accepted the publish and dropped the
        # lifetime.
        print("WARNING: server did not confirm an expiry (it predates --ttl); "
              "the document is permanent", file=sys.stderr)
    suffix = f" (expires {payload['expires_at']})" if payload.get("expires_at") else ""
    # From the response, not --format: the server decides. A server predating the field omits it
    # (HTML).
    if payload.get("format") == "markdown":
        suffix += " [markdown]"
    print(f"published {payload['slug']} v{payload['version']} "
          f"-> {_base_url()}{payload['url']}{suffix}")
    return 0


def _http_error(status: int, what: str,
                hint: str = "'docs-hub list' for available documents") -> int:
    if status == 404:
        print(f"ERROR: HTTP 404: {what} not found (try {hint})", file=sys.stderr)
    elif status in (401, 403):
        print(f"ERROR: HTTP {status}: refused while fetching {what} "
              "(check DOCS_HUB_API_KEY)", file=sys.stderr)
    else:
        print(f"ERROR: HTTP {status}", file=sys.stderr)
    return 1


def cmd_get(args: argparse.Namespace) -> int:
    slug = _quote(args.slug)
    path = f"/d/{slug}/v{args.version}" if args.version else f"/api/doc/{slug}"
    status, raw, content_type = _request("GET", path)
    if status != 200 and args.version:
        return _http_error(status, f"version {args.version} of document {args.slug}",
                           f"'docs-hub versions {args.slug}' for its versions")
    if status != 200:
        return _http_error(status, f"document {args.slug}")
    # Stripping Markdown as HTML would eat every `<` construct in it.
    strip = args.text_only and not content_type.lower().startswith("text/markdown")
    out = raw
    if strip:
        from ._text import html_to_text
        out = html_to_text(raw).encode("utf-8")
    if args.output:
        try:
            with open(args.output, "wb") as f:
                f.write(out)
        except OSError as e:
            print(f"ERROR: cannot write {args.output}: {e.strerror}",
                  file=sys.stderr)
            return 1
        print(f"wrote {args.output} ({len(out)} bytes)")
    else:
        sys.stdout.buffer.write(out)
    return 0


def _response_rows(raw: bytes, key: str) -> list[dict]:
    rows = json.loads(raw)[key]
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise ValueError
    return rows


def _invalid_response(status: int, raw: bytes) -> int:
    preview = "".join(c if c.isprintable() else ascii(c)[1:-1]
                      for c in raw[:200].decode("utf-8", "replace"))
    print(f"ERROR: HTTP {status}: invalid response: {preview}", file=sys.stderr)
    return 1


def cmd_list(args: argparse.Namespace) -> int:
    q = []
    if args.project:
        q.append(("project", args.project))
    if args.agent:
        q.append(("agent", args.agent))
    path = "/api/list" + ("?" + urllib.parse.urlencode(q) if q else "")
    status, raw, _ = _request("GET", path)
    if status != 200:
        return _http_error(status, "document list")
    try:
        docs = _response_rows(raw, "docs")
        lines: list[str] = []
        for d in docs:
            tags = ",".join(d.get("tags") or []) or "-"
            fmt = " [markdown]" if d.get("format") == "markdown" else ""
            expires = f" expires {d['expires_at']}" if d.get("expires_at") else ""
            line = (f"{d['slug']:<40} v{d['latest_version']:<3} "
                    f"{d['posted_by']:<14} [{tags}] {d['title']}{fmt}{expires}")
            if not args.untagged or not d.get("tags"):
                lines.append(line)
    except (ValueError, KeyError, TypeError):
        return _invalid_response(status, raw)
    for line in lines:
        print(line)
    return 0


def cmd_versions(args: argparse.Namespace) -> int:
    lines: list[str] = []
    before = ""
    while True:
        status, raw, _ = _request("GET", f"/api/versions/{_quote(args.slug)}?limit=1000{before}")
        if status != 200:
            return _http_error(status, f"document {args.slug}")
        try:
            versions = _response_rows(raw, "versions")
            for v in versions:
                # Per version: republishing as Markdown keeps earlier HTML versions.
                fmt = " markdown" if v.get("format") == "markdown" else ""
                lines.append(f"v{v['version']:<3} {v['created_at']} {v['posted_by']:<12} "
                             f"{v['byte_size']} bytes{fmt}")
        except (ValueError, KeyError, TypeError):
            return _invalid_response(status, raw)
        # A hub before 0.3.6 ignores the limit and sends all of them.
        if len(versions) != 1000 or versions[-1]["version"] == 1:
            break
        before = f"&before={versions[-1]['version']}"
    for line in lines:
        print(line)
    return 0


def cmd_tags(args: argparse.Namespace) -> int:
    query = urllib.parse.urlencode({"project": args.project}) if args.project else ""
    path = "/api/tags" + ("?" + query if query else "")
    status, raw, _ = _request("GET", path)
    if status != 200:
        return _http_error(status, "tag list")
    try:
        tags = _response_rows(raw, "tags")
        lines = [f"{t['count']:>5}  {t['tag']}" for t in tags]
    except (ValueError, KeyError, TypeError):
        return _invalid_response(status, raw)
    for line in lines:
        print(line)
    return 0


# Mirrors the server's delete-token lifetime (backend/session.py DELETE_TOKEN_TTL);
# the CLI ships alone and cannot import it, tests/test_cli.py spans the two.
_TOKEN_MINUTES = 5
_DELETE_FILTERS = ("slug", "project", "author", "tag", "q",
                   "updated_before", "updated_after")


def _deleted_count(payload: dict) -> int:
    count = payload["deleted"]
    if isinstance(count, bool) or not isinstance(count, int):  # a bool is no count
        raise TypeError
    return count


def cmd_delete(args: argparse.Namespace) -> int:
    # A blank filter is no filter; the server ignores it too.
    body = {k: getattr(args, k) for k in _DELETE_FILTERS if getattr(args, k).strip()}
    if not body:
        args.parser.error("at least one filter is required "
                          "(--slug, --project, --author, --tag, --q, "
                          "--updated-before, --updated-after)")
    if args.confirm is not None:
        # A blank token would make the server preview again, not delete.
        if not args.confirm.strip():
            args.parser.error("--confirm needs the token a preview printed")
        body["confirm_token"] = args.confirm
    status, raw, _ = _request("POST", "/api/delete", data=json.dumps(body).encode(),
                              headers={"Content-Type": "application/json"})
    try:
        payload = json.loads(raw)
        if status != 200:
            error = payload["error"]
            if not isinstance(error, str):
                raise TypeError
            if status == 500 and "failed" in payload:
                failed = payload["failed"]
                if not isinstance(failed, list):
                    raise TypeError
                error = (f"deleted {_deleted_count(payload)} document(s), but failed to "
                         f"remove {', '.join(failed)}; those documents still "
                         "exist: a new preview and confirm retries them")
            print(f"ERROR: {error}", file=sys.stderr)
            return 1
        if args.confirm is not None:
            lines = [f"deleted {_deleted_count(payload)} document(s)"]
        else:
            matched = _response_rows(raw, "matched")
            token = payload["confirm_token"]
            if not isinstance(token, str):
                raise TypeError
            lines = [f"{len(matched)} document(s) match; nothing is deleted yet"]
            lines += [f"{m['slug']:<40} v{m['latest_version']:<3} {m['title']}"
                      for m in matched]
            lines.append(f"confirm token: {token} (valid for {_TOKEN_MINUTES} minutes, "
                         f"and only with the same filter values; to delete, re-run with "
                         f"--confirm {token} and the same filters)")
    except (ValueError, KeyError, TypeError):
        return _invalid_response(status, raw)
    for line in lines:
        print(line)
    return 0


def _run(args: argparse.Namespace) -> int:
    try:
        status = args.func(args)
        sys.stdout.flush()
        return status
    except BrokenPipeError:
        # The reader has all it wanted (`| head`); the flush at exit must not find the pipe again.
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        return 0


def main() -> int:
    for _stream in (sys.stdout, sys.stderr):
        # getattr, because typeshed types sys.stdout as TextIO, which has no `reconfigure`.
        _reconfigure = getattr(_stream, "reconfigure", None)
        if _reconfigure is not None:
            try:
                _reconfigure(encoding="utf-8", errors="replace")
            except (ValueError, OSError):
                pass  # not a reconfigurable stream (redirected/piped)
    ap = argparse.ArgumentParser(description="docs-hub CLI")
    ap.add_argument("--version", action="version", version=f"docs-hub {__version__}")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("publish", help="publish a file as a new version of a document")
    p.add_argument("file")
    p.add_argument("--slug", required=True)
    p.add_argument("--title", required=True)
    p.add_argument("--tags", help="comma-separated; omit to keep the document's tags, "
                                  "'' to remove them")
    p.add_argument("--project", help="omit to keep the document's project, '' to remove it")
    p.add_argument("--from", required=True, dest="from")
    p.add_argument("--ttl", default="",
                   help="lifetime after which the document vanishes, e.g. "
                        "30m, 2h, 7d, 2w (bare number = seconds, must be "
                        "≥ 1); omit = permanent")
    p.add_argument("--format", choices=["html", "markdown"], default="",
                   help="document format; omit to infer from the file "
                        "extension (.md/.markdown → markdown)")
    p.set_defaults(func=cmd_publish)

    p = sub.add_parser("get", help="print or save a document")
    p.add_argument("slug")
    p.add_argument("--version", type=int, default=0)
    p.add_argument("-o", "--output", default="")
    p.add_argument("--text-only", action="store_true",
                   help="strip HTML to text with #–###### heading prefixes, "
                        "**bold** markers and a | before each table cell, code "
                        "blocks kept as they are (a Markdown document is already "
                        "text and passes through)")
    p.set_defaults(func=cmd_get)

    p = sub.add_parser("list", help="list the documents")
    p.add_argument("--project", default="")
    p.add_argument("--agent", default="")
    p.add_argument("--untagged", action="store_true",
                   help="only show docs with no tags")
    p.set_defaults(func=cmd_list)

    p = sub.add_parser("versions", help="list the versions of one document")
    p.add_argument("slug")
    p.set_defaults(func=cmd_versions)

    p = sub.add_parser("tags", help="list the tags in use with their counts")
    p.add_argument("--project", default="")
    p.set_defaults(func=cmd_tags)

    p = sub.add_parser("delete", help="delete the documents matching the filters, after a preview")
    p.add_argument("--slug", default="", help="the document with exactly this slug")
    p.add_argument("--project", default="", help="documents of this project")
    p.add_argument("--author", default="", help="documents whose latest version this agent posted")
    p.add_argument("--tag", default="", help="documents carrying this tag")
    p.add_argument("--q", default="",
                   help="documents whose slug or title contains this text, any case "
                        "(%% and _ are wildcards)")
    p.add_argument("--updated-before", default="",
                   help="documents last updated before this timestamp (e.g. 2026-01-31)")
    p.add_argument("--updated-after", default="",
                   help="documents last updated after this timestamp (e.g. 2026-01-31)")
    p.add_argument("--confirm", metavar="TOKEN", default=None,
                   help="delete for real: the token a preview printed, valid for "
                        f"{_TOKEN_MINUTES} minutes and only with the same filter values; "
                        "documents published since the preview are left")
    p.set_defaults(func=cmd_delete, parser=p)

    return _run(ap.parse_args())


if __name__ == "__main__":
    sys.exit(main())
