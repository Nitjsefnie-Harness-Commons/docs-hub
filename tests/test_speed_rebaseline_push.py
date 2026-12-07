"""speed-rebaseline.yml's push step, executed under bash -e against a local bare remote.

ssh is replaced at the boundary as in tests/test_ratchet_push.py: stand-in
ssh-agent and ssh-add, and git's insteadOf turning the GitHub URL into a path.
"""
# pylint: disable=protected-access  # Shares the sibling workflow suites' harnesses.
from __future__ import annotations

import json
import os
import shlex
import subprocess
import sys
from pathlib import Path

import pytest

import test_ratchet_push as rp
import test_release_chain as rc
import test_speed_pins as sp
import test_speed_rebaseline as sr
import test_speed_workflow as sw

_BRANCH, _NEW_PINS = sr._BRANCH, sr._NEW_PINS
_TOOLCHAIN = {"image": "python:3.15.1-slim-trixie@sha256:" + "1" * 64, "lock_sha256": "ab" * 32,
              "python": "3.15.1", "valgrind": "valgrind-3.24.0"}
_COUNTS = {"service.publish": 1_000_000, "service.list": 2_000_000,
           "service.versions": 3_000_000, "cli.transfer": 4_000_000, "cli.text": 5_000_000}
_BUMPED = {**_TOOLCHAIN, "image": "python:3.15.2-slim-trixie@sha256:" + "2" * 64,
           "valgrind": "valgrind-3.25.0"}
_RAISED = {**_COUNTS, "service.publish": 1_100_000, "cli.text": 4_900_000}
_DECLARATIONS = [
    f'Budget-Raise: .github/speed-budget.json toolchain.image "{_TOOLCHAIN["image"]}" -> '
    f'"{_BUMPED["image"]}"',
    'Budget-Raise: .github/speed-budget.json toolchain.valgrind "valgrind-3.24.0" -> '
    '"valgrind-3.25.0"',
    'Budget-Raise: .github/speed-budget.json workloads["service.publish"] 1000000 -> 1100000']


def _budget(toolchain: dict[str, str], counts: dict[str, int]) -> str:
    budget = {"schema_version": 1, "counter": "cachegrind-ir", "tolerance_pct": 0.5,
              "toolchain": toolchain, "workloads": counts}
    return json.dumps(budget, indent=2, sort_keys=True) + "\n"


def _commit(repo: Path, message: str, files: dict[str, str]) -> None:
    for rel, text in files.items():
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text(text, encoding="utf-8")
    for command in (["add", "."], ["commit", "-q", "-m", message]):
        subprocess.run(["git", "-C", str(repo), *command], check=True, capture_output=True,
                       env={**os.environ, **rp._GIT_IDENTITY})


def _seed(tmp_path: Path, *branch_commits: dict[str, str]) -> tuple[Path, str, str]:
    """A bare origin: master, and the pull request branch bumping the image. Both
    trees carry a speed.py and json.py that fail if the push step ran them."""
    seed, origin = tmp_path / "seed", tmp_path / "origin/example/repository.git"
    seed.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "master", str(seed)], check=True)
    shadow = 'raise SystemExit("the fetched tree ran")\n'
    _commit(seed, "seed", {".github/speed-budget.json": _budget(_TOOLCHAIN, _COUNTS),
                           "docker/speed/packages.json": sp.FILE, "json.py": shadow,
                           "scripts/ci/speed.py": shadow, "scripts/ci/speed_pins.py": shadow,
                           "docker/speed/Dockerfile": f"FROM {_TOOLCHAIN['image']}\n"})
    rp._git(seed, "checkout", "-q", "-b", _BRANCH)
    for files in ({"docker/speed/Dockerfile": f"FROM {_BUMPED['image']}\n"}, *branch_commits):
        _commit(seed, "bump the speed image", files)
    subprocess.run(["git", "clone", "-q", "--bare", str(seed), str(origin)], check=True)
    return origin, rp._git(origin, "rev-parse", "master"), rp._git(origin, "rev-parse", _BRANCH)


def _artifact(tmp_path: Path, pins: str = _NEW_PINS, toolchain: dict[str, str] | None = None,
              counts: dict[str, int] | None = None) -> None:
    data = tmp_path / "data"
    data.mkdir()
    (data / "packages.json").write_text(pins, encoding="utf-8")
    (data / "measurement.json").write_text(json.dumps({
        "schema_version": 1, "base_sha": "c" * 40, "toolchain": toolchain or _BUMPED,
        "counts": counts or _RAISED, "wall_seconds": {}}), encoding="utf-8")


