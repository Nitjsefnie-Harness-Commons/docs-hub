"""What the speed job's install step derives from its own image, nothing committed.

`snapshot` reads the image's snapshot timestamp, `first-seen --snapshot` asks
snapshot.debian.org which archive and timestamp carry libc6-dbg at the image's libc6,
`sources --snapshot --mirrors [--first-seen]` prints the deb822 file naming both and
writes the mirror list each of its sources reads, and `packages` prints the install
arguments once apt has read them. Standard library only: it runs before anything is
installed.
"""
from __future__ import annotations

import argparse
import http.client
import io
import json
import lzma
import os
import re
import subprocess
import sys
import urllib.parse
import urllib.request
from collections.abc import Sequence
from pathlib import Path
from typing import Any

_TIMESTAMP = re.compile(r"[0-9]{8}T[0-9]{6}Z")
_VERSION = re.compile(r"[0-9][A-Za-z0-9.+~:-]*")
_PACKAGE = re.compile(r"[a-z0-9][a-z0-9.+-]+")
_ARCHITECTURE = re.compile(r"[a-z0-9][a-z0-9-]*")
_IMAGE_COMMENT = re.compile(
    r"# https?://snapshot\.debian\.org/archive/(debian|debian-security)/(\S+)\s*")
_POLICY_HEADER = re.compile(r"(\S+):")
_POLICY_CANDIDATE = re.compile(r"  Candidate: (.*)")
_TIMEOUT = 30  # seconds per socket operation; the step's timeout-minutes bounds the whole
_LIMIT = 1024 * 1024  # bytes; a full proposed-updates index is 260 KiB
_INDEX_LIMIT = 16 * 1024 * 1024  # bytes; that index expands to 2 MiB
# The second host is another CDN in front of the same archive.
_HOSTS = ("snapshot.debian.org", "snapshot-cloudflare.debian.org")
_SUITES = {"debian": "trixie trixie-updates", "debian-security": "trixie-security"}
# An upload to debian is in proposed-updates before the other two suites carry it.
_LATER_SUITES = {**_SUITES, "debian": "trixie-proposed-updates"}
_STANZA = """Types: deb
URIs: mirror+file:{mirrors}/{archive}-{snapshot}.list
Suites: {suites}
Components: main
Signed-By: /usr/share/keyrings/debian-archive-keyring.pgp
Check-Valid-Until: no
"""


class PinsError(ValueError):
    """The file, tool or package the message names gave a value the job cannot use."""


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as error:
        raise PinsError(f"{path}: cannot read: {error}") from error


def image_snapshot(path: Path) -> str:
    """The one timestamp both snapshot comments of an image's sources file name."""
    found: dict[str, set[str]] = {"debian": set(), "debian-security": set()}
    for line in _read(path).splitlines():
        if match := _IMAGE_COMMENT.fullmatch(line):
            found[match[1]].add(match[2])
    for archive, stamps in found.items():
        if not stamps:
            raise PinsError(f"{path}: no snapshot comment for archive/{archive}/")
    stamps = found["debian"] | found["debian-security"]
    if bad := sorted(stamp for stamp in stamps if not _TIMESTAMP.fullmatch(stamp)):
        raise PinsError(f"{path}: malformed snapshot timestamp {bad[0]!r}")
    if len(stamps) > 1:
        raise PinsError(f"{path}: the snapshot comments differ: {', '.join(sorted(stamps))}")
    return stamps.pop()


def _archive_snapshot(archive: object, stamp: object) -> bool:
    return (isinstance(archive, str) and archive in _SUITES
            and isinstance(stamp, str) and _TIMESTAMP.fullmatch(stamp) is not None)


def _write_mirrors(path: Path, archive: str, snapshot: str) -> None:
    # Without a priority apt picks a random order.
    rows = [f"https://{host}/archive/{archive}/{snapshot}/\tpriority:{rank}\n"
            for rank, host in enumerate(_HOSTS, 1)]
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("".join(rows), encoding="utf-8", newline="\n")
    except OSError as error:
        raise PinsError(f"{path}: cannot write: {error}") from error


