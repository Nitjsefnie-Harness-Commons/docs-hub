"""speed.yml's apt install and paired base measurement, executed with stubs.

Each step runs under the shell GitHub gives it: `sh -e {0}` for a step of a
container job, such as speed.yml's, and `bash -e {0}` for other jobs' steps,
such as speed-rebaseline.yml's (`_run_step`), with a recording stub for every
interpreter and apt tool it calls; base resolution runs the real
scripts/ci/speed_base.py against a real repository.
"""
# pylint: disable=protected-access  # Shares the budget suite's git helpers.
from __future__ import annotations

import os
import re
import shlex
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

import test_budget_raise as f
import test_speed_pins as sp

_MEASURE = "Measure this commit's workloads"
_MISMATCH = "Ask whether the toolchain left the budget's"
_RESOLVE = "Resolve the base commit beside this one"
_BASE = "Measure the base commit beside this one"
_CHECK = "Check the counts against the committed budget"
_UPLOAD = "Upload the measurement"
_EVENT = ("DOCS_HUB_BASE_SHA", "DOCS_HUB_HEAD_SHA", "DOCS_HUB_BEFORE_SHA", "DOCS_HUB_EVENT_NAME")
# Records its argv, one NUL-joined line per call, then prints $STUB_PRINT.
_RECORDER = """#!/usr/bin/env bash
printf '%s\\0' "$@" >> "$STUB_LOG"
printf '\\n' >> "$STUB_LOG"
[ -z "${STUB_PRINT+x}" ] || printf '%s\\n' "$STUB_PRINT"
exit "${STUB_EXIT:-0}"
"""


def _steps() -> list[dict[str, Any]]:
    workflow = yaml.safe_load((f._REPO / ".github/workflows/speed.yml").read_text(encoding="utf-8"))
    return workflow["jobs"]["speed"]["steps"]


def _step(name: str) -> dict[str, Any]:
    return next(step for step in _steps() if step.get("name") == name)


def _stub(path: Path, log: Path, body: str = _RECORDER) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body.replace('"$STUB_LOG"', shlex.quote(str(log))), encoding="utf-8",
                    newline="\n")
    path.chmod(0o755)


def _calls(log: Path) -> list[list[str]]:
    if not log.exists():
        return []
    return [line.split("\0")[:-1] for line in log.read_text(encoding="utf-8").splitlines()]


def _container(step: dict[str, Any]) -> bool:
    """Whether the job holding this step runs in a container, read from the workflows."""
    jobs = [job for name in ("speed.yml", "speed-rebaseline.yml") for job in yaml.safe_load(
        (f._REPO / ".github/workflows" / name).read_text(encoding="utf-8"))["jobs"].values()
        if step in job["steps"]]
    assert jobs, "the step is in no job of the speed workflows"
    assert len({"container" in job for job in jobs}) == 1, "the step's jobs differ in container"
    return "container" in jobs[0]


def _shell(step: dict[str, Any], script: Path) -> list[str]:
    """The argv GitHub runs a step with: a step naming no shell gets `sh -e {0}` in a
    container job, where the image's dash accepts no bash syntax, else `bash -e {0}`."""
    template = step.get("shell", "sh -e {0}" if _container(step) else "bash -e {0}")
    assert "{0}" in template, f"a shell keyword this suite does not model: {template}"
    return shlex.split(template.replace("{0}", str(script)))


def _run_step(step: str | dict[str, Any], cwd: Path, runner: Path, env: dict[str, str],
              path: Path | None = None) -> subprocess.CompletedProcess[str]:
    """Run a speed.yml step named `step`, or the step `step` is, under its own shell."""
    step = _step(step) if isinstance(step, str) else step
    script = runner / "step.sh"
    script.write_text(step["run"], encoding="utf-8", newline="\n")
    inherited = {key: value for key, value in os.environ.items()
                 if key not in _EVENT and key != "DOCS_HUB_APT_SOURCES"
                 and not key.startswith(("GIT_", "STUB_"))}
    if path is not None:
        inherited["PATH"] = f"{path}{os.pathsep}{os.environ['PATH']}"
    return subprocess.run(
        _shell(step, script), cwd=cwd, check=False, capture_output=True, text=True,
        timeout=60,
        env={**inherited, "RUNNER_TEMP": str(runner),
             "GITHUB_OUTPUT": str(runner / "output.txt"),
             "GITHUB_STEP_SUMMARY": str(runner / "summary.md"), **env})


