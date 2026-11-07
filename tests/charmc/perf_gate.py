"""The perf gate (phase 8b item 8, decisions D-489): how charmi0's `build -O0`
of a charmc-shaped package grows with its size, extrapolated to charmc's
expected 100k-110k lines.

    uv run python tests/charmc/perf_gate.py [--sizes 1000,5000,10000] [--more]

Each size is generated (gen_synthetic.py) and built once in its own
memory-capped scope (CLAUDE.md: MemoryMax=8G) with a timeout; the wall
time, the CPU time (``ru_utime + ru_stime``: load skews the wall time) and
the peak RSS are printed, then a power-law fit ``y = a * N^b`` per measure
(least squares in log-log) and its projections.  ``--more`` adds 20k and
40k while the fit predicts their peak RSS under 6 GB, stopping at the
first measured point over 6 GB.  The gate trips when the projected build
of 110k lines takes over 6 GB or 8 minutes: then 8cp (charmi0 perf) comes
next.
"""

from __future__ import annotations

import math
import os
import resource
import shutil
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, HERE)

import gen_synthetic  # noqa: E402

GB = 1024.0 ** 3
LIMIT_RSS = 6 * GB
LIMIT_SECONDS = 8 * 60
TARGETS = (100000, 110000)
SCOPE = ["systemd-run", "--user", "--scope", "-q", "--slice=charmi.slice", "-p", "MemoryMax=8G", "-p", "MemorySwapMax=2G", "-p",
         "CPUWeight=1000", "--"]


class Point:
    def __init__(self, n: int, wall: float, cpu: float, rss: float, ok: bool):
        self.n = n
        self.wall = wall
        self.cpu = cpu
        self.rss = rss  # bytes
        self.ok = ok


def measure(n: int, timeout: int = 3600) -> Point:
    d = tempfile.mkdtemp(prefix="charmc-perf-")
    try:
        lines = gen_synthetic.generate(n, d)
        argv = SCOPE + ["timeout", str(timeout), sys.executable, "-m", "charmi0", "build", "-O0", "--no-cache",
                        "-o", os.path.join(d, "out")]
        if shutil.which("systemd-run") is None:
            argv = argv[len(SCOPE):]
        env = dict(os.environ)
        env["PYTHONPATH"] = ROOT
        before = resource.getrusage(resource.RUSAGE_CHILDREN)
        t0 = time.monotonic()
        p = subprocess.run(argv, cwd=d, env=env, stdin=subprocess.DEVNULL, capture_output=True)
        wall = time.monotonic() - t0
        after = resource.getrusage(resource.RUSAGE_CHILDREN)
        cpu = (after.ru_utime - before.ru_utime) + (after.ru_stime - before.ru_stime)
        rss = after.ru_maxrss * 1024.0
        ok = p.returncode == 0
        if not ok:
            sys.stderr.write(p.stderr.decode("utf-8", "replace")[-2000:])
        return Point(lines, wall, cpu, rss, ok)
    finally:
        shutil.rmtree(d, ignore_errors=True)


def fit(xs: list[float], ys: list[float]) -> tuple[float, float]:
    """``y = a * x^b`` by least squares on the logarithms: (a, b)."""
    lx = [math.log(x) for x in xs]
    ly = [math.log(max(y, 1e-9)) for y in ys]
    n = len(lx)
    mx = sum(lx) / n
    my = sum(ly) / n
    sxx = sum((x - mx) ** 2 for x in lx)
    if sxx == 0:
        return math.exp(my), 1.0
    b = sum((lx[i] - mx) * (ly[i] - my) for i in range(n)) / sxx
    a = math.exp(my - b * mx)
    return a, b


def project(points: list[Point], n: int) -> tuple[float, float, float]:
    xs = [float(p.n) for p in points]
    w = fit(xs, [p.wall for p in points])
    c = fit(xs, [p.cpu for p in points])
    r = fit(xs, [p.rss for p in points])
    return w[0] * n ** w[1], c[0] * n ** c[1], r[0] * n ** r[1]


def linear(points: list[Point], n: int) -> tuple[float, float, float]:
    """The line through the two largest points, at ``n``."""
    ps = sorted(points, key=lambda p: p.n)
    a = ps[len(ps) - 2]
    b = ps[len(ps) - 1]
    k = (n - b.n) / float(b.n - a.n)
    return (b.wall + (b.wall - a.wall) * k, b.cpu + (b.cpu - a.cpu) * k, b.rss + (b.rss - a.rss) * k)


def table(points: list[Point]) -> None:
    print("lines   wall s   CPU s   peak RSS MB  ok")
    for p in points:
        print(f"{p.n:6d} {p.wall:8.1f} {p.cpu:7.1f} {p.rss / 1048576:12.0f}  {'yes' if p.ok else 'NO'}")


def main(argv: list[str]) -> int:
    sizes = [1000, 5000, 10000]
    more = False
    i = 0
    while i < len(argv):
        if argv[i] == "--sizes" and i + 1 < len(argv):
            sizes = [int(x) for x in argv[i + 1].split(",")]
            i += 1
        elif argv[i] == "--more":
            more = True
        else:
            print("usage: perf_gate.py [--sizes N,N,...] [--more]", file=sys.stderr)
            return 2
        i += 1
    points: list[Point] = []
    for n in sizes:
        p = measure(n)
        points.append(p)
        print(f"perf_gate: {p.n} lines: {p.wall:.1f} s wall, {p.cpu:.1f} s CPU, {p.rss / 1048576:.0f} MB", flush=True)
    if more:
        for n in (20000, 40000):
            good = [p for p in points if p.ok]
            if len(good) >= 2 and project(good, n)[2] >= LIMIT_RSS:
                print(f"perf_gate: {n} lines skipped: the fit predicts over 6 GB")
                break
            p = measure(n)
            points.append(p)
            print(f"perf_gate: {p.n} lines: {p.wall:.1f} s wall, {p.cpu:.1f} s CPU, {p.rss / 1048576:.0f} MB",
                  flush=True)
            if p.rss >= LIMIT_RSS:
                break
    table(points)
    good = [p for p in points if p.ok]
    if len(good) < 2:
        print("perf_gate: too few successful builds to fit")
        return 1
    xs = [float(p.n) for p in good]
    for name, ys in (("wall", [p.wall for p in good]), ("cpu", [p.cpu for p in good]),
                     ("rss", [p.rss for p in good])):
        a, b = fit(xs, ys)
        print(f"perf_gate: fit {name} = {a:.3g} * N^{b:.3f}")
    tripped = False
    for n in TARGETS:
        w, c, r = project(good, n)
        print(f"perf_gate: projected {n} lines (power law): {w / 60:.1f} min wall, {c / 60:.1f} min CPU, "
              f"{r / GB:.2f} GB")
        # The fixed start-up cost bends the power law below linear; the
        # line through the two largest builds is the cautious projection.
        lw, lc, lr = linear(good, n)
        print(f"perf_gate: projected {n} lines (linear from the two largest): {lw / 60:.1f} min wall, "
              f"{lc / 60:.1f} min CPU, {lr / GB:.2f} GB")
        if max(r, lr) > LIMIT_RSS or max(c, lc) > LIMIT_SECONDS:
            tripped = True
    print("perf_gate: " + ("TRIPPED: insert 8cp next" if tripped else "ok: under 6 GB and 8 min"))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
