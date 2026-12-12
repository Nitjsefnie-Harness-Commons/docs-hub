"""Document blob storage on local disk and slug validation."""
from __future__ import annotations

import errno
import hashlib
import os
import re
import stat

from backend.settings import required

_SEGMENT = r"[a-z0-9]([a-z0-9_-]*[a-z0-9])?"
_SLUG_RE = re.compile(rf"^{_SEGMENT}(/{_SEGMENT})*$")

# One extension per stored format; checked so a wrongly derived extension
# cannot name another path.
_EXTS = ("html", "md")
_VERSION_FILE_RE = re.compile(r"v[0-9]+\.(html|md)")


def is_valid_slug(slug: str) -> bool:
    return bool(slug) and len(slug) <= 200 and _SLUG_RE.fullmatch(slug) is not None


def _store_root() -> str:
    return required("STORE_ROOT")


def blob_path(slug: str, version: int, ext: str = "html") -> str:
    if not is_valid_slug(slug):
        raise ValueError(f"invalid slug: {slug!r}")
    if ext not in _EXTS:
        raise ValueError(f"invalid ext: {ext!r}")
    root = os.path.realpath(_store_root())
    path = os.path.realpath(os.path.join(_store_root(), slug, f"v{version}.{ext}"))
    # The separator keeps a sibling like "<root>-x" from matching.
    if not path.startswith(root + os.sep):
        raise ValueError(f"path escapes store: {slug!r}")
    return path


def store_blob(slug: str, version: int, html: bytes,
               ext: str = "html") -> tuple[str, int, str]:
    # Returns (path, byte_size, sha256_hex).
    root = os.path.realpath(_store_root())
    path = os.path.realpath(blob_path(slug, version, ext))
    if not path.startswith(root + os.sep):
        raise ValueError(f"path escapes store: {slug!r}")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(html)
    return path, len(html), hashlib.sha256(html).hexdigest()


def read_blob(path: str) -> bytes:
    root = os.path.realpath(_store_root())
    path = os.path.realpath(path)
    if not path.startswith(root + os.sep):
        raise ValueError(f"path escapes store: {path!r}")
    with open(path, "rb") as f:
        return f.read()


def delete_doc(slug: str) -> None:
    # Only the slug's own regular version files go; ENOTEMPTY on the final
    # rmdir keeps a directory that still holds children or other entries.
    if not is_valid_slug(slug):
        raise ValueError(f"invalid slug: {slug!r}")
    root = os.path.realpath(_store_root())
    path = os.path.realpath(os.path.join(_store_root(), slug))
    if not path.startswith(root + os.sep):
        raise OSError(errno.EPERM, "path escapes store", path)
    try:
        names = os.listdir(path)
    except FileNotFoundError:
        return
    for name in names:
        if _VERSION_FILE_RE.fullmatch(name):
            file_path = os.path.normpath(os.path.join(path, name))
            if not file_path.startswith(root + os.sep):
                raise OSError(errno.EPERM, "path escapes store", file_path)
            st = os.lstat(file_path)
            if stat.S_ISDIR(st.st_mode):
                continue
            if not stat.S_ISREG(st.st_mode):
                raise OSError(errno.EPERM, "not a regular file", file_path)
            file_path = os.path.realpath(file_path)
            if not file_path.startswith(root + os.sep):
                raise OSError(errno.EPERM, "path escapes store", file_path)
            os.unlink(file_path)
    try:
        os.rmdir(path)
    except OSError as exc:
        if exc.errno != errno.ENOTEMPTY:
            raise
