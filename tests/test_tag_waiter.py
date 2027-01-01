"""Execute the tag waiter's Bash and jq against isolated check-run responses."""
from functools import partial
import json
import os
from pathlib import Path
import subprocess

import pytest
import yaml

_REPO = Path(__file__).resolve().parent.parent
_REQUIRED = ("aggregate",)
_ENV = {"DOCS_HUB_REPO": "example/repository", "DOCS_HUB_SHA": "0" * 40}
_STARVED = {"conclusion": "cancelled", "runner_name": "", "steps": []}
_ACQUIRED = {"conclusion": "cancelled", "runner_name": "runner 7", "steps": [{"name": "Set up"}]}


def _check(name: str, conclusion: str | None = "success",
           status: str = "completed",
           html_url: str | None = None) -> dict[str, str | None]:
    return {"name": name, "status": status, "conclusion": conclusion, "html_url": html_url}


def _row(name: str, conclusion: str | None, run_id: int, job: int = 1,
         status: str = "completed") -> dict[str, str | None]:
    return _check(name, conclusion, status,
                  f"https://github.com/example/repository/actions/runs/{run_id}/job/{job}")


def _run(run_id: int, event: str) -> dict[str, str | int]:
    return {"id": run_id, "event": event}


_PASSED = [_check(name) for name in _REQUIRED]
_RUNNING = [_check(name, None, "in_progress") for name in _REQUIRED]


def _expect(code: int, phrase: str, tmp_path: Path, *polls: list[dict[str, str | None]],
            # At least 2 where a poll must run: SECONDS can end a 1-second loop before its first.
            deadline: int = 10, workflow_env: dict[str, str] | None = None,
            runs: list[dict[str, str | int]] | None = None,
            jobs: dict[int, dict] | None = None) -> subprocess.CompletedProcess[str]:
    """Run the step; each poll reads the next of `polls`, and the last one repeats."""
    with (_REPO / ".github/workflows/tag.yml").open(encoding="utf-8") as stream:
        workflow = yaml.safe_load(stream)
    step = next(step for step in workflow["jobs"]["release-readiness"]["steps"]
                if step.get("name") == "Wait for the other gates on this commit")
    script = tmp_path / "step.sh"
    script.write_text(step["run"], encoding="utf-8")
    gh = tmp_path / "gh"
    gh.write_text("""#!/usr/bin/env python3
import json
import os
from pathlib import Path
import subprocess
import sys
args = sys.argv[1:]
checks = 'repos/example/repository/commits/' + '0' * 40 + '/check-runs'
runs = 'repos/example/repository/actions/runs?head_sha=' + '0' * 40
jobs = {'repos/example/repository/actions/jobs/' + job: answer
        for job, answer in json.loads(os.environ['JOBS']).items()}
log = Path(__file__).with_name('requests')
with log.open('a') as stream:
    stream.write(' '.join(args).replace('\\n', ' ') + '\\n')
if runs in args:
    payload = os.environ.get('RUNS', '{"workflow_runs": []}')
elif checks in args:
    polls = json.loads(os.environ['POLLS'])
    poll = min(log.read_text().count(checks), len(polls))
    payload = json.dumps({'check_runs': polls[poll - 1]})
elif asked := jobs.keys() & set(args):
    payload = json.dumps(jobs[asked.pop()])
else:
    raise SystemExit('unexpected endpoint: ' + repr(args))
query = args[args.index('--jq') + 1]
result = subprocess.run(['jq', '-r', query], input=payload, text=True)
raise SystemExit(result.returncode)
""", encoding="utf-8")
    gh.chmod(0o755)
    env = {key: value for key, value in os.environ.items()
           if key not in {"REPO", "SHA", "DOCS_HUB_REPO", "DOCS_HUB_SHA"}}
    env["PATH"] = f"{tmp_path}:{os.environ['PATH']}"
    extra = {**(_ENV if workflow_env is None else workflow_env),
             "POLLS": json.dumps(polls), "JOBS": json.dumps(jobs or {})}
    if runs is not None:
        extra["RUNS"] = json.dumps({"workflow_runs": runs})
    result = subprocess.run(
        ["bash", "-e", str(script)], check=False, capture_output=True, text=True,
        timeout=deadline + 4,
        env={**env, **extra,
             "TAG_WAIT_DEADLINE_SECONDS": str(deadline),
             "TAG_WAIT_SLEEP_SECONDS": "0.05"},
    )
    assert result.returncode == code, result.stdout + result.stderr
    assert phrase in result.stderr
    return result