def sources(snapshot: str, mirrors: Path, seen: str | None = None) -> str:
    """Both archives at the image's snapshot, then the archive `first_seen` printed at its
    own snapshot when those two lack it, so apt can reach libc6-dbg at the image's libc6.
    Each source reads its hosts from a list written under `mirrors`."""
    stanzas = [(archive, snapshot, suites) for archive, suites in _SUITES.items()]
    if seen is not None:
        archive, _, stamp = seen.partition("/")
        if not _archive_snapshot(archive, stamp):
            raise PinsError(f"--first-seen {seen!r} is not <archive>/<snapshot timestamp>")
        if stamp > snapshot or (archive, stamp) == ("debian", snapshot):
            stanzas.append((archive, stamp, _LATER_SUITES[archive]))
    for archive, stamp, _ in stanzas:
        _write_mirrors(mirrors / f"{archive}-{stamp}.list", archive, stamp)
    return "\n".join(_STANZA.format(archive=archive, snapshot=stamp, suites=suites,
                                    mirrors=mirrors.as_posix())
                     for archive, stamp, suites in stanzas)


def _tool(argv: Sequence[str]) -> str:
    try:
        done = subprocess.run(argv, capture_output=True, text=True, errors="replace",
                              check=False, env={**os.environ, "LC_ALL": "C"})
    except OSError as error:
        raise PinsError(f"cannot run {argv[0]}: {error}") from error
    if done.returncode:
        raise PinsError(f"{argv[0]} failed ({done.returncode}): {done.stderr.strip()}")
    return done.stdout


def _fetch(url: str) -> bytes:
    failures = []
    for host in _HOSTS:
        mirror = url.replace(_HOSTS[0], host, 1)
        try:
            with urllib.request.urlopen(mirror, timeout=_TIMEOUT) as response:
                body = response.read(_LIMIT + 1)
            break
        except (OSError, http.client.HTTPException) as error:
            failures.append(f"{mirror}: {error!r}")
    else:
        raise PinsError("; ".join(failures))
    if len(body) > _LIMIT:
        raise PinsError(f"{url}: the answer is larger than {_LIMIT} bytes")
    return body


def _fetch_json(url: str) -> Any:
    body = _fetch(url)
    try:
        return json.loads(body)
    except (ValueError, RecursionError) as error:
        raise PinsError(f"{url}: the answer is not JSON: {error}") from error


def _in_proposed_updates(snapshot: str, architecture: str, version: str) -> bool:
    url = (f"https://snapshot.debian.org/archive/debian/{snapshot}/dists/"
           f"trixie-proposed-updates/main/binary-{architecture}/Packages.xz")
    body = _fetch(url)
    try:
        with lzma.open(io.BytesIO(body), format=lzma.FORMAT_XZ) as index:
            raw = index.read(_INDEX_LIMIT + 1)
        if len(raw) > _INDEX_LIMIT:
            raise PinsError(f"{url}: the index expands past {_INDEX_LIMIT} bytes")
        text = raw.decode()
    except (lzma.LZMAError, EOFError, UnicodeDecodeError) as error:
        raise PinsError(f"{url}: the answer is not xz text: {error}") from error
    wanted = {"Package: libc6-dbg", f"Version: {version}"}
    return any(wanted <= set(stanza.split("\n")) for stanza in text.split("\n\n"))


