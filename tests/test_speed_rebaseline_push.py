"""speed-rebaseline.yml's push step, executed under bash -e against a local bare remote."""
# pylint: disable=protected-access  # Shares the sibling workflow suites' harnesses.
from __future__ import annotations

import json
import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

import test_ratchet_push as rp
import test_release_chain as rc
import test_speed_rebaseline as sr
import test_speed_workflow as sw

_BRANCH = sr._BRANCH
_BUDGET = ".github/speed-budget.json"
_TOOLCHAIN = {"image": "python:3.15.1-slim-trixie@sha256:" + "1" * 64, "lock_sha256": "ab" * 32,
              "python": "3.15.1", "valgrind": "valgrind-3.24.0"}
_COUNTS = {"service.publish": 1_000_000, "service.list": 2_000_000,
           "service.versions": 3_000_000, "cli.transfer": 4_000_000, "cli.text": 5_000_000}
_BUMPED = {**_TOOLCHAIN, "image": "python:3.15.2-slim-trixie@sha256:" + "2" * 64,
           "valgrind": "valgrind-3.25.0"}
_RAISED = {**_COUNTS, "service.publish": 1_100_000, "cli.text": 4_900_000}
_AUTHOR, _AUTHOR_ID = "qx7-author-fixture", "4242"
_TRAILER = f"Co-Authored-By: {_AUTHOR} <{_AUTHOR_ID}+{_AUTHOR}@users.noreply.github.com>"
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


def _run_git(repo: Path, *args: str, stdin: str | None = None) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True,
                          text=True, input=stdin, env={**os.environ, **rp._GIT_IDENTITY}
                          ).stdout.strip()


def _commit(repo: Path, message: str, files: dict[str, str]) -> None:
    for rel, text in files.items():
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text(text, encoding="utf-8")
    _run_git(repo, "add", ".")
    _run_git(repo, "commit", "-q", "-m", message)


def _commit_symlink(repo: Path, rel: str, target: str) -> None:
    # Through the index alone, so no host symlink support is needed.
    blob = _run_git(repo, "hash-object", "-w", "--stdin", stdin=target)
    _run_git(repo, "rm", "-r", "-q", "--cached", "--ignore-unmatch", rel)
    _run_git(repo, "update-index", "--add", "--cacheinfo", f"120000,{blob},{rel}")
    _run_git(repo, "commit", "-q", "-m", "link")


def _seed(tmp_path: Path, *branch_commits: dict[str, str],
          link: tuple[str, str] | None = None, budget: bool = True,
          later_master: dict[str, str] | None = None) -> tuple[Path, str, str]:
    # Both trees carry a speed.py and json.py that fail if the push step ran them.
    seed, origin = tmp_path / "seed", tmp_path / "origin/example/repository.git"
    seed.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "master", str(seed)], check=True)
    shadow = 'raise SystemExit("the fetched tree ran")\n'
    _commit(seed, "seed", {"json.py": shadow, "scripts/ci/speed.py": shadow,
                           "docker/speed/Dockerfile": f"FROM {_TOOLCHAIN['image']}\n",
                           **({_BUDGET: _budget(_TOOLCHAIN, _COUNTS)} if budget else {})})
    _run_git(seed, "checkout", "-q", "-b", _BRANCH)
    for files in ({"docker/speed/Dockerfile": f"FROM {_BUMPED['image']}\n"}, *branch_commits):
        _commit(seed, "bump the speed image", files)
    if link:
        _commit_symlink(seed, *link)
    if later_master:
        _run_git(seed, "checkout", "-q", "-f", "master")
        _commit(seed, "move master", later_master)
    subprocess.run(["git", "clone", "-q", "--bare", str(seed), str(origin)], check=True)
    return origin, rp._git(origin, "rev-parse", "master"), rp._git(origin, "rev-parse", _BRANCH)


