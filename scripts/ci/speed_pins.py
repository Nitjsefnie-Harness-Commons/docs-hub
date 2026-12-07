"""What the speed job's install step derives from its own image, nothing committed.

`snapshot` reads the image's snapshot timestamp, `sources --snapshot` prints the
deb822 file naming it, and `packages` prints the install arguments once apt has
read that snapshot. Standard library only: it runs before anything is installed.
"""
from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path

_TIMESTAMP = re.compile(r"[0-9]{8}T[0-9]{6}Z")
_VERSION = re.compile(r"[0-9][A-Za-z0-9.+~:-]*")
_IMAGE_COMMENT = re.compile(
    r"# https?://snapshot\.debian\.org/archive/(debian|debian-security)/(\S+)\s*")
_POLICY_HEADER = re.compile(r"(\S+):")
_POLICY_CANDIDATE = re.compile(r"  Candidate: (.*)")
_SOURCES = """Types: deb
URIs: https://snapshot.debian.org/archive/debian/{snapshot}
Suites: trixie trixie-updates
Components: main
Signed-By: /usr/share/keyrings/debian-archive-keyring.pgp
Check-Valid-Until: no

Types: deb
URIs: https://snapshot.debian.org/archive/debian-security/{snapshot}
Suites: trixie-security
Components: main
Signed-By: /usr/share/keyrings/debian-archive-keyring.pgp
Check-Valid-Until: no
"""


class PinsError(ValueError):
    """The file the message names is unreadable or holds a value the job cannot use."""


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


def _tool(argv: Sequence[str]) -> str:
    try:
        done = subprocess.run(argv, capture_output=True, text=True, errors="replace",
                              check=False, env={**os.environ, "LC_ALL": "C"})
    except OSError as error:
        raise PinsError(f"cannot run {argv[0]}: {error}") from error
    if done.returncode:
        raise PinsError(f"{argv[0]} failed ({done.returncode}): {done.stderr.strip()}")
    return done.stdout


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
    commands.add_parser("sources").add_argument("--snapshot", required=True)
    commands.add_parser("packages")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        if args.command == "snapshot":
            print(image_snapshot(args.sources))
        elif args.command == "sources":
            if not _TIMESTAMP.fullmatch(args.snapshot):
                raise PinsError(f"--snapshot {args.snapshot!r} is not a snapshot timestamp")
            sys.stdout.write(_SOURCES.format(snapshot=args.snapshot))
        else:
            print(packages())
    except PinsError as error:
        print(f"speed-pins: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
