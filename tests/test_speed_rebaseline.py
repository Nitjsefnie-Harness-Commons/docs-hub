"""speed-rebaseline.yml: one dispatch rebaselines a speed-image bump from data alone."""
# pylint: disable=protected-access  # Shares the sibling workflow suites' harnesses.
from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path
from typing import Any

import pytest

import test_ratchet_push as rp
import test_release_chain as rc
import test_speed_workflow as sw

_HEAD = "Read the pull request's head"
_DONE = "Recognize a head that already is the rebaseline"
_RUN = "Find the pull request's speed measurement"
_DATA = "Make a fresh directory for the artifact"
_PUSH = "Push the rebaseline to the pull request branch"
_BRANCH = "dependabot/docker/docker/speed/python-3.15.2"
_SHA = "a" * 40
_PARENT = "b" * 40
_BOT = "github-actions[bot]"
_BOT_EMAIL = "41898282+github-actions[bot]@users.noreply.github.com"
_SUBJECT = "chore(speed): rebaseline the speed budget for the new toolchain"
_BUDGET = ".github/speed-budget.json"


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
    assert set(jobs) == {"pr", "push"}
    assert jobs["push"]["environment"] == "master-push" and "environment" not in jobs["pr"]
    assert rc._needs(jobs["push"]) == {"pr"}
    assert jobs["pr"]["permissions"] == {
        "actions": "read", "contents": "read", "pull-requests": "read"}
    assert jobs["push"]["permissions"] == {"actions": "read", "contents": "read"}
    head, run = _step("pr", _HEAD)["id"], _step("pr", _RUN)["id"]
    assert jobs["pr"]["outputs"] == {
        key: f"${{{{ steps.{step}.outputs.{key} }}}}" for key, step in (
            ("sha", head), ("branch", head), ("author", head), ("author_id", head),
            ("run_id", run), ("rebaselined", _step("pr", _DONE)["id"]))}


def test_the_push_job_runs_scripts_from_its_one_checkout() -> None:
    # tests/test_release_chain.py holds that a literal-environment job's checkout names no ref.
    steps = [(job, step) for job, body in _workflow()["jobs"].items() for step in body["steps"]]
    checkouts = [(job, step) for job, step in steps if _action(step) == "actions/checkout"]
    assert len(checkouts) == 1 and checkouts[0][0] == "push"
    assert _step("push", _PUSH)["env"]["DOCS_HUB_TRUSTED"] == (
        "${{ github.workspace }}/" + checkouts[0][1]["with"]["path"])
    assert [_action(step) for job, step in steps if "uses" in step] == [
        "actions/checkout", "actions/download-artifact"]


def _download(steps: list[dict[str, Any]]) -> dict[str, Any]:
    return next(step for step in steps if _action(step) == "actions/download-artifact")["with"]


def test_the_download_takes_the_run_the_pr_job_found_into_the_data_directory() -> None:
    download = _download(_workflow()["jobs"]["push"]["steps"])
    assert (download["path"], download["run-id"]) == (
        f"${{{{ steps.{_step('push', _DATA)['id']}.outputs.dir }}}}",
        "${{ needs.pr.outputs.run_id }}")


def test_both_consumers_read_the_artifact_and_file_the_speed_leg_writes() -> None:
    # speed.yml's measure and upload steps produce; ratchet-push.yml and this workflow consume.
    upload, measure = sw._step(sw._UPLOAD)["with"], sw._step(sw._MEASURE)
    (written,) = re.findall(r'--out "\$RUNNER_TEMP/([^"/]+)"', measure["run"])
    assert f"${{{{ steps.{measure['id']}.outputs.temp }}}}/{written}" in upload["path"].splitlines()
    ratchet = rp._push_job()["steps"]
    consumers = [(_step("pr", _RUN)["run"], _download(_workflow()["jobs"]["push"]["steps"]),
                  _step("push", _PUSH)["run"], "$DOCS_HUB_DATA"),
                 (rp._step("List the triggering run's artifacts")["run"], _download(ratchet),
                  rp._step("Push the tighten commit to master")["run"],
                  _download(ratchet)["path"].replace("${{ runner.temp }}", "$RUNNER_TEMP"))]
    for listing, download, push, directory in consumers:
        assert re.findall(r"grep -qx '([^']*)'", listing) == [upload["name"]]
        assert download["name"] == upload["name"]
        assert set(re.findall(re.escape(directory) + r'/([^"]+)"', push)) == {written}