def _artifact(tmp_path: Path, origin: Path, toolchain: dict[str, str] | None = None,
              counts: dict[str, int] | None = None) -> None:
    # A pull_request run's speed.py measure records $GITHUB_SHA, the run's merge commit.
    merge = _run_git(origin, "commit-tree", f"{_BRANCH}^{{tree}}", "-p", "master", "-p", _BRANCH,
                     "-m", "Merge into master")
    data = tmp_path / "data"
    data.mkdir()
    (data / "measurement.json").write_text(json.dumps({
        "schema_version": 1, "base_sha": merge, "toolchain": toolchain or _BUMPED,
        "counts": counts or _RAISED, "wall_seconds": {}}), encoding="utf-8")


def _push(tmp_path: Path, sha: str, key: str = "test-key",
          moved_to: str | None = None) -> subprocess.CompletedProcess[str]:
    # `moved_to` moves the branch on the remote just before the push, as a concurrent push would.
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
    if moved_to:
        git, origin = shutil.which("git"), tmp_path / "origin/example/repository.git"
        assert git
        sw._stub(bin_dir / "git", tmp_path / "ssh.log", '#!/bin/sh\ncase " $* " in *" push "*) '
                 f'{shlex.quote(git)} --git-dir={shlex.quote(str(origin))} update-ref '
                 f'refs/heads/{_BRANCH} {moved_to} ;; esac\nexec {shlex.quote(git)} "$@"\n')
    (poison / "json.py").write_text('raise RuntimeError("poisoned json")\n', encoding="utf-8")
    (home / ".gitconfig").write_text(
        f'[url "{tmp_path / "origin"}/"]\n\tinsteadOf = git@github.com:\n', encoding="utf-8")
    env = {key: value for key, value in os.environ.items()
           if not key.startswith(("GIT_", "DOCS_HUB_")) and key not in {"REPO", "XDG_CONFIG_HOME"}}
    return subprocess.run(
        sw._shell(sr._step("push", sr._PUSH), script), cwd=tmp_path, check=False,
        capture_output=True, text=True, timeout=120,
        env={**env, "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}", "HOME": str(home),
             "RUNNER_TEMP": str(tmp_path), "GITHUB_STEP_SUMMARY": str(tmp_path / "summary"),
             "PYTHONPATH": str(poison), "DOCS_HUB_MASTER_PUSH_DEPLOY_KEY": key,
             "DOCS_HUB_REPO": "example/repository", "DOCS_HUB_BRANCH": _BRANCH,
             "DOCS_HUB_SHA": sha, "DOCS_HUB_DEFAULT_BRANCH": "master",
             "DOCS_HUB_AUTHOR": _AUTHOR, "DOCS_HUB_AUTHOR_ID": _AUTHOR_ID,
             "DOCS_HUB_DATA": str(tmp_path / "data"), "DOCS_HUB_TRUSTED": str(rc._REPO)})


def _landed(origin: Path, master: str) -> list[tuple[str, list[str]]]:
    shas = rp._git(origin, "rev-list", "--reverse", f"{master}..{_BRANCH}").splitlines()
    return [(rp._git(origin, "log", "-1", "--format=%s", sha), rp._git(
        origin, "diff-tree", "--no-commit-id", "--name-only", "-r", sha).splitlines())
        for sha in shas]


def _message(origin: Path) -> str:
    commit = subprocess.run(["git", "-C", str(origin), "cat-file", "commit", _BRANCH],
                            check=True, capture_output=True, text=True).stdout
    return commit.partition("\n\n")[2]


def _pr_files_written(tmp_path: Path) -> list[Path]:
    return [path for name in ("Dockerfile", "json.py", "speed.py")
            for path in tmp_path.rglob(name)
            if tmp_path / "seed" not in path.parents and path.parent != tmp_path / "poison"]


