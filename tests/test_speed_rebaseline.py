"""speed-rebaseline.yml: one dispatch moves a speed-image bump's pins and rebaselines it.

Each step that decides runs under bash -e with stand-ins at its boundaries
(gh, apt-cache, dpkg-query); tests/test_speed_rebaseline_push.py runs the
push step against a local bare remote.
"""
# pylint: disable=protected-access  # Shares the sibling workflow suites' harnesses.
from __future__ import annotations

import json
import shlex
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

import test_ratchet_push as rp
import test_release_chain as rc
import test_speed_pins as sp
import test_speed_workflow as sw

_HEAD = "Read the pull request's head"
_RESOLVE = "Resolve the image's snapshot and pins"
_DATA = "Make a fresh directory for the artifact"
_PUSH = "Push the pins and the rebaseline to the pull request branch"
_SHARED = (sw._INSTALL, "Build the virtualenv from the speed lock", sw._MEASURE)
_BRANCH = "dependabot/docker/docker/speed/python-3.15.2"
_SNAPSHOT = "20270102T030405Z"
_NEW_PINS = (f'{{\n  "snapshot": "{_SNAPSHOT}",\n  "valgrind": "1:3.25.0-1",\n'
             '  "libc6-dbg": "2.41-13"\n}\n')


def _workflow() -> dict[str, Any]:
    return rc._workflow("speed-rebaseline.yml")


def _step(job: str, name: str) -> dict[str, Any]:
    return next(step for step in _workflow()["jobs"][job]["steps"] if step.get("name") == name)


def _action(step: dict[str, Any]) -> str:
    return step.get("uses", "").partition("@")[0]


def test_the_workflow_is_a_dispatch_taking_a_pull_request_number() -> None:
    workflow = _workflow()
    assert workflow["name"] == "speed rebaseline"
    assert set(rp._triggers(workflow)) == {"workflow_dispatch"}
    inputs = rp._triggers(workflow)["workflow_dispatch"]["inputs"]
    assert set(inputs) == {"pr"} and (inputs["pr"]["type"], inputs["pr"]["required"]) == (
        "number", True)
    assert workflow["permissions"] == {}
    assert workflow["concurrency"] == {"group": "speed-rebaseline-${{ inputs.pr }}",
                                       "cancel-in-progress": False}


def test_the_push_job_is_top_level_in_the_master_push_environment() -> None:
    # An environment secret reads empty in a workflow_call callee.
    jobs = _workflow()["jobs"]
    assert set(jobs) == {"pr", "measure", "push"}
    assert jobs["push"]["environment"] == "master-push"
    assert rc._needs(jobs["push"]) == {"pr", "measure"} and rc._needs(jobs["measure"]) == {"pr"}
    assert "environment" not in jobs["pr"] and "environment" not in jobs["measure"]
    assert jobs["pr"]["permissions"] == {"contents": "read", "pull-requests": "read"}
    assert jobs["measure"]["permissions"] == {"contents": "read"}
    assert jobs["push"]["permissions"] == {"contents": "read"}


def test_the_measure_job_runs_the_speed_jobs_steps_in_the_pull_requests_image() -> None:
    # A consistency check between the two workflows' steps, not a pin of either.
    for name in _SHARED:
        assert _step("measure", name) == sw._step(name), name
    images = next(s for s in rc._workflow("speed.yml")["jobs"]["images"]["steps"]
                  if s.get("id") == "pins")
    assert next(s for s in _workflow()["jobs"]["pr"]["steps"] if s.get("id") == "pins") == images
    speed, measure = rc._workflow("speed.yml")["jobs"]["speed"], _workflow()["jobs"]["measure"]
    image = "${{ needs.pr.outputs.speed }}"
    assert measure["env"] == {**speed["env"], "DOCS_HUB_SPEED_IMAGE": image}
    assert measure["container"] == {**speed["container"], "image": image}
    assert measure["services"]["postgres"] == {
        **speed["services"]["postgres"], "image": "${{ needs.pr.outputs.image17 }}"}
    assert set(_workflow()["jobs"]["pr"]["outputs"]) >= {"sha", "branch", "speed", "image17"}


