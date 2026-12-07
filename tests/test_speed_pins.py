"""Tests for the speed job's package pins (scripts/ci/speed_pins.py, docker/speed/packages.json)."""
# pylint: disable=protected-access  # Shares the speed gate suite's loader and repo root.
from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from types import ModuleType

import pytest

import test_speed_gate as f

pytestmark = pytest.mark.portable

_PINS = f._REPO / "docker/speed/packages.json"
_SNAPSHOT = "20261123T000000Z"
FILE = ('{\n  "snapshot": "20261123T000000Z",\n  "valgrind": "1:3.24.0-3",\n'
        '  "libc6-dbg": "2.41-12+deb13u5"\n}\n')
# What the speed job's install step wrote from a heredoc before the pins moved out.
SOURCES = """Types: deb
URIs: https://snapshot.debian.org/archive/debian/{ts}
Suites: trixie trixie-updates
Components: main
Signed-By: /usr/share/keyrings/debian-archive-keyring.pgp
Check-Valid-Until: no

Types: deb
URIs: https://snapshot.debian.org/archive/debian-security/{ts}
Suites: trixie-security
Components: main
Signed-By: /usr/share/keyrings/debian-archive-keyring.pgp
Check-Valid-Until: no
"""
_IMAGE_SOURCES = """Types: deb
# http://snapshot.debian.org/archive/debian/{debian}
URIs: mirror+file:///etc/apt/mirrors/debian.list
Suites: trixie trixie-updates
Components: main

Types: deb
# http://snapshot.debian.org/archive/debian-security/{security}
URIs: mirror+file:///etc/apt/mirrors/debian-security.list
Suites: trixie-security
Components: main
"""
_HEREDOC = """Types: deb
URIs: https://snapshot.debian.org/archive/debian/20261123T000000Z
Suites: trixie trixie-updates
Components: main
Signed-By: /usr/share/keyrings/debian-archive-keyring.pgp
Check-Valid-Until: no

Types: deb
URIs: https://snapshot.debian.org/archive/debian-security/20261123T000000Z
Suites: trixie-security
Components: main
Signed-By: /usr/share/keyrings/debian-archive-keyring.pgp
Check-Valid-Until: no
"""
Run = Callable[..., tuple[int, str, str]]


@pytest.fixture(name="speed_pins")
def _speed_pins() -> ModuleType:
    return f._load("ci_speed_pins", f._REPO / "scripts/ci/speed_pins.py")


@pytest.fixture(name="run")
def _run(speed_pins: ModuleType, capsys: pytest.CaptureFixture[str]) -> Run:
    def call(*argv: object) -> tuple[int, str, str]:
        code = speed_pins.main([str(word) for word in argv])
        captured = capsys.readouterr()
        return code, captured.out, captured.err
    return call


def _pins(tmp_path: Path, **override: object) -> Path:
    pins = {"snapshot": _SNAPSHOT, "valgrind": "1:3.24.0-3", "libc6-dbg": "2.41-12+deb13u5",
            **override}
    path = tmp_path / "packages.json"
    path.write_text(json.dumps({k: v for k, v in pins.items() if v is not None}),
                    encoding="utf-8")
    return path


def test_the_committed_pins_are_valid_in_the_documented_shape(run: Run) -> None:
    # Values move with every speed-image bump, so none is pinned here.
    text = _PINS.read_text(encoding="utf-8")
    pins = json.loads(text)
    assert list(pins) == ["snapshot", "valgrind", "libc6-dbg"]
    assert text == json.dumps(pins, indent=2) + "\n"
    assert run("packages", "--pins", _PINS) == (
        0, f"valgrind={pins['valgrind']}\nlibc6-dbg={pins['libc6-dbg']}\n", "")
    assert run("sources", "--pins", _PINS) == (0, SOURCES.format(ts=pins["snapshot"]), "")


