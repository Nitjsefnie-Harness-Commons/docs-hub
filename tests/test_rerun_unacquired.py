"""scripts/ci/rerun_unacquired.py over jobs shaped like the attempt-jobs API's,
and the rerun-unacquired workflow step that acts on its verdict."""
from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

_SCRIPT = Path(__file__).resolve().parents[1] / "scripts/ci/rerun_unacquired.py"
_SPEC = importlib.util.spec_from_file_location("rerun_unacquired", _SCRIPT)
assert _SPEC is not None and _SPEC.loader is not None
_MODULE = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(_MODULE)
_GATE = yaml.safe_load((_SCRIPT.parents[2] / ".github/workflows/ci-gate.yml").read_text("utf-8"))
[_FOLD] = [step["name"] for step in _GATE["jobs"]["aggregate"]["steps"]]
RERUN, NO, UNDECIDED, MAC = 3, 0, 2, "tests / portable (macos-15, 3.14)"


def _steps(*conclusions: str, middle: str = "Run tests") -> list[dict]:
    return [{"name": name, "status": "completed", "conclusion": conclusion, "number": number}
            for number, (name, conclusion)
            in enumerate(zip(("Set up job", middle, "Complete job"), conclusions), 1)]


def _job(name: str, conclusion: str = "success", **fields: object) -> dict:
    return {"name": name, "status": "completed", "conclusion": conclusion, "run_attempt": 1,
            "runner_name": "GitHub Actions 1", "steps": _steps("success", conclusion), **fields}


def _agg(*steps: str, conclusion: str = "failure", name: str = "aggregate") -> dict:
    return _job(name, conclusion, steps=_steps(*steps, middle=_FOLD))


def _pages(*pages: list[dict], total: int | None = None) -> str:
    total = sum(map(len, pages)) if total is None else total
    return "".join(json.dumps({"total_count": total, "jobs": jobs}) for jobs in pages)


GREEN, STARVED = _job("lint"), _job(MAC, "cancelled", runner_name="", steps=[])
PAIR, FOLDED = [GREEN, STARVED], _agg("success", "failure", "success")
BASE, TOOK, AGG = [*PAIR, FOLDED], f"no runner took {MAC}", "aggregate concluded"
UND = "rerun-unacquired: could not decide: "
ROWS = {  # jobs (or the raw --jobs text), exit status, reason, run conclusion, attempt
    "attempt 1": (BASE, RERUN, TOOK),
    "attempt 2": (BASE, RERUN, TOOK, "failure", 2),
    "attempt 3": (BASE, NO, "attempt 3 ", "failure", 3),
    "run success": (BASE, NO, "the run concluded success", "success"),
    "run cancelled": (BASE, NO, "the run concluded cancelled", "cancelled"),
    "no unacquired job": ([GREEN, FOLDED], NO, "no job was cancelled before"),
    "cancelled with a runner": ([GREEN, {**STARVED, "runner_name": "x"}, FOLDED], NO, f"{MAC} con"),
    "cancelled with steps": ([GREEN, {**STARVED, "steps": _steps("success")}, FOLDED], NO, MAC),
    "failed, no runner or steps": ([GREEN, {**STARVED, "conclusion": "failure"}, FOLDED], NO, MAC),
    "runner_name null": ([GREEN, {**STARVED, "runner_name": None}, FOLDED], RERUN, TOOK),
    "another job failed": ([*BASE, _job("suites", "failure")], NO, "suites concluded failure"),
    "a job timed out": ([*BASE, _job("speed", "timed_out")], NO, "speed concluded timed_out"),
    "aggregate after a failed step": ([*PAIR, _agg("failure", "failure")], NO, f"{AGG} failure"),
    "aggregate fold step passed": ([*PAIR, _agg("success", "success")], NO, f"{AGG} failure"),
    "aggregate failing after the fold": ([*PAIR, _agg("success", "failure", "failure")], NO, AGG),
    "aggregate later step skipped": ([*PAIR, _agg("success", "failure", "skipped")], RERUN, TOOK),
    "aggregate timed out": ([*PAIR, _agg("success", "failure", conclusion="timed_out")], NO,
                            f"{AGG} timed_out"),
    "a fold-shaped other job": ([*BASE, _agg("success", "failure", name="x / aggregate")], NO,
                                f"x / {AGG} failure"),
    "aggregate failing at another step": ([*PAIR, _job("aggregate", "failure")], NO, AGG),
    "skipped job": ([*BASE, _job("freshness", "skipped", runner_name=None, steps=[])], RERUN, TOOK),
    "two unacquired jobs": ([*BASE, {**STARVED, "name": "b"}], RERUN, f"{TOOK}, b"),
    "unacquired job on page 2": (_pages([GREEN, FOLDED], [STARVED]), RERUN, TOOK),
    "blocking job on page 2": (_pages(PAIR, [FOLDED, _job("x", "failure")]), NO, "x concluded"),
    "a page missing": (_pages(PAIR, total=3), UNDECIDED, UND),
    "runner_name absent": (_pages([{k: v for k, v in STARVED.items() if k != "runner_name"}]),
                           UNDECIDED, UND),
    "a job from another attempt": (_pages([{**STARVED, "run_attempt": 2}]), UNDECIDED, UND),
    "empty": ("", UNDECIDED, UND),
    "not JSON": ('{"total_count": 3, "jobs": [', UNDECIDED, UND),
    "a non-integer attempt": (_pages(BASE), UNDECIDED, "invalid int value", "failure", "one"),
}


