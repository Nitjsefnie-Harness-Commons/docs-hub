#!/usr/bin/env python3
"""Run a command within a budget and retain its output as evidence."""
from __future__ import annotations

import argparse
import ctypes
import math
import os
import re
import shlex
import signal
import stat as stat_module
import subprocess
import sys
import tempfile
import threading
import time
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import BinaryIO

LOG_CAP = 8 * 1024 * 1024
RSS_CAP = 1024 ** 3
LINE_CAP = 500
POLL_INTERVAL = 0.5
KILL_GRACE = 5.0
# Half the budget, so a hung attempt always leaves time for another.
ATTEMPT_SHARE = 0.5
BACKOFF_INITIAL = 1.0
BACKOFF_MAX = 30.0
_STAMP = re.compile(r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}Z ")
PR_SET_CHILD_SUBREAPER = 36
PR_GET_CHILD_SUBREAPER = 37


def _prctl(option: int, value: object) -> None:
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.prctl(option, value, 0, 0, 0) != 0:
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error))


@contextmanager
def _subreaper() -> Iterator[None]:
    previous = ctypes.c_int()
    _prctl(PR_GET_CHILD_SUBREAPER, ctypes.byref(previous))
    if not previous.value:
        _prctl(PR_SET_CHILD_SUBREAPER, 1)
    try:
        yield
    finally:
        if not previous.value:
            _prctl(PR_SET_CHILD_SUBREAPER, 0)


@dataclass(frozen=True)
class Process:
    pid: int
    ppid: int
    state: str
    name: str
    rss: int
    hwm: str
    peak: str
    threads: str
    wchan: str
    cmdline: str


def _process(path: Path, group: int) -> Process | None:
    try:
        stat = (path / "stat").read_text(encoding="utf-8", errors="replace")
        close = stat.rfind(")")
        fields = stat[close + 1:].split()
        if int(fields[2]) != group:
            return None
        status = dict(line.split(":", 1) for line in
                      (path / "status").read_text(encoding="utf-8", errors="replace").splitlines()
                      if ":" in line)
        rss = int(status.get("VmRSS", "0 kB").split()[0]) * 1024
        return Process(int(path.name), int(fields[1]), fields[0],
                       stat[stat.find("(") + 1:close], rss,
                       status.get("VmHWM", " unavailable").strip().replace("kB", "KiB"),
                       status.get("VmPeak", " unavailable").strip().replace("kB", "KiB"),
                       status.get("Threads", " unavailable").strip(),
                       (path / "wchan").read_text(encoding="utf-8").strip(),
                       (path / "cmdline").read_bytes().replace(b"\0", b" ").decode(
                           "utf-8", errors="replace").strip())
    except (FileNotFoundError, ProcessLookupError):
        return None


def _group(group: int) -> list[Process]:
    processes = []
    for path in Path("/proc").iterdir():
        if path.name.isdecimal():
            process = _process(path, group)
            if process is not None:
                processes.append(process)
    return processes


def _signal(group: int, sig: int) -> bool:
    try:
        os.killpg(group, sig)
    except ProcessLookupError:
        return False
    return True


def _reap_group(child: subprocess.Popen, deadline: float) -> None:
    child.poll()
    while time.monotonic() < deadline:
        try:
            status = os.waitid(os.P_PGID, child.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT)
            if status is None:
                return
            if status.si_pid == child.pid:
                child.poll()
            else:
                os.waitpid(status.si_pid, os.WNOHANG)
        except ChildProcessError:
            return


def _wait_group(child: subprocess.Popen, deadline: float) -> bool:
    while True:
        _reap_group(child, deadline)
        if not _signal(child.pid, 0):
            return True
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return False
        time.sleep(min(POLL_INTERVAL, remaining))


def _stop(child: subprocess.Popen) -> None:
    _signal(child.pid, signal.SIGTERM)
    if not _wait_group(child, time.monotonic() + KILL_GRACE):
        _signal(child.pid, signal.SIGKILL)
        if not _wait_group(child, time.monotonic() + KILL_GRACE):
            print(f"process group {child.pid} did not exit after SIGKILL", file=sys.stderr)
    try:
        child.wait(timeout=KILL_GRACE)
    except subprocess.TimeoutExpired:
        print(f"process {child.pid} could not be reaped", file=sys.stderr)


def _copy(source: BinaryIO, log: Path) -> None:
    """Append the output to the log, each line after the UTC time its first byte arrived."""
    fresh = True
    with source, log.open("ab", buffering=0) as output:
        while chunk := os.read(source.fileno(), 65536):
            now = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3]
            stamp = f"{now}Z ".encode()
            stamped = chunk.replace(b"\n", b"\n" + stamp)
            if chunk.endswith(b"\n"):
                stamped = stamped[:-len(stamp)]
            output.write(stamp + stamped if fresh else stamped)
            fresh = chunk.endswith(b"\n")


def _next_mirror(lists: Path) -> None:
    """Move each apt mirror list's first mirror to its end; the priorities stay in place."""
    for path in lists.glob("*.list"):
        rows = [line.split("\t") for line in path.read_text(encoding="utf-8").splitlines()]
        uris = [row[0] for row in rows]
        path.write_text("".join("\t".join([uri, *row[1:]]) + "\n" for uri, row in
                                zip(uris[1:] + uris[:1], rows)), encoding="utf-8")