def _push(tmp_path: Path, sha: str, key: str = "test-key") -> subprocess.CompletedProcess[str]:
    script, bin_dir, home, poison = (tmp_path / name for name in ("push.sh", "bin", "home",
                                                                  "poison"))
    script.write_text(sr._step("push", sr._PUSH)["run"], encoding="utf-8", newline="\n")
    for directory in (bin_dir, home, poison):
        directory.mkdir()
    sw._stub(bin_dir / "ssh-agent", tmp_path / "ssh.log",
             "#!/usr/bin/env bash\nprintf 'SSH_AUTH_SOCK=%s; export SSH_AUTH_SOCK;\\n"
             "SSH_AGENT_PID=%s; export SSH_AGENT_PID;\\n' \"$PWD/agent.sock\" \"$$\"\n")
    sw._stub(bin_dir / "ssh-add", tmp_path / "ssh.log", "#!/usr/bin/env bash\nexit 0\n")
    # A python3 started while the deploy key is still exported fails the step.
    sw._stub(bin_dir / "python3", tmp_path / "ssh.log",
             '#!/bin/sh\nif [ "${DOCS_HUB_MASTER_PUSH_DEPLOY_KEY+x}" ]; then exit 91; fi\n'
             f'exec {shlex.quote(sys.executable)} "$@"\n')
    (poison / "json.py").write_text('raise RuntimeError("poisoned json")\n', encoding="utf-8")
    (home / ".gitconfig").write_text(
        f'[url "{tmp_path / "origin"}/"]\n\tinsteadOf = git@github.com:\n', encoding="utf-8")
    env = {key: value for key, value in os.environ.items()
           if not key.startswith(("GIT_", "DOCS_HUB_")) and key not in {
               "REPO", "XDG_CONFIG_HOME"}}
    return subprocess.run(
        [rp._bash(), "-e", str(script)], cwd=tmp_path, check=False, capture_output=True,
        text=True, timeout=120,
        env={**env, "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}", "HOME": str(home),
             "RUNNER_TEMP": str(tmp_path), "GITHUB_STEP_SUMMARY": str(tmp_path / "summary"),
             "PYTHONPATH": str(poison), "DOCS_HUB_MASTER_PUSH_DEPLOY_KEY": key,
             "DOCS_HUB_REPO": "example/repository", "DOCS_HUB_BRANCH": _BRANCH,
             "DOCS_HUB_SHA": sha, "DOCS_HUB_DEFAULT_BRANCH": "master",
             "DOCS_HUB_DATA": str(tmp_path / "data"), "DOCS_HUB_TRUSTED": str(rc._REPO)})


def _landed(origin: Path, master: str) -> list[tuple[str, list[str]]]:
    """Each commit the branch holds past master, oldest first: subject, files."""
    shas = rp._git(origin, "rev-list", "--reverse", f"{master}..{_BRANCH}").splitlines()
    return [(rp._git(origin, "log", "-1", "--format=%s", sha), rp._git(
        origin, "diff-tree", "--no-commit-id", "--name-only", "-r", sha).splitlines())
        for sha in shas]


_PINS_COMMIT = ("ci(speed): move the apt snapshot and pins to the new speed image's",
                ["docker/speed/packages.json"])
_BUDGET_COMMIT = ("chore(speed): rebaseline the speed budget for the new toolchain",
                  [".github/speed-budget.json"])
_BUMP = ("bump the speed image", ["docker/speed/Dockerfile"])


def test_a_toolchain_bump_lands_a_pins_commit_then_a_declared_rebaseline(
        tmp_path: Path) -> None:
    origin, master, head = _seed(tmp_path)
    _artifact(tmp_path)
    done = _push(tmp_path, head)
    assert done.returncode == 0, done.stdout + done.stderr
    assert _landed(origin, master) == [_BUMP, _PINS_COMMIT, _BUDGET_COMMIT]
    assert rp._git(origin, "log", "-1", "--format=%b", _BRANCH).splitlines() == _DECLARATIONS
    assert rp._git(origin, "log", "-2", "--format=%an <%ae>", _BRANCH).splitlines() == [
        "github-actions[bot] <41898282+github-actions[bot]@users.noreply.github.com>"] * 2
    assert rp._git(origin, "show", f"{_BRANCH}:docker/speed/packages.json") + "\n" == _NEW_PINS
    assert rp._git(origin, "show", f"{_BRANCH}:.github/speed-budget.json") + "\n" == _budget(
        _BUMPED, _RAISED)
    # The window's own gate accepts the commit as a pull request would carry it.
    clone = tmp_path / "check"
    subprocess.run(["git", "clone", "-q", str(origin), str(clone)], check=True)
    judged = subprocess.run(
        [sys.executable, str(rc._REPO / "scripts/ci/budget_raise.py"), "--event",
         "pull_request", "--base", master, "--head", rp._git(origin, "rev-parse", _BRANCH)],
        cwd=clone, check=False, capture_output=True, text=True)
    assert judged.returncode == 0, judged.stdout + judged.stderr
    assert f"not relaxed against merge base {master}" in judged.stdout


