"""Options, results and the compiler/child process runners."""

from __future__ import annotations

import os
import signal
import subprocess
import threading
import time

from .constants import DEFAULT_COMPILE_TIMEOUT, DEFAULT_RUN_TIMEOUT, ROOT
from .cases import TestCase


class Options:
    def __init__(self) -> None:
        self.compiler: list[str] = []
        self.compile_timeout = DEFAULT_COMPILE_TIMEOUT
        self.run_timeout = DEFAULT_RUN_TIMEOUT
        self.verbose = False
        self.lint_only = False
        # Extra `build` flags per build of a run test (``--variants``).
        self.variants: list[list[str]] = [[]]
        # ``--also-variants``: flag sets each run/test case is also built
        # with, from the same front end as its default build, reported as a
        # second list of results (what a ``--variants`` run of them prints).
        self.also_variants: list[list[str]] = []
        # ``--sample-seed``: when set, a case builds with some of ``also_variants`` only (``sample_variants``).
        self.sample_seed = ""
        # ``--no-shared-front-end``: a compile per flag set, as before.
        self.share_front_end = True
        # ``--cache-twice``: every run/reject/test case is
        # judged twice, the second time from the build cache; the two results
        # must be the same.  ``cache_twice_debug`` names the one run case
        # that is also built with ``-g`` both times.
        self.cache_twice = False
        self.cache_twice_debug = ""
        # Variables added to each compiler run's environment (``--cache-twice``'s
        # third build: ``CHARMI_CACHE_ONLY=ast,check,obj``).
        self.compiler_env: dict[str, str] = {}
        # ``--cache-twice``'s remote leg: every Nth case
        # (by a stable hash of its name; 0: none, 1: all) is also built by a
        # writer and then by a reader of a ``file://`` remote, each with an
        # empty local cache of its own; the results must be the same.
        self.remote_every = REMOTE_EVERY


class Result:
    def __init__(self, case: TestCase, status: str, detail: str = ""):
        self.case = case
        self.status = status
        self.detail = detail




class ProcResult:
    def __init__(self) -> None:
        self.returncode = 0
        self.timed_out = False
        self.start_error = ""  # non-empty if the process could not be started, or was stopped for its memory
        self.stdout = ""
        self.stderr = ""

    def describe(self) -> str:
        if self.start_error != "":
            return self.start_error
        if self.timed_out:
            return "timed out"
        if self.returncode < 0:
            return f"killed by signal {-self.returncode}"
        return f"exit status {self.returncode}"


def compiler_env() -> dict[str, str]:
    """The environment for compiler runs: ``ROOT`` on ``PYTHONPATH``, so
    ``charmi`` works from a package test's directory."""
    env = dict(os.environ)
    old = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = ROOT if old == "" else ROOT + os.pathsep + old
    return env


COMPILER_ENV = compiler_env()

# The most memory one process of a case may hold.  Cases run side by side under one 8 GiB cap (`./x`), so a compile that
# grows without end would take its neighbours with it.
MEMORY_LIMIT = 4 << 30
MEMORY_POLL = 0.25  # seconds between two looks at it
PAGE = os.sysconf("SC_PAGE_SIZE")

# The default of ``--cache-twice-remote``: one case in 16 (the leg is two
# cold builds, so every case would double the stage's time).
REMOTE_EVERY = 16


def run_compiler(opts: Options, args: list[str], timeout: float, cwd: str) -> ProcResult:
    """``opts.compiler ARGS`` in ``cwd`` as a process."""
    env = None
    if len(opts.compiler_env) > 0:
        env = dict(COMPILER_ENV)
        env.update(opts.compiler_env)
    return run_process(opts.compiler + args, timeout, cwd, env=env)


def resident_bytes(pid: int) -> int:
    """The memory the process holds now; 0 once it has ended, and on a host without /proc (no limit there)."""
    try:
        with open(f"/proc/{pid}/statm", encoding="ascii") as f:
            return int(f.read().split()[1]) * PAGE
    except (OSError, IndexError):
        return 0


def run_process(argv: list[str], timeout: float, cwd: str, stdin: str | None = None,
                env: dict[str, str] | None = None) -> ProcResult:
    """Run ``argv``; ``stdin`` is fed to it (None: /dev/null, so nothing
    can wait for input), ``env`` replaces the environment.  A process that
    comes to hold more than ``MEMORY_LIMIT`` is killed and its result says
    so.  One killed from outside runs once more: cases share one memory
    cgroup, whose killer may pick a case that did nothing wrong."""
    res = run_once(argv, timeout, cwd, stdin, env)
    if res.returncode == -signal.SIGKILL:
        return run_once(argv, timeout, cwd, stdin, env)
    return res


def feed(proc: subprocess.Popen[bytes], data: bytes) -> None:
    """Writes ``data`` to the process from a thread: ``communicate`` drops what it had not sent when a timeout ends it,
    and `run_once` calls it once per look at the memory."""
    pipe, proc.stdin = proc.stdin, None
    assert pipe is not None

    def write() -> None:
        try:
            with pipe:
                pipe.write(data)
        except OSError:
            pass  # it ended, or closed its input, without reading everything

    threading.Thread(target=write, daemon=True).start()


def run_once(argv: list[str], timeout: float, cwd: str, stdin: str | None, env: dict[str, str] | None) -> ProcResult:
    res = ProcResult()
    try:
        proc = subprocess.Popen(argv, cwd=cwd, env=env if env is not None else COMPILER_ENV,
                                stdin=subprocess.DEVNULL if stdin is None else subprocess.PIPE,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    except OSError as e:
        res.start_error = f"cannot execute {argv[0]}: {e}"
        return res
    if stdin is not None:
        feed(proc, stdin.encode("utf-8"))
    deadline = time.monotonic() + timeout
    with proc:
        while True:
            try:
                out, err = proc.communicate(timeout=max(0.0, min(MEMORY_POLL, deadline - time.monotonic())))
                break
            except subprocess.TimeoutExpired:
                over = resident_bytes(proc.pid) > MEMORY_LIMIT
                if not over and time.monotonic() < deadline:
                    continue
                if over:
                    res.start_error = f"{os.path.basename(argv[0])} was stopped: it used more than {MEMORY_LIMIT >> 20} MiB of memory"
                res.timed_out = not over
                proc.kill()
                out, err = proc.communicate()
                break
    # A process stopped here has no exit status of its own.
    res.returncode = 0 if res.timed_out or res.start_error != "" else proc.returncode
    res.stdout = out.decode("utf-8", "replace")
    res.stderr = err.decode("utf-8", "replace")
    return res