def test_todays_pins_give_the_heredoc_and_arguments_the_step_had(
        run: Run, tmp_path: Path) -> None:
    pins = _pins(tmp_path)
    assert run("packages", "--pins", pins) == (
        0, "valgrind=1:3.24.0-3\nlibc6-dbg=2.41-12+deb13u5\n", "")
    assert run("sources", "--pins", pins) == (0, _HEREDOC, "")


def test_sources_carry_the_files_snapshot_in_both_uris(run: Run, tmp_path: Path) -> None:
    code, out, _ = run("sources", "--pins", _pins(tmp_path, snapshot="20270102T030405Z"))
    assert (code, out) == (0, SOURCES.format(ts="20270102T030405Z"))


def test_sources_for_a_bare_snapshot_are_the_pins_files_sources(run: Run) -> None:
    # The rebaseline workflow writes them before any version is known.
    assert run("sources", "--snapshot", "20270102T030405Z") == (
        0, SOURCES.format(ts="20270102T030405Z"), "")


@pytest.mark.parametrize("stamp", ["20270102", "20270102T030405Z\n", "", "latest"])
def test_a_bare_snapshot_that_is_no_timestamp_is_refused(run: Run, stamp: str) -> None:
    code, out, err = run("sources", "--snapshot", stamp)
    assert (code, out) == (1, "")
    assert "--snapshot" in err and "timestamp" in err


@pytest.mark.parametrize("argv", [[], ["--snapshot", _SNAPSHOT, "--pins", _PINS]])
def test_sources_take_exactly_one_of_a_pins_file_and_a_snapshot(
        run: Run, argv: list[object]) -> None:
    with pytest.raises(SystemExit) as refused:
        run("sources", *argv)
    assert refused.value.code == 2


@pytest.mark.parametrize("override, complaint", [
    ({"snapshot": "20261123"}, "snapshot"),
    ({"snapshot": "20261123T000000Z\n"}, "snapshot"),
    ({"snapshot": 20261123}, "snapshot"),
    ({"valgrind": ""}, "valgrind"),
    ({"valgrind": "(none)"}, "valgrind"),
    ({"valgrind": "1:3.24.0 3"}, "valgrind"),
    ({"valgrind": 3}, "valgrind"),
    ({"libc6-dbg": "(none)"}, "libc6-dbg"),
    ({"libc6-dbg": "2.41-12+deb13u5\n"}, "libc6-dbg"),
    ({"libc6-dbg": None}, "missing"),
    ({"valgrind": None}, "missing"),
    ({"snapshot": None}, "missing"),
    ({"extra": "1"}, "unknown"),
])
@pytest.mark.parametrize("subcommand", ["sources", "packages"])
def test_every_pins_reader_validates_the_whole_file(
        run: Run, tmp_path: Path, subcommand: str, override: dict[str, object],
        complaint: str) -> None:
    path = _pins(tmp_path, **override)
    code, out, err = run(subcommand, "--pins", path)
    assert (code, out) == (1, "")
    assert str(path) in err and complaint in err


@pytest.mark.parametrize("text, complaint", [
    ("{", "JSON"), ("[]", "object"), ("null", "object")])
def test_a_pins_file_that_is_not_a_json_object_is_refused(
        run: Run, tmp_path: Path, text: str, complaint: str) -> None:
    path = tmp_path / "packages.json"
    path.write_text(text, encoding="utf-8")
    code, out, err = run("packages", "--pins", path)
    assert (code, out) == (1, "")
    assert str(path) in err and complaint in err


def test_a_pins_file_that_is_not_utf8_is_refused(run: Run, tmp_path: Path) -> None:
    path = tmp_path / "packages.json"
    path.write_bytes(b'{"snapshot": "\xff"}')
    code, out, err = run("packages", "--pins", path)
    assert (code, out) == (1, "")
    assert str(path) in err and "cannot read" in err


def test_a_missing_pins_file_is_refused(run: Run, tmp_path: Path) -> None:
    path = tmp_path / "absent.json"
    code, out, err = run("sources", "--pins", path)
    assert (code, out) == (1, "")
    assert str(path) in err and "read" in err


