"""scripts/ci/rerun_unacquired.py over jobs shaped like the attempt-jobs API's."""
from __future__ import annotations

import importlib.util
import json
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
with (_SCRIPT.parents[2] / ".github/workflows/ci-gate.yml").open(encoding="utf-8") as _stream:
    [_FOLD] = [step["name"] for step in yaml.safe_load(_stream)["jobs"]["aggregate"]["steps"]]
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