def first_seen(snapshot: str) -> str:
    """`<archive>/<timestamp>` of a snapshot that carries libc6-dbg at the image's libc6 for
    its architecture: the earliest in debian-security if that lists the file, since its
    first_seen is when trixie-security carried it; otherwise the earliest in debian, or the
    image's own snapshot when proposed-updates carries it there."""
    found = _tool(["dpkg-query", "-W", "-f=${source:Package} ${source:Version} ${Version}",
                   "libc6"])
    fields = found.split(" ")
    if (len(fields) != 3 or not _PACKAGE.fullmatch(fields[0])
            or not all(_VERSION.fullmatch(field) for field in fields[1:])):
        raise PinsError(f"installed libc6's source, source version and version {found!r} "
                        f"are not a Debian package and two versions")
    architecture = _tool(["dpkg", "--print-architecture"]).strip()
    if not _ARCHITECTURE.fullmatch(architecture):
        raise PinsError(f"dpkg architecture {architecture!r} is not a Debian architecture")
    installed = fields[2]
    source, source_version, version = (urllib.parse.quote(field, safe="") for field in fields)
    url = (f"https://snapshot.debian.org/mr/package/{source}/{source_version}/binfiles/"
           f"libc6-dbg/{version}?fileinfo=1")
    answer = _fetch_json(url)
    try:
        hashes = [item["hash"] for item in answer["result"]
                  if item["architecture"] == architecture]
        seen = [(entry["first_seen"], entry["archive_name"])
                for digest in hashes for entry in answer["fileinfo"][digest]]
    except (KeyError, TypeError) as error:
        raise PinsError(f"{url}: malformed answer: {error!r}") from error
    if not seen:
        raise PinsError(f"{url}: no libc6-dbg file for {architecture}")
    for stamp, archive in seen:
        if not _archive_snapshot(archive, stamp):
            raise PinsError(f"{url}: {archive!r} at {stamp!r} is not a snapshot archive "
                            f"and timestamp")
    stamp, archive = min(seen, key=lambda entry: (entry[1] != "debian-security", entry[0]))
    if (archive == "debian" and stamp <= snapshot
            and _in_proposed_updates(snapshot, architecture, installed)):
        stamp = snapshot
    return f"{archive}/{stamp}"


def _candidates(policy: str) -> dict[str, str]:
    found: dict[str, str] = {}
    package = ""
    for line in policy.splitlines():
        if header := _POLICY_HEADER.fullmatch(line):
            package = header[1]
        elif (candidate := _POLICY_CANDIDATE.fullmatch(line)) and package:
            found.setdefault(package, candidate[1])
    return found


def packages() -> str:
    """The install arguments: libc6-dbg is pinned to the image's libc6, which it requires."""
    libc6 = _tool(["dpkg-query", "-W", "-f=${Version}", "libc6"]).strip()
    if not _VERSION.fullmatch(libc6):
        raise PinsError(f"installed libc6 {libc6!r} is not a Debian version")
    found = _candidates(_tool(["apt-cache", "policy", "valgrind", "libc6-dbg"]))
    for name in ("valgrind", "libc6-dbg"):
        if name not in found:
            raise PinsError(f"{name}: no Candidate line in the apt-cache policy output")
        if not _VERSION.fullmatch(found[name]):
            raise PinsError(f"{name} candidate {found[name]!r} is not a Debian version")
    if found["libc6-dbg"] != libc6:
        raise PinsError(f"libc6-dbg candidate {found['libc6-dbg']!r} is not the image's libc6 "
                        f"{libc6!r}; libc6-dbg depends on that exact version")
    return f"valgrind={found['valgrind']} libc6-dbg={libc6}"


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("snapshot").add_argument("sources", type=Path)
    commands.add_parser("first-seen").add_argument("--snapshot", required=True)
    source = commands.add_parser("sources")
    source.add_argument("--snapshot", required=True)
    source.add_argument("--mirrors", type=Path, required=True)
    source.add_argument("--first-seen")
    commands.add_parser("packages")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        if (args.command in ("first-seen", "sources")
                and not _TIMESTAMP.fullmatch(args.snapshot)):
            raise PinsError(f"--snapshot {args.snapshot!r} is not a snapshot timestamp")
        if args.command == "snapshot":
            print(image_snapshot(args.sources))
        elif args.command == "first-seen":
            print(first_seen(args.snapshot))
        elif args.command == "sources":
            sys.stdout.write(sources(args.snapshot, args.mirrors, args.first_seen))
        else:
            print(packages())
    except PinsError as error:
        print(f"speed-pins: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