@pytest.mark.parametrize("row", ROWS.values(), ids=ROWS.keys())
def test_the_decision(tmp_path: Path, capsys: pytest.CaptureFixture[str], row: tuple) -> None:
    jobs, expected, reason, conclusion, attempt = (*row, *("failure", 1)[len(row) - 3:])
    text = jobs if isinstance(jobs, str) else _pages([{**j, "run_attempt": attempt} for j in jobs])
    (tmp_path / "jobs.json").write_text(text, encoding="utf-8")
    try:
        code = _MODULE.main(["--conclusion", conclusion, "--attempt", str(attempt),
                             "--jobs", str(tmp_path / "jobs.json")])
    except SystemExit as stop:
        code = stop.code
    out, err = capsys.readouterr()
    if expected == UNDECIDED:
        assert (code, out) == (expected, "") and reason in err
    else:
        assert (code, err) == (expected, "") and out.count("\n") == 1 and reason in out
        assert out.startswith(f"rerun-unacquired: {'rerun' if code == RERUN else 'no rerun'}: ")


def test_the_script_runs_isolated(tmp_path: Path) -> None:
    (tmp_path / "jobs.json").write_text(_pages(BASE), encoding="utf-8")
    done = subprocess.run([sys.executable, "-I", _SCRIPT, "--conclusion", "failure", "--attempt",
                           "1", "--jobs", tmp_path / "jobs.json"], capture_output=True, text=True,
                          check=False)
    assert (done.returncode, done.stderr) == (RERUN, "")
    assert done.stdout == f"rerun-unacquired: rerun: {TOOK}\n"


def _rerun_workflow() -> tuple[dict, dict, dict]:
    path = _SCRIPT.parents[2] / ".github/workflows/rerun-unacquired.yml"
    workflow = yaml.safe_load(path.read_text(encoding="utf-8"))
    [job] = workflow["jobs"].values()
    [step] = [step for step in job["steps"] if "run" in step]
    return workflow, job, step


def test_the_workflow_acts_only_on_a_failed_gate_run() -> None:
    workflow, job, step = _rerun_workflow()
    # PyYAML reads the unquoted `on` key as True.
    assert workflow[True] == {"workflow_run": {"workflows": [_GATE["name"]],
                                               "types": ["completed"]}}
    assert (workflow["permissions"], workflow["concurrency"]) == ({}, {
        "group": "rerun-unacquired-${{ github.event.workflow_run.id }}",
        "cancel-in-progress": False})
    assert job["permissions"] == {"actions": "write", "contents": "read"}
    assert 0 < job["timeout-minutes"] <= 10
    assert sorted(part.strip() for part in job["if"].split("&&")) == [
        "github.event.workflow_run.conclusion == 'failure'",
        "github.event.workflow_run.run_attempt < 3"]
    assert step["env"]["GH_TOKEN"] == "${{ github.token }}" and "${{" not in step["run"]


_URL, _RUNS = "repos/o/r/actions/runs/4242/attempts/2/jobs", "repos/o/r/actions/workflows/77/runs"
_EVENT = {"${{ github.token }}": "t", "${{ github.repository }}": "o/r",
          "${{ github.event.workflow_run.id }}": "4242",
          "${{ github.event.workflow_run.run_attempt }}": "2",
          "${{ github.event.workflow_run.head_branch }}": "feat/x",
          "${{ github.event.workflow_run.head_repository.full_name }}": "f/r",
          "${{ github.event.workflow_run.workflow_id }}": "77"}
