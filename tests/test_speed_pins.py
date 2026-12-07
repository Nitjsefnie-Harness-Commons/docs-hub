"""Tests for what the speed job derives from its own image (scripts/ci/speed_pins.py)."""
# pylint: disable=protected-access  # Shares the speed gate suite's loader and repo root.
from __future__ import annotations

import os
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from types import ModuleType

import pytest

import test_speed_gate as f

pytestmark = pytest.mark.portable

_SNAPSHOT = "20261123T000000Z"
# What the speed job's install step wrote from a heredoc before it derived its snapshot.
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


def test_sources_carry_the_given_snapshot_in_both_uris(run: Run) -> None:
    assert run("sources", "--snapshot", "20270102T030405Z") == (
        0, SOURCES.format(ts="20270102T030405Z"), "")
    assert run("sources", "--snapshot", _SNAPSHOT) == (0, _HEREDOC, "")


@pytest.mark.parametrize("stamp", ["20270102", "20270102T030405Z\n", "", "latest"])
def test_a_snapshot_that_is_no_timestamp_is_refused(run: Run, stamp: str) -> None:
    code, out, err = run("sources", "--snapshot", stamp)
    assert (code, out) == (1, "")
    assert "--snapshot" in err and "timestamp" in err


def test_sources_need_a_snapshot(run: Run) -> None:
    with pytest.raises(SystemExit) as refused:
        run("sources")
    assert refused.value.code == 2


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


# Stand-ins for the two tools `packages` runs. Each refuses any argv it was not written
# for, and apt-cache refuses a locale other than C, whose output the helper could not read.
_DPKG_QUERY = r"""#!/bin/sh
case "$*" in
  '-W -f=${Version} libc6'|'-W -f ${Version} libc6'|'-W --showformat=${Version} libc6') ;;
  *) echo "stub dpkg-query: unmodelled: $*" >&2; exit 99 ;;
esac
printf '%s' "$STUB_LIBC6"
exit "${STUB_DPKG_EXIT:-0}"
"""
_APT_CACHE = r"""#!/bin/sh
case "$*" in
  'policy valgrind libc6-dbg'|'policy libc6-dbg valgrind') ;;
  *) echo "stub apt-cache: unmodelled: $*" >&2; exit 99 ;;
esac
[ "${LC_ALL:-}" = C ] || { echo "stub apt-cache: LC_ALL is '${LC_ALL:-}', not C" >&2; exit 98; }
printf '%s' "$STUB_POLICY"
exit "${STUB_APT_EXIT:-0}"
"""
TODAY = {"libc6": "2.41-12+deb13u5", "valgrind": "1:3.24.0-3", "libc6-dbg": "2.41-12+deb13u5"}


def apt_stubs(bin_dir: Path) -> None:
    bin_dir.mkdir(parents=True, exist_ok=True)
    for name, body in (("dpkg-query", _DPKG_QUERY), ("apt-cache", _APT_CACHE)):
        (bin_dir / name).write_text(body, encoding="utf-8", newline="\n")
        (bin_dir / name).chmod(0o755)


def stub_env(libc6: str = TODAY["libc6"], valgrind: str | None = TODAY["valgrind"],
             libc6_dbg: str | None = TODAY["libc6-dbg"], *, reverse: bool = False,
             dpkg_exit: int = 0, apt_exit: int = 0) -> dict[str, str]:
    """What the two stand-ins print, as `apt-cache policy` words it: a package whose
    candidate is None gets no block at all, as an uncached name does."""
    blocks = [f"{name}:\n  Installed: (none)\n  Candidate: {candidate}\n  Version table:\n"
              f" *** {candidate} 500\n        500 https://snapshot.debian.org/archive/debian/"
              f"{_SNAPSHOT} trixie/main amd64 Packages\n        100 /var/lib/dpkg/status\n"
              for name, candidate in (("valgrind", valgrind), ("libc6-dbg", libc6_dbg))
              if candidate is not None]
    return {"STUB_LIBC6": libc6, "STUB_POLICY": "".join(blocks[::-1] if reverse else blocks),
            "STUB_DPKG_EXIT": str(dpkg_exit), "STUB_APT_EXIT": str(apt_exit)}


