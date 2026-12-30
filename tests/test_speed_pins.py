"""Tests for what the speed job derives from its own image (scripts/ci/speed_pins.py)."""
# pylint: disable=protected-access  # Shares the speed gate suite's loader and repo root.
from __future__ import annotations

import email.message
import http.client
import io
import json
import lzma
import sys
import urllib.error
from collections.abc import Callable
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest

import test_speed_gate as f

pytestmark = pytest.mark.portable

_SNAPSHOT = "20261123T000000Z"
_STANZA = """Types: deb
URIs: mirror+file:MIRRORS/%s-{ts}.list
Suites: %s
Components: main
Signed-By: /usr/share/keyrings/debian-archive-keyring.pgp
Check-Valid-Until: no
"""
SOURCES = "\n".join([_STANZA % ("debian", "trixie trixie-updates"),
                     _STANZA % ("debian-security", "trixie-security")])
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
_HEREDOC = SOURCES.format(ts=_SNAPSHOT)
Run = Callable[..., tuple[int, str, str]]
Apt = Callable[..., None]
Asked = list[tuple[str, object]]
Mr = Callable[..., Asked]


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


def _sources(run: Run, mirrors: Path, *argv: object) -> tuple[int, str, str]:
    code, out, err = run("sources", "--mirrors", mirrors, *argv)
    return code, out.replace(mirrors.as_posix(), "MIRRORS"), err


def _refusal(result: tuple[int, str, str]) -> str:
    code, out, err = result
    assert (code, out) == (1, "") and err.startswith("speed-pins: "), err
    return err


def test_sources_carry_the_given_snapshot_in_both_uris(run: Run, tmp_path: Path) -> None:
    assert _sources(run, tmp_path, "--snapshot", "20270102T030405Z") == (
        0, SOURCES.format(ts="20270102T030405Z"), "")


def test_each_source_has_a_list_of_the_same_snapshot_on_two_hosts_in_a_fixed_order(
        run: Run, tmp_path: Path) -> None:
    assert _sources(run, tmp_path, "--snapshot", _SNAPSHOT, "--first-seen", SECURITY_U6)[0] == 0
    for archive, stamp in (("debian", _SNAPSHOT), ("debian-security", _SNAPSHOT),
                           SECURITY_U6.split("/")):
        path = tmp_path / f"{archive}-{stamp}.list"
        rows = [line.split("\t") for line in path.read_text(encoding="utf-8").splitlines()]
        assert [row[1] for row in rows] == ["priority:1", "priority:2"]
        hosts = [row[0].removesuffix(f"/archive/{archive}/{stamp}/") for row in rows]
        assert len(set(hosts)) == 2 and all(host.count("/") == 2 for host in hosts), hosts


@pytest.mark.parametrize("command", ["sources", "first-seen"])
@pytest.mark.parametrize("stamp", ["20270102", "20270102T030405Z\n", "", "latest"])
def test_a_snapshot_that_is_no_timestamp_is_refused(
        run: Run, tmp_path: Path, command: str, stamp: str) -> None:
    mirrors = ["--mirrors", tmp_path] if command == "sources" else []
    err = _refusal(run(command, "--snapshot", stamp, *mirrors))
    assert "--snapshot" in err and "timestamp" in err


@pytest.mark.parametrize("command", ["sources", "first-seen"])
def test_sources_and_first_seen_need_a_snapshot(run: Run, command: str) -> None:
    with pytest.raises(SystemExit) as refused:
        run(command)
    assert refused.value.code == 2


# Where libc6-dbg 2.41-12+deb13u6 first appeared, after an image snapshot of 20261123T000000Z.
SECURITY_U6 = "debian-security/20261208T173612Z"
SECURITY_STANZA = "\n" + (_STANZA % ("debian-security", "trixie-security")).format(
    ts="20261208T173612Z")
_DEBIAN_STANZA = "\n" + _STANZA % ("debian", "trixie-proposed-updates")


