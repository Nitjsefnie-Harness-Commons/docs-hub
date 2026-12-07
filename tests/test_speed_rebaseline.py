"""speed-rebaseline.yml: one dispatch rebaselines a speed-image bump.

Each step that decides runs under its job's shell with a stand-in at its
boundary (gh); tests/test_speed_rebaseline_push.py runs the push step against
a local bare remote.
"""
# pylint: disable=protected-access  # Shares the sibling workflow suites' harnesses.
from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

import test_ratchet_push as rp
import test_release_chain as rc
import test_speed_workflow as sw

_HEAD = "Read the pull request's head"
_DATA = "Make a fresh directory for the artifact"
_PUSH = "Push the rebaseline to the pull request branch"
_SHARED = (sw._INSTALL, "Build the virtualenv from the speed lock", sw._MEASURE)
_BRANCH = "dependabot/docker/docker/speed/python-3.15.2"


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


def test_a_full_checkout_precedes_the_venv() -> None:
    steps = _workflow()["jobs"]["measure"]["steps"]
    names = [step.get("name") for step in steps]
    assert [name for name in names if name in _SHARED] == list(_SHARED)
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
        "STUB_PR": json.dumps(pr), "STUB_LOG": str(log)}, tmp_path / "bin", container=False)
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
    done = sw._run_step(_step("push", _DATA), tmp_path, runner, {}, container=False)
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
