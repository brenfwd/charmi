"""charmc's own dump goldens (M4, D-1475/D-1476): the token, AST, module-graph and lowered-CIR dumps of every corpus
case (tests/run, tests/reject, tests/test, package tests) and of every std module, as one digest per `MODE CASE`, one small file
per case under tests/charmc/goldens/dumps/ (`CASE.txt` holding that case's `MODE DIGEST` lines, so lanes that change
different cases touch different files and do not conflict).  They replace the comparison with charmi0's dumps: a change in any dump shows up as a
digest that differs, and the failing case names the mode; `--show CASE MODE` prints the dump to diff by hand.

    uv run python tests/charmc/golden.py                # check (exit 1 on a difference or a missing / extra case)
    uv run python tests/charmc/golden.py --update       # rewrite goldens/dumps/ from charmc's current output
    uv run python tests/charmc/golden.py -k NAME        # only cases whose name contains NAME
    uv run python tests/charmc/golden.py --show NAME MODE

The compiler is tests/compiler.py's (charmc by default, `$CHARMC`)."""

from __future__ import annotations

import argparse
import concurrent.futures
import hashlib
import os
import re
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tests"))

import run_tests  # noqa: E402
from tests import compiler, jobserver  # noqa: E402

GOLDENS = os.path.join(HERE, "goldens", "dumps")  # one CASE.txt per case
MODES = {
    "tokens": ["check", "--emit-tokens"],
    "ast": ["check", "--emit-ast"],
    "modules": ["check", "--dump-modules"],
    # the lowered CIR depends on the target (its C layout facts, errno, ...): the goldens' is x86-64 Linux's
    "cir": ["check", "--dump-cir=lowered", "--target", "x86_64-unknown-linux-gnu"],
}
TIMEOUT = 300 * max(1.0, run_tests.TIMEOUT_SCALE)  # a hang guard, scaled (D-1478)

# Dumps whose diagnostics include N002's scan of the C library, which runs only on a Linux host (driver.charmi
# check_reserved_exports): another host prints fewer errors, so they are compared on Linux only.
LINUX_HOST_ONLY = {"cir std/heap/cexport.charmi", "cir reject/n002_export_reserved.charmi"}


def linux_host() -> bool:
    return sys.platform.startswith("linux")


class Case:
    def __init__(self, name: str, path: str, cwd: str, package: bool) -> None:
        self.name, self.path, self.cwd, self.package = name, path, cwd, package

    def argv(self, mode: str) -> list[str]:
        f = [] if self.package else [os.path.relpath(self.path, self.cwd)]
        return [*compiler.command(), *MODES[mode], *f]


def cases() -> list[Case]:
    out = []
    for tc in run_tests.discover(run_tests.TESTS_DIR):
        if tc.multi:
            out.append(Case(tc.name, tc.root, tc.cwd, True))
        else:
            out.append(Case(tc.name, tc.path, tc.cwd, False))
    std = os.path.join(ROOT, "std")
    for d, dirs, files in os.walk(std):
        dirs.sort()
        for fn in sorted(files):
            if fn.endswith(".charmi"):
                p = os.path.join(d, fn)
                out.append(Case(os.path.relpath(p, ROOT), p, ROOT, False))
    return out


def normalize(text: str) -> str:
    tmp = os.environ.get("TMPDIR", "/tmp").rstrip("/")
    text = text.replace(ROOT + "/", "")
    return re.sub(re.escape(tmp) + r"/charm(?:i0|c)-[A-Za-z0-9_-]+/", "<tmp>/", text)


def dump(c: Case, mode: str) -> str:
    # one job of ./ci.sh's job server (tests/jobserver.py): the charmc stage runs beside the others (D-1479)
    with jobserver.token():
        return dump_one(c, mode)


def dump_one(c: Case, mode: str) -> str:
    try:
        p = subprocess.run(c.argv(mode), cwd=c.cwd, capture_output=True, text=True, timeout=TIMEOUT,
                           stdin=subprocess.DEVNULL, errors="replace")
        return f"status {p.returncode}\n{normalize(p.stdout)}\n--- stderr\n{normalize(p.stderr)}"
    except subprocess.TimeoutExpired:
        return "timeout"


def digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()[:16]


def golden_file(case: str) -> str:
    return os.path.join(GOLDENS, case + ".txt")


def read_goldens() -> dict[str, str]:
    """`MODE CASE` -> digest, from every file under GOLDENS."""
    out: dict[str, str] = {}
    for d, _, files in os.walk(GOLDENS):
        for fn in files:
            if not fn.endswith(".txt"):
                continue
            path = os.path.join(d, fn)
            case = os.path.relpath(path, GOLDENS)[: -len(".txt")]
            for line in open(path, encoding="utf-8"):
                if line.strip():
                    mode, _, h = line.rstrip("\n").partition(" ")
                    out[f"{mode} {case}"] = h
    return out


def write_goldens(digests: dict[str, str]) -> None:
    """Rewrite GOLDENS from `MODE CASE` -> digest: one file per case, files of cases no longer present removed."""
    by_case: dict[str, list[str]] = {}
    for key, h in sorted(digests.items()):
        mode, _, case = key.partition(" ")
        by_case.setdefault(case, []).append(f"{mode} {h}")
    keep = set()
    for case, lines in by_case.items():
        path = golden_file(case)
        keep.add(path)
        text = "\n".join(lines) + "\n"
        if os.path.exists(path) and open(path, encoding="utf-8").read() == text:
            continue
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
    for d, dirs, files in os.walk(GOLDENS, topdown=False):
        for fn in files:
            if fn.endswith(".txt") and os.path.join(d, fn) not in keep:
                os.remove(os.path.join(d, fn))
        if d != GOLDENS and not os.listdir(d):
            os.rmdir(d)


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--update", action="store_true")
    ap.add_argument("-k", action="append", default=[])
    ap.add_argument("-j", type=int, default=min(8, os.cpu_count() or 2))
    ap.add_argument("--show", nargs=2, metavar=("CASE", "MODE"))
    a = ap.parse_args(argv)
    cs = cases()
    if a.show:
        for c in cs:
            if c.name == a.show[0]:
                print(dump(c, a.show[1]))
                return 0
        print("no such case", file=sys.stderr)
        return 2
    sel = [c for c in cs if not a.k or any(k in c.name for k in a.k)]
    jobs = [(c, m) for c in sel for m in MODES]
    with concurrent.futures.ThreadPoolExecutor(a.j) as ex:
        got = list(ex.map(lambda cm: digest(dump(*cm)), jobs))
    now = {f"{m} {c.name}": h for (c, m), h in zip(jobs, got)}
    old = read_goldens()
    if a.update:
        if a.k:
            old.update(now)
            now = old
        write_goldens(now)
        print(f"golden: {len(now)} digests written")
        return 0
    bad = [k for k, v in now.items() if k in old and old[k] != v and not (k in LINUX_HOST_ONLY and not linux_host())]
    new = [k for k in now if k not in old]
    gone = [] if a.k else [k for k in old if k not in now]
    for k in bad:
        print(f"FAIL {k}: the dump changed (golden.py --show {k.split(' ', 1)[1]} {k.split(' ', 1)[0]})")
    for k in new:
        print(f"FAIL {k}: no golden (run golden.py --update)")
    for k in gone:
        print(f"FAIL {k}: golden for a case that is gone")
    print(f"golden: {len(now) - len(bad) - len(new)} of {len(now)} match; {len(bad)} changed, {len(new)} new, {len(gone)} gone")
    return 1 if bad or new or gone else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