def _state(path: Path, reason: str, threshold: str, measured: str,
           elapsed: float, size: int, processes: list[Process]) -> None:
    lines = [f"reason: {reason}", f"threshold: {threshold}", f"measured: {measured}",
             f"elapsed: {elapsed:.3f} seconds", f"log size: {size} B"]
    for process in processes:
        lines.extend([f"pid: {process.pid}", f"ppid: {process.ppid}",
                      f"state: {process.state}", f"name: {process.name}",
                      f"VmRSS: {process.rss // 1024} KiB", f"VmHWM: {process.hwm}",
                      f"VmPeak: {process.peak}", f"Threads: {process.threads}",
                      f"wchan: {process.wchan}", f"cmdline: {process.cmdline}"])
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _watch(child: subprocess.Popen, log: Path, state: Path, started: float,
           deadline: float) -> tuple[int, str]:
    while True:
        _reap_group(child, deadline)
        size = log.stat().st_size
        processes = _group(child.pid)
        rss = sum(process.rss for process in processes)
        status = child.poll()
        if status is not None and not _signal(child.pid, 0):
            return status, f"exit status {status}"
        now = time.monotonic()
        if now >= deadline:
            reason = "deadline"
            threshold = f"{deadline - started:.3f} seconds"
            measured = f"{now - started:.3f} seconds"
        elif size > LOG_CAP:
            reason, threshold, measured = "log-size", f"{LOG_CAP} B", f"{size} B"
        elif rss > RSS_CAP:
            reason, threshold, measured = "memory", f"{RSS_CAP} B", f"{rss} B"
        else:
            delay = max(0, min(POLL_INTERVAL, deadline - time.monotonic()))
            if status is None:
                try:
                    child.wait(timeout=delay)
                except subprocess.TimeoutExpired:
                    pass
            else:
                time.sleep(delay)
            continue
        _state(state, reason, threshold, measured, now - started, size, processes)
        _stop(child)
        return 124, f"{reason} ({measured})"


def _read_log(path: Path, *, tail: bool = False) -> str:
    with path.open("rb") as output:
        if tail:
            output.seek(0, os.SEEK_END)
            output.seek(max(0, output.tell() - LOG_CAP))
        return output.read(LOG_CAP).decode("utf-8", errors="replace")


def _compact_log(path: Path) -> None:
    with path.open("rb") as source:
        info = os.fstat(source.fileno())
        if info.st_size <= LOG_CAP:
            return
        half = LOG_CAP // 2
        head = source.read(half)
        source.seek(info.st_size - half)
        tail = source.read(half)
        separator = b"" if not head or head.endswith(b"\n") else b"\n"
        removed = info.st_size - len(head) - len(tail)
        marker = separator + f"... {removed} bytes elided ...\n".encode()
        temporary = tempfile.NamedTemporaryFile(dir=path.parent, prefix=f".{path.name}.",
                                                suffix=".tmp", delete=False)
        target = Path(temporary.name)
        try:
            with temporary:
                os.fchmod(temporary.fileno(), stat_module.S_IMODE(info.st_mode))
                temporary.write(head + marker + tail)
            os.replace(target, path)
        finally:
            if target.exists():
                target.unlink()


def _clip(line: str) -> str:
    if len(line) <= LINE_CAP:
        return line
    return f"{line[:LINE_CAP]} ...[{len(line[LINE_CAP:].encode())} more bytes]"


def _report(command: list[str], attempt: int, result: str, log: str) -> None:
    lines = log.splitlines()
    print(f"{shlex.join(command)}: attempt {attempt}: {result}", file=sys.stderr)
    print("last 10 lines:", file=sys.stderr)
    for line in lines[-10:]:
        print(_clip(line), file=sys.stderr)
    print("most repeated lines:", file=sys.stderr)
    for line, count in Counter(_STAMP.sub("", line) for line in lines).most_common(3):
        print(f"{count}: {_clip(line)}", file=sys.stderr)


def _run(command: list[str], evidence: Path, started: float, deadline: float,
         mirrors: Path | None = None) -> int:
    attempt = 0
    status = 124
    backoff = BACKOFF_INITIAL
    while time.monotonic() < deadline:
        attempt += 1
        if attempt > 1 and mirrors is not None:
            _next_mirror(mirrors)
        log = evidence / f"attempt-{attempt}.log"
        with log.open("wb"):
            pass
        begun = time.monotonic()
        if begun >= deadline:
            break
        limit = min(deadline, begun + (deadline - started) * ATTEMPT_SHARE)
        # A Popen context manager waits without a bound on exit.
        # pylint: disable-next=consider-using-with
        child = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                 stderr=subprocess.STDOUT, start_new_session=True)
        copier = threading.Thread(target=_copy, args=(child.stdout, log), daemon=True)
        copier.start()
        try:
            status, result = _watch(child, log, evidence / f"attempt-{attempt}-state.txt",
                                    begun, limit)
        except BaseException:
            _stop(child)
            raise
        finally:
            # A process that left the group can still hold the pipe open.
            copier.join(KILL_GRACE)
            _compact_log(log)
        content = _read_log(log, tail=status != 0)
        if status == 0:
            print(content, end="")
            return 0
        _report(command, attempt, result, content)
        if _signal(child.pid, 0):
            return status
        remaining = deadline - time.monotonic()
        if remaining > 0:
            time.sleep(min(backoff, remaining))
            backoff = min(backoff * 2, BACKOFF_MAX)
    return status


def main(argv: list[str] | None = None) -> int:
    started = time.monotonic()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--budget", type=float, required=True)
    parser.add_argument("--evidence", type=Path, required=True)
    parser.add_argument("--mirrors", type=Path,
                        help="directory of apt mirror lists; each retry starts at the next mirror")
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args(argv)
    if not math.isfinite(args.budget):
        parser.error("--budget must be finite")
    command = args.command
    if command and command[0] == "--":
        command = command[1:]
    if not command:
        parser.error("a command is required after --")
    args.evidence.mkdir(parents=True, exist_ok=True)
    with _subreaper():
        return _run(command, args.evidence, started, started + args.budget, args.mirrors)


if __name__ == "__main__":
    sys.exit(main())