_BUDGET_COMMIT = ("chore(speed): rebaseline the speed budget for the new toolchain", [_BUDGET])
_BUMP = ("bump the speed image", ["docker/speed/Dockerfile"])
_MESSAGE = "\n".join([_BUDGET_COMMIT[0], "", *_DECLARATIONS, "", _TRAILER]) + "\n"


def test_a_toolchain_bump_lands_one_declared_rebaseline(tmp_path: Path) -> None:
    origin, master, head = _seed(tmp_path)
    _artifact(tmp_path, origin)
    done = _push(tmp_path, head)
    assert done.returncode == 0, done.stdout + done.stderr
    assert _landed(origin, master) == [_BUMP, _BUDGET_COMMIT]
    assert rp._git(origin, "rev-parse", f"{_BRANCH}^") == head
    assert _message(origin) == _MESSAGE
    env = sr._step("push", sr._PUSH)["env"]
    assert (env["DOCS_HUB_AUTHOR"], env["DOCS_HUB_AUTHOR_ID"]) == (
        "${{ needs.pr.outputs.author }}", "${{ needs.pr.outputs.author_id }}")
    assert rp._git(origin, "log", "-1", "--format=%an <%ae>", _BRANCH) == (
        "github-actions[bot] <41898282+github-actions[bot]@users.noreply.github.com>")
    assert rp._git(origin, "show", f"{_BRANCH}:{_BUDGET}") + "\n" == _budget(_BUMPED, _RAISED)
    assert rp._git(origin, "ls-tree", _BRANCH, _BUDGET).startswith("100644 blob ")
    assert not _pr_files_written(tmp_path)
    clone = tmp_path / "check"
    subprocess.run(["git", "clone", "-q", str(origin), str(clone)], check=True)
    judged = subprocess.run(
        [sys.executable, str(rc._REPO / "scripts/ci/budget_raise.py"), "--event",
         "pull_request", "--base", master, "--head", rp._git(origin, "rev-parse", _BRANCH)],
        cwd=clone, check=False, capture_output=True, text=True)
    assert judged.returncode == 0, judged.stdout + judged.stderr
    assert f"not relaxed against merge base {master}" in judged.stdout


def test_the_landed_commit_is_the_one_the_recognition_step_takes_for_its_own(
        tmp_path: Path) -> None:
    origin, _, head = _seed(tmp_path)
    _artifact(tmp_path, origin)
    assert _push(tmp_path, head).returncode == 0
    fields = rp._git(origin, "log", "-1", "--format=%P%n%an%n%ae%n%cn%n%ce", _BRANCH).splitlines()
    answer = sr._commit(
        parents=tuple(fields[0].split()), author=(fields[1], fields[2]),
        committer=(fields[3], fields[4]), subject=_message(origin).partition("\n")[0],
        files=tuple(rp._git(origin, "diff-tree", "--no-commit-id", "--name-only", "-r",
                            _BRANCH).splitlines()))
    (tmp_path / "recognize").mkdir()
    _, outputs, _ = sr._recognize(tmp_path / "recognize", answer)
    assert outputs == {"rebaselined": "true"}


def test_a_default_branch_that_moved_elsewhere_still_lands_the_rebaseline(tmp_path: Path) -> None:
    # Only the budget's blob decides: master's tip past the merge base is no refusal.
    origin, _, head = _seed(tmp_path, later_master={"README": "master moved\n"})
    _artifact(tmp_path, origin)
    done = _push(tmp_path, head)
    assert done.returncode == 0, done.stdout + done.stderr
    assert rp._git(origin, "rev-parse", f"{_BRANCH}^") == head
    assert _message(origin) == _MESSAGE
    assert rp._git(origin, "show", f"{_BRANCH}:{_BUDGET}") + "\n" == _budget(_BUMPED, _RAISED)