def test_a_runner_may_take_four_hours(tmp_path: Path):
    workflow = yaml.safe_load((_REPO / ".github/workflows/tag.yml").read_text(encoding="utf-8"))
    job = workflow["jobs"]["release-readiness"]
    wait = next(step["run"] for step in job["steps"]
                if step.get("name") == "Wait for the other gates on this commit")
    rows = ["in_progress\tnull\taggregate\tnull"] * 4 + ["completed\tsuccess\taggregate\tnull"]
    # Each sleep passes an hour; SECONDS is bash's own clock.
    script = ("hour=0\nsleep() { hour=$((hour + 1)); SECONDS=$((hour * 3600)); }\n"
              'gh() { case "$*" in *check-runs*) sed -n "$((hour + 1))p" rows ;; esac; }\n' + wait)
    (tmp_path / "rows").write_text("\n".join(rows) + "\n", encoding="utf-8")
    result = subprocess.run(["bash", "-e", "-c", script], check=False, capture_output=True,
                            text=True, timeout=30, cwd=tmp_path, env={**os.environ, **_ENV})
    assert result.returncode == 0, result.stdout + result.stderr
    assert job["timeout-minutes"] > 5 * 60


_tags = partial(_expect, 0, "")
_refuses = partial(_expect, 1, "Refusing to tag")
_times_out = partial(_expect, 1, "Timed out")


def test_all_required_checks_succeed(tmp_path: Path):
    _tags(tmp_path, _PASSED)


@pytest.mark.parametrize("workflow_env", [
    _ENV,
    {"REPO": "example/repository", "SHA": "0" * 40},
    {**_ENV, "REPO": "example/legacy", "SHA": "1" * 40},
    {"DOCS_HUB_REPO": "", "DOCS_HUB_SHA": "",
     "REPO": "example/repository", "SHA": "0" * 40},
])
def test_workflow_env_prefers_prefix_and_accepts_legacy(tmp_path: Path,
                                                        workflow_env: dict[str, str]):
    _tags(tmp_path, _PASSED, workflow_env=workflow_env)


@pytest.mark.parametrize("checks", [
    *([_check(name) for name in _REQUIRED if name != missing] for missing in _REQUIRED),
    [_check("tests / suites (3.15, 16)")],
    [_row("security-review", "success", 1)],
    _RUNNING,
])
def test_missing_or_running_required_check_waits_until_deadline(
        tmp_path: Path, checks: list[dict[str, str | None]]):
    _times_out(tmp_path, checks, runs=[_run(1, "push")], deadline=2)


@pytest.mark.parametrize("conclusion", ["skipped", "failure", "cancelled", "timed_out", "neutral"])
def test_required_check_must_succeed(tmp_path: Path, conclusion: str):
    _refuses(tmp_path, [_check(name, conclusion) for name in _REQUIRED])


@pytest.mark.parametrize("extra", [
    [_check("tag", "failure"), _check("tag")],
    [_check("release-readiness", "failure")],
    [_check("release-readiness", "failure"), _check("tag", "failure")],
    [_check("security-review")],
    [_check("tests / suites (3.15, 16)")],
])
def test_exempt_and_successful_extra_checks_are_allowed(
        tmp_path: Path, extra: list[dict[str, str | None]]):
    _tags(tmp_path, _PASSED + extra)


@pytest.mark.parametrize("aggregate_status", [None, "in_progress"])
@pytest.mark.parametrize("conclusion", ["failure", "cancelled"])
def test_nested_failure_refuses_before_aggregate_completes(
        tmp_path: Path, aggregate_status: str | None, conclusion: str):
    checks = [_check("tests / suites (3.15, 16)", conclusion)]
    if aggregate_status is not None:
        checks.append(_check("aggregate", None, aggregate_status))
    _refuses(tmp_path, checks)


@pytest.mark.parametrize("name,conclusion", [
    ("security-review", "failure"), ("security-review", "cancelled"),
    ("security-review", "timed_out"), ("tag-security", "failure"),
    ("release-readiness-security", "failure"),
])
def test_additional_failed_check_refuses(tmp_path: Path, name: str, conclusion: str):
    _refuses(tmp_path, _PASSED + [_check(name, conclusion)])


def test_timeout_reports_the_last_poll(tmp_path: Path):
    _expect(1, "\n    in_progress\tnull\taggregate\tnull\n", tmp_path, _RUNNING, deadline=2)


def test_timeout_after_a_poll_with_no_checks_says_a_poll_ran(tmp_path: Path):
    result = _expect(1, "Checks reported by the last poll:", tmp_path, [], deadline=2)
    assert "No poll ran before the deadline." not in result.stderr