def test_the_resolve_step_precedes_the_install_and_a_full_checkout_precedes_the_venv() -> None:
    steps = _workflow()["jobs"]["measure"]["steps"]
    names = [step.get("name") for step in steps]
    assert [name for name in names if name in (_RESOLVE, *_SHARED)] == [_RESOLVE, *_SHARED]
    assert _action(steps[0]) == "actions/checkout"
    install, venv = names.index(sw._INSTALL), names.index(_SHARED[1])
    assert any(_action(step) == "actions/checkout" for step in steps[install:venv])


_GH = """#!/usr/bin/env python3
import os, subprocess, sys
args = sys.argv[1:]
with open(os.environ["STUB_LOG"], "a", encoding="utf-8") as log:
    print(*args, file=log)
jq = args[args.index("--jq") + 1] if "--jq" in args else "."
rest = [arg for arg in args[1:] if arg not in ("--jq", jq)]
if args[:1] == ["api"] and rest == [os.environ["STUB_URL"]]:
    sys.exit(subprocess.run(["jq", "-r", jq], input=os.environ["STUB_PR"], text=True,
                            check=False).returncode)
sys.exit("stand-in gh refused: " + " ".join(args))
"""


def _pr(state: str = "open", repo: str | None = "example/repository", sha: str = "a" * 40,
        ref: str = _BRANCH) -> dict[str, Any]:
    return {"state": state, "head": {"repo": repo and {"full_name": repo}, "sha": sha, "ref": ref}}


def _read_head(tmp_path: Path, number: str, pr: dict[str, Any]
               ) -> tuple[subprocess.CompletedProcess[str], dict[str, str], list[str]]:
    runner, log = tmp_path / "runner", tmp_path / "gh.log"
    sw._stub(tmp_path / "bin/gh", log, _GH)
    runner.mkdir()
    done = sw._run_step(_step("pr", _HEAD), tmp_path, runner, {
        "GH_TOKEN": "t", "DOCS_HUB_REPO": "example/repository", "DOCS_HUB_PR": number,
        "DOCS_HUB_DEFAULT_BRANCH": "master", "STUB_URL": "repos/example/repository/pulls/326",
        "STUB_PR": json.dumps(pr), "STUB_LOG": str(log)}, tmp_path / "bin")
    calls = log.read_text(encoding="utf-8").splitlines() if log.exists() else []
    return done, sw._outputs(runner), calls


def test_an_open_same_repository_pull_request_gives_its_head(tmp_path: Path) -> None:
    done, outputs, calls = _read_head(tmp_path, "326", _pr())
    assert done.returncode == 0, done.stdout + done.stderr
    assert outputs == {"sha": "a" * 40, "branch": _BRANCH}
    assert len(calls) == 1


@pytest.mark.parametrize("number, pr, complaint", [
    ("326", _pr(state="closed"), "closed"),
    ("326", _pr(repo="someone/fork"), "someone/fork"),
    ("326", _pr(repo=None), "null"),
    ("326", _pr(sha="A" * 40), "AAAA"),
    ("326", _pr(sha="a" * 39), "a" * 39), ("326", _pr(sha="a" * 41), "a" * 41),
    ("326", _pr(ref="feature..x"), "feature..x"),
    ("326", _pr(ref="master"), "master"),
    ("326", _pr(ref="two\nlines"), "fields"),
    ("0326", _pr(), "0326"), ("3.5", _pr(), "3.5"), ("", _pr(), "number"),
])
def test_a_pull_request_the_push_cannot_serve_is_refused(
        tmp_path: Path, number: str, pr: dict[str, Any], complaint: str) -> None:
    done, outputs, calls = _read_head(tmp_path, number, pr)
    assert done.returncode != 0
    assert complaint in done.stderr, done.stderr
    assert not outputs
    # A malformed number is refused before any API call.
    assert len(calls) == (number == "326")


def test_the_pull_request_step_reads_its_inputs_through_env_alone() -> None:
    step = _step("pr", _HEAD)
    assert step["env"]["DOCS_HUB_PR"] == "${{ inputs.pr }}"
    assert "${{" not in step["run"]
    for job in ("measure", "push"):
        for step in _workflow()["jobs"][job]["steps"]:
            assert "${{" not in step.get("run", ""), (job, step.get("name"))