def test_a_default_branch_whose_budget_moved_since_the_merge_base_is_refused(
        tmp_path: Path) -> None:
    # A tighten on master after the fork: the commit would conflict with master's budget.
    tightened = _budget(_TOOLCHAIN, {**_COUNTS, "cli.text": 4_999_999})
    origin, _, head = _seed(tmp_path, later_master={_BUDGET: tightened})
    _artifact(tmp_path, origin)
    _refused(tmp_path, origin, head, head, "update the branch from master first")
    assert not (tmp_path / "rebaseline-work/speed-budget.json").exists()


@pytest.mark.parametrize("counts", [_COUNTS, {**_COUNTS, "cli.text": 4_000_000}, _RAISED])
def test_a_measurement_on_the_budgets_own_toolchain_is_refused(
        tmp_path: Path, counts: dict[str, int]) -> None:
    # Count drift on an unchanged toolchain is no rebaseline: the ordinary budget gate judges it.
    origin, _, head = _seed(tmp_path)
    _artifact(tmp_path, origin, toolchain=_TOOLCHAIN, counts=counts)
    _refused(tmp_path, origin, head, head, "needs no rebaseline")


def _refused(tmp_path: Path, origin: Path, head: str, sha: str, complaint: str,
             key: str = "test-key") -> None:
    done = _push(tmp_path, sha, key)
    assert done.returncode != 0
    assert complaint in done.stderr, done.stdout + done.stderr
    assert rp._git(origin, "rev-parse", _BRANCH) == head


def test_an_empty_deploy_key_is_refused_before_anything_is_fetched(tmp_path: Path) -> None:
    origin, _, head = _seed(tmp_path)
    _artifact(tmp_path, origin)
    _refused(tmp_path, origin, head, head, "missing its secret", key="")
    assert not (tmp_path / "rebaseline-work").exists()


@pytest.mark.parametrize("existing", ["directory", "symlink"])
def test_a_work_directory_the_step_did_not_create_is_refused(tmp_path: Path, existing: str) -> None:
    origin, _, head = _seed(tmp_path)
    _artifact(tmp_path, origin)
    (tmp_path / "elsewhere").mkdir()
    work = tmp_path / "rebaseline-work"
    if existing == "directory":
        work.mkdir()
    else:
        work.symlink_to(tmp_path / "elsewhere")
    _refused(tmp_path, origin, head, head, "already exists")
    assert not list((tmp_path / "elsewhere").iterdir())


def test_a_head_that_moved_since_the_measurement_is_refused(tmp_path: Path) -> None:
    origin, master, head = _seed(tmp_path, {"README": "later\n"})
    _artifact(tmp_path, origin)
    measured = rp._git(origin, "rev-parse", f"{head}^")
    assert measured != master
    _refused(tmp_path, origin, head, measured, "the pull request head moved; dispatch again")


def test_a_branch_that_already_rebaselined_is_refused(tmp_path: Path) -> None:
    origin, _, head = _seed(tmp_path, {_BUDGET: _budget(_BUMPED, _COUNTS)})
    _artifact(tmp_path, origin)
    _refused(tmp_path, origin, head, head, "Keep exactly one rebaseline commit")


def test_a_merge_base_without_a_budget_is_refused(tmp_path: Path) -> None:
    origin, _, head = _seed(tmp_path, {_BUDGET: _budget(_TOOLCHAIN, _COUNTS)}, budget=False)
    _artifact(tmp_path, origin)
    _refused(tmp_path, origin, head, head, "has no .github/speed-budget.json")


@pytest.mark.parametrize("link, target", [(_BUDGET, "victim.json"), (".github", "victim-dir")])
def test_a_symlinked_budget_path_redirects_no_write(tmp_path: Path, link: str, target: str) -> None:
    victim = tmp_path / target
    if target.endswith(".json"):
        victim.write_text("victim\n", encoding="utf-8")
    else:
        victim.mkdir()
    origin, _, head = _seed(tmp_path, link=(link, str(victim)))
    _artifact(tmp_path, origin)
    _refused(tmp_path, origin, head, head, "Keep exactly one rebaseline commit")
    if victim.is_dir():
        assert not list(victim.iterdir())
    else:
        assert victim.read_text(encoding="utf-8") == "victim\n"


