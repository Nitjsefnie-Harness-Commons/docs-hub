#!/usr/bin/env python3
"""Read and write the speed job's package pins, docker/speed/packages.json.

The speed job installs valgrind and libc6-dbg from a snapshot.debian.org
source fixed to the timestamp its image was built from. The file holds that
timestamp and both versions; the job's install step reads them through the
`sources` and `packages` subcommands. `snapshot` reads the timestamp out of
an image's own sources file, `sources --snapshot` names it before any version
is known and `write` records a new set, so a digest bump can move all three
together. Standard library only: it runs under the
image's python3 before anything is installed.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from collections.abc import Sequence
from pathlib import Path

_TIMESTAMP = re.compile(r"[0-9]{8}T[0-9]{6}Z")
_VERSION = re.compile(r"[0-9][A-Za-z0-9.+~:-]*")
_KEYS = ("snapshot", "valgrind", "libc6-dbg")
_IMAGE_COMMENT = re.compile(
    r"# https?://snapshot\.debian\.org/archive/(debian|debian-security)/(\S+)\s*")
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


def _check(path: Path, pins: dict[str, object]) -> dict[str, str]:
    if missing := [key for key in _KEYS if key not in pins]:
        raise PinsError(f"{path}: missing {', '.join(missing)}")
    if unknown := [key for key in pins if key not in _KEYS]:
        raise PinsError(f"{path}: unknown key {', '.join(unknown)}")
    for key in _KEYS:
        value = pins[key]
        shape = _TIMESTAMP if key == "snapshot" else _VERSION
        if not isinstance(value, str) or not shape.fullmatch(value):
            raise PinsError(f"{path}: {key} {value!r} is not "
                            + ("a snapshot timestamp like 20261123T000000Z"
                               if key == "snapshot" else "a Debian version"))
    return {key: str(pins[key]) for key in _KEYS}


def load(path: Path) -> dict[str, str]:
    try:
        pins = json.loads(_read(path))
    except json.JSONDecodeError as error:
        raise PinsError(f"{path}: not valid JSON: {error}") from error
    if not isinstance(pins, dict):
        raise PinsError(f"{path}: not a JSON object")
    return _check(path, pins)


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


def write(out: Path, snapshot: str, valgrind: str, libc6: str, libc6_dbg: str) -> None:
    if libc6_dbg != libc6:
        raise PinsError(f"{out}: libc6-dbg candidate {libc6_dbg!r} is not the image's "
                        f"libc6 {libc6!r}; libc6-dbg depends on that exact version")
    pins = _check(out, {"snapshot": snapshot, "valgrind": valgrind, "libc6-dbg": libc6})
    try:
        out.write_text(json.dumps(pins, indent=2) + "\n", encoding="utf-8")
    except OSError as error:
        raise PinsError(f"{out}: cannot write: {error}") from error


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("snapshot").add_argument("sources", type=Path)
    sources = commands.add_parser("sources").add_mutually_exclusive_group(required=True)
    sources.add_argument("--pins", type=Path)
    sources.add_argument("--snapshot")
    commands.add_parser("packages").add_argument("--pins", type=Path, required=True)
    command = commands.add_parser("write")
    for option in ("snapshot", "valgrind", "libc6", "libc6-dbg-candidate"):
        command.add_argument(f"--{option}", required=True)
    command.add_argument("--out", type=Path, required=True)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        if args.command == "snapshot":
            print(image_snapshot(args.sources))
        elif args.command == "sources":
            snapshot = load(args.pins)["snapshot"] if args.pins else args.snapshot
            if not _TIMESTAMP.fullmatch(snapshot):
                raise PinsError(f"--snapshot {snapshot!r} is not a snapshot timestamp")
            sys.stdout.write(_SOURCES.format(snapshot=snapshot))
        elif args.command == "packages":
            pins = load(args.pins)
            print(f"valgrind={pins['valgrind']}\nlibc6-dbg={pins['libc6-dbg']}")
        else:
            write(args.out, args.snapshot, args.valgrind, args.libc6,
                  args.libc6_dbg_candidate)
    except PinsError as error:
        print(f"speed-pins: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
