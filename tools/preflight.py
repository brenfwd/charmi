#!/usr/bin/env python3
"""10-second fail-fast preflight check for `./x preflight` (and the gate).

Catches the high-frequency slips before a long build or test run:
  1. Tracked files under `scratch/` (`git add -f scratch/...` leaks), and tracked executables: jj tracks every file it
     finds, so a binary a build leaves in the tree is committed unseen.
  2. The fast lint tests (tools/lint.py).
  3. Formatting of the Charmi trees outside compiler/ (`charmi fmt --check`) with this tree's build/bin/charmi, when it
     is built and current (`./x fmt` checks compiler/ itself; preflight never builds).

Stdlib only (`python3 -I tools/preflight.py`).
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # python3 -I does not add the script's directory
import lint  # noqa: E402
import vcs  # noqa: E402  (tools/vcs.py: git or jj checkouts)

CHECKS = ("scratch", "lint", "fmt")  # `--only` names, in run order
FMT_TREES = ("std", "examples", "tests/run", "tests/reject", "tests/test", "tests/fmt", "docs/by-example")


def _git(*args: str, root: str = ROOT) -> subprocess.CompletedProcess[str]:
    return vcs.git(root, *args)


def check_scratch_tracked(root: str = ROOT) -> list[str]:
    """Return any tracked paths under `scratch/` (must be empty)."""
    r = _git("ls-files", "scratch/*", "scratch/**", root=root)
    if r.returncode != 0:
        return []
    return sorted({ln.strip() for ln in r.stdout.splitlines() if ln.strip()})


def check_binaries_tracked(root: str = ROOT) -> list[str]:
    """Return the tracked ELF and Mach-O files outside a `fixtures/` directory (must be empty)."""
    r = _git("ls-files", root=root)
    found = []
    for path in r.stdout.splitlines() if r.returncode == 0 else []:
        full = os.path.join(root, path)
        if "/fixtures/" in f"/{path}" or not os.path.isfile(full):
            continue
        with open(full, "rb") as f:
            if f.read(4) in (b"\x7fELF", b"\xcf\xfa\xed\xfe"):
                found.append(path)
    return found


def newest_source(root: str) -> float:
    """The newest modification time of a compiler/src file (0 without one)."""
    src = os.path.join(root, "compiler", "src")
    return max((os.path.getmtime(os.path.join(d, n)) for d, _, names in os.walk(src) for n in names), default=0.0)


def fmt_compiler(root: str) -> str:
    """This tree's build/bin/charmi when it is built and no compiler/src file is newer; "" otherwise."""
    built = os.path.join(root, "build", "bin", "charmi")
    if not os.access(built, os.X_OK) or newest_source(root) > os.path.getmtime(built):
        return ""
    return built


def without_skipped_lines(text: str) -> str:
    """fmt --check's output without its `skipped FILE` lines (one per `// fmt: ignore-file` test, ~150): they buried
    the real failure in a red run's summary (2026-11-15)."""
    return "".join(line for line in text.splitlines(keepends=True) if not line.startswith("skipped "))


class Lap:
    """Per-check timing: `preflight: NAME N s` on stderr after each check that ran."""

    def __init__(self, quiet: bool):
        self.quiet, self.last = quiet, time.monotonic()

    def done(self, name: str) -> None:
        now = time.monotonic()
        if not self.quiet:
            print(f"preflight: {name} {round(now - self.last)} s", file=sys.stderr)
        self.last = now


def run_fmt_check(cc: str, paths: list[str], root: str) -> bool:
    """`charmi fmt --check PATHS`: True when it found a file to fix (its report is printed)."""
    env = {**os.environ, "CHARMI_STDLIB": os.path.join(root, "std")}
    r = subprocess.run([cc, "fmt", "--check", *paths], cwd=root, env=env, capture_output=True, text=True)
    sys.stdout.write(r.stdout)
    sys.stderr.write(without_skipped_lines(r.stderr))
    return r.returncode != 0


def fmt_check(root: str, skipped: list[str]) -> bool:
    """The fmt step; True when a file needs formatting."""
    cc = fmt_compiler(root)
    if not cc:
        skipped.append("fmt (build/bin/charmi is not built or older than compiler/src: `./x build`)")
        return False
    trees = [t for t in FMT_TREES if os.path.exists(os.path.join(root, t))]
    return bool(trees) and run_fmt_check(cc, trees, root)


def run_preflight(root: str = ROOT, skip_fmt: bool = False, quiet: bool = False, only: set[str] | None = None) -> int:
    """`only`: run just these CHECKS; None runs all."""
    t0 = time.monotonic()
    lap = Lap(quiet)

    def wanted(check: str) -> bool:
        return only is None or check in only

    tracked_scratch = check_scratch_tracked(root) if wanted("scratch") else []
    binaries = check_binaries_tracked(root) if wanted("scratch") else []
    if wanted("scratch"):
        lap.done("scratch")
    if tracked_scratch:
        print("preflight: FAIL: tracked files under scratch/ (remove with `git rm --cached "
              + " ".join(tracked_scratch[:5]) + "`):", file=sys.stderr)
        for p in tracked_scratch:
            print(f"  {p}", file=sys.stderr)
        return 1
    if binaries:
        print("preflight: FAIL: tracked executables (delete them; a build wrote them into the tree): "
              + ", ".join(binaries), file=sys.stderr)
        return 1

    if wanted("lint"):
        if lint.run_lint(root, quiet=True) != 0:
            print("preflight: FAIL: lint (run `./x lint`)", file=sys.stderr)
            return 1
        lap.done("lint")

    skipped: list[str] = []
    if wanted("fmt") and not skip_fmt:
        failed = fmt_check(root, skipped)
        lap.done("fmt")
        if failed:
            print("preflight: FAIL: formatting check failed (fix with build/bin/charmi fmt PATHS)", file=sys.stderr)
            return 1

    for what in skipped:
        print(f"preflight: SKIP {what}", file=sys.stderr)
    if not quiet:
        note = f", {len(skipped)} check(s) skipped" if skipped else ""
        print(f"preflight: ok ({time.monotonic() - t0:.1f} s{note})")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--root", default=ROOT, help="repository root")
    ap.add_argument("--skip-fmt", action="store_true", help="skip fast fmt --check")
    ap.add_argument("--only", action="append", choices=CHECKS, metavar="CHECK",
                    help="run only this check (repeatable): " + ", ".join(CHECKS))
    ap.add_argument("-q", "--quiet", action="store_true", help="print only errors")
    a = ap.parse_args(argv)
    return run_preflight(a.root, skip_fmt=a.skip_fmt, quiet=a.quiet, only=set(a.only) if a.only else None)


if __name__ == "__main__":
    sys.exit(main())
