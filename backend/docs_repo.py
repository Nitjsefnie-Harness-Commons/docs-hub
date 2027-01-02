"""Document and version operations on the docs DB and blob store."""
from __future__ import annotations

import logging
import os
import re
import stat
from typing import LiteralString

import psycopg

from backend import db, storage
from backend.settings import required

_log = logging.getLogger(__name__)

# `markdown` is rendered at serve time (backend/render.py); both are stored verbatim.
FORMATS = ("html", "markdown")

# Both name a version of the slug before them.
_VERSION_SLUG = re.compile(r".+/(v[0-9]{1,10}|versions)")

# NULL expires_at means permanent. Every query that returns or mutates a doc
# applies this, so an expired doc is gone before the reaper runs.
_LIVE: LiteralString = "(d.expires_at IS NULL OR d.expires_at > now())"
# The exact complement of _LIVE, so reader and deleter share one boundary.
_EXPIRED: LiteralString = "(d.expires_at IS NOT NULL AND d.expires_at <= now())"


def _slug_lock(c, slug: str) -> None:
    # Every writer of a slug's blob directory takes this, so a publish never
    # interleaves with a purge or delete unlinking that slug's files. Held to commit.
    c.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (slug,))


def _cleanup_failed_version(slug: str, version: int, ext: str, cause: BaseException) -> None:
    root = os.path.realpath(required("STORE_ROOT"))
    path = os.path.normpath(os.path.join(root, slug, f"v{version}.{ext}"))
    if not path.startswith(root + os.sep):
        raise ValueError(f"path escapes store: {path!r}") from cause
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return
    if not stat.S_ISREG(st.st_mode):
        _log.error("nonregular leftover for slug %r at %r (file kind %r) "
                   "left in place during publish cleanup",
                   slug.replace("\r", "").replace("\n", ""),
                   path.replace("\r", "").replace("\n", ""),
                   stat.S_IFMT(st.st_mode))
        return
    try:
        path = os.path.realpath(path)
        if not path.startswith(root + os.sep):
            raise ValueError(f"path escapes store: {path!r}") from cause
        os.unlink(path)
    except FileNotFoundError:
        pass
    except OSError as e:
        _log.error("failed to remove uncommitted version file %r: %r",
                   path.replace("\r", "").replace("\n", ""),
                   str(e).replace("\r", "").replace("\n", ""))


def _holds(path: str, html: bytes) -> bool:
    # Reads the file, so a publish replaces a missing or damaged one.
    try:
        return storage.read_blob(path) == html
    except (OSError, ValueError):
        return False