def _outputs(runner: Path) -> dict[str, str]:
    output = runner / "output.txt"
    if not output.exists():
        return {}
    return dict(line.split("=", 1) for line in output.read_text(encoding="utf-8").splitlines())


def _expression(value: str) -> str:
    body = re.sub(r"\s+", " ", value).strip()
    return body[3:-2].strip() if body.startswith("${{") and body.endswith("}}") else body


def test_the_paired_steps_sit_between_the_head_measure_and_the_upload() -> None:
    names = [step.get("name") for step in _steps()]
    paired = [_MEASURE, _MISMATCH, _RESOLVE, _BASE, _CHECK, _UPLOAD]
    assert [name for name in names if name in paired] == paired


@pytest.mark.parametrize("printed, code, expected", [
    ("true", 0, "true"), ("false", 0, "false"),
    ("maybe", 0, None), ("", 0, None), ("true", 1, None),
])
def test_the_mismatch_step_records_only_a_true_or_false_answer(
        tmp_path: Path, printed: str, code: int, expected: str | None) -> None:
    runner, log = tmp_path / "runner", tmp_path / "calls.log"
    _stub(runner / "venv/bin/python", log)
    done = _run_step(_MISMATCH, tmp_path, runner, {"STUB_PRINT": printed, "STUB_EXIT": str(code)})
    assert _calls(log) == [["scripts/ci/speed.py", "mismatch", "--measurements",
                            f"{runner}/measurement.json", "--budget", ".github/speed-budget.json"]]
    if expected is None:
        assert done.returncode != 0, done.stdout + done.stderr
        assert not _outputs(runner)
    else:
        assert done.returncode == 0, done.stdout + done.stderr
        assert _outputs(runner) == {"mismatch": expected}


def test_the_base_and_check_steps_read_the_mismatch_steps_own_answer(tmp_path: Path) -> None:
    runner = tmp_path / "runner"
    _stub(runner / "venv/bin/python", tmp_path / "calls.log")
    assert _run_step(_MISMATCH, tmp_path, runner, {"STUB_PRINT": "true"}).returncode == 0
    (key,) = _outputs(runner)
    reference = f"steps.{_step(_MISMATCH)['id']}.outputs.{key}"
    for name in (_RESOLVE, _BASE):
        assert _expression(_step(name)["if"]) == f"{reference} == 'true'", name
    assert _expression(_step(_CHECK)["env"]["DOCS_HUB_SPEED_MISMATCH"]) == reference


def test_the_resolve_step_reads_the_budget_raise_steps_event_variables() -> None:
    # The measured commit is the checkout's HEAD, never DOCS_HUB_HEAD_SHA.
    raise_env = _step("Refuse an undeclared budget raise")["env"]
    assert _step(_RESOLVE)["env"] == {name: raise_env[name] for name in _EVENT
                                      if name != "DOCS_HUB_HEAD_SHA"}


def test_both_measure_steps_count_under_the_jobs_env_alone() -> None:
    # speed.py hands os.environ to every counted child, so a step-level
    # variable on one side only would sit in that side's counts alone.
    assert "env" not in _step(_MEASURE) and "env" not in _step(_BASE)


def _checkout(tmp_path: Path) -> dict[str, str]:
    """A pull request's merge commit checked out: master + head, whose lock
    differs from master's, with master past the fork point."""
    repo = f._repo(tmp_path)
    for name in ("speed_base.py", "budget_raise.py", "budget_chain.py"):
        (repo / "scripts/ci").mkdir(parents=True, exist_ok=True)
        shutil.copyfile(f._REPO / "scripts/ci" / name, repo / "scripts/ci" / name)
    shas = {"fork": f._commit(repo, "fork", **{"requirements-speed.txt": "lock at fork\n"})}
    shas["master"] = f._commit(repo, "master moves", **{"src/other.py": "print(1)\n"})
    f._git(repo, "checkout", "-q", "-b", "side", shas["fork"])
    shas["head"] = f._commit(repo, "head", **{"requirements-speed.txt": "lock at head\n"})
    f._git(repo, "checkout", "-q", "--detach", shas["master"])
    f._git(repo, "merge", "-q", "--no-ff", "-m", "Merge head into master", shas["head"])
    return shas


