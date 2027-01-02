"""Structure pins over ratchet-push.yml across the two workflows."""
import json
import os
import shlex
import sys
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

_REPO = Path(__file__).resolve().parent.parent

_GIT_IDENTITY = {"GIT_AUTHOR_NAME": "seed", "GIT_AUTHOR_EMAIL": "seed@example.com",
                 "GIT_COMMITTER_NAME": "seed", "GIT_COMMITTER_EMAIL": "seed@example.com"}


def _workflow() -> dict[str, Any]:
    path = _REPO / ".github/workflows/ratchet-push.yml"
    assert path.is_file(), "The push workflow needs its workflow file"
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def _triggers(workflow: dict[str, Any]) -> dict[str, Any]:
    # PyYAML's YAML 1.1 loader reads unquoted `on` as True.
    return workflow.get("on", workflow.get(True, {}))


def _push_job() -> dict[str, Any]:
    jobs = _workflow()["jobs"]
    assert set(jobs) == {"push"}
    return jobs["push"]


def _step(name: str) -> dict[str, Any]:
    return next(step for step in _push_job()["steps"] if step.get("name") == name)


def _conjuncts(expression: str) -> set[str]:
    # A disjunction would widen the admission set.
    body = expression.strip()
    if body.startswith("${{") and body.endswith("}}"):
        body = body[3:-2].strip()
    assert "||" not in body
    return {part.strip() for part in body.split("&&")}


def test_the_trigger_keys_on_the_gate_workflow_itself() -> None:
    gate = yaml.safe_load((_REPO / ".github/workflows/ci-gate.yml").read_text(encoding="utf-8"))
    run = _triggers(_workflow())["workflow_run"]
    assert run["workflows"] == [gate["name"]]
    assert run["types"] == ["completed"]


def test_the_push_job_admits_only_green_master_pushes() -> None:
    # Green-only lives here: the job reads nothing of the run's conclusion.
    assert _conjuncts(_push_job()["if"]) == {
        "github.event.workflow_run.event == 'push'",
        "github.event.workflow_run.head_branch == 'master'",
        "github.event.workflow_run.head_repository.full_name == github.repository",
        "github.event.workflow_run.conclusion == 'success'",
    }


def test_the_push_job_runs_in_the_master_push_environment() -> None:
    job = _push_job()
    assert job["environment"] == "master-push"
    assert _workflow()["permissions"] == {}
    assert job["permissions"] == {"actions": "read"}


def test_the_push_never_cancels_a_run_mid_push() -> None:
    concurrency = _workflow()["concurrency"]
    # Keyed on the triggering run: a pull request cannot supersede a
    # pending master tighten.
    for field in ("event", "head_branch"):
        assert f"github.event.workflow_run.{field}" in concurrency["group"]
    assert (concurrency["cancel-in-progress"], concurrency["queue"]) == (False, "max")


def test_the_listing_step_sets_only_the_prefixed_run_id_variable() -> None:
    # The old name is never set; the script still reads it as a fallback.
    env = _step("List the triggering run's artifacts")["env"]
    assert "DOCS_HUB_RUN_ID" in env
    assert "RUN_ID" not in env


def _bash() -> str:
    if os.name != "nt":
        return "bash"
    # The first bash on PATH under Windows is the WSL launcher, which
    # cannot run Windows-path arguments.
    git = shutil.which("git")
    assert git, "Git for Windows supplies the bash that runs workflow scripts"
    return next(str(candidate) for ancestor in Path(git).parents
                for candidate in (ancestor / "usr" / "bin" / "bash.exe",
                                  ancestor / "bin" / "bash.exe")
                if candidate.is_file())


