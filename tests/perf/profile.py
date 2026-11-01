"""Per-stage CPU of the phase 5i sample (docs/checklists/phase5i-compiler-perf.md
item 1 (b)).

    uv run python tests/perf/profile.py [--runs N] [-j JOBS] [--sample FILE] [--charmi0 DIR]

Runs every command of tests/perf/sample.txt (a fresh ``python -m charmi0``
process each, with ``CHARMI0_PHASE_TIMES`` set; a ``build`` gets ``-o`` a
temporary file), ``--runs`` times (default 3), and prints, per stage, the
best (smallest) of the runs' totals over the sample, then the counters
(the same in every run) and the visits per block of each checker.
``--charmi0 DIR`` profiles the copy of the compiler in DIR (DIR/charmi0,
e.g. a copy of an earlier version: the commands then run in a temporary
directory with ``PYTHONPATH=DIR`` and absolute paths).
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
CHECKERS = ("linearity", "borrow", "borrow_live", "ranges_live")


def read_sample(path: str) -> list[list[str]]:
    out: list[list[str]] = []
    with open(path) as f:
        for line in f:
            s = line.strip()
            if s == "" or s.startswith("#"):
                continue
            out.append(s.split())
    return out


def run_one(argv: list[str], tmp: str, k: int, compiler: str) -> list[dict]:
    times = os.path.join(tmp, f"times-{k}.jsonl")
    args = list(argv)
    if args[0] == "build":
        args += ["-o", os.path.join(tmp, f"exe-{k}")]
    env = dict(os.environ)
    env["CHARMI0_PHASE_TIMES"] = times
    cwd = ROOT
    if compiler != "":
        env["PYTHONPATH"] = compiler
        cwd = tmp
        j = 1
        while j < len(args):
            if not args[j].startswith("-") and os.path.exists(os.path.join(ROOT, args[j])):
                args[j] = os.path.join(ROOT, args[j])
            j += 1
    subprocess.run([sys.executable, "-m", "charmi0"] + args, cwd=cwd, env=env,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=600)
    lines: list[dict] = []
    try:
        with open(times) as f:
            for raw in f:
                lines.append(json.loads(raw))
    except OSError:
        pass
    return lines


def run_sample(cmds: list[list[str]], jobs: int, compiler: str) -> tuple[dict[str, float], dict[str, int]]:
    tmp = tempfile.mkdtemp(prefix="charmi-prof-")
    stages: dict[str, float] = {}
    counters: dict[str, int] = {}
    try:
        with ThreadPoolExecutor(jobs) as ex:
            futs = [ex.submit(run_one, c, tmp, k, compiler) for k, c in enumerate(cmds)]
            for fu in futs:
                for rec in fu.result():
                    for name, t in rec["stages"].items():
                        stages[name] = stages.get(name, 0.0) + t
                    for name, n in rec["counters"].items():
                        counters[name] = counters.get(name, 0) + n
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return stages, counters


def main(argv: list[str]) -> int:
    runs = 3
    jobs = 1
    sample = os.path.join(HERE, "sample.txt")
    compiler = ""
    i = 0
    while i < len(argv):
        if argv[i] == "--runs":
            runs = int(argv[i + 1])
            i += 2
        elif argv[i] == "-j":
            jobs = int(argv[i + 1])
            i += 2
        elif argv[i] == "--charmi0":
            compiler = os.path.abspath(argv[i + 1])
            i += 2
        elif argv[i] == "--sample":
            sample = argv[i + 1]
            i += 2
        else:
            print(__doc__)
            return 2
    cmds = read_sample(sample)
    best: dict[str, float] = {}
    counters: dict[str, int] = {}
    for _r in range(runs):
        stages, counters = run_sample(cmds, jobs, compiler)
        for name, t in stages.items():
            if name not in best or t < best[name]:
                best[name] = t
    total = 0.0
    print(f"{len(cmds)} commands, best of {runs} (process CPU seconds):")
    for name in sorted(best, key=lambda n: -best[n]):
        total += best[name]
        print(f"  {name:20s} {best[name]:8.2f}")
    print(f"  {'(sum)':20s} {total:8.2f}")
    checked = best.get("stage_linearity", 0.0) + best.get("stage_borrow", 0.0) + best.get("stage_ranges", 0.0)
    print(f"  {'linearity+borrow+ranges':20s} {checked:8.2f}")
    print("counters:")
    for name in sorted(counters):
        print(f"  {name:20s} {counters[name]}")
    for c in CHECKERS:
        blocks = counters.get(c + "_blocks", 0)
        if blocks > 0:
            print(f"  {c + ' visits/block':20s} {counters.get(c + '_visits', 0) / blocks:.3f}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