def test_every_workflow_that_pins_githubs_host_keys_pins_the_same_lines() -> None:
    pinned = {path.name: re.findall(r"'(github\.com [^']+)'", path.read_text(encoding="utf-8"))
              for path in (rc._REPO / ".github/workflows").glob("*.yml")}
    pinned = {name: keys for name, keys in pinned.items() if keys}
    assert {"speed-rebaseline.yml", "ratchet-push.yml"} <= set(pinned)
    assert len({tuple(keys) for keys in pinned.values()}) == 1, pinned


def test_the_measurement_is_found_in_the_ci_gate_workflow() -> None:
    assert rc._workflow("ci-gate.yml")["name"] == "ci gate"
    assert "/actions/workflows/ci-gate.yml/runs?" in _step("pr", _RUN)["run"]


# The API documents no run order, so the runs keep the fixture's.
_GH = """#!/usr/bin/env python3
import json, os, subprocess, sys
from urllib.parse import parse_qsl, urlsplit
args = sys.argv[1:]
with open(os.environ["STUB_LOG"], "a", encoding="utf-8") as log:
    print(*args, file=log)
jq, paths, rest = ".", [], iter(args[1:])
for arg in rest:
    if arg == "--jq":
        jq = next(rest)
    elif arg == "-H":
        next(rest)
    elif arg != "--paginate":
        paths.append(arg)
if args[:1] != ["api"] or len(paths) != 1:
    sys.exit("stand-in gh refused: " + " ".join(args))
url = urlsplit(paths[0])
query, repo = dict(parse_qsl(url.query)), "repos/example/repository/"
if url.path == repo + "pulls/326" and not query:
    answer = json.loads(os.environ["STUB_PR"])
elif url.path == repo + "commits/" + os.environ["STUB_COMMIT_SHA"] and not query:
    answer = json.loads(os.environ["STUB_COMMIT"])
elif url.path == repo + "actions/workflows/ci-gate.yml/runs" and set(query) <= {
        "event", "status", "head_sha", "per_page"}:
    runs = [run for run in json.loads(os.environ["STUB_RUNS"])
            if all(run[key] == query[key] for key in ("event", "status", "head_sha")
                   if key in query)]
    answer = {"total_count": len(runs), "workflow_runs": runs[:int(query.get("per_page", 30))]}
elif (url.path.startswith(repo + "actions/runs/") and url.path.endswith("/artifacts")
      and set(query) <= {"per_page"}):
    run = url.path[len(repo + "actions/runs/"):-len("/artifacts")]
    artifacts = json.loads(os.environ["STUB_ARTIFACTS"]).get(run)
    if artifacts is None:
        sys.exit("stand-in gh: no run " + run)
    answer = {"total_count": len(artifacts), "artifacts": artifacts}
else:
    sys.exit("stand-in gh refused: " + " ".join(args))
sys.exit(subprocess.run(["jq", "-r", jq], input=json.dumps(answer), text=True,
                        check=False).returncode)
"""


def _pr(state: str = "open", repo: str | None = "example/repository", sha: str = _SHA,
        ref: str = _BRANCH, login: Any = "qx7-author-fixture", uid: Any = 4242) -> dict[str, Any]:
    return {"state": state, "head": {"repo": repo and {"full_name": repo}, "sha": sha, "ref": ref},
            "user": {"login": login, "id": uid}}


def _gate_run(run_id: int, created: str, sha: str = _SHA, event: str = "pull_request",
              status: str = "completed", repo: str = "example/repository",
              branch: str = _BRANCH) -> dict[str, Any]:
    return {"id": run_id, "created_at": created, "head_sha": sha, "event": event,
            "status": status, "head_repository": {"full_name": repo}, "head_branch": branch}


def _artifact(name: str = "speed-measurement", expired: bool = False) -> dict[str, Any]:
    return {"name": name, "expired": expired}


