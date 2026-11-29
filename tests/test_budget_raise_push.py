"""Push windows: a side-branch push defers to the PR route; a default-branch
push that rewrote history is judged by its endpoints, honouring no declaration."""
# pylint: disable=protected-access  # Use real commits and a local bare remote.
import subprocess
from pathlib import Path

import pytest

import test_budget_raise as f

_PUB = 'workloads["w.pub"]'
_OLD = {f.CODE: "print(2)\n"}


def _budget_files(pub: int = 100, **fields) -> dict:
    return f._doc(fields.pop("workloads", {"w.pub": pub, "w.list": 200}), **fields)


def _force_push(tmp_path: Path, branch: str, old: dict, new: dict | None,
                message: str = "rewritten tip") -> tuple[Path, str, str]:
    """Push an old tip over the seed to a bare origin, then force-push a rewrite
    of it from the seed (the seed itself when new is None); (repo, before, head)."""
    repo, _base = f._seeded(tmp_path)
    remote = tmp_path / "remote.git"
    f._git(repo, "clone", "--bare", str(repo), str(remote))
    f._git(repo, "remote", "add", "origin", f"file://{remote}")
    f._git(repo, "checkout", "-B", branch)
    before = f._commit(repo, "old tip", **old)
    f._git(repo, "push", "-u", "origin", branch)
    f._git(repo, "reset", "--hard", "HEAD^")
    head = f._git(repo, "rev-parse", "HEAD") if new is None else f._commit(repo, message, **new)
    f._git(repo, "push", "--force-with-lease", "origin", branch)
    return repo, before, head


@pytest.mark.parametrize("branch, default",
                         [("feature", "main"), ("main", "main"), ("feature", "feature")])
@pytest.mark.parametrize("before_kind", ["held", "fetched", "missing"])
@pytest.mark.parametrize("source", ["env", "flags"])
def test_a_force_push_is_skipped_off_the_default_branch_and_judged_on_it(
        tmp_path: Path, branch: str, default: str, before_kind: str, source: str) -> None:
    repo, before, head = _force_push(tmp_path, branch, _OLD, {f.CODE: "print(3)\n"})
    if before_kind == "fetched":  # A fresh clone, where the old tip is on no ref.
        f._git(tmp_path, "clone", "--quiet", f"file://{tmp_path / 'remote.git'}", "fresh")
        repo = tmp_path / "fresh"
        assert subprocess.run(["git", "cat-file", "-e", before], cwd=repo, check=False).returncode
    before = "f" * 40 if before_kind == "missing" else before
    flags = ["--event", "push", "--before", before, "--head", head]
    env = {"DOCS_HUB_REF_NAME": branch, "DOCS_HUB_DEFAULT_BRANCH": default}
    if source == "flags":
        flags += ["--ref-name", branch, "--default-branch", default]
        env = {"DOCS_HUB_REF_NAME": "wrong", "DOCS_HUB_DEFAULT_BRANCH": "wrong"}
    result = f._run(repo, *flags, env=env)
    refused = branch == default and before_kind == "missing"
    assert result.returncode == (2 if refused else 0), result.stdout + result.stderr
    assert f._git(repo, "rev-parse", "--is-shallow-repository") == "false"  # speed_base needs it
    if branch != default:
        assert "skipping" in result.stdout and "pull_request" in result.stdout
    elif refused:
        assert "unknown revision" in result.stderr and "from origin" in result.stderr
    else:
        assert f"not relaxed against before {before}, which is not an ancestor" in result.stdout


# Each relaxing row names its finding; None rows pass. The first row's head
# equals the merge base, so only judging from before refuses it.
@pytest.mark.parametrize("old, new, message, finding", [
    (_budget_files(50), {f.CODE: "print(3)\n"}, None, f"{_PUB}: reference 50, head 100 — raised"),
    (_OLD, _budget_files(300), None, f"{_PUB}: reference 100, head 300 — raised"),
    (_OLD, _budget_files(tolerance=5.0), None, "tolerance_pct: reference 1.0, head 5.0 — raised"),
    (_OLD, _budget_files(workloads={"w.pub": 100}), None, "head absent — key removed"),
    (_OLD, _budget_files(workloads={"w.pub": 100, "w.list": 200, "w3": 1}), None, "key added"),
    (_OLD, {f.BUDGET: None}, None, "the document was deleted"),
    (_OLD, _budget_files(chain=f.CHAIN_B), None, "changed on a push that is not a fast-forward"),
    (_OLD, _budget_files(300), f._declared_raise_message(_PUB, 100, 300), "head 300 — raised"),
    (_OLD, _budget_files(50), None, None),
    ({f.BUDGET: None}, {f.CODE: "print(3)\n"}, None, None),
    (_budget_files(50), None, None, f"{_PUB}: reference 50, head 100 — raised"),
], ids=["raise-over-a-dropped-tightening", "raise", "tolerance-raise", "key-removed",
        "key-added", "deleted", "toolchain", "declared-raise", "tightening", "absent-at-before",
        "backward-reset-undoes-a-tightening"])
def test_a_rewritten_default_branch_judges_before_against_head(
        tmp_path: Path, old: dict, new: dict | None, message: str | None,
        finding: str | None) -> None:
    repo, before, head = _force_push(tmp_path, "main", old, new, message or "rewritten tip")
    result = f._run(repo, "--event", "push", "--before", before, "--head", head)
    assert result.returncode == (1 if finding else 0), result.stdout + result.stderr
    if finding:
        assert finding in result.stdout and "not a fast-forward" in result.stdout


def test_side_branch_context_never_skips_a_pull_request(tmp_path: Path) -> None:
    repo, base = f._seeded(tmp_path)
    f._commit(repo, "undeclared raise", **_budget_files(300))
    result = f._run(repo, "--event", "pull_request", "--base", base, "--head", "HEAD",
                    env={"DOCS_HUB_REF_NAME": "feature", "DOCS_HUB_DEFAULT_BRANCH": "main"})
    assert result.returncode == 1, result.stdout + result.stderr


@pytest.mark.parametrize("ref_name, default_branch", [("feature", ""), ("", "main")])
@pytest.mark.parametrize("before", ["f" * 40, "f" * 39, "f" * 41])  # Only a full SHA is fetched.
def test_incomplete_branch_context_keeps_push_validation(
        tmp_path: Path, ref_name: str, default_branch: str, before: str) -> None:
    repo, _base = f._seeded(tmp_path)
    result = f._run(repo, "--event", "push", "--before", before, "--head", "HEAD",
                    env={"DOCS_HUB_REF_NAME": ref_name,
                         "DOCS_HUB_DEFAULT_BRANCH": default_branch})
    assert result.returncode == 2, result.stdout + result.stderr
    assert "unknown revision" in result.stderr
    assert ("from origin" in result.stderr) == (len(before) == 40)