_APT_CACHE = """#!/usr/bin/env bash
[ "$#" = 2 ] && [ "$1" = policy ] || { echo "stand-in apt-cache refused: $*" >&2; exit 2; }
case "$2" in
  valgrind) candidate="$STUB_VALGRIND" ;;
  libc6-dbg) candidate="$STUB_LIBC6_DBG" ;;
  *) echo "stand-in apt-cache refused: $*" >&2; exit 2 ;;
esac
printf '%s:\\n  Installed: (none)\\n  Candidate: %s\\n  Version table:\\n' "$2" "$candidate"
printf '     %s 500\\n        500 https://snapshot.debian.org trixie/main amd64\\n' "$candidate"
exit "${STUB_APT_CACHE_EXIT:-0}"
"""
_DPKG_QUERY = """#!/usr/bin/env bash
case "$*" in
  '-W -f=${Version} libc6'|'-W -f ${Version} libc6'|'-W --showformat=${Version} libc6')
    printf '%s' "$STUB_LIBC6" ;;
  *) echo "stand-in dpkg-query refused: $*" >&2; exit 2 ;;
esac
"""


def _resolve(tmp_path: Path, image: str | None = None, sources: str | None = "default",
             **stub: str) -> tuple[subprocess.CompletedProcess[str], list[list[str]]]:
    """Run the resolve step against tmp_path alone: the image's sources file is a
    temp copy, and `sources` None leaves DOCS_HUB_APT_SOURCES unset."""
    repo, runner, log, bin_dir = (tmp_path / name for name in ("repo", "runner", "calls.log",
                                                               "bin"))
    (repo / "scripts/ci").mkdir(parents=True)
    (repo / "docker/speed").mkdir(parents=True)
    (repo / "scripts/ci/speed_pins.py").write_text(
        (rc._REPO / "scripts/ci/speed_pins.py").read_text(encoding="utf-8"), encoding="utf-8")
    (repo / "docker/speed/packages.json").write_text(sp.FILE, encoding="utf-8")
    (tmp_path / "debian.sources").write_text(
        sp._image_sources(_SNAPSHOT, _SNAPSHOT) if image is None else image, encoding="utf-8")
    sw._stub(bin_dir / "python3", log, sw._PYTHON3.replace("PYTHON", shlex.quote(sys.executable)))
    sw._stub(bin_dir / "apt-cache", log, _APT_CACHE)
    sw._stub(bin_dir / "dpkg-query", log, _DPKG_QUERY)
    runner.mkdir()
    target = {} if sources is None else {"DOCS_HUB_APT_SOURCES": str(tmp_path / "debian.sources")}
    done = sw._run_step(_step("measure", _RESOLVE), repo, runner, {
        **target, "STUB_SEEN": str(tmp_path / "seen"), "STUB_VALGRIND": "1:3.25.0-1",
        "STUB_LIBC6_DBG": "2.41-13", "STUB_LIBC6": "2.41-13", **stub}, bin_dir)
    return done, sw._calls(log)


def _update_call(runner: Path) -> list[str]:
    return ["--budget", "120", "--evidence", f"{runner}/resolve-evidence/update", "--",
            "apt-get", "update", "--error-on=any", "-o", "Acquire::Retries=0",
            "-o", "Acquire::http::Timeout=30", "-o", "Acquire::https::Timeout=30"]


def test_the_resolve_step_pins_the_images_snapshot_and_its_candidates(tmp_path: Path) -> None:
    done, calls = _resolve(tmp_path)
    runner, repo = tmp_path / "runner", tmp_path / "repo"
    assert done.returncode == 0, done.stdout + done.stderr
    assert calls == [_update_call(runner)]
    # The image's snapshot sources were in place before its apt-get update ran.
    expected = sp.SOURCES.format(ts=_SNAPSHOT)
    assert (tmp_path / "seen-update").read_text(encoding="utf-8") == expected
    assert (tmp_path / "debian.sources").read_text(encoding="utf-8") == expected
    assert (runner / "packages.json").read_text(encoding="utf-8") == _NEW_PINS
    assert (repo / "docker/speed/packages.json").read_text(encoding="utf-8") == _NEW_PINS
    assert sw._outputs(runner) == {"evidence": f"{runner}/resolve-evidence"}
    # speed.yml's install step, run next in the same tree, installs what resolve found.
    (tmp_path / "install").mkdir()
    done = sw._run_step(sw._INSTALL, repo, tmp_path / "install", {
        "DOCS_HUB_APT_SOURCES": str(tmp_path / "debian.sources"), "HOME": str(tmp_path),
        "GITHUB_WORKSPACE": str(repo), "STUB_SEEN": str(tmp_path / "seen")}, tmp_path / "bin")
    assert done.returncode == 0, done.stdout + done.stderr
    installed = sw._calls(tmp_path / "calls.log")[-1]
    assert installed[-2:] == ["valgrind=1:3.25.0-1", "libc6-dbg=2.41-13"]


