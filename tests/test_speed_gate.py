"""Tests for the instruction-count speed gate (scripts/ci/speed.py)."""
from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import pytest

_REPO = Path(__file__).resolve().parent.parent
_SCRIPT = _REPO / "scripts/ci/speed.py"
_POLICY = _REPO / "scripts/ci/speed_budget.py"


def _load(name: str, path: Path) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(name="speed")
def _speed() -> ModuleType:
    return _load("ci_speed", _SCRIPT)


@pytest.fixture(name="policy")
def _policy() -> ModuleType:
    return _load("ci_speed_budget", _POLICY)


TOOLCHAIN = {"python": "3.15.1 (main, Oct 21 2026, 14:53:25) [GCC 13.3.0]",
             "valgrind": "valgrind-3.24.0",
             "image": "python:3.15.1-slim-trixie@sha256:" + "53" * 32,
             "lock_sha256": "ab" * 32}

# Differs from TOOLCHAIN in one field, so a mutant copying either side's toolchain fails.
MEASURED_CHAIN = {**TOOLCHAIN, "lock_sha256": "cd" * 32}


def _measurement(counts: dict[str, int], chain: dict | None = None) -> dict:
    return {"toolchain": dict(chain if chain is not None else TOOLCHAIN), "counts": counts}


def _budget(counts: dict[str, int] | None = None, **fields: object) -> dict:
    document = {"schema_version": 1, "counter": "cachegrind-ir",
                "tolerance_pct": 30, "toolchain": dict(TOOLCHAIN),
                "workloads": counts or {"service.publish": 1000,
                                        "service.list": 2000}}
    return {**document, **fields}


def _rows(result: dict) -> dict[str, str]:
    return {row["name"]: row["verdict"] for row in result["rows"]}


def test_budget_refuses_malformed_json(policy: ModuleType, tmp_path: Path) -> None:
    path = tmp_path / "budget.json"
    path.write_text("{not json", encoding="utf-8")
    with pytest.raises(policy.BudgetError, match="budget.json"):
        policy.load(path)


@pytest.mark.parametrize("document", [[], "x"])
def test_a_measurement_that_is_not_an_object_is_refused(
        policy: ModuleType, tmp_path: Path, document: object) -> None:
    path = tmp_path / "m.json"
    path.write_text(json.dumps(document), encoding="utf-8")
    with pytest.raises(policy.BudgetError, match="not a JSON object"):
        policy.load_measurement(path)


@pytest.mark.parametrize("fields, match", [
    ({"extra": 1}, "unknown budget field"),
    *(({"workloads": {"service.publish": count}}, "service.publish")
      for count in ("900", 900.0, True, 0, -1)),
    *(({"tolerance_pct": float(literal)}, "tolerance_pct") for literal in ("inf", "nan", "-inf")),
    ({"counter": "wall-clock"}, "counter"),
    ({"toolchain": {**TOOLCHAIN, "compiler": "gcc 13"}}, "compiler"),
])
def test_budget_refuses_a_bad_field(policy: ModuleType, fields: dict, match: str) -> None:
    with pytest.raises(policy.BudgetError, match=match):
        policy.validate(_budget(**fields))


@pytest.mark.parametrize("field", ["schema_version", "counter", "tolerance_pct",
                                   "toolchain", "workloads"])
def test_budget_refuses_a_missing_field(policy: ModuleType, field: str) -> None:
    document = _budget()
    del document[field]
    with pytest.raises(policy.BudgetError, match="missing budget field"):
        policy.validate(document)


def test_check_passes_a_count_within_tolerance(policy: ModuleType) -> None:
    result = policy.check(_budget(), _measurement({"service.publish": 1299, "service.list": 2000}))
    assert result["failed"] is False
    rows = {row["name"]: row for row in result["rows"]}
    assert rows["service.publish"]["verdict"] == "ok"
    assert rows["service.publish"]["delta"] == 299


@pytest.mark.parametrize("counts, chain, name, verdict, failed", [
    ({"service.publish": 1300, "service.list": 2000}, {}, "service.publish", "ok", False),
    ({"service.publish": 1301, "service.list": 2000}, {}, "service.publish", "FAIL", True),
    ({"service.list": 2000}, {}, "service.publish", "missing", True),
    ({"service.publish": 5, "service.list": 2000, "cli.text": 7}, {}, "cli.text", "unknown", True),
    ({"service.publish": 900000, "service.list": 2000}, {"image": None},
     "service.publish", "not compared", False),
])
def test_check_judges_each_workload(policy: ModuleType, counts: dict, chain: dict, name: str,
                                    verdict: str, failed: bool) -> None:
    result = policy.check(_budget(), _measurement(counts, {**TOOLCHAIN, **chain}))
    assert _rows(result)[name] == verdict
    assert result["failed"] is failed