def _interpreters(tmp_path: Path) -> Path:
    """`python -m venv DIR` plants a recorder at DIR/bin/python; python3 is real."""
    bin_dir = tmp_path / "bin"
    log = tmp_path / "python.log"
    _stub(bin_dir / "python", log, _RECORDER.replace(
        'exit "${STUB_EXIT:-0}"',
        f'[ "$1 $2" = "-m venv" ] && mkdir -p "$3/bin" && '
        f'cp {shlex.quote(str(bin_dir / "recorder"))} "$3/bin/python"\nexit 0\n'))
    _stub(bin_dir / "recorder", tmp_path / "base-venv.log")
    (bin_dir / "python3").write_text(f'#!/bin/sh\nexec {shlex.quote(sys.executable)} "$@"\n',
                                     encoding="utf-8", newline="\n")
    (bin_dir / "python3").chmod(0o755)
    return bin_dir


def test_a_mismatch_measures_the_base_tip_with_its_own_lock(tmp_path: Path) -> None:
    shas = _checkout(tmp_path)
    runner = tmp_path / "runner"
    runner.mkdir()
    done = _run_step(_RESOLVE, tmp_path / "repo", runner, {
        "DOCS_HUB_EVENT_NAME": "pull_request", "DOCS_HUB_BASE_SHA": shas["master"],
        "DOCS_HUB_HEAD_SHA": shas["head"], "DOCS_HUB_BEFORE_SHA": ""}, _interpreters(tmp_path))
    assert done.returncode == 0, done.stdout + done.stderr
    # The measure step gets no event variables (_run_step drops inherited ones).
    done = _run_step(_BASE, tmp_path / "repo", runner, {}, _interpreters(tmp_path))
    assert done.returncode == 0, done.stdout + done.stderr
    tree = runner / "base-tree"
    assert f._git(tree, "rev-parse", "HEAD") == shas["master"]
    assert (tmp_path / "repo/requirements-speed.txt").read_text(encoding="utf-8") \
        == "lock at head\n"
    assert (tree / "requirements-speed.txt").read_text(encoding="utf-8") == "lock at fork\n"
    assert _calls(tmp_path / "python.log") == [["-m", "venv", f"{runner}/base-venv"]]
    assert _calls(tmp_path / "base-venv.log") == [
        ["-m", "pip", "install", "--require-hashes", "-r", f"{tree}/requirements-speed.txt"],
        ["scripts/ci/speed.py", "measure", "--tree", str(tree), "--database", "docs_speed",
         "--out", f"{runner}/base-measurement.json", "--base-sha", shas["master"]]]


@pytest.mark.parametrize("event", [
    {"DOCS_HUB_EVENT_NAME": "push", "DOCS_HUB_BEFORE_SHA": "abc1234"},
    {"DOCS_HUB_EVENT_NAME": "pull_request", "DOCS_HUB_BASE_SHA": "nosuchrev"},
])
def test_an_unresolved_base_fails_the_step_before_anything_is_built(
        tmp_path: Path, event: dict[str, str]) -> None:
    shas = _checkout(tmp_path)
    runner = tmp_path / "runner"
    runner.mkdir()
    done = _run_step(_RESOLVE, tmp_path / "repo", runner,
                     {"DOCS_HUB_HEAD_SHA": shas["head"], **event}, _interpreters(tmp_path))
    assert done.returncode != 0
    assert "speed-base: " in done.stderr
    assert not (runner / "base-tree").exists()
    assert _calls(tmp_path / "python.log") == [] and _calls(tmp_path / "base-venv.log") == []


