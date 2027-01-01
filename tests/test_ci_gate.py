"""Check CI ownership and execute the aggregate and conflict-marker guards."""
import os
from pathlib import Path
import subprocess
from typing import Any

import pytest
import yaml

_REPO = Path(__file__).resolve().parent.parent
_CALLEES = ("tests", "lint", "types", "eslint", "audit", "actionlint", "codeql", "secrets",
            "speed", "size-baseline")
# base-freshness stays last: _LEGS[:-1] are the legs with no designed skip.
_LEGS = (*_CALLEES, "report", "conflict-markers", "base-freshness")
_SCHEDULED = {"codeql", "secrets"}
_RECORDS = ("ci-thresholds", "comment-share", "size-baseline", "test-times")
# The size-ratchet install block keeps its own triggers; audit, its own concurrency group.
_STANDALONE = "size-baseline"
_DROPPED_IN = (_STANDALONE, "audit")
_SIZE_BASELINE_GROUP = (
    "${{ github.workflow == 'size baseline' && format('size-baseline-{0}',"
    " github.event_name == 'push' && format('{0}-{1}', github.ref, github.sha) || github.ref)"
    " || format('size-baseline-called-{0}', github.run_id) }}")


def _workflow(filename: str = "ci-gate.yml") -> dict[str, Any]:
    path = _REPO / ".github/workflows" / filename
    assert path.is_file(), f"Missing workflow: {filename}"
    with path.open(encoding="utf-8") as stream:
        return yaml.safe_load(stream)


def _triggers(workflow: dict[str, Any]) -> dict[str, Any]:
    # PyYAML's YAML 1.1 loader reads an unquoted `on` key as True.
    return workflow.get("on", workflow.get(True, {}))


def _step(job: str, name: str,
          filename: str = "ci-gate.yml") -> dict[str, Any]:
    return next(step for step in _workflow(filename)["jobs"][job]["steps"]
                if step.get("name") == name)


def _fold_step() -> dict[str, Any]:
    return _step("aggregate", "Fold the leg results into one verdict")


def _env_name(leg: str) -> str:
    return "DOCS_HUB_LEG_" + leg.upper().replace("-", "_")


def test_ci_gate_runs_on_every_pull_request_and_pushes_to_master() -> None:
    workflow = _workflow()
    assert workflow["name"] == "ci gate"
    triggers = _triggers(workflow)
    assert set(triggers) == {"pull_request", "push", "workflow_dispatch"}
    filters = {"paths", "paths-ignore", "branches", "branches-ignore", "tags", "tags-ignore"}
    assert triggers["push"] == {"branches": ["master"], "paths-ignore": [
        f".github/{name}.json" for name in _RECORDS]}
    assert not filters.intersection(triggers["pull_request"] or {})
    assert not {"push", "pull_request"}.intersection(_triggers(_workflow("audit.yml")))
    assert workflow["permissions"] == {"contents": "read"}
    assert workflow["concurrency"] == {
        "group": "ci-gate-${{ github.event_name == 'push' && github.sha || github.ref }}",
        "cancel-in-progress": True}


def test_ci_gate_calls_all_ten_gates_with_minimal_permissions() -> None:
    jobs = _workflow()["jobs"]
    assert set(jobs) == {*_LEGS, "aggregate"}
    for name in _CALLEES:
        job = jobs[name]
        # The prefix spelling (./ or $/) is deliberately not pinned.
        prefix, slash, remainder = job["uses"].partition("/")
        assert slash and prefix in ("$", ".")
        assert remainder == f".github/workflows/{name}.yml"
        assert "with" not in job and "secrets" not in job
        if name == "codeql":
            assert job["permissions"] == {
                "security-events": "write", "actions": "read", "contents": "read"}
        elif name == "audit":  # on the default branch it files an issue per vulnerability
            assert job["permissions"] == {"contents": "read", "issues": "write"}
        else:
            assert "permissions" not in job


@pytest.mark.parametrize("name", [name for name in _CALLEES if name not in _DROPPED_IN])
def test_callees_leave_push_and_pull_request_to_the_gate(name: str) -> None:
    workflow = _workflow(f"{name}.yml")
    triggers = _triggers(workflow)
    expected = {"workflow_call", "workflow_dispatch"}
    if name in _SCHEDULED:
        expected.add("schedule")
        assert triggers["schedule"]
    assert set(triggers) == expected
    # `github.ref` inside a called workflow is the caller's ref: the event name
    # keeps a callee's own schedule/dispatch run out of the gate's leg group,
    # and a push leg groups by its commit, so no other push's leg cancels it.
    assert workflow["concurrency"]["group"] == f"{name}-${{{{ github.event_name }}}}-" + (
        "${{ github.event_name == 'push' && github.sha || github.ref }}")
    _assert_read_only_permissions(name, workflow)