def test_check_on_a_toolchain_mismatch_compares_nothing(policy: ModuleType) -> None:
    measured = {**TOOLCHAIN, "valgrind": "valgrind-3.22.0"}
    result = policy.check(_budget(),
                          _measurement({"service.publish": 900000,
                                        "service.list": 2000}, measured))
    assert result["failed"] is False
    assert result["toolchain_diff"] == {"valgrind": ("valgrind-3.24.0", "valgrind-3.22.0")}
    assert set(_rows(result).values()) == {"not compared"}


def test_check_reports_a_malformed_budget_with_exit_one(
        speed: ModuleType, tmp_path: Path,
        capsys: pytest.CaptureFixture[str]) -> None:
    budget, measurement = tmp_path / "budget.json", tmp_path / "m.json"
    budget.write_text("{not json", encoding="utf-8")
    measurement.write_text(json.dumps(_measurement(
        {"service.publish": 1000, "service.list": 2000})), encoding="utf-8")
    assert speed.main(["check", "--measurements", str(measurement), "--budget", str(budget)]) == 1
    assert "budget.json" in capsys.readouterr().err


def test_check_exits_zero_on_a_toolchain_mismatch(speed: ModuleType,
                                                  tmp_path: Path,
                                                  capsys: pytest.CaptureFixture[str]) -> None:
    budget, measurement = tmp_path / "budget.json", tmp_path / "m.json"
    budget.write_text(json.dumps(_budget()), encoding="utf-8")
    measurement.write_text(json.dumps(_measurement(
        {"service.publish": 900000, "service.list": 900000},
        {**TOOLCHAIN, "valgrind": "valgrind-3.22.0"})), encoding="utf-8")
    assert speed.main(["check", "--measurements", str(measurement), "--budget", str(budget)]) == 0
    assert ("toolchain: MISMATCH — counts not compared without a base measurement"
            in capsys.readouterr().out.splitlines())


def test_check_fails_a_count_past_the_budget_with_exit_one(
        speed: ModuleType, tmp_path: Path) -> None:
    budget, measurement = tmp_path / "budget.json", tmp_path / "m.json"
    budget.write_text(json.dumps(_budget()), encoding="utf-8")
    measurement.write_text(json.dumps(_measurement(
        {"service.publish": 1301, "service.list": 2000})), encoding="utf-8")
    assert speed.main(["check", "--measurements", str(measurement), "--budget", str(budget)]) == 1


def test_check_renders_the_wall_time_table(speed: ModuleType, tmp_path: Path,
                                           capsys: pytest.CaptureFixture[str]) -> None:
    budget, measurement = tmp_path / "budget.json", tmp_path / "m.json"
    summary = tmp_path / "summary.md"
    budget.write_text(json.dumps(_budget()), encoding="utf-8")
    fixture = _measurement({"service.publish": 1000, "service.list": 2000})
    fixture["wall_seconds"] = {"service.publish": 0.5, "service.list": 0.25}
    measurement.write_text(json.dumps(fixture), encoding="utf-8")
    assert speed.main(["check", "--measurements", str(measurement),
                       "--budget", str(budget), "--summary", str(summary)]) == 0
    out = capsys.readouterr().out
    assert "### Wall time (non-gating)" in out
    assert "off-CPU" in out
    assert "| service.publish | 0.500 |" in out
    summary_text = summary.read_text(encoding="utf-8")
    assert "### Wall time (non-gating)" in summary_text
    assert "| service.publish | 0.500 |" in summary_text


# The budget is 1000 and 2000. tolerance_pct 30 puts the margin at 15%, so 850 sits on it.
@pytest.mark.parametrize("counts, tolerance, chain, expected", [
    ((800, 2500), 30, TOOLCHAIN, (800, 2000)),
    ((850, 2000), 30, TOOLCHAIN, None),
    ((849, 1800), 30, TOOLCHAIN, (849, 2000)),
    ((999, 2000), 0, TOOLCHAIN, (999, 2000)),
    ((1100, 1600), 30, TOOLCHAIN, (1000, 1600)),
    ((1000, 2000), 30, TOOLCHAIN, None),
    ((800, 2000), 30, MEASURED_CHAIN, None),
    ((1400, 900), 30, TOOLCHAIN, None),
], ids=["one-fell", "on-the-margin", "past-and-inside-the-margin", "zero-tolerance",
        "never-raises", "nothing-fell", "toolchain-mismatch", "after-a-failure"])
