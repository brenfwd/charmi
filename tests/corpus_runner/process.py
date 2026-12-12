"""Options, results and the compiler/child process runners."""

from __future__ import annotations

import os
import subprocess

from .constants import DEFAULT_COMPILE_TIMEOUT, DEFAULT_RUN_TIMEOUT, ROOT
from .cases import TestCase


class Options:
    def __init__(self) -> None:
        self.compiler: list[str] = []
        self.compile_timeout = DEFAULT_COMPILE_TIMEOUT
        self.run_timeout = DEFAULT_RUN_TIMEOUT
        self.verbose = False
        self.lint_only = False
        self.known: dict[str, str] = {}  # tests/known_failures.txt under charmc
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
        # ``--cache-twice`` (phase 7c): every run/reject/test case is
        # judged twice, the second time from the build cache; the two results
        # must be the same.  ``cache_twice_debug`` names the one run case
        # that is also built with ``-g`` both times.
        self.cache_twice = False
        self.cache_twice_debug = ""
        # Variables added to each compiler run's environment (``--cache-twice``'s
        # third build: ``CHARMI_CACHE_ONLY=ast,check,obj``).
        self.compiler_env: dict[str, str] = {}
        # ``--cache-twice``'s remote leg (phase 12l): every Nth case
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
        self.start_error = ""  # non-empty if the process could not be started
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
    ``charmc`` works from a package test's directory."""
    env = dict(os.environ)
    old = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = ROOT if old == "" else ROOT + os.pathsep + old
    return env


COMPILER_ENV = compiler_env()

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


def run_process(argv: list[str], timeout: float, cwd: str, stdin: str | None = None,
                env: dict[str, str] | None = None) -> ProcResult:
    """Run ``argv``; ``stdin`` is fed to it (None: /dev/null, so nothing
    can wait for input), ``env`` replaces the environment."""
    res = ProcResult()
    try:
        if stdin is None:
            proc = subprocess.run(
                argv,
                cwd=cwd,
                env=env if env is not None else COMPILER_ENV,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=timeout,
            )
        else:
            proc = subprocess.run(
                argv,
                cwd=cwd,
                env=env if env is not None else COMPILER_ENV,
                input=stdin.encode("utf-8"),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=timeout,
            )
    except subprocess.TimeoutExpired as e:
        res.timed_out = True
        if e.stdout:
            res.stdout = e.stdout.decode("utf-8", "replace")
        if e.stderr:
            res.stderr = e.stderr.decode("utf-8", "replace")
        return res
    except OSError as e:
        res.start_error = f"cannot execute {argv[0]}: {e}"
        return res
    res.returncode = proc.returncode
    res.stdout = proc.stdout.decode("utf-8", "replace")
    res.stderr = proc.stderr.decode("utf-8", "replace")
    return res