def _image_sources(debian: str = _SNAPSHOT, security: str = _SNAPSHOT,
                   scheme: str = "http") -> str:
    text = _IMAGE_SOURCES.format(debian=debian, security=security)
    return text.replace("# http:", f"# {scheme}:")


@pytest.mark.parametrize("scheme", ["http", "https"])
def test_the_image_snapshot_is_read_from_its_two_comment_lines(
        run: Run, tmp_path: Path, scheme: str) -> None:
    path = tmp_path / "debian.sources"
    path.write_text(_image_sources(scheme=scheme), encoding="utf-8")
    assert run("snapshot", path) == (0, _SNAPSHOT + "\n", "")


@pytest.mark.parametrize("text, complaint", [
    (_image_sources().replace("# http://snapshot.debian.org/archive/debian/" + _SNAPSHOT, ""),
     "archive/debian/"),
    (_image_sources().replace("# http://snapshot.debian.org/archive/debian-security/"
                              + _SNAPSHOT, ""), "archive/debian-security/"),
    (_image_sources(security="20261122T000000Z"), "differ"),
    (_image_sources(debian="2026112T000000Z", security="2026112T000000Z"), "malformed"),
])
def test_an_image_without_one_consistent_snapshot_is_refused(
        run: Run, tmp_path: Path, text: str, complaint: str) -> None:
    path = tmp_path / "debian.sources"
    path.write_text(text, encoding="utf-8")
    code, out, err = run("snapshot", path)
    assert (code, out) == (1, "")
    assert str(path) in err and complaint in err


def test_an_unreadable_image_sources_file_is_refused(run: Run, tmp_path: Path) -> None:
    path = tmp_path / "absent"
    code, _, err = run("snapshot", path)
    assert code == 1 and str(path) in err and "read" in err


def _write(run: Run, out: Path, **given: str) -> tuple[int, str, str]:
    values = {"snapshot": _SNAPSHOT, "valgrind": "1:3.25.0-1", "libc6": "2.41-13",
              "libc6-dbg-candidate": "2.41-13", **given}
    return run("write", *(arg for key, value in values.items() for arg in (f"--{key}", value)),
               "--out", out)


def test_write_records_the_candidate_matching_libc6(run: Run, tmp_path: Path) -> None:
    out = tmp_path / "packages.json"
    assert _write(run, out) == (0, "", "")
    assert out.read_text(encoding="utf-8") == (
        '{\n  "snapshot": "20261123T000000Z",\n  "valgrind": "1:3.25.0-1",\n'
        '  "libc6-dbg": "2.41-13"\n}\n')
    assert run("packages", "--pins", out)[0] == 0


@pytest.mark.parametrize("given, complaint", [
    ({"libc6-dbg-candidate": "2.41-14"}, "2.41-14"),
    ({"snapshot": "latest"}, "snapshot"),
    ({"valgrind": "(none)"}, "valgrind"),
    ({"libc6": "(none)", "libc6-dbg-candidate": "(none)"}, "libc6"),
])
def test_write_refuses_what_it_could_not_pin(
        run: Run, tmp_path: Path, given: dict[str, str], complaint: str) -> None:
    out = tmp_path / "packages.json"
    code, stdout, err = _write(run, out, **given)
    assert (code, stdout) == (1, "")
    assert str(out) in err and complaint in err
    assert not out.exists()


def test_a_candidate_that_differs_from_libc6_names_both(run: Run, tmp_path: Path) -> None:
    _, _, err = _write(run, tmp_path / "packages.json", **{"libc6-dbg-candidate": "2.41-14"})
    assert "2.41-13" in err and "2.41-14" in err


def test_write_refuses_a_path_it_cannot_write(run: Run, tmp_path: Path) -> None:
    out = tmp_path / "no-such-directory" / "packages.json"
    code, stdout, err = _write(run, out)
    assert (code, stdout) == (1, "")
    assert str(out) in err and "cannot write" in err