def _commit(parents: tuple[str, ...] = (_PARENT,), author: tuple[str, str] = (_BOT, _BOT_EMAIL),
            committer: tuple[str, str] = (_BOT, _BOT_EMAIL), subject: str = _SUBJECT,
            files: tuple[str, ...] = (_BUDGET,)) -> dict[str, Any]:
    """The commits API's answer; the message has a body and a trailer, as the push's does."""
    return {"sha": _SHA, "parents": [{"sha": parent} for parent in parents],
            "commit": {"author": {"name": author[0], "email": author[1]},
                       "committer": {"name": committer[0], "email": committer[1]},
                       "message": f"{subject}\n\nBudget-Raise: x\n\nCo-Authored-By: a <1+a@x>\n"},
            "files": [{"filename": name} for name in files]}


def _run_pr_step(tmp_path: Path, name: str, env: dict[str, str], runs: list[dict[str, Any]],
                 artifacts: dict[str, list[dict[str, Any]]], pr: dict[str, Any] | None = None,
                 commit: dict[str, Any] | None = None
                 ) -> tuple[subprocess.CompletedProcess[str], dict[str, str], list[str]]:
    runner, log = tmp_path / "runner", tmp_path / "gh.log"
    sw._stub(tmp_path / "bin/gh", log, _GH)
    runner.mkdir()
    done = sw._run_step(_step("pr", name), tmp_path, runner, {
        "GH_TOKEN": "t", "DOCS_HUB_REPO": "example/repository", "STUB_LOG": str(log),
        "STUB_PR": json.dumps(pr or _pr()), "STUB_COMMIT_SHA": _SHA,
        "STUB_COMMIT": json.dumps(commit or _commit()), "STUB_RUNS": json.dumps(runs),
        "STUB_ARTIFACTS": json.dumps(artifacts), **env}, tmp_path / "bin")
    calls = log.read_text(encoding="utf-8").splitlines() if log.exists() else []
    return done, sw._outputs(runner), calls


def _read_head(tmp_path: Path, number: str, pr: dict[str, Any]
               ) -> tuple[subprocess.CompletedProcess[str], dict[str, str], list[str]]:
    return _run_pr_step(tmp_path, _HEAD, {"DOCS_HUB_PR": number,
                                          "DOCS_HUB_DEFAULT_BRANCH": "master"}, [], {}, pr)


@pytest.mark.parametrize("login", ["qx7-fixture-b2", "dependabot[bot]", "qx7-", "qx7--b"])
def test_an_open_same_repository_pull_request_gives_its_head(tmp_path: Path, login: str) -> None:
    done, outputs, calls = _read_head(tmp_path, "326", _pr(login=login))
    assert done.returncode == 0, done.stdout + done.stderr
    assert outputs == {"sha": _SHA, "branch": _BRANCH, "author": login, "author_id": "4242"}
    assert len(calls) == 1


@pytest.mark.parametrize("number, pr, complaint", [
    ("326", _pr(state="closed"), "closed"), ("326", _pr(repo="someone/fork"), "someone/fork"),
    ("326", _pr(repo=None), "null"), ("326", _pr(sha="A" * 40), "AAAA"),
    ("326", _pr(sha="a" * 39), "a" * 39), ("326", _pr(sha="a" * 41), "a" * 41),
    ("326", _pr(ref="feature..x"), "feature..x"), ("326", _pr(ref="master"), "master"),
    ("326", _pr(ref="two\nlines"), "fields"), ("326", _pr(login=None), "fields"),
    *[("326", _pr(login=bad), f"login '{bad}'") for bad in ("-a", "a b", "[bot]", "a[bot]x", "")],
    *[("326", _pr(uid=bad), f"id '{bad}'") for bad in (0, "012", -1, 1.5)],
    ("326", _pr(uid=None), "fields"), ("0326", _pr(), "0326"), ("3.5", _pr(), "3.5"),
    ("", _pr(), "number")])
def test_a_pull_request_the_push_cannot_serve_is_refused(
        tmp_path: Path, number: str, pr: dict[str, Any], complaint: str) -> None:
    done, outputs, calls = _read_head(tmp_path, number, pr)
    assert done.returncode != 0
    assert complaint in done.stderr, done.stderr
    assert not outputs
    # A malformed number is refused before any API call.
    assert len(calls) == (number == "326")