def test_timeout_before_any_poll_says_none_ran(tmp_path: Path):
    # An inherited runs variable must not pass for a poll's output.
    result = _expect(1, "No poll ran before the deadline.", tmp_path, _PASSED, deadline=0,
                     workflow_env={**_ENV, "runs": "inherited"})
    assert "Reported checks:" not in result.stdout


def test_push_produced_checks_are_judged(tmp_path: Path):
    _tags(tmp_path, _PASSED, runs=[_run(1, "push")])


@pytest.mark.parametrize("event,name", [("push", "security-review"),
                                        ("pull_request", "security-review"),
                                        ("push", "aggregate")])
def test_failed_push_and_pull_request_checks_refuse(tmp_path: Path, event: str, name: str):
    checks = [_check(required) for required in _REQUIRED if name != "aggregate"]
    checks.append(_row(name, "failure", 2))
    _refuses(tmp_path, checks, runs=[_run(1, "push"), _run(2, event)])


@pytest.mark.parametrize("event,conclusion,status", [
    ("issue_comment", "failure", "completed"), ("issue_comment", "cancelled", "completed"),
    ("issue_comment", None, "in_progress"), ("schedule", "failure", "completed"),
])
def test_rows_of_other_events_are_skipped(tmp_path: Path, event: str,
                                          conclusion: str | None, status: str):
    _tags(tmp_path, _PASSED + [_row("claim", conclusion, 11, status=status)],
          runs=[_run(11, event)], jobs={1: _STARVED})


@pytest.mark.parametrize("url,run_id", [
    ("https://github.com/example/repository/runs/11/job/1", 11),
    ("https://github.com/example/repository/actions/runs/99/job/1", 99),
])
def test_unidentified_rows_are_judged(tmp_path: Path, url: str, run_id: int):
    # Fail closed: a row whose run has no /actions/runs/<id> in its html_url, or an id the
    # runs listing never returned, is judged even when an identified push run exists.
    _refuses(tmp_path, _PASSED + [_check("security-review", "failure", html_url=url)],
             runs=[_run(run_id, "push")])


_LEG = _row("macos", "cancelled", 1, 5)
_FOLD = _row("aggregate", "failure", 1, 6)


@pytest.mark.parametrize("runner_name", ["", None])
def test_starved_legs_are_waited_out_until_a_rerun_passes(tmp_path: Path, runner_name: str | None):
    second, job = _row("macos 2", "cancelled", 1, 9), {**_STARVED, "runner_name": runner_name}
    _tags(tmp_path, [_LEG, second], [_FOLD, _LEG, second], [_row("macos", None, 1, 7, "queued")],
          [_row(name, "success", 1, 7) for name in ("macos", "macos 2", "aggregate")],
          runs=[_run(1, "push")], jobs={5: job, 9: job})
    requests = (tmp_path / "requests").read_text(encoding="utf-8")
    assert (requests.count("/check-runs"), requests.count("/actions/jobs/")) == (4, 2)


def test_a_starved_leg_nobody_reruns_times_out(tmp_path: Path):
    result = _times_out(tmp_path, [_LEG, _FOLD], runs=[_run(1, "push")], jobs={5: _STARVED},
                        deadline=2)
    assert "\tmacos\t" in result.stderr and "never given a runner" in result.stdout


@pytest.mark.parametrize("beside", [
    _row("speed", "cancelled", 1, 7), _row("lint", "failure", 1, 7),
    _row("aggregate", "failure", 2, 7), _row("aggregate", "timed_out", 1, 7),
    _check("aggregate", "failure"), _check("external", "cancelled"),
])
def test_a_starved_leg_excuses_only_the_fold_of_its_run(tmp_path: Path,
                                                        beside: dict[str, str | None]):
    _refuses(tmp_path, [_LEG, beside], runs=[_run(1, "push"), _run(2, "push")],
             jobs={5: _STARVED, 7: _ACQUIRED})


@pytest.mark.parametrize("job", [{**_ACQUIRED, "steps": []}, {**_ACQUIRED, "runner_name": ""}])
def test_a_leg_with_a_runner_or_steps_is_not_starved(tmp_path: Path, job: dict):
    _refuses(tmp_path, [_LEG, _FOLD], runs=[_run(1, "push")], jobs={5: job})


def test_no_job_is_read_when_nothing_is_cancelled(tmp_path: Path):
    _refuses(tmp_path, [_row("macos", "success", 1, 5), _FOLD], runs=[_run(1, "push")])
    assert "/actions/jobs/" not in (tmp_path / "requests").read_text(encoding="utf-8")
