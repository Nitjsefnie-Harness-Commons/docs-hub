"""speed-rebaseline-start.yml: a Dependabot pull request gets its rebaseline by itself."""
# pylint: disable=protected-access  # Shares the sibling workflow suites' harnesses.
import json
from pathlib import Path

import pytest

import test_ratchet_push as rp
import test_release_chain as rc
import test_speed_workflow as sw

_FLOW = rc._workflow("speed-rebaseline-start.yml")
_JOB = _FLOW["jobs"]["start"]
_SHA, _BRANCH = "a" * 40, "dependabot/docker/docker/speed/python-614f360"
_BOT, _MEASURED, _BASE = "dependabot[bot]", "speed-measurement", "base-measurement.json"
_GH = """#!/usr/bin/env bash
echo "$*" >> "$STUB_LOG"
case "$1 $2" in
  "api -X") jq -r "${@: -1}" <<< "$STUB_PULLS" ;;
  "api -H") jq -r "${@: -1}" <<< "$STUB_ARTIFACTS" ;;
  "run download") mkdir "${@: -1}" && touch "${@: -1}/measurement.json" "${@: -1}/$STUB_SECOND" ;;
  "workflow run") ;;
  *) exit 9 ;;
esac
"""


def test_a_failed_gate_run_of_a_dependabot_branch_starts_the_job() -> None:
    assert rp._triggers(_FLOW) == {"workflow_run": {
        "workflows": [rc._workflow("ci-gate.yml")["name"]], "types": ["completed"]}}
    run = "github.event.workflow_run."
    assert rp._conjuncts(_JOB["if"]) == {
        f"{run}conclusion == 'failure'", f"{run}event == 'pull_request'",
        f"{run}head_repository.full_name == github.repository",
        f"startsWith({run}head_branch, 'dependabot/')"}
    assert (_FLOW["permissions"], _JOB["permissions"]) == (
        {}, {"actions": "write", "pull-requests": "read"})
    assert "${{" not in _JOB["steps"][0]["run"]


@pytest.mark.parametrize("login, sha, artifact, second, started", [
    (_BOT, _SHA, _MEASURED, _BASE, True), ("someone", _SHA, _MEASURED, _BASE, False),
    (_BOT, "b" * 40, _MEASURED, _BASE, False), (_BOT, _SHA, "coverage", _BASE, False),
    (_BOT, _SHA, _MEASURED, "measurement.json", False)])
def test_only_a_moved_toolchain_dispatches_the_rebaseline(
        tmp_path: Path, login: str, sha: str, artifact: str, second: str, started: bool) -> None:
    log, pull = tmp_path / "gh.log", {"number": 326, "user": {"login": login}, "head": {"sha": sha}}
    sw._stub(tmp_path / "bin/gh", log, _GH)
    done = sw._run_step(_JOB["steps"][0], tmp_path, tmp_path, {
        "DOCS_HUB_REPO": "o/r", "DOCS_HUB_DEFAULT_BRANCH": "master", "DOCS_HUB_RUN_ID": "77",
        "DOCS_HUB_SHA": _SHA, "DOCS_HUB_BRANCH": _BRANCH, "STUB_PULLS": json.dumps([pull]),
        "STUB_ARTIFACTS": json.dumps({"artifacts": [{"name": artifact}]}),
        "STUB_SECOND": second}, tmp_path / "bin")
    assert done.returncode == 0, done.stderr
    calls = log.read_text(encoding="utf-8").splitlines()
    assert f"repos/o/r/pulls -f state=open -f head=o:{_BRANCH} " in calls[0]
    assert [call for call in calls if call.startswith("workflow")] == [
        "workflow run speed-rebaseline.yml --repo o/r --ref master -f pr=326"] * started
