"""Entering the charmi.slice 8G cgroup scope (CLAUDE.md "Memory safety"), idempotently: the port of `charmi_scope` in
tools/coord/lib.sh (which the gate scripts still source) and of `enter_slice_if_needed` of the old `x`."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys

from xcli.common import ROOT

# OOMPolicy=continue: a process over the cap is killed alone; by default systemd then stops the whole scope.
SLICE_PROPS = ["-p", "MemoryMax=8G", "-p", "MemorySwapMax=2G", "-p", "OOMPolicy=continue", "-p", "CPUWeight=1000"]
SYSTEMD_RUN = ["systemd-run", "--user", "--scope", "-q", "--slice=charmi.slice"]
ALREADY_INSIDE = "/charmi.slice/"


def cgroup_file() -> str:
    return os.environ.get("CHARMI_CGROUP_FILE") or "/proc/self/cgroup"


def inside_slice() -> bool:
    try:
        with open(cgroup_file(), encoding="utf-8", errors="replace") as f:
            return ALREADY_INSIDE in f.read()
    except OSError:
        return False


def scope_prefix(nested: bool = False) -> list[str]:
    """The command prefix that runs a command inside charmi.slice, or [] when none is wanted or possible: off Linux,
    when CHARMI_X_NO_SLICE=1, without systemd-run, when already inside the slice (unless `nested`), and, with a
    warning, when systemd-run cannot start a scope (no user bus: ssh without a session, containers, cron)."""
    if os.environ.get("CHARMI_X_NO_SLICE") == "1":
        return []
    if not sys.platform.startswith("linux") or not shutil.which("systemd-run"):
        return []
    if not nested and inside_slice():
        return []
    prefix = [*SYSTEMD_RUN, *SLICE_PROPS, "--"]
    probe = subprocess.run(prefix + ["true"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
    if probe.returncode == 0:
        return prefix
    print("warning: systemd-run cannot start a user scope (no user bus?); running WITHOUT the 8G memory cap",
          file=sys.stderr)
    return []


def enter(cmd: str, args: list[str]) -> None:
    """Re-exec `./x CMD ARGS` inside the slice; returns (and the caller goes on) when no wrapper is wanted."""
    prefix = scope_prefix()
    if prefix:
        os.execvp(prefix[0], [*prefix, os.path.join(ROOT, "x"), cmd, *args])
