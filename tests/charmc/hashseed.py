"""charmi0's output must not depend on Python's string hashing (phase 8b
item 7, decisions D-488): charmc has no such hash, so anything charmi0
prints in a `set` / `dict`-of-`id()` order would be a divergence nobody can
port.  Each case is compiled in a fresh process (no fork server: a fork
inherits its server's seed) under ``PYTHONHASHSEED=0`` and ``=1``, and the
two runs' diagnostics, ``--dump-cir``, ``--emit-tokens``, ``--emit-ast``,
``--dump-modules`` and pre-optimization ``--emit-llvm`` (-O0) must be
equal.

    uv run python tests/charmc/hashseed.py [--full] [--sample N] [-j N] [-k TEXT]

Default: a fixed sample of 40 cases (every k-th case of the corpus in name
order, std modules as entries among them); ``--full`` (./ci.sh
--charmc-full): every case.
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import harness  # noqa: E402

ROOT = harness.ROOT
SAMPLE = 40
SEEDS = ("0", "1")
TIMEOUT = 300.0


def sample(cases: list[harness.Case], n: int) -> list[harness.Case]:
    """Every k-th case (name order), so the sample spreads over run, reject,
    test and std."""
    cases = sorted(cases, key=lambda c: c.name)
    if n <= 0 or n >= len(cases):
        return cases
    step = len(cases) / n
    out: list[harness.Case] = []
    i = 0
    while len(out) < n:
        out.append(cases[int(i * step)])
        i += 1
    return out


def runs_of(c: harness.Case, tmp: str) -> list[tuple[str, list[str], str]]:
    """(what, argv, file whose text is compared besides stdout/stderr)."""
    f = c.file_arg()
    ll = os.path.join(tmp, "out.ll")
    out = [
        ("check", ["check"] + f, ""),
        ("cir", ["check", "--dump-cir"] + f, ""),
        ("modules", ["check", "--dump-modules"] + f, ""),
    ]
    if not c.package:
        out.append(("tokens", ["check", "--emit-tokens"] + f, ""))
        out.append(("ast", ["check", "--emit-ast"] + f, ""))
    if c.kind == "run":
        out.append(("ir", ["build", "-O0", "--emit-llvm=" + ll, "-o", os.path.join(tmp, "exe")] + f, ll))
    return out


def one(c: harness.Case, what: str, argv: list[str], side: str, seed: str, tmp: str) -> str:
    env = dict(os.environ)
    env["PYTHONHASHSEED"] = seed
    env["CHARMI0_NO_CACHE"] = "1"
    env["PYTHONPATH"] = ROOT
    env["TMPDIR"] = tmp
    try:
        p = subprocess.run([sys.executable, "-m", "charmi0"] + argv, cwd=c.cwd, env=env, stdin=subprocess.DEVNULL,
                           capture_output=True, timeout=TIMEOUT)
    except subprocess.TimeoutExpired:
        return "<timeout>"
    text = f"status {p.returncode}\n--stdout\n{harness.decode(p.stdout)}\n--stderr\n{harness.decode(p.stderr)}"
    if side != "":
        try:
            with open(side, encoding="utf-8", errors="replace") as fh:
                text += "\n--file\n" + fh.read()
            os.unlink(side)
        except OSError:
            text += "\n--file\n<none>"
    return harness.normalize(text, tmp)


def check_case(c: harness.Case) -> list[str]:
    """The kinds of output that differ between the seeds."""
    bad: list[str] = []
    tmp = tempfile.mkdtemp(prefix="charmc-seed-")
    try:
        for what, argv, side in runs_of(c, tmp):
            a = one(c, what, argv, side, SEEDS[0], tmp)
            b = one(c, what, argv, side, SEEDS[1], tmp)
            if a != b:
                bad.append(what + ": " + harness.first_difference(a, b))
    finally:
        harness.remove_tree(tmp)
    return bad


def main(argv: list[str]) -> int:
    full = False
    n = SAMPLE
    jobs = max(1, (os.cpu_count() or 4) // 2)
    filters: list[str] = []
    i = 0
    while i < len(argv):
        a = argv[i]
        if a == "--full":
            full = True
        elif a == "--sample" and i + 1 < len(argv):
            n = int(argv[i + 1])
            i += 1
        elif a == "-j" and i + 1 < len(argv):
            jobs = int(argv[i + 1])
            i += 1
        elif a == "-k" and i + 1 < len(argv):
            filters.append(argv[i + 1])
            i += 1
        else:
            print("usage: hashseed.py [--full] [--sample N] [-j N] [-k TEXT]", file=sys.stderr)
            return 2
        i += 1
    cases = harness.corpus_cases()
    if len(filters) > 0:
        cases = [c for c in cases if any(f in c.name for f in filters)]
    elif not full:
        cases = sample(cases, n)
    failed = 0
    with ThreadPoolExecutor(max_workers=jobs) as pool:
        for c, bad in zip(cases, pool.map(check_case, cases)):
            if len(bad) > 0:
                failed += 1
                for b in bad:
                    print(f"hashseed: DIFFERS {c.name}: {b}")
    print(f"hashseed: {len(cases)} cases under PYTHONHASHSEED={' and '.join(SEEDS)}: {failed} differ")
    return 1 if failed > 0 else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