def test_unchanged_pins_land_the_rebaseline_alone(tmp_path: Path) -> None:
    origin, master, head = _seed(tmp_path)
    _artifact(tmp_path, pins=sp.FILE)
    done = _push(tmp_path, head)
    assert done.returncode == 0, done.stdout + done.stderr
    assert _landed(origin, master) == [_BUMP, _BUDGET_COMMIT]


def test_moved_pins_under_an_unchanged_budget_land_the_pins_commit_alone(
        tmp_path: Path) -> None:
    origin, master, head = _seed(tmp_path)
    _artifact(tmp_path, toolchain=_TOOLCHAIN, counts=_COUNTS)
    done = _push(tmp_path, head)
    assert done.returncode == 0, done.stdout + done.stderr
    assert _landed(origin, master) == [_BUMP, _PINS_COMMIT]


def test_nothing_to_change_pushes_nothing_and_says_so(tmp_path: Path) -> None:
    origin, _, head = _seed(tmp_path)
    _artifact(tmp_path, pins=sp.FILE, toolchain=_TOOLCHAIN, counts=_COUNTS)
    done = _push(tmp_path, head)
    assert done.returncode == 0, done.stdout + done.stderr
    assert rp._git(origin, "rev-parse", _BRANCH) == head
    assert "nothing to push" in (tmp_path / "summary").read_text(encoding="utf-8")


def _refused(tmp_path: Path, origin: Path, head: str, sha: str, complaint: str,
             key: str = "test-key") -> None:
    done = _push(tmp_path, sha, key)
    assert done.returncode != 0
    assert complaint in done.stderr, done.stdout + done.stderr
    assert rp._git(origin, "rev-parse", _BRANCH) == head


def test_an_empty_deploy_key_is_refused_before_anything_is_fetched(tmp_path: Path) -> None:
    origin, _, head = _seed(tmp_path)
    _artifact(tmp_path)
    _refused(tmp_path, origin, head, head, "missing its secret", key="")
    assert not (tmp_path / "rebaseline-repo").exists()


def test_a_head_that_moved_since_the_measurement_is_refused(tmp_path: Path) -> None:
    origin, master, head = _seed(tmp_path, {"README": "later\n"})
    _artifact(tmp_path)
    measured = rp._git(origin, "rev-parse", f"{head}^")
    assert measured != master
    _refused(tmp_path, origin, head, measured, "the pull request head moved; dispatch again")


def test_a_branch_that_already_rebaselined_is_refused(tmp_path: Path) -> None:
    origin, _, head = _seed(tmp_path, {".github/speed-budget.json": _budget(_BUMPED, _COUNTS)})
    _artifact(tmp_path)
    _refused(tmp_path, origin, head, head, "Keep exactly one rebaseline commit")


@pytest.mark.parametrize("pins, measurement", [
    ('{"snapshot": "latest", "valgrind": "1", "libc6-dbg": "2"}\n', True), (_NEW_PINS, False)])
def test_an_artifact_without_its_payload_is_refused(
        tmp_path: Path, pins: str, measurement: bool) -> None:
    origin, _, head = _seed(tmp_path)
    _artifact(tmp_path, pins=pins)
    if not measurement:
        (tmp_path / "data/measurement.json").unlink()
    _refused(tmp_path, origin, head, head, "speed-pins: " if measurement else "measurement")


def test_a_rejected_push_fails_the_step(tmp_path: Path) -> None:
    origin, _, head = _seed(tmp_path)
    _artifact(tmp_path)
    hook = origin / "hooks/pre-receive"
    hook.write_text("#!/bin/sh\necho refused by the remote >&2\nexit 1\n", encoding="utf-8")
    hook.chmod(0o755)
    _refused(tmp_path, origin, head, head, "refused by the remote")


def test_the_deploy_key_leaves_the_environment_before_any_python_runs() -> None:
    lines = [line.strip() for line in sr._step("push", sr._PUSH)["run"].splitlines()]
    loaded = next(i for i, line in enumerate(lines) if line.startswith("ssh-add"))
    unset = lines.index("unset DOCS_HUB_MASTER_PUSH_DEPLOY_KEY")
    python = next(i for i, line in enumerate(lines) if "python3" in line)
    assert loaded < unset < python
    assert not any("MASTER_PUSH_DEPLOY_KEY" in line for line in lines[unset + 1:])
    assert all("python3 -I " in line for line in lines if "python3" in line)