def test_size_baseline_runs_standalone_in_a_group_no_called_run_shares() -> None:
    workflow = _workflow(f"{_STANDALONE}.yml")
    assert _triggers(workflow) == {
        "pull_request": None, "push": {"branches": ["main", "master"]}, "workflow_call": None,
    }
    # A called run's `github.workflow` is the caller's name, so it takes the
    # run_id arm and never shares the standalone run's group.
    assert workflow["name"] == "size baseline"
    assert _workflow()["name"].casefold() != workflow["name"]
    assert workflow["concurrency"] == {"group": _SIZE_BASELINE_GROUP, "cancel-in-progress": True}
    _assert_read_only_permissions(_STANDALONE, workflow)


def _assert_read_only_permissions(name: str, workflow: dict[str, Any]) -> None:
    if name == "codeql":
        assert workflow["permissions"] == {}
    elif "permissions" in workflow:
        assert workflow["permissions"] == {"contents": "read"}
    for job_name, job in workflow["jobs"].items():
        permissions = job.get("permissions", {})
        if name == "codeql" and job_name == "analyze":
            # Only analysis uploads security events; the caller grants this
            # write scope solely to CodeQL, keeping other callees read-only.
            assert permissions == {
                "security-events": "write", "actions": "read", "contents": "read"}
        elif isinstance(permissions, dict):
            assert "write" not in permissions.values()
        else:
            assert permissions in (None, "read-all")


def test_aggregate_always_folds_exactly_its_legs_without_checkout() -> None:
    job = _workflow()["jobs"]["aggregate"]
    assert sorted(job["needs"]) == sorted(_LEGS)
    assert job["if"] in ("${{ always() }}", "always()")
    assert "name" not in job
    assert job["permissions"] == {"contents": "read"}
    assert all(step.get("uses", "").partition("@")[0] != "actions/checkout"
               for step in job["steps"])
    assert _fold_step()["env"] == {
        **{_env_name(leg): "${{ needs." + leg + ".result }}" for leg in _LEGS},
        "DOCS_HUB_EVENT_NAME": "${{ github.event_name }}",
    }


def test_local_legs_have_checkout_and_read_only_permissions() -> None:
    for name in ("conflict-markers", "base-freshness"):
        job = _workflow()["jobs"][name]
        assert job["permissions"] == {"contents": "read"}
        assert job["steps"][0].get("uses", "").partition("@")[0] == "actions/checkout"
        assert len(job["steps"]) == 2
    freshness = _workflow()["jobs"]["base-freshness"]
    assert freshness["if"] == "github.event_name == 'pull_request'"
    assert "if" not in freshness["steps"][1]