def _recognize(tmp_path: Path, commit: dict[str, Any]
               ) -> tuple[subprocess.CompletedProcess[str], dict[str, str], list[str]]:
    head = _step("pr", _HEAD)["id"]
    assert {key: _step("pr", _DONE)["env"][key] for key in ("DOCS_HUB_SHA", "DOCS_HUB_PR")} == {
        "DOCS_HUB_SHA": f"${{{{ steps.{head}.outputs.sha }}}}",
        "DOCS_HUB_PR": "${{ inputs.pr }}"}
    return _run_pr_step(tmp_path, _DONE, {"DOCS_HUB_SHA": _SHA, "DOCS_HUB_PR": "326"}, [], {},
                        commit=commit)


def test_the_workflows_own_rebaseline_commit_is_recognized_and_nothing_is_pushed(
        tmp_path: Path) -> None:
    done, outputs, calls = _recognize(tmp_path, _commit())
    assert done.returncode == 0, done.stdout + done.stderr
    assert outputs == {"rebaselined": "true"}
    assert done.stdout.splitlines() == [
        f"::notice::pull request #326 is already rebaselined (its head {_SHA} is this workflow's "
        f"rebaseline commit on {_PARENT}): there is nothing to push"]
    # The filter spans lines, so the log holds more than the one call's line.
    assert calls[0].startswith(
        f"api -H Cache-Control: no-cache repos/example/repository/commits/{_SHA} --jq ")


@pytest.mark.parametrize("commit", [
    _commit(parents=(_PARENT, "c" * 40)), _commit(parents=()),
    _commit(author=("someone", _BOT_EMAIL)), _commit(author=(_BOT, "someone@example.com")),
    _commit(committer=("someone", _BOT_EMAIL)), _commit(committer=(_BOT, "someone@example.com")),
    _commit(subject=_SUBJECT + " again"), _commit(subject="fix: " + _SUBJECT),
    _commit(files=(_BUDGET, "README.md")), _commit(files=("README.md",)), _commit(files=())])
def test_any_other_head_is_not_taken_for_the_rebaseline(
        tmp_path: Path, commit: dict[str, Any]) -> None:
    done, outputs, _ = _recognize(tmp_path, commit)
    assert done.returncode == 0, done.stdout + done.stderr
    assert outputs == {"rebaselined": "false"}
    assert "::notice" not in done.stdout


@pytest.mark.parametrize("commit", [_commit(parents=("not-a-sha",)), _commit(parents=("B" * 40,)),
                                    _commit(parents=("b" * 39,))])
def test_a_parent_that_is_no_full_commit_id_fails_before_the_notice(
        tmp_path: Path, commit: dict[str, Any]) -> None:
    done, outputs, _ = _recognize(tmp_path, commit)
    assert done.returncode != 0 and "parent" in done.stderr, done.stderr
    assert "::notice" not in done.stdout and not outputs


def test_a_failed_commit_read_fails_the_step(tmp_path: Path) -> None:
    runner = tmp_path / "runner"
    runner.mkdir()
    sw._stub(tmp_path / "bin/gh", tmp_path / "gh.log", "#!/bin/sh\nexit 1\n")
    done = sw._run_step(_step("pr", _DONE), tmp_path, runner, {
        "GH_TOKEN": "t", "DOCS_HUB_REPO": "example/repository", "DOCS_HUB_SHA": _SHA,
        "DOCS_HUB_PR": "326"}, tmp_path / "bin")
    assert done.returncode != 0 and not sw._outputs(runner)


def test_a_rebaselined_head_skips_the_measurement_and_the_push() -> None:
    rebaselined = f"steps.{_step('pr', _DONE)['id']}.outputs.rebaselined"
    jobs = _workflow()["jobs"]
    assert [step["name"] for step in jobs["pr"]["steps"]] == [_HEAD, _DONE, _RUN]
    assert sw._expression(_step("pr", _RUN)["if"]) == f"{rebaselined} != 'true'"
    assert jobs["pr"]["outputs"]["rebaselined"] == f"${{{{ {rebaselined} }}}}"
    assert sw._expression(jobs["push"]["if"]) == "needs.pr.outputs.rebaselined != 'true'"