@pytest.mark.parametrize("mismatch, event, expected", [
    ("true", "push", ["--base-measurements", "{runner}/base-measurement.json"]),
    ("false", "push", []),
    ("true", "pull_request", ["--base-measurements", "{runner}/base-measurement.json",
                              "--refuse-mismatch"]),
    ("false", "pull_request", ["--refuse-mismatch"]),
    ("true", "workflow_dispatch", ["--base-measurements", "{runner}/base-measurement.json"]),
    ("false", "pull_request_target", []),
    ("false", "", []),
    ("", "pull_request", None), ("maybe", "push", None),
])
def test_the_check_step_passes_its_flags_by_mismatch_and_event(
        tmp_path: Path, mismatch: str, event: str, expected: list[str] | None) -> None:
    runner, log = tmp_path / "runner", tmp_path / "calls.log"
    _stub(runner / "venv/bin/python", log)
    for name in ("speed_budget.py", "speed_paired.py", "budget_chain.py"):
        (tmp_path / "scripts/ci").mkdir(parents=True, exist_ok=True)
        (tmp_path / "scripts/ci" / name).write_text("", encoding="utf-8")
    done = _run_step(_CHECK, tmp_path, runner,
                     {"DOCS_HUB_SPEED_MISMATCH": mismatch, "DOCS_HUB_EVENT_NAME": event})
    if expected is None:
        assert done.returncode != 0 and _calls(log) == [], done.stdout + done.stderr
        return
    assert done.returncode == 0, done.stdout + done.stderr
    assert _calls(log) == [["scripts/ci/speed.py", "check", "--measurements",
                            f"{runner}/measurement.json", "--budget", ".github/speed-budget.json",
                            "--summary", f"{runner}/summary.md",
                            *(arg.format(runner=runner) for arg in expected)]]


def test_the_check_step_refuses_a_missing_budget_chain(tmp_path: Path) -> None:
    runner, log = tmp_path / "runner", tmp_path / "calls.log"
    _stub(runner / "venv/bin/python", log)
    for name in ("speed_budget.py", "speed_paired.py"):
        (tmp_path / "scripts/ci").mkdir(parents=True, exist_ok=True)
        (tmp_path / "scripts/ci" / name).write_text("", encoding="utf-8")
    done = _run_step(_CHECK, tmp_path, runner,
                     {"DOCS_HUB_SPEED_MISMATCH": "false", "DOCS_HUB_EVENT_NAME": "push"})
    assert done.returncode != 0 and _calls(log) == []


def test_the_check_step_reads_the_event_name_through_its_env_alone() -> None:
    step = _step(_CHECK)
    assert _expression(step["env"]["DOCS_HUB_EVENT_NAME"]) == "github.event_name"
    assert "${{" not in step["run"]


_INSTALL = "Install git, the Postgres client and valgrind"
_ORIGINAL = "ORIGINAL\n"
# python3 for the install step: bounded_apt.py is recorded (with the sources file as it
# stood at the call), speed_pins.py runs for real unless $STUB_FAIL names its subcommand,
# which prints a plausible answer and then fails, so a step that ignored the status goes on.
# Each speed_pins.py subcommand is logged, so a command after a failure shows.
_PYTHON3 = """#!/usr/bin/env bash
if [ "$1" = scripts/ci/bounded_apt.py ]; then
  shift
  printf '%s\\0' "$@" >> "$STUB_LOG"
  printf '\\n' >> "$STUB_LOG"
  cp "$DOCS_HUB_APT_SOURCES" "$STUB_SEEN-$7"
  exit 0
fi
[ "$1" != scripts/ci/speed_pins.py ] || echo "$2" >> "$STUB_SEEN-pins"
if [ "$1 $2" = "scripts/ci/speed_pins.py ${STUB_FAIL:-}" ]; then
  case "$2" in
    snapshot) echo 20261123T000000Z ;;
    packages) echo "valgrind=1:3.24.0-3 libc6-dbg=2.41-12+deb13u5" ;;
  esac
  echo "stub: speed_pins $2 failed" >&2
  exit 1
fi
exec PYTHON "$@"
"""


_FIXTURE_SOURCES = object()  # _install's default: the sources file it writes in tmp_path