def test_a_symlinked_budget_with_the_base_blob_becomes_a_regular_file(tmp_path: Path) -> None:
    # A link whose target text is the base budget's bytes has the base blob's id.
    origin, master, head = _seed(tmp_path, link=(_BUDGET, _budget(_TOOLCHAIN, _COUNTS)))
    assert rp._git(origin, "ls-tree", head, _BUDGET).startswith("120000 blob ")
    _artifact(tmp_path, origin)
    done = _push(tmp_path, head)
    assert done.returncode == 0, done.stdout + done.stderr
    assert rp._git(origin, "ls-tree", _BRANCH, _BUDGET).startswith("100644 blob ")
    assert rp._git(origin, "show", f"{_BRANCH}:{_BUDGET}") + "\n" == _budget(_BUMPED, _RAISED)
    assert [files for _, files in _landed(origin, master)][-1] == [_BUDGET]


def test_an_artifact_without_its_measurement_is_refused(tmp_path: Path) -> None:
    origin, _, head = _seed(tmp_path)
    _artifact(tmp_path, origin)
    (tmp_path / "data/measurement.json").unlink()
    _refused(tmp_path, origin, head, head, "measurement")


@pytest.mark.parametrize("counts, complaint", [
    ({**_RAISED, "service.extra": 1}, "service.extra, which the runner does not measure"),
    ({name: _RAISED[name] for name in list(_RAISED)[1:]}, "lacks service.publish"),
    ({**_RAISED, "cli.text": "many"}, "counts must map workload names to positive integers")])
def test_a_measurement_the_dispatch_refs_speed_py_cannot_read_is_refused(
        tmp_path: Path, counts: dict[str, Any], complaint: str) -> None:
    # Another workload set needs the pull request's own speed.py: the hand route.
    origin, _, head = _seed(tmp_path)
    _artifact(tmp_path, origin, counts=counts)
    _refused(tmp_path, origin, head, head, complaint)


def test_a_rejected_push_fails_the_step(tmp_path: Path) -> None:
    origin, _, head = _seed(tmp_path)
    _artifact(tmp_path, origin)
    hook = origin / "hooks/pre-receive"
    hook.write_text("#!/bin/sh\necho refused by the remote >&2\nexit 1\n", encoding="utf-8")
    hook.chmod(0o755)
    _refused(tmp_path, origin, head, head, "refused by the remote")


def test_a_branch_that_moved_before_the_push_is_never_overwritten(tmp_path: Path) -> None:
    # Kills a --force or +refspec push: the concurrent commit is not the rebaseline's parent.
    origin, _, head = _seed(tmp_path)
    concurrent = _run_git(origin, "commit-tree", f"{head}^{{tree}}", "-p", head, "-m", "later")
    _artifact(tmp_path, origin)
    done = _push(tmp_path, head, moved_to=concurrent)
    assert done.returncode != 0, done.stdout + done.stderr
    assert rp._git(origin, "rev-parse", _BRANCH) == concurrent


def test_the_deploy_key_leaves_the_environment_before_any_python_runs() -> None:
    lines = [line.strip() for line in sr._step("push", sr._PUSH)["run"].splitlines()]
    loaded = next(i for i, line in enumerate(lines) if line.startswith("ssh-add"))
    unset = lines.index("unset DOCS_HUB_MASTER_PUSH_DEPLOY_KEY")
    python = [i for i, line in enumerate(lines) if "python3" in line]
    assert python and loaded < unset < python[0]
    assert not any("MASTER_PUSH_DEPLOY_KEY" in line for line in lines[unset + 1:])
    assert all('python3 -I "$DOCS_HUB_TRUSTED/scripts/ci/' in lines[i] for i in python)