def test_tighten_lowers_only_a_drop_past_half_the_tolerance(
        policy: ModuleType, counts: tuple, tolerance: int, chain: dict, expected: tuple) -> None:
    names = ("service.publish", "service.list")
    result = policy.tighten(_budget(tolerance_pct=tolerance),
                            _measurement(dict(zip(names, counts)), chain))
    assert result == (expected and dict(zip(names, expected)))


def test_tighten_writes_the_budget_only_when_something_fell(
        speed: ModuleType, tmp_path: Path) -> None:
    budget, measurement = tmp_path / "budget.json", tmp_path / "m.json"
    budget.write_text(json.dumps(_budget()), encoding="utf-8")
    measurement.write_text(json.dumps(_measurement(
        {"service.publish": 800, "service.list": 2500})), encoding="utf-8")
    assert speed.main(["tighten", "--measurements", str(measurement), "--budget", str(budget)]) == 0
    document = json.loads(budget.read_text(encoding="utf-8"))
    assert document["workloads"] == {"service.publish": 800, "service.list": 2000}
    assert document["toolchain"] == TOOLCHAIN
    assert document["tolerance_pct"] == 30
    before = budget.read_bytes()
    # A drop inside the margin (800 * 0.85 = 680) writes nothing either.
    measurement.write_text(json.dumps(_measurement(
        {"service.publish": 750, "service.list": 2000})), encoding="utf-8")
    assert speed.main(["tighten", "--measurements", str(measurement), "--budget", str(budget)]) == 0
    assert budget.read_bytes() == before
    # A toolchain difference blocks the write even when counts fell past the margin of the
    # already tightened half (800), so a mutant tightening past the mismatch changes the bytes.
    measurement.write_text(json.dumps(_measurement(
        {"service.publish": 600, "service.list": 2500}, MEASURED_CHAIN)),
        encoding="utf-8")
    assert speed.main(["tighten", "--measurements", str(measurement), "--budget", str(budget)]) == 0
    assert budget.read_bytes() == before


def test_rebaseline_rewrites_toolchain_and_workloads(policy: ModuleType) -> None:
    document = policy.rebaseline(
        _budget(),
        _measurement({"service.publish": 1500, "service.list": 2600},
                     MEASURED_CHAIN),
        ("service.publish", "service.list"))
    assert document["toolchain"] == MEASURED_CHAIN
    assert document["workloads"] == {"service.publish": 1500, "service.list": 2600}
    assert document["tolerance_pct"] == 30
    assert document["counter"] == "cachegrind-ir"
    assert document["schema_version"] == 1


def test_rebaseline_refuses_a_measurement_that_misses_a_workload(policy: ModuleType) -> None:
    with pytest.raises(policy.BudgetError, match="service.list"):
        policy.rebaseline(_budget(), _measurement({"service.publish": 1500}),
                          ("service.publish", "service.list"))


def test_rebaseline_without_a_budget_seeds_the_default_tolerance(policy: ModuleType) -> None:
    document = policy.rebaseline(
        None, _measurement({"service.publish": 1500, "service.list": 2600}),
        ("service.publish", "service.list"))
    assert document["tolerance_pct"] == 1.0


def test_measure_writes_counts_toolchain_wall_and_base_sha_of_this_checkout_by_default(
        speed: ModuleType, monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path) -> None:
    counts = dict.fromkeys(speed.WORKLOADS, 111)
    trees: list[Path] = []
    monkeypatch.setattr(speed, "reset", lambda tree, database: trees.append(tree))
    monkeypatch.setattr(speed, "counted", lambda database, name, scratch, tree,
                        binary="valgrind": trees.append(tree) or 111)
    monkeypatch.setattr(speed, "wall_times", lambda database, tree: trees.append(tree)
                        or dict.fromkeys(speed.WORKLOADS, 0.5))
    locks: list[Path] = []
    monkeypatch.setattr(speed.speed_budget, "toolchain", lambda lock, binary="valgrind":
                        locks.append(lock) or dict(TOOLCHAIN))
    # Away from the checkout, so a default of the caller's cwd differs from it.
    monkeypatch.chdir(tmp_path)
    out = tmp_path / "measurements.json"
    # A runner has no valgrind; the counter binary only has to exist and is never exec'd.
    assert speed.main(["measure", "--database", "docs_speed_test",
                       "--out", str(out), "--base-sha", "abc123",
                       "--valgrind", sys.executable]) == 0
    artifact = json.loads(out.read_text(encoding="utf-8"))
    assert artifact["counts"] == counts
    assert artifact["toolchain"] == TOOLCHAIN
    assert artifact["wall_seconds"] == dict.fromkeys(speed.WORKLOADS, 0.5)
    assert artifact["base_sha"] == "abc123"
    # One reset and one count per workload, the final reset, the wall run.
    assert trees == [_REPO] * (2 * len(speed.WORKLOADS) + 2)
    assert locks == [_REPO / "requirements-speed.txt"]