def _install(tmp_path: Path, image: str | None = None, fail: str = "",
             sources: str | None | object = _FIXTURE_SOURCES, **apt: Any,
             ) -> tuple[subprocess.CompletedProcess[str], list[list[str]]]:
    """Run the install step in an image whose sources file holds `image` (default: one built
    at 20261123T000000Z); `apt` is what the stubbed dpkg-query and apt-cache answer
    (sp.stub_env). `sources` None leaves DOCS_HUB_APT_SOURCES out, a string is its value,
    and by default it names the fixture's file in tmp_path. The host's /etc is never named."""
    repo, runner, log = tmp_path / "repo", tmp_path / "runner", tmp_path / "calls.log"
    (repo / "scripts/ci").mkdir(parents=True)
    shutil.copyfile(f._REPO / "scripts/ci/speed_pins.py", repo / "scripts/ci/speed_pins.py")
    (tmp_path / "debian.sources").write_text(
        sp._image_sources() if image is None else image, encoding="utf-8")
    _stub(tmp_path / "bin/python3", log, _PYTHON3.replace("PYTHON", shlex.quote(sys.executable)))
    sp.apt_stubs(tmp_path / "bin")
    runner.mkdir()
    target = {} if sources is None else {"DOCS_HUB_APT_SOURCES": str(
        tmp_path / "debian.sources" if sources is _FIXTURE_SOURCES else sources)}
    done = _run_step(_INSTALL, repo, runner, {
        **target, **sp.stub_env(**apt), "HOME": str(tmp_path), "GITHUB_WORKSPACE": str(repo),
        "STUB_SEEN": str(tmp_path / "seen"), "STUB_FAIL": fail}, tmp_path / "bin")
    return done, _calls(log)


def _pins_run(tmp_path: Path) -> list[str]:
    """The speed_pins.py subcommands the step ran, in order."""
    return (tmp_path / "seen-pins").read_text(encoding="utf-8").split()


def _apt_calls(tmp_path: Path, install: str | None) -> list[list[str]]:
    """The two bounded apt calls; `install` is the pair of counted packages, None for none."""
    evidence = f"{tmp_path}/runner/apt-evidence"
    apt = ["-o", "Acquire::Retries=0", "-o", "Acquire::http::Timeout=30",
           "-o", "Acquire::https::Timeout=30"]
    update = ["--budget", "120", "--evidence", f"{evidence}/update", "--", "apt-get", "update",
              "--error-on=any", *apt]
    if install is None:
        return [update]
    return [update, ["--budget", "420", "--evidence", f"{evidence}/install", "--", "apt-get",
                     "install", *apt, "-y", "--no-install-recommends", "git",
                     "postgresql-client", *install.split()]]


def _check_install(tmp_path: Path, done: subprocess.CompletedProcess[str],
                   calls: list[list[str]], snapshot: str, packages: str) -> None:
    assert done.returncode == 0, done.stdout + done.stderr
    assert calls == _apt_calls(tmp_path, packages)
    # The sources were in place before the first apt command, not just by the end.
    expected = sp.SOURCES.format(ts=snapshot)
    assert (tmp_path / "seen-update").read_text(encoding="utf-8") == expected
    assert (tmp_path / "debian.sources").read_text(encoding="utf-8") == expected
    assert not (tmp_path / "runner/debian.sources").exists()
    assert _outputs(tmp_path / "runner") == {"evidence": f"{tmp_path}/runner/apt-evidence"}
    assert str(tmp_path / "repo") in (tmp_path / ".gitconfig").read_text(encoding="utf-8")


def test_the_install_step_writes_todays_sources_and_installs_todays_versions(
        tmp_path: Path) -> None:
    done, calls = _install(tmp_path)
    _check_install(tmp_path, done, calls, "20261123T000000Z",
                   "valgrind=1:3.24.0-3 libc6-dbg=2.41-12+deb13u5")
    assert (tmp_path / "debian.sources").read_text(encoding="utf-8") == sp._HEREDOC


