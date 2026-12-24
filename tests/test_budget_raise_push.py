"""Push windows: a side branch defers to the PR route, a rewrite is judged by its endpoints."""
# pylint: disable=protected-access  # Use real commits and a local bare remote.
import subprocess
from itertools import product
from pathlib import Path

import pytest

import test_budget_raise as f
import test_speed_gate as gate

_PUB = 'workloads["w.pub"]'
_OLD, _NEW = {f.CODE: "print(2)\n"}, {f.CODE: "print(3)\n"}
_LOWERED, _RAISED = (f._doc({"w.pub": pub, "w.list": 200}) for pub in (50, 300))


def _force_push(tmp_path: Path, branch: str, old: dict, new: dict | None,
                message: str = "rewritten tip", fresh: bool = False) -> tuple[Path, str, str]:
    repo, _base = f._seeded(tmp_path)
    remote = tmp_path / "remote.git"
    f._git(repo, "checkout", "-B", branch)
    before = f._commit(repo, "old tip", **old)
    f._git(repo, "clone", "--bare", str(repo), str(remote))
    f._git(repo, "remote", "add", "origin", remote.as_uri())
    f._git(repo, "reset", "--hard", "HEAD^")
    head = f._git(repo, "rev-parse", "HEAD") if new is None else f._commit(repo, message, **new)
    f._git(repo, "push", "--force", "origin", branch)
    if fresh:  # A clone where the old tip is on no ref.
        f._git(tmp_path, "clone", "-cuser.name=g", "-cuser.email=g@x", remote.as_uri(), "fresh")
        repo = tmp_path / "fresh"
        assert subprocess.run(["git", "cat-file", "-e", before], cwd=repo, check=False).returncode
    return repo, before, head


def _check(repo: Path, start: str, head: str, code: int, *flags: str, event: str = "push",
           context: tuple[str, str] = ("main", "main")) -> subprocess.CompletedProcess:
    result = f._run(repo, "--event", event, "--before" if event == "push" else "--base", start,
                    "--head", head, *flags,
                    env=dict(zip(("DOCS_HUB_REF_NAME", "DOCS_HUB_DEFAULT_BRANCH"), context)))
    assert result.returncode == code, result.stdout + result.stderr
    return result


@pytest.mark.parametrize("source, context, tip", [
    *product(["env", "flags"], [("feature", "main"), ("main", "main"), ("feature", "feature")],
             ["held", "fetched", "missing"]),
    *product(["env"], [("feature", ""), ("", "main")], ["missing", "short", "long"])])
def test_a_force_push_is_skipped_only_when_known_to_be_off_the_default_branch(
        tmp_path: Path, source: str, context: tuple[str, str], tip: str) -> None:
    ref, default = context
    repo, before, head = _force_push(tmp_path, ref or "main", _OLD, _NEW, fresh=tip == "fetched")
    unknown = {"missing": "f" * 40, "short": "f" * 39, "long": "f" * 41}.get(tip)
    skipped = context == ("feature", "main")
    flags = ["--ref-name", ref, "--default-branch", default] if source == "flags" else []
    result = _check(repo, unknown or before, head, 2 if unknown and not skipped else 0, *flags,
                    context=("wrong", "wrong") if flags else context)
    assert f._git(repo, "rev-parse", "--is-shallow-repository") == "false"  # speed_base needs it
    if skipped:
        assert "skipping" in result.stdout and "pull_request" in result.stdout
    elif unknown:  # Only a full SHA is fetched.
        assert "unknown revision" in result.stderr
        assert ("from origin" in result.stderr) == (tip == "missing")
    else:
        assert f"not relaxed against before {before}, which is not an ancestor" in result.stdout


def test_a_push_refused_without_its_old_tip_clears_on_a_re_run_or_the_next_fast_forward(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture) -> None:
    repo, before, head = _force_push(tmp_path, "main", _OLD, _NEW, fresh=True)
    f._git(repo, "config", "remote.origin.uploadpack", "cat;")  # Silent until git's pipe closes.
    check = gate._load("ci_budget_raise", f._SCRIPT)
    monkeypatch.setattr(check, "_FETCH_TIMEOUT", 0.2)
    monkeypatch.chdir(repo)
    assert check.main(["--event", "push", "--before", before, "--head", head]) == 2
    message = capsys.readouterr().err
    assert "within 0.2 s). Re-run if" in message and "next fast-forward push" in message
    for files, code in ((_OLD, 0), (_RAISED, 1)):
        tip = f._commit(repo, "on top", **files)
        result = _check(repo, head, tip, code)
        assert f"against base {head}" in result.stdout
    f._git(repo, "config", "--unset", "remote.origin.uploadpack")
    _check(repo, before, head, 0)


# The first row's head equals the merge base, so only judging from before refuses it.
@pytest.mark.parametrize("old, new, message, finding", [
    (_LOWERED, _NEW, None, f"{_PUB}: reference 50, head 100 — raised"),
    (_OLD, _RAISED, None, f"{_PUB}: reference 100, head 300 — raised"),
    (_OLD, f._doc(tolerance=5.0), None, "tolerance_pct: reference 1.0, head 5.0 — raised"),
    (_OLD, f._doc(workloads={"w.pub": 100}), None, "head absent — key removed"),
    (_OLD, f._doc(workloads={"w.pub": 100, "w.list": 200, "w3": 1}), None, "key added"),
    (_OLD, {f.BUDGET: None}, None, "the document was deleted"),
    (_OLD, f._doc(chain=f.CHAIN_B), None, "changed on a push that is not a fast-forward"),
    (_OLD, _RAISED, f._declared_raise_message(_PUB, 100, 300), "head 300 — raised"),
    (_OLD, _LOWERED, None, ""),
    ({f.BUDGET: None}, _NEW, None, ""),
    (_LOWERED, None, None, f"{_PUB}: reference 50, head 100 — raised"),
], ids=["dropped-tightening", "raise", "tolerance-raise", "key-removed", "key-added", "deleted",
        "toolchain", "declared-raise", "tightening", "absent-at-before", "backward-reset"])
def test_a_rewritten_default_branch_judges_before_against_head(
        tmp_path: Path, old: dict, new: dict | None, message: str | None, finding: str) -> None:
    repo, before, head = _force_push(tmp_path, "main", old, new, message or "rewritten tip")
    result = _check(repo, before, head, 1 if finding else 0)
    assert finding in result.stdout and ("not a fast-forward" in result.stdout) == bool(finding)


def test_side_branch_context_never_skips_a_pull_request(tmp_path: Path) -> None:
    repo, base = f._seeded(tmp_path)
    f._commit(repo, "undeclared raise", **_RAISED)
    _check(repo, base, "HEAD", 1, event="pull_request", context=("feature", "main"))