def _find_run(tmp_path: Path, runs: list[dict[str, Any]], artifacts: dict[str, list[dict[str, Any]]]
              ) -> tuple[subprocess.CompletedProcess[str], dict[str, str], list[str]]:
    head = _step("pr", _HEAD)["id"]
    assert {key: _step("pr", _RUN)["env"][key] for key in ("DOCS_HUB_SHA", "DOCS_HUB_BRANCH")} == {
        "DOCS_HUB_SHA": f"${{{{ steps.{head}.outputs.sha }}}}",
        "DOCS_HUB_BRANCH": f"${{{{ steps.{head}.outputs.branch }}}}"}
    return _run_pr_step(tmp_path, _RUN, {"DOCS_HUB_SHA": _SHA, "DOCS_HUB_BRANCH": _BRANCH},
                        runs, artifacts)


def test_the_newest_completed_ci_gate_run_of_the_head_gives_the_measurement(tmp_path: Path) -> None:
    runs = [_gate_run(11, "2026-12-07T10:00:00Z"), _gate_run(13, "2026-12-07T12:00:00Z"),
            _gate_run(12, "2026-12-07T11:00:00Z"),
            _gate_run(14, "2026-12-07T13:00:00Z", status="in_progress"),
            _gate_run(15, "2026-12-07T14:00:00Z", sha="b" * 40),
            _gate_run(16, "2026-12-07T15:00:00Z", event="push"),
            _gate_run(17, "2026-12-07T16:00:00Z", repo="someone/fork"),
            _gate_run(18, "2026-12-07T17:00:00Z", branch="another")]
    done, outputs, _ = _find_run(tmp_path, runs, {
        "13": [_artifact("coverage"), _artifact()], "11": [_artifact()], "12": [_artifact()]})
    assert done.returncode == 0, done.stdout + done.stderr
    assert outputs == {"run_id": "13"}


@pytest.mark.parametrize("runs, artifacts, complaint", [
    ([], {}, "no completed ci gate run"),
    ([_gate_run(14, "2026-12-07T13:00:00Z", status="in_progress")], {"14": [_artifact()]},
     "no completed ci gate run"),
    ([_gate_run(15, "2026-12-07T14:00:00Z", sha="b" * 40)], {"15": [_artifact()]},
     "no completed ci gate run"),
    ([_gate_run(16, "2026-12-07T15:00:00Z", event="push")], {"16": [_artifact()]},
     "no completed ci gate run"),
    # The same commit under another pull request's head is another merge, measured apart.
    ([_gate_run(17, "2026-12-07T16:00:00Z", repo="someone/fork")], {"17": [_artifact()]},
     "no completed ci gate run"),
    ([_gate_run(18, "2026-12-07T17:00:00Z", branch="another")], {"18": [_artifact()]},
     "no completed ci gate run"),
    ([_gate_run(13, "2026-12-07T12:00:00Z")], {"13": [_artifact("speed-measurements")]},
     "carries no unexpired speed-measurement"),
    ([_gate_run(13, "2026-12-07T12:00:00Z")], {"13": [_artifact(expired=True)]},
     "carries no unexpired speed-measurement"),
    # The newest run decides even when an older one still holds an artifact.
    ([_gate_run(12, "2026-12-07T11:00:00Z"), _gate_run(13, "2026-12-07T12:00:00Z")],
     {"12": [_artifact()], "13": []}, "run 13")])
def test_a_head_without_a_measured_ci_gate_run_is_refused(
        tmp_path: Path, runs: list[dict[str, Any]], artifacts: dict[str, list[dict[str, Any]]],
        complaint: str) -> None:
    done, outputs, _ = _find_run(tmp_path, runs, artifacts)
    assert done.returncode != 0
    assert complaint in done.stderr, done.stderr
    assert not outputs


def test_the_steps_read_their_inputs_through_env_alone() -> None:
    assert _step("pr", _HEAD)["env"]["DOCS_HUB_PR"] == "${{ inputs.pr }}"
    for job in ("pr", "push"):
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