def test_a_different_image_flows_through_the_same_step_unchanged(tmp_path: Path) -> None:
    # The image's own file, read before the overwrite, names the snapshot; nothing committed does.
    image = sp._image_sources("20270102T030405Z", "20270102T030405Z")
    done, calls = _install(tmp_path, image, libc6="2.42-1", valgrind="1:3.25.0-1",
                           libc6_dbg="2.42-1")
    _check_install(tmp_path, done, calls, "20270102T030405Z",
                   "valgrind=1:3.25.0-1 libc6-dbg=2.42-1")


def test_the_shell_the_steps_run_under_refuses_the_syntax_that_failed_the_live_job(
        tmp_path: Path) -> None:
    # Without this the install tests would pass on a host whose sh is bash.
    script = tmp_path / "bashism.sh"
    script.write_text('pins="a b"\nmapfile -t counted <<< "$pins"\n', encoding="utf-8")
    assert subprocess.run(_shell(_step(_INSTALL), script), check=False, capture_output=True,
                          timeout=60).returncode != 0


@pytest.mark.parametrize("fail", ["snapshot", "sources"])
def test_a_failing_helper_fails_the_install_step_before_the_target_or_apt(
        tmp_path: Path, fail: str) -> None:
    done, calls = _install(tmp_path, fail=fail)
    assert done.returncode != 0, done.stdout + done.stderr
    assert f"stub: speed_pins {fail} failed" in done.stderr, done.stderr
    assert calls == []
    # No later helper command ran: the step stopped at the failing one.
    assert _pins_run(tmp_path) == ["snapshot", "sources"][:["snapshot", "sources"].index(fail) + 1]
    assert (tmp_path / "debian.sources").read_text(encoding="utf-8") == sp._image_sources()


def test_an_image_that_names_no_snapshot_fails_the_step_and_keeps_its_sources(
        tmp_path: Path) -> None:
    done, calls = _install(tmp_path, _ORIGINAL)
    assert done.returncode != 0, done.stdout + done.stderr
    assert "speed-pins:" in done.stderr and "archive/debian/" in done.stderr
    assert calls == []
    assert (tmp_path / "debian.sources").read_text(encoding="utf-8") == _ORIGINAL


@pytest.mark.parametrize("fail, apt, complaint", [
    ("packages", {}, "stub: speed_pins packages failed"),
    ("", {"libc6_dbg": "2.41-12+deb13u6"}, "is not the image's libc6"),
    ("", {"valgrind": "(none)"}, "valgrind candidate '(none)'"),
    ("", {"dpkg_exit": 1}, "dpkg-query failed")])
def test_unresolved_packages_fail_the_install_step_after_update_and_before_install(
        tmp_path: Path, fail: str, apt: dict[str, Any], complaint: str) -> None:
    done, calls = _install(tmp_path, fail=fail, **apt)
    assert done.returncode != 0, done.stdout + done.stderr
    assert complaint in done.stderr, done.stderr
    assert calls == _apt_calls(tmp_path, None)
    assert _pins_run(tmp_path) == ["snapshot", "sources", "packages"]


@pytest.mark.parametrize("sources", [None, ""])
def test_the_install_step_without_a_sources_path_fails_before_any_write_or_apt_command(
        tmp_path: Path, sources: str | None) -> None:
    done, calls = _install(tmp_path, sources=sources)
    assert done.returncode != 0
    assert "set DOCS_HUB_APT_SOURCES to the deb822 file to write" in done.stderr, done.stderr
    assert calls == []
    # Only the fixture inputs and the step script exist: no output line, temp file or helper
    # log, so the guard ran before every command of the step.
    assert sorted(path.relative_to(tmp_path).as_posix()
                  for path in tmp_path.rglob("*") if path.is_file()) == [
        "bin/apt-cache", "bin/dpkg-query", "bin/python3", "debian.sources",
        "repo/scripts/ci/speed_pins.py", "runner/step.sh"]
    assert (tmp_path / "debian.sources").read_text(encoding="utf-8") == sp._image_sources()


def test_the_install_step_names_its_sources_file_through_env_alone() -> None:
    step = _step(_INSTALL)
    assert step["id"] == "apt"
    assert step["env"] == {"DOCS_HUB_APT_SOURCES": "/etc/apt/sources.list.d/debian.sources"}
    assert "${{" not in step["run"]