@pytest.mark.parametrize("seen", [
    f"debian-security/{_SNAPSHOT}", "debian-security/20261110T120000Z",
    "debian-security/20251231T235959Z", "debian/20261110T120000Z", "debian/20251231T235959Z"])
def test_a_libc6_dbg_the_image_snapshot_already_carries_leaves_the_sources_unchanged(
        run: Run, tmp_path: Path, seen: str) -> None:
    assert _sources(run, tmp_path, "--snapshot", _SNAPSHOT, "--first-seen", seen) == (
        0, _HEREDOC, "")


@pytest.mark.parametrize("seen, stanza", [
    (SECURITY_U6, SECURITY_STANZA),
    ("debian/20261214T144816Z", _DEBIAN_STANZA.format(ts="20261214T144816Z")),
    (f"debian/{_SNAPSHOT}", _DEBIAN_STANZA.format(ts=_SNAPSHOT))])
def test_a_libc6_dbg_the_two_sources_lack_adds_its_archive_at_the_snapshot_that_carries_it(
        run: Run, tmp_path: Path, seen: str, stanza: str) -> None:
    assert _sources(run, tmp_path, "--snapshot", _SNAPSHOT, "--first-seen", seen) == (
        0, _HEREDOC + stanza, "")


@pytest.mark.parametrize("seen", [
    "debian-ports/20261208T173612Z", "debian-security/latest", "debian-security",
    "20261208T173612Z", "", "debian-security/20261208T173612Z/", "/20261208T173612Z",
    "debian-security/20261208T173612Z\n"])
def test_a_first_seen_that_is_no_archive_snapshot_is_refused(
        run: Run, tmp_path: Path, seen: str) -> None:
    err = _refusal(_sources(run, tmp_path, "--snapshot", _SNAPSHOT, "--first-seen", seen))
    assert err.startswith("speed-pins: --first-seen ") and repr(seen) in err, err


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
    err = _refusal(run("snapshot", path))
    assert str(path) in err and complaint in err


def test_an_unreadable_sources_file_and_an_unwritable_list_are_refused(
        run: Run, tmp_path: Path) -> None:
    path = tmp_path / "absent"
    assert f"{path}: cannot read: " in _refusal(run("snapshot", path))
    path.touch()
    assert "cannot write: " in _refusal(run("sources", "--snapshot", _SNAPSHOT, "--mirrors", path))


