"""Phase 5.2 item 9: the formatter's speed (decisions D-312), as child CPU
time (``RUSAGE_CHILDREN``), best of three runs, so a loaded CI host does not
fail it.  The limits are generous multiples of the measured numbers
recorded in D-312, safety net included."""

from __future__ import annotations

import os
import resource
import subprocess
import sys
import time
import unittest

from tests import compiler

from charmi0 import fmt
from tests.procs import performance

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
TREES = ["std", "examples", "tests/run", "tests/reject", "tests/test", "tests/fmt"]


def child_cpu(args: list[str], stdin: str | None = None) -> tuple[float, float, int]:
    """(child CPU seconds, wall seconds, exit status) of ``charmi0 fmt ARGS``."""
    env = dict(os.environ)
    env["PYTHONPATH"] = ROOT
    before = resource.getrusage(resource.RUSAGE_CHILDREN)
    t0 = time.monotonic()
    r = subprocess.run([*compiler.command(), "fmt"] + args, cwd=ROOT, input=stdin, capture_output=True,
                       text=True, env=env, timeout=300)
    wall = time.monotonic() - t0
    after = resource.getrusage(resource.RUSAGE_CHILDREN)
    cpu = (after.ru_utime - before.ru_utime) + (after.ru_stime - before.ru_stime)
    return cpu, wall, r.returncode


def best(args: list[str], stdin: str | None = None, wall_clock: bool = False) -> float:
    out = float("inf")
    for _ in range(3):
        cpu, wall, _st = child_cpu(args, stdin)
        v = cpu
        if wall_clock:
            v = wall
        if v < out:
            out = v
    return out


def generated(n_fns: int) -> str:
    parts: list[str] = []
    k = 0
    while k < n_fns:
        parts.append(f"fn f{k}(a: u32, b: u32) u32 {{\n    let c = a +% b\n    if c > {k} {{ c }} else {{ g(a, b, c) }}\n}}\n")
        k += 1
    return "\n".join(parts)


def cpu_of_format(text: str) -> float:
    b = float("inf")
    for _ in range(3):
        t0 = time.process_time()
        r = fmt.format_source(text, "<gen>")
        t = time.process_time() - t0
        assert r.status == fmt.OK
        if t < b:
            b = t
    return b


@performance
class PerfTests(unittest.TestCase):
    def test_std(self) -> None:
        self.assertLess(best(["--check", "std"]), 4.0)

    def test_every_formatted_tree(self) -> None:
        self.assertLess(best(["--check"] + TREES), 24.0)

    def test_a_2000_line_file(self) -> None:
        text = generated(500)
        self.assertGreaterEqual(text.count("\n"), 2000)
        self.assertLess(cpu_of_format(text), 3.0)

    def test_stdin_hello_world_starts_fast(self) -> None:
        self.assertLess(best(["-"], 'pub fn main() i32 { 0 }\n', True), 0.8)

    def test_linear_scaling(self) -> None:
        small = cpu_of_format(generated(100))
        large = cpu_of_format(generated(1000))
        self.assertLess(large / max(small, 0.001), 15.0)


if __name__ == "__main__":
    unittest.main()
