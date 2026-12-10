"""Running a `queue add` precheck command (`./x preflight`, regen.sh) on a memory-starved, loaded host.

Admission: the command does not start until MemAvailable is at least its measured peak RSS (kept in a file, the largest
seen) plus MARGIN_GIB, waited for without a deadline.  The stall window starts when the command does.
Stall timeout: the command is killed only after `stall` seconds with no progress (output grew or the process tree used
CPU), so a slow but progressing run finishes.  Clock, sleep, memory and the CPU probe are injectable (no wall-clock tests).
"""
from __future__ import annotations

import contextlib
import os
import signal
import subprocess
import tempfile
import time
from collections.abc import Callable
from typing import NamedTuple

DEFAULT_PEAK_GIB = 4.0  # until a peak is measured
MARGIN_GIB = 1.0
POLL_SECONDS = 15  # memory polls
PROC_POLL_SECONDS = 1  # process polls
NICE = "10"  # low CPU weight: a precheck yields to the gate and the agents
CLK_TCK = os.sysconf("SC_CLK_TCK")
# /proc/PID/stat fields after the ")" of the command name: session, then utime stime cutime cstime.
SESSION, UTIME, STIME, CUTIME, CSTIME = 3, 11, 12, 13, 14


class Ran(NamedTuple):
    ok: bool
    output: str
    stalled: bool
    peak_kb: int


def read_peak_gib(peak_path: str) -> float:
    try:
        with open(peak_path, encoding="utf-8") as f:
            text = f.read().strip()
    except OSError:
        return 0.0
    return int(text) / (1024 * 1024) if text.isdigit() else 0.0


def write_peak_kb(peak_path: str, peak_kb: int) -> None:
    """Keep the largest peak seen (atomically)."""
    if peak_kb / (1024 * 1024) <= read_peak_gib(peak_path):
        return
    os.makedirs(os.path.dirname(peak_path), exist_ok=True)
    tmp = f"{peak_path}.{os.getpid()}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(f"{peak_kb}\n")
    os.replace(tmp, peak_path)


def needed_gib(peak_path: str) -> float:
    return (read_peak_gib(peak_path) or DEFAULT_PEAK_GIB) + MARGIN_GIB


def wait_for_memory(peak_path: str, avail_gib: Callable[[], float], sleep: Callable[[float], None] = time.sleep,
                    note: Callable[[str], None] = lambda _: None) -> None:
    """Block, with no deadline, until MemAvailable covers the measured peak plus the margin (`note` says so once)."""
    need = needed_gib(peak_path)
    told = False
    while avail_gib() < need:
        if not told:
            note(f"waiting for {need:.1f} GiB of free memory before the next precheck step")
            told = True
        sleep(POLL_SECONDS)


def session_cpu_seconds(session: int) -> float:
    """CPU seconds (own and reaped children) of every process of `session`; the progress probe."""
    ticks = 0
    for name in os.listdir("/proc"):
        if not name.isdigit():
            continue
        try:
            with open(f"/proc/{name}/stat", encoding="utf-8") as f:
                fields = f.read().rsplit(")", 1)[1].split()
        except (OSError, IndexError):
            continue
        if int(fields[SESSION]) == session:
            ticks += sum(int(fields[i]) for i in (UTIME, STIME, CUTIME, CSTIME))
    return ticks / CLK_TCK


class StallWatch:
    """Whether `stall` seconds passed without progress (the output size or the CPU seconds grew)."""

    def __init__(self, stall: float, now: float):
        self.stall, self.last_progress = stall, now
        self.size, self.cpu = -1, -1.0

    def stalled(self, now: float, size: int, cpu: float) -> bool:
        if size > self.size or cpu > self.cpu:
            self.last_progress = now
        self.size, self.cpu = max(size, self.size), max(cpu, self.cpu)
        return now - self.last_progress >= self.stall


def run_stalled(argv: list[str], cwd: str, stall: float, *, clock: Callable[[], float] = time.monotonic,
                sleep: Callable[[float], None] = time.sleep, cpu: Callable[[int], float] = session_cpu_seconds) -> Ran:
    """Run `argv` at low priority in its own session; kill it when it makes no progress for `stall` seconds."""
    with tempfile.TemporaryFile("w+") as out:
        proc = subprocess.Popen(["nice", "-n", NICE, *argv], cwd=cwd, stdout=out, stderr=subprocess.STDOUT,
                                start_new_session=True)
        watch = StallWatch(stall, clock())
        stalled = False
        while True:
            pid, status, usage = os.wait4(proc.pid, os.WNOHANG)
            if pid:
                break
            if watch.stalled(clock(), os.fstat(out.fileno()).st_size, cpu(proc.pid)):
                stalled = True
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(proc.pid, signal.SIGKILL)
                _, status, usage = os.wait4(proc.pid, 0)
                break
            sleep(PROC_POLL_SECONDS)
        proc.returncode = os.waitstatus_to_exitcode(status)  # reaped here: Popen need not warn
        out.seek(0)
        return Ran(os.waitstatus_to_exitcode(status) == 0 and not stalled, out.read(), stalled, usage.ru_maxrss)


def run_admitted(argv: list[str], cwd: str, stall: float, peak_path: str, avail_gib: Callable[[], float],
                 note: Callable[[str], None] = lambda _: None, **injected) -> Ran:
    """`wait_for_memory`, then `run_stalled`, then record the peak RSS."""
    wait_for_memory(peak_path, avail_gib, injected.get("sleep", time.sleep), note)
    ran = run_stalled(argv, cwd, stall, **injected)
    write_peak_kb(peak_path, ran.peak_kb)
    return ran