# Each stand-in refuses any argv it was not written for; apt-cache refuses a locale other
# than C, whose output the helper could not read.
_DPKG_QUERY = r"""#!/bin/sh
case "$*" in
  '-W -f=${Version} libc6'|'-W -f ${Version} libc6'|'-W --showformat=${Version} libc6')
    printf '%s' "$STUB_LIBC6" ;;
  '-W -f=${source:Package} ${source:Version} ${Version} libc6')
    printf '%s' "$STUB_LIBC6_SOURCE" ;;
  *) echo "stub dpkg-query: unmodelled: $*" >&2; exit 99 ;;
esac
exit "${STUB_DPKG_EXIT:-0}"
"""
_DPKG = r"""#!/bin/sh
[ "$*" = --print-architecture ] || { echo "stub dpkg: unmodelled: $*" >&2; exit 99; }
printf '%s\n' "$STUB_ARCH"
exit "${STUB_ARCH_EXIT:-0}"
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
    for name, body in (("dpkg-query", _DPKG_QUERY), ("dpkg", _DPKG), ("apt-cache", _APT_CACHE)):
        (bin_dir / name).write_text(body, encoding="utf-8", newline="\n")
        (bin_dir / name).chmod(0o755)


def stub_env(libc6: str = TODAY["libc6"], valgrind: str | None = TODAY["valgrind"],
             libc6_dbg: str | None = TODAY["libc6-dbg"], *, reverse: bool = False,
             dpkg_exit: int = 0, apt_exit: int = 0, source: str | None = None,
             arch: str = "amd64", arch_exit: int = 0) -> dict[str, str]:
    # `source` is dpkg-query's "${source:Package} ${source:Version} ${Version}" for libc6.
    source = f"glibc {libc6} {libc6}" if source is None else source
    # A package whose candidate is None gets no block, as an uncached name does.
    blocks = [f"{name}:\n  Installed: (none)\n  Candidate: {candidate}\n  Version table:\n"
              f" *** {candidate} 500\n        500 https://snapshot.debian.org/archive/debian/"
              f"{_SNAPSHOT} trixie/main amd64 Packages\n        100 /var/lib/dpkg/status\n"
              for name, candidate in (("valgrind", valgrind), ("libc6-dbg", libc6_dbg))
              if candidate is not None]
    return {"STUB_LIBC6": libc6, "STUB_POLICY": "".join(blocks[::-1] if reverse else blocks),
            "STUB_DPKG_EXIT": str(dpkg_exit), "STUB_APT_EXIT": str(apt_exit),
            "STUB_LIBC6_SOURCE": source, "STUB_ARCH": arch, "STUB_ARCH_EXIT": str(arch_exit)}


@pytest.fixture(name="apt")
def _apt(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Apt:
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


def test_packages_resolve_todays_image_to_the_arguments_the_step_had(run: Run, apt: Apt) -> None:
    apt()
    assert run("packages") == (0, "valgrind=1:3.24.0-3 libc6-dbg=2.41-12+deb13u5\n", "")


def test_packages_follow_a_different_image_and_read_each_candidate_under_its_own_header(
        run: Run, apt: Apt) -> None:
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
    ({"libc6_dbg": "2.41-13"}, "'2.41-13' is not the image's libc6 '2.41-12+deb13u5'"),
])
def test_packages_refuse_what_they_could_not_pin(
        run: Run, apt: Apt, given: dict[str, object], complaint: str) -> None:
    apt(**given)
    assert complaint in _refusal(run("packages"))


_MR_U6 = ("https://snapshot.debian.org/mr/package/glibc/2.41-12%2Bdeb13u6/binfiles/libc6-dbg/"
          "2.41-12%2Bdeb13u6?fileinfo=1")
_U6 = "2.41-12+deb13u6"
_INDEX = ("https://snapshot.debian.org/archive/debian/20261123T000000Z/dists/"
          "trixie-proposed-updates/main/binary-amd64/Packages.xz")


def _mr_answer(**files: list[tuple[object, object]]) -> dict[str, object]:
    # The mr binfiles shape: one file per architecture, listed under each archive it is in.
    return {"package": "glibc", "binary": "libc6-dbg",
            "result": [{"architecture": arch, "hash": f"hash-{arch}"} for arch in files],
            "fileinfo": {f"hash-{arch}": [
                {"archive_name": archive, "first_seen": seen, "name": f"libc6-dbg_{arch}.deb",
                 "path": "/pool/main/g/glibc", "size": 1} for archive, seen in entries]
                for arch, entries in files.items()}}


_U6_ANSWER = _mr_answer(amd64=[("debian-security", "20261208T173612Z"),
                               ("debian", "20261214T144816Z")],
                        arm64=[("debian", "20261201T000000Z")])


@pytest.fixture(name="mr")
def _mr(speed_pins: ModuleType, monkeypatch: pytest.MonkeyPatch) -> Mr:
    # Stands in for snapshot.debian.org: each request takes the next body, answered as JSON or
    # raw bytes, or raised when it is an error; a request past the last body fails the test.
    def answer(*bodies: object) -> Asked:
        asked: Asked = []

        def urlopen(url: str, timeout: object = None) -> io.BytesIO:
            asked.append((url, timeout))
            assert len(asked) <= len(bodies), f"unexpected request: {url}"
            body = bodies[len(asked) - 1]
            if isinstance(body, BaseException):
                raise body
            return io.BytesIO(body if isinstance(body, bytes) else json.dumps(body).encode())
        monkeypatch.setattr(speed_pins.urllib.request, "urlopen", urlopen)
        return asked
    return answer


@pytest.mark.parametrize("size", [0, 1024 * 1024])  # the cap itself is still read
def test_first_seen_names_the_security_snapshot_that_first_carried_the_images_libc6(
        run: Run, apt: Apt, mr: Mr, size: int) -> None:
    apt(libc6=_U6)
    asked = mr(json.dumps(_U6_ANSWER).encode().ljust(size))
    assert run("first-seen", "--snapshot", _SNAPSHOT) == (0, SECURITY_U6 + "\n", "")
    [(url, timeout)] = asked
    assert url == _MR_U6
    assert isinstance(timeout, (int, float)) and 0 < timeout <= 60


def test_first_seen_reads_the_file_of_the_images_own_architecture(
        run: Run, apt: Apt, mr: Mr) -> None:
    apt(libc6=_U6, arch="arm64")
    mr(_U6_ANSWER)
    assert run("first-seen", "--snapshot", _SNAPSHOT) == (0, "debian/20261201T000000Z\n", "")


def test_first_seen_asks_under_the_source_package_and_its_own_version(
        run: Run, apt: Apt, mr: Mr) -> None:
    apt(libc6="2.42-1+b1", source="glibc 2.42-1 2.42-1+b1")
    asked = mr(_mr_answer(amd64=[("debian", "20270101T000000Z")]))
    assert run("first-seen", "--snapshot", _SNAPSHOT) == (0, "debian/20270101T000000Z\n", "")
    assert asked[0][0] == ("https://snapshot.debian.org/mr/package/glibc/2.42-1/binfiles/"
                           "libc6-dbg/2.42-1%2Bb1?fileinfo=1")


@pytest.mark.parametrize("entries, seen", [
    ([("debian", "20261214T144816Z")], "debian/20261214T144816Z"),
    ([("debian", "20261208T173612Z"), ("debian-security", "20261208T173612Z")], SECURITY_U6),
    ([("debian-security", "20261208T173612Z"), ("debian", "20261208T173612Z")], SECURITY_U6),
    ([("debian", "20261201T000000Z"), ("debian-security", "20261208T173612Z")], SECURITY_U6),
    ([("debian-security", "20261210T000000Z"), ("debian-security", "20261208T173612Z")],
     SECURITY_U6),
    ([("debian", "20261214T144816Z"), ("debian", "20261201T000000Z")], "debian/20261201T000000Z"),
    ([("debian", "20261101T000000Z"), ("debian-security", "20261110T000000Z")],
     "debian-security/20261110T000000Z"),
])
def test_first_seen_prefers_debian_security_then_the_earliest_debian_entry(
        run: Run, apt: Apt, mr: Mr, entries: list[tuple[object, object]], seen: str) -> None:
    apt(libc6=_U6)
    asked = mr(_mr_answer(amd64=entries))
    assert run("first-seen", "--snapshot", _SNAPSHOT) == (0, seen + "\n", "")
    assert len(asked) == 1  # Only a debian entry no later than the snapshot needs the index.


def _packages(*stanzas: tuple[str, str]) -> bytes:
    return lzma.compress("\n".join(
        f"Package: {name}\nSource: glibc\nVersion: {version}\nArchitecture: amd64\n"
        for name, version in stanzas).encode())


_U5 = TODAY["libc6"]
_U5_SEEN = [("debian", "20261114T144101Z")]


@pytest.mark.parametrize("arch", ["amd64", "arm64"])
def test_a_snapshot_inside_the_proposed_updates_window_gets_that_suite_at_the_snapshot(
        run: Run, apt: Apt, mr: Mr, tmp_path: Path, arch: str) -> None:
    apt(arch=arch)
    asked = mr(_mr_answer(**{arch: _U5_SEEN}),
               _packages(("libc6", _U5), ("libc6-dbg", _U5), ("zlib1g", "1:1.3")))
    seen = f"debian/{_SNAPSHOT}"
    assert run("first-seen", "--snapshot", _SNAPSHOT) == (0, seen + "\n", "")
    assert asked[1:] == [(_INDEX.replace("amd64", arch), asked[0][1])]
    assert _sources(run, tmp_path, "--snapshot", _SNAPSHOT, "--first-seen", seen) == (
        0, _HEREDOC + _DEBIAN_STANZA.format(ts=_SNAPSHOT), "")


@pytest.mark.parametrize("stanzas", [
    [], [("libc6", _U5)], [("libc6-dbg", _U6)], [("libc6-dbg", _U6), ("libc6", _U5)],
    [("libc6-dbg", _U5 + "+b1")], [("libc6-dbg-cross", _U5)]])
def test_a_proposed_updates_index_without_the_images_libc6_dbg_keeps_the_first_entry(
        run: Run, apt: Apt, mr: Mr, stanzas: list[tuple[str, str]]) -> None:
    apt()
    asked = mr(_mr_answer(amd64=_U5_SEEN), _packages(*stanzas))
    assert run("first-seen", "--snapshot", _SNAPSHOT) == (0, "debian/20261114T144101Z\n", "")
    assert len(asked) == 2


@pytest.mark.parametrize("index, complaint", [
    (urllib.error.HTTPError(_INDEX, 404, "NOT FOUND", email.message.Message(), None), "404"),
    (b"<html>busy</html>", "not xz text"),
    (b"", "not xz text"),
    (_packages(("libc6-dbg", _U5))[:-20], "not xz text"),
    (lzma.compress(b"Package: \xff\n"), "not xz text"),
    (lzma.compress(b" " * (16 * 1024 * 1024 + 1)), "expands past 16777216 bytes"),
], ids=["404", "html", "empty", "truncated", "not-utf8", "expands"])
def test_first_seen_refuses_a_proposed_updates_index_it_cannot_use_and_names_the_url(
        run: Run, apt: Apt, mr: Mr, index: object, complaint: str) -> None:
    apt()
    mr(_mr_answer(amd64=_U5_SEEN), index, index)
    err = _refusal(run("first-seen", "--snapshot", _SNAPSHOT))
    assert err.startswith(f"speed-pins: {_INDEX}: ") and complaint in err, err


@pytest.mark.parametrize("body, complaint", [
    (urllib.error.HTTPError(_MR_U6, 404, "NOT FOUND", email.message.Message(), None), "404"),
    (urllib.error.URLError(TimeoutError("timed out")), "timed out"),
    (TimeoutError("The read operation timed out"), "timed out"),
    (http.client.IncompleteRead(b"{"), "IncompleteRead"),
    (b"<html>busy</html>", "not JSON"),
    (b"\xff\xfe\xfd", "not JSON"),
    ([], "malformed"),
    ({"result": [{"architecture": "amd64", "hash": "h"}], "fileinfo": {}}, "malformed"),
    ({"result": [{"architecture": "amd64", "hash": ["h"]}], "fileinfo": {}}, "malformed"),
    ({"result": [{"architecture": "amd64", "hash": "h"}], "fileinfo": {"h": ["x"]}},
     "malformed"),
    (_mr_answer(arm64=[("debian", "20261201T000000Z")]), "no libc6-dbg file for amd64"),
    (_mr_answer(amd64=[]), "no libc6-dbg file for amd64"),
    (_mr_answer(amd64=[("debian-security", "2026-12-08")]), "'2026-12-08'"),
    (_mr_answer(amd64=[("debian-security", 20261208)]), "20261208"),
    (_mr_answer(amd64=[("debian-ports", "20261208T173612Z")]), "'debian-ports'"),
    (_mr_answer(amd64=[(["debian"], "20261208T173612Z")]), "['debian']"),
    (_mr_answer(amd64=[("debian", "20261201T000000Z"), ("debian-ports", "20261208T173612Z")]),
     "'debian-ports'"),
    (b" " * (1024 * 1024 + 1), "larger than 1048576 bytes"),
])
def test_first_seen_refuses_an_answer_it_cannot_use_and_names_the_url(
        run: Run, apt: Apt, mr: Mr, body: object, complaint: str) -> None:
    apt(libc6=_U6)
    asked = mr(body, body)
    err = _refusal(run("first-seen", "--snapshot", _SNAPSHOT))
    assert err.startswith(f"speed-pins: {_MR_U6}: ") and complaint in err, err
    assert err.count(_MR_U6) == 1, err
    assert len(asked) == (2 if isinstance(body, Exception) else 1)


def test_first_seen_asks_the_other_host_when_the_first_one_fails(
        run: Run, apt: Apt, mr: Mr) -> None:
    apt(libc6=_U6)
    asked = mr(TimeoutError("timed out"), _U6_ANSWER)
    assert run("first-seen", "--snapshot", _SNAPSHOT) == (0, SECURITY_U6 + "\n", "")
    assert [url for url, _ in asked] == [
        _MR_U6, _MR_U6.replace("snapshot.", "snapshot-cloudflare.", 1)]


def test_first_seen_refuses_an_answer_too_deep_to_decode(
        run: Run, apt: Apt, mr: Mr,
        speed_pins: ModuleType, monkeypatch: pytest.MonkeyPatch) -> None:
    # The depth that overflows the decoder differs by interpreter, so the decoder is faked.
    def overflow(_body: bytes) -> object:
        raise RecursionError("maximum recursion depth exceeded while decoding a JSON array")
    apt(libc6=_U6)
    mr(_U6_ANSWER)
    monkeypatch.setattr(speed_pins, "json", SimpleNamespace(loads=overflow))
    err = _refusal(run("first-seen", "--snapshot", _SNAPSHOT))
    assert err.startswith(f"speed-pins: {_MR_U6}: the answer is not JSON: "), err


@pytest.mark.parametrize("given, complaint", [
    ({"dpkg_exit": 1}, "dpkg-query failed"),
    ({"source": f"glibc {_U6}"}, f"'glibc {_U6}'"),
    ({"source": f"glibc {_U6} {_U6} x"}, f"'glibc {_U6} {_U6} x'"),
    ({"source": f"glibc/x {_U6} {_U6}"}, f"'glibc/x {_U6} {_U6}'"),
    ({"source": f"glibc ../x {_U6}"}, f"'glibc ../x {_U6}'"),
    ({"source": f"glibc {_U6} {_U6}?x=1"}, f"'glibc {_U6} {_U6}?x=1'"),
    ({"arch_exit": 1}, "dpkg failed"),
    ({"arch": ""}, "architecture ''"),
    ({"arch": "amd64 x"}, "architecture 'amd64 x'"),
])
def test_first_seen_refuses_what_dpkg_reports_before_asking(
        run: Run, apt: Apt, mr: Mr, given: dict[str, object], complaint: str) -> None:
    apt(libc6=_U6, **given)
    asked = mr(_U6_ANSWER)
    assert complaint in _refusal(run("first-seen", "--snapshot", _SNAPSHOT))
    assert asked == []


@pytest.mark.parametrize("argv, tool", [
    (["packages"], "dpkg-query"), (["packages"], "apt-cache"),
    (["first-seen", "--snapshot", _SNAPSHOT], "dpkg-query"),
    (["first-seen", "--snapshot", _SNAPSHOT], "dpkg")])
def test_a_missing_tool_is_refused_before_any_request(
        run: Run, apt: Apt, mr: Mr, tmp_path: Path, argv: list[str], tool: str) -> None:
    apt()
    asked = mr()
    (tmp_path / "stub-bin" / tool).unlink()
    assert f"cannot run {tool}" in _refusal(run(*argv))
    assert asked == []