def publish(slug: str, title: str, tags: list[str] | None, project: str | None,
            posted_by: str, html: bytes,
            ttl_seconds: int | None = None, fmt: str = "html") -> dict:
    # `html` holds the raw bytes in whichever format `fmt` names; the name is
    # kept so callers and stored dict keys stay put. Each publish restates the
    # expiry (not sticky). An expired slug is purged first and restarts at v1;
    # if its old files cannot be removed, OSError fails the request and the
    # expired row stays for retry. Tags or a project of None keep what the
    # document has; [] and "" clear them.
    if not storage.is_valid_slug(slug):
        raise ValueError(f"invalid slug: {slug!r}")
    if _VERSION_SLUG.fullmatch(slug):
        raise ValueError(f"invalid slug: {slug!r} is the address of a version; "
                         "end it with something other than v<number> or versions")
    if fmt not in FORMATS:
        raise ValueError(f"invalid format: {fmt!r}")
    with db.docs_conn() as c:
        # Otherwise a concurrent purge_expired or delete_docs could unlink the
        # file between this publish writing it and committing its row.
        _slug_lock(c, slug)
        stale = c.execute(
            f"DELETE FROM docs d WHERE d.slug=%s AND {_EXPIRED} RETURNING id",
            (slug,)).fetchone()
        if stale is not None:
            try:
                storage.delete_doc(slug)
            except OSError as e:
                blob_dir = os.path.join(required("STORE_ROOT"), slug)
                _log.error("failed to remove stored files for %r at %r: %r",
                           slug.replace("\r", "").replace("\n", ""),
                           blob_dir.replace("\r", "").replace("\n", ""),
                           str(e).replace("\r", "").replace("\n", ""))
                raise
        row = c.execute(
            "SELECT d.id, d.latest_version, d.tags, d.project, v.file_path, v.sha256 FROM docs d "
            "LEFT JOIN doc_versions v ON v.doc_id=d.id AND v.version=d.latest_version "
            "AND v.byte_size=%s AND v.format=%s WHERE d.slug=%s",
            (len(html), fmt, slug)).fetchone()
        path = digest = None
        if row is None:
            inserted = c.execute(
                "INSERT INTO docs (slug, title, tags, project, latest_version) "
                "VALUES (%s,%s,%s,%s,0) RETURNING id",
                (slug, title, tags or [], project or None),
            ).fetchone()
            if inserted is None:
                raise RuntimeError("INSERT ... RETURNING id yielded no row")
            doc_id = inserted[0]
            version = 1
        else:
            doc_id, latest, old_tags, old_project, path, digest = row
            version = latest + 1
            tags = old_tags if tags is None else tags
            project = old_project if project is None else project
        ext = "md" if fmt == "markdown" else "html"
        # The file leads the row; unlink before commit, whose failure may leave a durable row.
        try:
            if path is None or not _holds(path, html):
                path, _, digest = storage.store_blob(slug, version, html, ext=ext)
            c.execute(
                "INSERT INTO doc_versions "
                "(doc_id, version, posted_by, file_path, byte_size, sha256, format) "
                "VALUES (%s,%s,%s,%s,%s,%s,%s)",
                (doc_id, version, posted_by, path, len(html), digest, fmt),
            )
            updated = c.execute(
                "UPDATE docs SET latest_version=%s, title=%s, tags=%s, project=%s, "
                "updated_at=now(), expires_at=now() + make_interval(secs => %s) "
                "WHERE id=%s RETURNING expires_at",
                (version, title, tags or [], project or None, ttl_seconds, doc_id),
            ).fetchone()
            if updated is None:
                raise RuntimeError(
                    "UPDATE ... RETURNING expires_at yielded no row")
        except BaseException as exc:
            _cleanup_failed_version(slug, version, ext, exc)
            raise
        c.commit()
    return {"slug": slug, "version": version, "doc_id": doc_id,
            "expires_at": updated[0], "format": fmt}


def _version_row(slug: str, version: int) -> dict | None:
    with db.docs_conn() as c:
        row = c.execute(
            "SELECT v.version, v.posted_by, v.created_at, v.file_path, "
            "v.byte_size, v.sha256, d.title, v.format, d.id "
            "FROM doc_versions v JOIN docs d ON d.id=v.doc_id "
            f"WHERE d.slug=%s AND v.version=%s AND {_LIVE}",
            (slug, version),
        ).fetchone()
    if row is None:
        return None
    return {
        "version": row[0], "posted_by": row[1], "created_at": row[2],
        "file_path": row[3], "byte_size": row[4], "sha256": row[5],
        "title": row[6], "format": row[7], "doc_id": row[8],
    }


def get_version(slug: str, version: int) -> dict | None:
    # The "html" key holds the stored blob whatever "format" says; renaming it
    # would ripple through views, api and the CLI.
    meta = _version_row(slug, version)
    if meta is None:
        return None
    root = os.path.realpath(required("STORE_ROOT"))
    path = os.path.realpath(meta["file_path"])
    if not path.startswith(root + os.sep):
        raise ValueError(f"path escapes store: {path!r}")
    try:
        meta["html"] = storage.read_blob(path)
    except FileNotFoundError:
        # A delete holds the row until it commits.
        with db.docs_conn() as c:
            row = c.execute("SELECT 1 FROM docs WHERE id=%s FOR KEY SHARE SKIP LOCKED",
                            (meta["doc_id"],)).fetchone()
        if row is None:
            return None
        raise
    return meta


def get_latest(slug: str) -> dict | None:
    with db.docs_conn() as c:
        row = c.execute(
            f"SELECT latest_version FROM docs d WHERE d.slug=%s AND {_LIVE}",
            (slug,)).fetchone()
    if row is None:
        return None
    return get_version(slug, row[0])