def _run_list_step(tmp_path: Path,
                   workflow_env: dict[str, str],
                   artifacts: list[str] | None = None) -> subprocess.CompletedProcess[str]:
    step = _step("List the triggering run's artifacts")
    script = tmp_path / "step.sh"
    # LF: bash rejects the CRLF write_text emits on Windows.
    script.write_text(step["run"], encoding="utf-8", newline="\n")
    if not {"REPO", "DOCS_HUB_REPO"} & workflow_env.keys():
        workflow_env = {"DOCS_HUB_REPO": "example/repository", **workflow_env}
    gh = tmp_path / "gh"
    gh.write_text("""#!/usr/bin/env bash
for arg in "$@"; do
  case "$arg" in
    repos/*/artifacts) printf '%s\\n' "$arg" >> "$GH_LOG" ;;
  esac
done
cat "${GH_ARTIFACTS:-/dev/null}"
""", encoding="utf-8", newline="\n")
    gh.chmod(0o755)
    env = {key: value for key, value in os.environ.items()
           if key not in {"REPO", "DOCS_HUB_REPO", "RUN_ID", "DOCS_HUB_RUN_ID"}}
    if artifacts is not None:
        (tmp_path / "artifacts.txt").write_text(
            "".join(f"{name}\n" for name in artifacts), encoding="utf-8")
        env["GH_ARTIFACTS"] = str(tmp_path / "artifacts.txt")
    return subprocess.run(
        [_bash(), "-e", str(script)], check=False, capture_output=True,
        text=True, timeout=5,
        env={**env, "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}",
             **workflow_env,
             "GITHUB_OUTPUT": str(tmp_path / "output.txt"),
             "GH_LOG": str(tmp_path / "gh-calls.log")},
    )


@pytest.mark.parametrize("artifacts, staged_speed", [
    (["speed-measurement"], "true"),
    (["test-ratchet-x-1_2", "speed-measurement"], "true"),
    (["test-ratchet-x-1_2"], "false"),
    ([], "false"),
])
def test_the_listing_reports_the_speed_arm(
        tmp_path: Path, artifacts: list[str], staged_speed: str) -> None:
    result = _run_list_step(tmp_path, {"DOCS_HUB_RUN_ID": "3" * 10}, artifacts)
    assert result.returncode == 0, result.stdout + result.stderr
    output = dict(line.split("=", 1) for line in
                  (tmp_path / "output.txt").read_text(encoding="utf-8").splitlines())
    assert output == {"staged_speed": staged_speed}
    log = (tmp_path / "gh-calls.log").read_text(encoding="utf-8").splitlines()
    assert len(log) == 1


@pytest.mark.parametrize("workflow_env, expected_run_id", [
    ({"DOCS_HUB_RUN_ID": "1" * 10}, "1" * 10),
    ({"RUN_ID": "2" * 10}, "2" * 10),
    ({"DOCS_HUB_RUN_ID": "1" * 10, "RUN_ID": "2" * 10}, "1" * 10),
])
def test_the_run_id_reaches_the_artifacts_url(
        tmp_path: Path, workflow_env: dict[str, str],
        expected_run_id: str) -> None:
    result = _run_list_step(tmp_path, workflow_env)
    assert result.returncode == 0, result.stdout + result.stderr
    log = (tmp_path / "gh-calls.log").read_text(encoding="utf-8").splitlines()
    assert log == [f"repos/example/repository/actions/runs/{expected_run_id}/artifacts"]


def test_the_deploy_key_is_prefixed_and_falls_back_to_the_old_secret() -> None:
    # GitHub's || is falsy-on-empty: the prefixed secret wins, the old alone still authenticates.
    env = _step("Push the tighten commit to master")["env"]
    expression = env["DOCS_HUB_MASTER_PUSH_DEPLOY_KEY"]
    assert "secrets.DOCS_HUB_MASTER_PUSH_DEPLOY_KEY" in expression
    assert "secrets.MASTER_PUSH_DEPLOY_KEY" in expression
    assert (expression.index("secrets.DOCS_HUB_MASTER_PUSH_DEPLOY_KEY")
            < expression.index("secrets.MASTER_PUSH_DEPLOY_KEY"))
    assert "MASTER_PUSH_DEPLOY_KEY" not in env