@pytest.mark.parametrize("stub, complaint", [
    ({"STUB_VALGRIND": "(none)"}, "valgrind"),
    ({"STUB_LIBC6_DBG": ""}, "libc6-dbg"),
    ({"STUB_LIBC6_DBG": "2.41-14"}, "2.41-14"),
    ({"STUB_LIBC6": "2.41-12"}, "2.41-12"),
    ({"STUB_APT_CACHE_EXIT": "100"}, ""),
])
def test_a_candidate_the_job_cannot_pin_fails_the_step_and_writes_no_pins(
        tmp_path: Path, stub: dict[str, str], complaint: str) -> None:
    done, calls = _resolve(tmp_path, **stub)
    assert done.returncode != 0, done.stdout + done.stderr
    assert complaint in done.stderr
    assert calls == [_update_call(tmp_path / "runner")]
    assert not (tmp_path / "runner/packages.json").exists()
    assert (tmp_path / "repo/docker/speed/packages.json").read_text(encoding="utf-8") == sp.FILE


def test_an_image_without_a_snapshot_fails_before_any_write_or_apt_command(
        tmp_path: Path) -> None:
    image = "Types: deb\nURIs: http://deb.debian.org/debian\n"
    done, calls = _resolve(tmp_path, image=image)
    assert done.returncode != 0 and "archive/debian/" in done.stderr, done.stderr
    assert calls == []
    assert (tmp_path / "debian.sources").read_text(encoding="utf-8") == image


@pytest.mark.parametrize("sources", [None, ""])
def test_the_resolve_step_without_a_sources_path_fails_closed(
        tmp_path: Path, sources: str | None) -> None:
    done, calls = _resolve(tmp_path, sources=None,
                           **({} if sources is None else {"DOCS_HUB_APT_SOURCES": sources}))
    assert done.returncode != 0
    assert "DOCS_HUB_APT_SOURCES" in done.stderr, done.stderr
    assert calls == [] and not (tmp_path / "runner/packages.json").exists()
    assert (tmp_path / "debian.sources").read_text(encoding="utf-8") == sp._image_sources(
        _SNAPSHOT, _SNAPSHOT)


def test_the_resolve_step_names_the_images_sources_file_through_env_alone() -> None:
    step = _step("measure", _RESOLVE)
    assert step["env"] == sw._step(sw._INSTALL)["env"]
    assert step["run"].splitlines()[0].startswith(': "${DOCS_HUB_APT_SOURCES:?')


@pytest.mark.parametrize("existing", [None, "directory", "symlink", "dangling"])
def test_the_artifact_lands_only_in_a_directory_the_job_creates(
        tmp_path: Path, existing: str | None) -> None:
    runner = tmp_path / "runner"
    runner.mkdir()
    (tmp_path / "elsewhere").mkdir()
    data = runner / "rebaseline-data"
    if existing == "directory":
        data.mkdir()
    elif existing:
        data.symlink_to(tmp_path / ("elsewhere" if existing == "symlink" else "nowhere"))
    done = sw._run_step(_step("push", _DATA), tmp_path, runner, {})
    if existing is None:
        assert done.returncode == 0, done.stdout + done.stderr
        assert data.is_dir() and not data.is_symlink()
        assert sw._outputs(runner) == {"dir": str(data)}
        assert _step("push", _PUSH)["env"]["DOCS_HUB_DATA"] == (
            f"${{{{ steps.{_step('push', _DATA)['id']}.outputs.dir }}}}")
    else:
        assert done.returncode != 0 and "already exists" in done.stderr, done.stderr
        assert not sw._outputs(runner)
        assert not list((tmp_path / "elsewhere").iterdir())