@pytest.fixture(name="apt")
def _apt(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Callable[..., None]:
    if sys.platform == "win32":
        pytest.skip("the stand-ins are POSIX sh executables; `packages` runs only in the "
                    "Debian speed image")
    apt_stubs(tmp_path / "stub-bin")
    monkeypatch.setenv("PATH", str(tmp_path / "stub-bin"))
    monkeypatch.setenv("LC_ALL", "de_DE.UTF-8")

    def configure(**given: object) -> None:
        for key, value in stub_env(**given).items():  # type: ignore[arg-type]
            monkeypatch.setenv(key, value)
    return configure


@pytest.mark.parametrize("names, code", [
    (["valgrind", "libc6-dbg"], 0), (["libc6-dbg", "valgrind"], 0), (["valgrind"], 99),
    (["valgrind", "valgrind"], 99), (["valgrind", "libc6-dbg", "gdb"], 99)])
def test_the_apt_cache_stand_in_takes_the_two_packages_in_either_order_and_nothing_else(
        apt: Callable[..., None], names: list[str], code: int) -> None:
    # apt-cache policy takes its packages in any order; the stand-in models no argv order.
    apt()
    done = subprocess.run(["apt-cache", "policy", *names], capture_output=True, text=True,
                          check=False, env={**os.environ, "LC_ALL": "C"})
    assert done.returncode == code, done.stderr


def test_packages_resolve_todays_image_to_the_arguments_the_step_had(
        run: Run, apt: Callable[..., None]) -> None:
    apt()
    assert run("packages") == (0, "valgrind=1:3.24.0-3 libc6-dbg=2.41-12+deb13u5\n", "")


def test_packages_follow_a_different_image_and_read_each_candidate_under_its_own_header(
        run: Run, apt: Callable[..., None]) -> None:
    apt(libc6="2.42-1", valgrind="1:3.25.0-1", libc6_dbg="2.42-1", reverse=True)
    assert run("packages") == (0, "valgrind=1:3.25.0-1 libc6-dbg=2.42-1\n", "")


@pytest.mark.parametrize("given, complaint", [
    ({"dpkg_exit": 1}, "dpkg-query failed"),
    ({"libc6": ""}, "installed libc6 ''"),
    ({"libc6": "2.41 12"}, "installed libc6 '2.41 12'"),
    ({"apt_exit": 1}, "apt-cache failed"),
    ({"valgrind": None}, "valgrind: no Candidate line"),
    ({"libc6_dbg": None}, "libc6-dbg: no Candidate line"),
    ({"valgrind": "(none)"}, "valgrind candidate '(none)' is not a Debian version"),
    ({"valgrind": "1:3.24.0 3"}, "valgrind candidate '1:3.24.0 3' is not a Debian version"),
    ({"libc6_dbg": "(none)"}, "libc6-dbg candidate '(none)' is not a Debian version"),
    ({"libc6_dbg": "2.41-12+deb13u6"}, "'2.41-12+deb13u6' is not the image's libc6"),
])
def test_packages_refuse_what_they_could_not_pin(
        run: Run, apt: Callable[..., None], given: dict[str, object], complaint: str) -> None:
    apt(**given)
    code, out, err = run("packages")
    assert (code, out) == (1, "")
    assert err.startswith("speed-pins: ") and complaint in err, err


def test_a_candidate_that_differs_from_libc6_names_both(
        run: Run, apt: Callable[..., None]) -> None:
    apt(libc6="2.41-13", libc6_dbg="2.41-14")
    _, _, err = run("packages")
    assert "2.41-13" in err and "2.41-14" in err


@pytest.mark.parametrize("tool", ["dpkg-query", "apt-cache"])
def test_packages_refuse_a_missing_tool(
        run: Run, apt: Callable[..., None], tmp_path: Path, tool: str) -> None:
    apt()
    (tmp_path / "stub-bin" / tool).unlink()
    code, out, err = run("packages")
    assert (code, out) == (1, "")
    assert f"cannot run {tool}" in err, err