def test_the_deploy_key_leaves_the_environment_before_fetched_code_runs() -> None:
    lines = [line.strip() for line in
             _step("Push the tighten commit to master")["run"].splitlines()]
    loaded = next(i for i, line in enumerate(lines) if line.startswith("ssh-add"))
    unset = lines.index("unset DOCS_HUB_MASTER_PUSH_DEPLOY_KEY")
    python = next(i for i, line in enumerate(lines) if "python3" in line)
    assert loaded < unset < python
    assert not any("MASTER_PUSH_DEPLOY_KEY" in line for line in lines[unset + 1:])


def test_the_speed_download_runs_only_for_the_speed_arm() -> None:
    # The push step holds the deploy key: it runs for the speed arm alone.
    for name in ("Download the speed measurement artifact", "Push the tighten commit to master"):
        assert _conjuncts(_step(name)["if"]) == {"steps.list.outputs.staged_speed == 'true'"}


_SPEED_BUDGET = {"schema_version": 1, "counter": "cachegrind-ir",
                 "tolerance_pct": 0.5, "toolchain": {
                     "python": "fixture", "valgrind": "fixture",
                     "image": None, "lock_sha256": "ab" * 32},
                 "workloads": {"fixture": 2_000_000}}


def _seed_remote(tmp_path: Path) -> tuple[Path, str]:
    origin = tmp_path / "origin" / "example" / "repository.git"
    seed = tmp_path / "seed"
    seed.mkdir()
    for rel in ("scripts/ci/speed.py", "scripts/ci/speed_budget.py",
                "scripts/ci/speed_paired.py", "scripts/ci/budget_chain.py"):
        target = seed / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(_REPO / rel, target)
    (seed / ".github").mkdir()
    (seed / ".github/speed-budget.json").write_text(json.dumps(_SPEED_BUDGET), encoding="utf-8")
    for command in (["git", "init", "-q", str(seed)],
                    ["git", "-C", str(seed), "add", "."],
                    ["git", "-C", str(seed), "commit", "-m", "seed"],
                    ["git", "clone", "-q", "--bare", str(seed), str(origin)]):
        subprocess.run(command, check=True, capture_output=True, env=os.environ | _GIT_IDENTITY)
    return origin, _git(origin, "rev-parse", "refs/heads/master")


def _measurement(tmp_path: Path, base: str) -> None:
    counts = {name: value - 1_000_000 for name, value in _SPEED_BUDGET["workloads"].items()}
    data = {"schema_version": 1, "base_sha": base, "toolchain": _SPEED_BUDGET["toolchain"],
            "counts": counts, "wall_seconds": {}}
    path = tmp_path / "speed-data" / "measurement.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")


def _push_env(tmp_path: Path) -> dict[str, str]:
    """A push step's environment: ssh stand-ins, a hostile json.py and GitHub's remote on disk."""
    bin_dir, poison, home = (tmp_path / name for name in ("bin", "poison", "home"))
    for directory in (bin_dir, poison, home):
        directory.mkdir()
    for name, body in {
            "ssh-agent": "#!/usr/bin/env bash\nprintf 'SSH_AUTH_SOCK=%s; export SSH_AUTH_SOCK;\\n"
                         "SSH_AGENT_PID=%s; export SSH_AGENT_PID;\\n' \"$PWD/agent.sock\" \"$$\"\n",
            "ssh-add": "#!/usr/bin/env bash\nexit 0\n",
            # A python3 started while the deploy key is still exported fails the step.
            "python3": '#!/bin/sh\n[ -z "${DOCS_HUB_MASTER_PUSH_DEPLOY_KEY+x}" ] || exit 91\n'
                       f'exec {shlex.quote(sys.executable)} "$@"\n'}.items():
        (bin_dir / name).write_text(body, encoding="utf-8", newline="\n")
        (bin_dir / name).chmod(0o755)
    (poison / "json.py").write_text('raise RuntimeError("poisoned json")\n', encoding="utf-8")
    (home / ".gitconfig").write_text(
        f'[url "{tmp_path / "origin"}/"]\n\tinsteadOf = git@github.com:\n', encoding="utf-8")
    inherited = {key: value for key, value in os.environ.items() if not key.startswith(
        ("GIT_", "DOCS_HUB_")) and key not in {"REPO", "XDG_CONFIG_HOME"}}
    return {**inherited, "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}", "HOME": str(home),
            "RUNNER_TEMP": str(tmp_path), "GITHUB_STEP_SUMMARY": str(tmp_path / "summary"),
            "DOCS_HUB_MASTER_PUSH_DEPLOY_KEY": "test-key", "PYTHONPATH": str(poison)}