def _run_script(tmp_path: Path, script: str,
                env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    path = tmp_path / "step.sh"
    path.write_text(script, encoding="utf-8")
    # The prefixed verdict variables are set only through `env`; a stray one
    # in the session environment must not fake a leg result. DOCS_HUB_API_KEY
    # and every other real DOCS_HUB_* variable pass through untouched.
    inherited = {
        key: value for key, value in os.environ.items()
        if not key.startswith(("LEG_", "DOCS_HUB_LEG_"))
        and key != "DOCS_HUB_EVENT_NAME"
    }
    return subprocess.run(
        ["bash", "-e", str(path)], cwd=tmp_path, check=False,
        capture_output=True, text=True, timeout=5,
        env={**inherited, "PATH": f"{tmp_path}:{os.environ['PATH']}", **env},
    )


def _run_fold(tmp_path: Path, results: dict[str, str],
              event: str | None = "push") -> subprocess.CompletedProcess[str]:
    step = _fold_step()
    assert set(results) <= set(step["env"])
    env = {name: value for name, value in {**results, "DOCS_HUB_EVENT_NAME": event}.items()
           if value is not None}
    return _run_script(tmp_path, step["run"], env)


def _success_env() -> dict[str, str]:
    return dict.fromkeys(_fold_step()["env"], "success")


def test_fold_accepts_every_leg_succeeding(tmp_path: Path) -> None:
    result = _run_fold(tmp_path, _success_env())
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize("leg", _LEGS[:-1])
@pytest.mark.parametrize("outcome", ["failure", "cancelled", "skipped"])
def test_fold_refuses_every_unsuccessful_required_leg(tmp_path: Path, leg: str,
                                                      outcome: str) -> None:
    results = _success_env()
    results[_env_name(leg)] = outcome
    result = _run_fold(tmp_path, results)
    assert result.returncode == 1, result.stdout + result.stderr
    assert leg in result.stdout + result.stderr


@pytest.mark.parametrize("outcome,exit_code", [("failure", 1), ("cancelled", 1), ("skipped", 0)])
def test_fold_accepts_only_the_designed_freshness_skip(tmp_path: Path, outcome: str,
                                                       exit_code: int) -> None:
    results = _success_env()
    results[_env_name("base-freshness")] = outcome
    result = _run_fold(tmp_path, results)
    assert result.returncode == exit_code, result.stdout + result.stderr
    if exit_code:
        assert "base-freshness" in result.stdout + result.stderr


@pytest.mark.parametrize("event,exit_code", [
    ("push", 0), ("workflow_dispatch", 0), ("pull_request", 1), ("", 1), (None, 1),
])
def test_freshness_skip_exemption_needs_a_non_pull_request_event(
        tmp_path: Path, event: str | None, exit_code: int) -> None:
    results = _success_env()
    results[_env_name("base-freshness")] = "skipped"
    result = _run_fold(tmp_path, results, event)
    assert result.returncode == exit_code, result.stdout + result.stderr
    if exit_code:
        assert "base-freshness" in result.stdout + result.stderr


@pytest.mark.parametrize("leg", _LEGS)
@pytest.mark.parametrize("empty", [False, True])
def test_fold_refuses_unset_and_empty_results(tmp_path: Path, leg: str, empty: bool) -> None:
    results = _success_env()
    if empty:
        results[_env_name(leg)] = ""
    else:
        del results[_env_name(leg)]
    result = _run_fold(tmp_path, results)
    assert result.returncode == 1, result.stdout + result.stderr
    assert leg in result.stdout + result.stderr


def test_fold_honours_the_legacy_name_when_the_prefixed_one_is_unset(
        tmp_path: Path) -> None:
    env = _success_env()
    del env[_env_name("tests")]
    env["LEG_TESTS"] = "failure"
    result = _run_script(tmp_path, _fold_step()["run"], env)
    assert result.returncode == 1, result.stdout + result.stderr
    # Without the fallback the same leg would be reported as missing.
    assert "tests: failure" in result.stdout + result.stderr


def test_fold_prefers_the_prefixed_name_when_both_names_are_set(
        tmp_path: Path) -> None:
    env = _success_env()
    env["LEG_TESTS"] = "failure"
    result = _run_script(tmp_path, _fold_step()["run"], env)
    assert result.returncode == 0, result.stdout + result.stderr


def test_fold_reports_every_offending_leg(tmp_path: Path) -> None:
    result = _run_fold(tmp_path, dict.fromkeys(_fold_step()["env"], "failure"))
    assert result.returncode == 1, result.stdout + result.stderr
    for leg in _LEGS:
        assert leg in result.stdout + result.stderr


def _commit_file(tmp_path: Path, text: str) -> None:
    (tmp_path / "example.md").write_text(text, encoding="utf-8")
    for args in (["init", "-q"], ["config", "user.name", "CI test"],
                 ["config", "user.email", "ci@example.invalid"], ["add", "example.md"],
                 ["-c", "core.hooksPath=/dev/null", "commit", "-qm", "fixture"]):
        subprocess.run(["git", *args], cwd=tmp_path, check=True, capture_output=True)


@pytest.mark.parametrize("text,exit_code", [
    ("# Clean document\n", 0),
    ("<<<<<<< HEAD\n", 1),
    (">>>>>>> branch\n", 1),
    ("=======\n", 1),
    ("<<<<<<<\n", 1),
    (">>>>>>>\n", 1),
    ("========\n<<<<<<<prose\n>>>>>>>prose\n", 0),
])
def test_conflict_marker_scan_checks_tracked_markdown(
        tmp_path: Path, text: str, exit_code: int) -> None:
    _commit_file(tmp_path, text)
    step = _step("conflict-markers", "Check no tracked file carries a merge-conflict marker")
    result = _run_script(tmp_path, step["run"], {})
    assert result.returncode == exit_code, result.stdout + result.stderr
    if exit_code:
        assert f"example.md:1:{text.strip()}" in result.stdout
        assert "rebase" in result.stdout.lower()


def test_conflict_marker_scan_propagates_grep_error(tmp_path: Path) -> None:
    _commit_file(tmp_path, "# Clean document\n")
    shim = tmp_path / "git"
    shim.write_text('#!/bin/sh\n[ "$1" = grep ] || exit 99\nexit 2\n', encoding="utf-8")
    shim.chmod(0o755)
    step = _step("conflict-markers", "Check no tracked file carries a merge-conflict marker")
    result = _run_script(tmp_path, step["run"], {})
    assert result.returncode == 2, result.stdout + result.stderr
    assert "no marker was looked for" in result.stdout