def record_visit(slug: str, doc_id: int, version: int) -> None:
    # Keyed on the id that was read, so a republished slug never inherits it.
    try:
        with db.docs_conn() as c:
            c.execute("INSERT INTO doc_visits (doc_id, version) VALUES (%s,%s)",
                      (doc_id, version))
            c.commit()
    except psycopg.Error as e:
        _log.error("failed to record a visit of %r version %r: %r",
                   slug.replace("\r", "").replace("\n", ""), version,
                   str(e).replace("\r", "").replace("\n", ""))


def is_public(slug: str) -> bool:
    with db.docs_conn() as c:
        row = c.execute(
            f"SELECT public FROM docs d WHERE d.slug=%s AND {_LIVE}",
            (slug,)).fetchone()
    return bool(row and row[0])


def set_public(slug: str, public: bool) -> bool:
    # The flag lives on the docs row, so re-publishing never touches it.
    with db.docs_conn() as c:
        row = c.execute(
            f"UPDATE docs d SET public=%s WHERE d.slug=%s AND {_LIVE} "
            "RETURNING id", (public, slug)).fetchone()
        c.commit()
    return row is not None


def list_docs(project: str | None = None, agent: str | None = None) -> list[dict]:
    # `agent` filters by the poster of the latest version.
    sql = (
        "SELECT d.slug, d.title, d.tags, d.project, d.updated_at, "
        "d.latest_version, v.posted_by, v.byte_size, d.public, d.expires_at, "
        "v.format, w.visits, w.last_visited_at "
        "FROM docs d JOIN doc_versions v "
        "ON v.doc_id=d.id AND v.version=d.latest_version "
        "CROSS JOIN LATERAL (SELECT count(*) AS visits, "
        "max(visited_at) AS last_visited_at "
        "FROM doc_visits WHERE doc_id=d.id) w"
    )
    clauses: list[LiteralString] = [_LIVE]
    params: list = []
    if project is not None:
        clauses.append("d.project=%s")
        params.append(project)
    if agent is not None:
        clauses.append("v.posted_by=%s")
        params.append(agent)
    sql += " WHERE " + " AND ".join(clauses)
    sql += " ORDER BY d.updated_at DESC"
    with db.docs_conn() as c:
        rows = c.execute(sql, params).fetchall()
    return [
        {"slug": r[0], "title": r[1], "tags": r[2], "project": r[3],
         "updated_at": r[4], "latest_version": r[5], "posted_by": r[6],
         "byte_size": r[7], "public": r[8], "expires_at": r[9],
         "format": r[10], "visits": r[11], "last_visited_at": r[12]}
        for r in rows
    ]


def find_docs(filters: dict) -> list[dict]:
    sql = (
        "SELECT d.slug, d.title, d.latest_version, d.updated_at "
        "FROM docs d JOIN doc_versions v "
        "ON v.doc_id=d.id AND v.version=d.latest_version"
    )
    clauses: list[LiteralString] = [_LIVE]
    params: list = []
    if filters.get("slug"):
        clauses.append("d.slug=%s")
        params.append(filters["slug"])
    if filters.get("project"):
        clauses.append("d.project=%s")
        params.append(filters["project"])
    if filters.get("author"):
        clauses.append("v.posted_by=%s")
        params.append(filters["author"])
    if filters.get("tag"):
        clauses.append("%s = ANY(d.tags)")
        params.append(filters["tag"])
    if filters.get("q"):
        clauses.append("(d.title ILIKE %s OR d.slug ILIKE %s)")
        like = f"%{filters['q']}%"
        params += [like, like]
    if filters.get("updated_before"):
        clauses.append("d.updated_at < %s")
        params.append(filters["updated_before"])
    if filters.get("updated_after"):
        clauses.append("d.updated_at > %s")
        params.append(filters["updated_after"])
    sql += " WHERE " + " AND ".join(clauses)
    sql += " ORDER BY d.updated_at DESC"
    with db.docs_conn() as c:
        try:
            rows = c.execute(sql, params).fetchall()
        except (psycopg.errors.InvalidDatetimeFormat, psycopg.errors.DatetimeFieldOverflow,
                psycopg.errors.InvalidParameterValue) as e:
            raise ValueError("updated_before and updated_after take a date or time such as "
                             "2026-01-31 or 2026-01-31T12:00:00Z") from e
    return [{"slug": r[0], "title": r[1], "latest_version": r[2], "updated_at": r[3]}
            for r in rows]


