"""A stalled test ends its run, naming itself, before the CI step limit."""
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

pytestmark = pytest.mark.portable

_REPO = Path(__file__).resolve().parent.parent
_STALLED = """import time


def test_sleeps_past_the_limit():
    time.sleep(60)
"""


def test_a_stalled_test_exits_and_names_itself(tmp_path: Path) -> None:
    stalled = tmp_path / "test_stalled.py"
    stalled.write_text(_STALLED, encoding="utf-8")
    result = subprocess.run(
        [sys.executable, "-m", "pytest", "-c", str(_REPO / "pyproject.toml"),
         "--rootdir", str(tmp_path), "-o", "faulthandler_timeout=1", str(stalled)],
        cwd=tmp_path, check=False, capture_output=True, text=True, timeout=30,
    )
    output = result.stdout + result.stderr
    assert result.returncode != 0, output
    assert "Timeout" in output, output
    assert "in test_sleeps_past_the_limit" in output, output


def test_the_per_test_limit_fits_inside_each_pytest_step_and_job(
        pytestconfig: pytest.Config) -> None:
    limit = float(pytestconfig.getini("faulthandler_timeout"))
    assert limit > 0
    workflow = yaml.safe_load(
        (_REPO / ".github/workflows/tests.yml").read_text(encoding="utf-8"))
    # The Python jobs' ratchet steps run pytest; app-js runs the same action under node.
    steps = {
        name: (job, step)
        for name, job in workflow["jobs"].items()
        if any(s.get("uses", "").startswith("actions/setup-python@") for s in job["steps"])
        for step in job["steps"]
        if step.get("uses", "").partition("@")[0] == "Nitjsefnie-Actions/test-ratchet/run"
    }
    assert set(steps) == {"suites", "portable"}
    for name, (job, step) in steps.items():
        step_limit = step.get("timeout-minutes")
        assert step_limit is not None, name
        assert limit < step_limit * 60, (name, limit, step_limit)
        assert step_limit < job["timeout-minutes"], (name, step_limit, job["timeout-minutes"])