_GH = """#!/usr/bin/env python3
import os, subprocess, sys
args = sys.argv[1:]
with open(os.environ["STUB_LOG"], "a", encoding="utf-8") as log:
    print(*args, file=log)
if args[:2] == ["run", "rerun"]:
    sys.exit(0)
fresh, jq = "Cache-Control: no-cache", args[args.index("--jq") + 1] if "--jq" in args else ""
rest = set(args) - {"api", "-H", "--header", fresh, "-X", "--method", "-f", "-F", "--jq", jq}
if args[0] == "api" and fresh in args and os.environ["STUB_FAIL"] not in args:
    if rest == {"GET", *os.environ["STUB_QUERY"].split()}:
        sys.exit(subprocess.run(["jq", "-r", jq], input=os.environ["STUB_RUNS"], check=False,
                                text=True).returncode)
    if rest - {"--paginate"} == {os.environ["STUB_URL"]} and not jq:
        pages = os.environ["STUB_PAGES"].splitlines()
        sys.exit(print("".join(pages if "--paginate" in args else pages[:1])))
sys.exit("stand-in gh refused: " + " ".join(args))
"""
_SPLIT = ([GREEN, FOLDED], [STARVED])
STEP_ROWS = {  # pages gh serves (None: gh fails; an int: the module's exit), conclusion,
    # outcome, event, the head fork's runs below a newer base-repo run (None: the read fails)
    "re-run": (_SPLIT, "failure", "rerun"),
    "a test failed": (([*BASE, _job("suites", "failure")],), "failure", "done"),
    "the run succeeded": ((BASE,), "success", "done"),
    "no listing": ((), "failure", "red"),
    "the listing failed": (None, "failure", "red"),
    "module exit 1": (1, "failure", "red"),
    "a newer run of the branch": (_SPLIT, "failure", "skip", "workflow_dispatch", [4343, 4242]),
    "a master push": (_SPLIT, "failure", "rerun", "push", [4343]),
    "the runs read failed": (_SPLIT, "failure", "red", "pull_request", None),
    "the run unlisted": (_SPLIT, "failure", "red", "pull_request", []),
}


@pytest.mark.parametrize("row", STEP_ROWS.values(), ids=STEP_ROWS.keys())
def test_the_workflow_step(tmp_path: Path, row: tuple) -> None:
    pages, conclusion, outcome, kind, runs = (*row, "pull_request", [4242])[:5]
    step = _rerun_workflow()[2]
    workspace, poison = _SCRIPT.parents[2], tmp_path / "poison"
    if isinstance(pages, int):
        (tmp_path / "scripts/ci").mkdir(parents=True)
        (tmp_path / _SCRIPT.relative_to(workspace)).write_text(f"raise SystemExit({pages})\n",
                                                               encoding="utf-8")
        workspace, pages = tmp_path, ()
    poison.mkdir()
    (poison / "json.py").write_text("raise RuntimeError('not isolated')\n", encoding="utf-8")
    (tmp_path / "gh").write_text(_GH, encoding="utf-8")
    (tmp_path / "gh").chmod(0o755)
    (tmp_path / "step.sh").write_text(step["run"], encoding="utf-8")
    served, event = pages or (), {**_EVENT, "${{ github.event.workflow_run.conclusion }}":
                                  conclusion, "${{ github.event.workflow_run.event }}": kind}
    env = {key: value for key, value in os.environ.items()
           if not key.startswith(("DOCS_HUB_", "STUB_"))}
    env.update({name: event[value] for name, value in step["env"].items()},
               PATH=f"{tmp_path}{os.pathsep}{env['PATH']}", RUNNER_TEMP=str(tmp_path),
               GITHUB_WORKSPACE=str(workspace), PYTHONPATH=str(poison), STUB_URL=_URL,
               STUB_LOG=str(tmp_path / "gh.log"),
               STUB_FAIL=_URL if pages is None else _RUNS if runs is None else "",
               STUB_QUERY=f"{_RUNS} event={kind} branch=feat/x per_page=100",
               STUB_RUNS=json.dumps({"workflow_runs": [
                   {"id": run, "head_repository": {"full_name": "o/r" if run == 9 else "f/r"}}
                   for run in [9, *(runs or ())]]}),
               STUB_PAGES="\n".join(_pages([{**j, "run_attempt": 2} for j in page],
                                           total=sum(map(len, served))) for page in served))
    done = subprocess.run(["bash", "-e", str(tmp_path / "step.sh")], cwd=tmp_path, env=env,
                          capture_output=True, text=True, timeout=30, check=False)
    calls = (tmp_path / "gh.log").read_text(encoding="utf-8").splitlines()
    assert (done.returncode, calls[0].split()[0]) == (int(outcome == "red"), "api"), done.stderr
    assert [call for call in calls if call.startswith("run ")] == (
        ["run rerun 4242 --failed --repo o/r"] if outcome == "rerun" else [])
    assert (outcome == "skip") == ("run 4343 is newer" in done.stdout)