def _run_push_step(tmp_path: Path, repo_env: dict[str, str] | None = None
                   ) -> subprocess.CompletedProcess[str]:
    script = tmp_path / "push-step.sh"
    script.write_text(_step("Push the tighten commit to master")["run"], encoding="utf-8",
                      newline="\n")
    return subprocess.run(
        [_bash(), "-e", str(script)], cwd=tmp_path, check=False, capture_output=True, text=True,
        timeout=120, env={**_push_env(tmp_path), **(
            {"DOCS_HUB_REPO": "example/repository"} if repo_env is None else repo_env)})


def _git(origin: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(origin), *args], check=True,
                          capture_output=True, text=True).stdout.strip()


def test_the_push_step_lands_its_commit(tmp_path: Path) -> None:
    origin, seed = _seed_remote(tmp_path)
    _measurement(tmp_path, seed)
    result = _run_push_step(tmp_path)
    assert result.returncode == 0, result.stdout + result.stderr
    assert _git(origin, "log", "--format=%s", "refs/heads/master").splitlines() == [
        "chore(ratchet): Tighten the speed budget", "seed"]
    assert _git(origin, "diff-tree", "--no-commit-id", "--name-only", "-r",
                "refs/heads/master").splitlines() == [".github/speed-budget.json"]
    assert _git(origin, "rev-parse", "refs/heads/master") == _git(
        tmp_path / "raise-repo", "rev-parse", "HEAD")


def test_a_stale_measurement_drops_with_a_notice(tmp_path: Path) -> None:
    origin, _seed = _seed_remote(tmp_path)
    _measurement(tmp_path, "b" * 40)
    result = _run_push_step(tmp_path)
    assert result.returncode == 0, result.stdout + result.stderr
    assert _git(origin, "log", "--format=%s", "refs/heads/master") == "seed"
    assert "master moved while this run measured" in (
        tmp_path / "summary").read_text(encoding="utf-8")


def test_a_rejected_push_while_master_stood_still_fails_the_step(tmp_path: Path) -> None:
    origin, seed = _seed_remote(tmp_path)
    _measurement(tmp_path, seed)
    (origin / "hooks" / "pre-receive").write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
    (origin / "hooks" / "pre-receive").chmod(0o755)
    result = _run_push_step(tmp_path)
    assert result.returncode == 1
    assert "rejected while master stood still" in result.stderr
    assert _git(origin, "log", "--format=%s", "refs/heads/master") == "seed"


def test_a_rejected_push_while_master_moved_drops_with_a_notice(tmp_path: Path) -> None:
    origin, seed = _seed_remote(tmp_path)
    _measurement(tmp_path, seed)
    moved = subprocess.run(
        ["git", "-C", str(origin), "commit-tree", "refs/heads/master^{tree}",
         "-m", "moved"], check=True, capture_output=True, text=True,
        env={**os.environ, **_GIT_IDENTITY}).stdout.strip()
    (origin / "hooks" / "pre-receive").write_text(
        f"#!/bin/sh\n"
        f"env -u GIT_QUARANTINE_PATH -u GIT_OBJECT_DIRECTORY"
        f" -u GIT_ALTERNATE_OBJECT_DIRECTORIES"
        f" git update-ref refs/heads/master {moved}\nexit 1\n",
        encoding="utf-8")
    (origin / "hooks" / "pre-receive").chmod(0o755)
    result = _run_push_step(tmp_path)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "master moved before the tighten landed" in (
        tmp_path / "summary").read_text(encoding="utf-8")
    assert _git(origin, "rev-parse", "refs/heads/master") == moved
