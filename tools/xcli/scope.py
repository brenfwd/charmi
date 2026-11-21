"""Entering the charmi.slice 8G cgroup scope (CLAUDE.md "Memory safety"), idempotently: the port of `charmi_scope` in
tools/coord/lib.sh (which the gate scripts still source) and of `enter_slice_if_needed` of the old `x`."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys

from xcli.common import ROOT

DEFAULT_MEMORY_MAX = "8G"
# `CHARMI_MEMORY_MAX` raises the cap for one command, only for full-LTO links of charmc or clang (about 9-12 GB;
# the user approved it on 2026-11-19): `CHARMI_MEMORY_MAX=14G ./x ...`.  Higher values are refused.
MEMORY_MAX_CHOICES = ("8G", "10G", "12G", "14G")


def memory_max() -> str:
    want = os.environ.get("CHARMI_MEMORY_MAX", "").strip() or DEFAULT_MEMORY_MAX
    if want not in MEMORY_MAX_CHOICES:
        sys.exit(f"x: CHARMI_MEMORY_MAX={want} is not one of {', '.join(MEMORY_MAX_CHOICES)}")
    return want


# Lane work gets a low CPU and IO weight: the integration train's runner and the scopes of its stages ask for 10000
# (tools/coord/queue_runner.py GATE_CPU_WEIGHT, through CHARMI_CPU_WEIGHT / CHARMI_IO_WEIGHT), so the one gate every
# lane waits on is not starved by lanes' builds and tests (2026-11-21: load 16-21 on 16 cores).
LANE_WEIGHT = "100"


def weight(var: str) -> str:
    want = os.environ.get(var, "").strip() or LANE_WEIGHT
    if not want.isdigit() or not 1 <= int(want) <= 10000:
        sys.exit(f"x: {var}={want} is not a cgroup weight (1..10000)")
    return want


def slice_props() -> list[str]:
    # OOMPolicy=continue: a process over the cap is killed alone; by default systemd then stops the whole scope.
    return ["-p", "MemoryMax=" + memory_max(), "-p", "MemorySwapMax=2G", "-p", "OOMPolicy=continue",
            "-p", "CPUWeight=" + weight("CHARMI_CPU_WEIGHT"), "-p", "IOWeight=" + weight("CHARMI_IO_WEIGHT")]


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
    # a raised cap needs its own scope: the one we are in has the default
    if not nested and inside_slice() and memory_max() == DEFAULT_MEMORY_MAX:
        return []
    prefix = [*SYSTEMD_RUN, *slice_props(), "--"]
    probe = subprocess.run(prefix + ["true"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
    if probe.returncode == 0:
        return prefix
    print("warning: systemd-run cannot start a user scope (no user bus?); running WITHOUT the " + memory_max() + " memory cap",
          file=sys.stderr)
    return []


def enter(cmd: str, args: list[str]) -> None:
    """Re-exec `./x CMD ARGS` inside the slice; returns (and the caller goes on) when no wrapper is wanted."""
    prefix = scope_prefix()
    if prefix:
        os.execvp(prefix[0], [*prefix, os.path.join(ROOT, "x"), cmd, *args])