def test_workload_prints_the_counts_as_json(speed: ModuleType,
                                            monkeypatch: pytest.MonkeyPatch,
                                            capsys: pytest.CaptureFixture[str]) -> None:
    counts = dict.fromkeys(speed.WORKLOADS, 111)
    monkeypatch.setattr(speed, "workload", lambda database, names=None, binary="valgrind": counts)
    assert speed.main(["workload", "--database", "docs_speed_test",
                       "--valgrind", sys.executable]) == 0
    assert json.loads(capsys.readouterr().out) == counts


def test_workload_refuses_a_server_that_exits_at_startup(tmp_path: Path) -> None:
    stub, marker = tmp_path / "valgrind-stub", tmp_path / "stub-ran"
    # POSIX: the stub is the server and exits at startup. The marker proves the flag was
    # threaded; with a real valgrind the test would pass either way.
    stub.write_text('#!/bin/sh\n: > "$STUB_MARKER"\nexit 3\n', encoding="utf-8")
    stub.chmod(0o755)
    done = subprocess.run([sys.executable, str(_SCRIPT), "workload", "--database", "x",
                           "--valgrind", str(stub)],
                          cwd=tmp_path, capture_output=True, text=True, check=False,
                          env={**os.environ, "STUB_MARKER": str(marker)})
    assert done.returncode != 0
    assert "the server exited" in done.stderr
    assert marker.is_file()


def test_a_counted_run_refuses_a_missing_valgrind_binary(
        speed: ModuleType, tmp_path: Path,
        capsys: pytest.CaptureFixture[str]) -> None:
    assert speed.main(["workload", "--database", "x", "--valgrind", "/nonexistent/valgrind"]) == 1
    error = capsys.readouterr().err
    assert "no valgrind binary at /nonexistent/valgrind" in error
    assert "Traceback" not in error
    assert not list(tmp_path.iterdir())
    out = tmp_path / "m.json"
    assert speed.main(["measure", "--database", "x", "--out", str(out),
                       "--valgrind", "/nonexistent/valgrind"]) == 1
    assert "no valgrind binary at" in capsys.readouterr().err
    assert not out.exists()


@pytest.mark.parametrize("count", [0, -1, True, 1.5, "1000"])
def test_measurement_refuses_an_invalid_count(
        policy: ModuleType, tmp_path: Path, count: object) -> None:
    path = tmp_path / "measurement.json"
    path.write_text(json.dumps(_measurement({"service.publish": count})), encoding="utf-8")
    with pytest.raises(policy.BudgetError, match="integers"):
        policy.load_measurement(path)


@pytest.mark.parametrize("field", ["python", "valgrind", "image", "lock_sha256"])
@pytest.mark.parametrize("value", [[], {}, 1, False])
@pytest.mark.parametrize("kind", ["budget", "measurement"])
def test_toolchain_refuses_values_other_than_strings_or_null(
        policy: ModuleType, tmp_path: Path, field: str,
        value: object, kind: str) -> None:
    chain = {**TOOLCHAIN, field: value}
    document = (_budget(toolchain=chain) if kind == "budget"
                else _measurement({"service.publish": 1000}, chain))
    path = tmp_path / "data.json"
    path.write_text(json.dumps(document), encoding="utf-8")
    load = policy.load if kind == "budget" else policy.load_measurement
    with pytest.raises(policy.BudgetError, match="toolchain"):
        load(path)


def test_tighten_refuses_zero_without_rewriting_the_budget(
        speed: ModuleType, tmp_path: Path) -> None:
    budget, measurement = tmp_path / "budget.json", tmp_path / "m.json"
    budget.write_text(json.dumps(_budget()), encoding="utf-8")
    original = budget.read_bytes()
    measurement.write_text(json.dumps(_measurement(
        {"service.publish": 0, "service.list": 2000})), encoding="utf-8")
    assert speed.main(["tighten", "--measurements", str(measurement), "--budget", str(budget)]) == 1
    assert budget.read_bytes() == original