def delete_docs(slugs: list[str]) -> tuple[int, list[str]]:
    # Returns (deleted, failed); a failed slug's row rolls back for retry.
    # The blobs go while the per-slug lock is held, or a concurrent publish
    # could write a file this call is about to remove. A crash between the
    # unlinks and the commit leaves a row whose blobs are gone: the slug reads
    # as broken until re-published or deleted again.
    deleted = 0
    failed: list[str] = []
    for slug in slugs:
        try:
            with db.docs_conn() as c:
                _slug_lock(c, slug)
                row = c.execute("DELETE FROM docs WHERE slug=%s RETURNING id",
                                (slug,)).fetchone()
                if row is not None:
                    storage.delete_doc(slug)
                c.commit()
            if row is not None:
                deleted += 1
        except OSError as e:
            blob_dir = os.path.join(required("STORE_ROOT"), slug)
            _log.error("failed to remove stored files for %r at %r: %r",
                       slug.replace("\r", "").replace("\n", ""),
                       blob_dir.replace("\r", "").replace("\n", ""),
                       str(e).replace("\r", "").replace("\n", ""))
            failed.append(slug)
    return deleted, failed


def purge_expired() -> int:
    # One transaction per slug under the publish lock, blobs removed while it
    # is held: a publish of the same slug either waits and finds no stale row,
    # or won and the re-checked _EXPIRED no longer matches. A crash before the
    # commit rolls the row back, but it is expired, so _LIVE hides it and the
    # next purge deletes it again. A failed slug's row stays for the next cycle.
    with db.docs_conn() as c:
        slugs = [r[0] for r in
                 c.execute(f"SELECT d.slug FROM docs d WHERE {_EXPIRED}"
                           ).fetchall()]
        c.commit()
    purged = 0
    for slug in slugs:
        try:
            with db.docs_conn() as c:
                _slug_lock(c, slug)
                row = c.execute(
                    f"DELETE FROM docs d WHERE d.slug=%s AND {_EXPIRED} "
                    "RETURNING id", (slug,)).fetchone()
                if row is not None:
                    storage.delete_doc(slug)
                c.commit()
            if row is not None:
                purged += 1
        except OSError as e:
            blob_dir = os.path.join(required("STORE_ROOT"), slug)
            _log.error("failed to remove stored files for %r at %r: %r",
                       slug.replace("\r", "").replace("\n", ""),
                       blob_dir.replace("\r", "").replace("\n", ""),
                       str(e).replace("\r", "").replace("\n", ""))
    return purged


def list_versions(slug: str, before: int | None = None,
                  limit: int | None = None) -> list[dict]:
    with db.docs_conn() as c:
        rows = c.execute(
            "SELECT v.version, v.posted_by, v.created_at, v.byte_size, "
            "v.sha256, v.format "
            "FROM doc_versions v JOIN docs d ON d.id=v.doc_id "
            f"WHERE d.slug=%s AND {_LIVE} AND v.version < COALESCE(%s, 2147483647) "
            "ORDER BY v.version DESC LIMIT %s", (slug, before, limit),
        ).fetchall()
    return [
        {"version": r[0], "posted_by": r[1], "created_at": r[2],
         "byte_size": r[3], "sha256": r[4], "format": r[5]}
        for r in rows
    ]


def list_tags(project: str | None = None) -> list[dict]:
    sql = "SELECT unnest(d.tags) AS tag, COUNT(*) AS n FROM docs d"
    clauses: list[LiteralString] = [_LIVE]
    params: list = []
    if project is not None:
        clauses.append("d.project=%s")
        params.append(project)
    sql += " WHERE " + " AND ".join(clauses)
    sql += " GROUP BY tag ORDER BY n DESC, tag ASC"
    with db.docs_conn() as c:
        rows = c.execute(sql, params).fetchall()
    return [{"tag": r[0], "count": r[1]} for r in rows]
