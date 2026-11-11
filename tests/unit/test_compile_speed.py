"""Compile speed guards (decisions D-1870, D-1871): ``charmc check`` of a
generated program must not grow quadratically with the number of comptime
names, nor with the number of instances of one generic function.

Before D-1870 every comptime name lookup (``sema.calls.name_entry``,
``sema.type_eval.scope_entry``, ...) scanned every comptime entry of the
whole program, so a program with N generic functions took O(N^2): the
1,000 below checked in 13-14 s of CPU (2026-11-11, loaded host), charmc's
own 220k lines in 538-770 s.  With the index the same program takes about
2 s.  The time is child CPU time (``RUSAGE_CHILDREN``), best of up to three runs,
so a loaded host does not fail it; the budget sits between the two."""

from __future__ import annotations

import os
import resource
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from tests import compiler  # noqa: E402
from tests.procs import performance  # noqa: E402

# Generic functions, each with two comptime parameters, eight comptime
# constants and 40 references to them, instantiated once each.
N_FNS = 1000
BUDGET = 5.0

# Instances of one generic function with three comptime parameters (D-1871):
# before it every instance scanned every instance's comptime binds
# (`sema.templates.comptime_binds` and five more readers of `inst_binds`)
# and `lower.check_link_names` compared every pair of link names, so 8,000
# instances checked in 13-19 s of CPU (2026-11-11); with the indexes 1.5-2.5 s.
N_INSTANCES = 8000
INSTANCE_BUDGET = 8.0


def generated(n: int) -> str:
    names = "ABCDEFGH"
    consts = "".join(f"    const {c}: u32 = N + {i}\n" for i, c in enumerate(names))
    refs = " +% ".join([f"({c} as T)" for c in names] * 5)
    parts: list[str] = []
    for k in range(n):
        parts.append(f"fn g{k}(comptime T: type, comptime N: u32, x: T) T {{\n{consts}    x +% {refs}\n}}\n\n"
                     f"fn h{k}(s: u32) u32 {{ g{k}(u32, {k}, s) }}\n")
    parts.append("pub fn main() i32 { if h0(1) == 7 { 1 } else { 0 } }\n")
    return "\n".join(parts)


def generated_instances(n: int) -> str:
    parts = ["fn g(comptime T: type, comptime N: u32, comptime M: u32, x: T) T {\n"
             "    const A: u32 = N + M\n    x +% (A as T) +% (N as T)\n}\n"]
    for k in range(n):
        parts.append(f"fn h{k}(s: u32) u32 {{ g(u32, {k}, {k * 7}, s) }}\n")
    parts.append("pub fn main() i32 { if h0(1) == 7 { 1 } else { 0 } }\n")
    return "\n".join(parts)


def best_cpu(source: str, budget: float) -> float:
    """The CPU time of `check` of `source`, best of up to three runs (stops under `budget`)."""
    with tempfile.TemporaryDirectory(prefix="charmi-speed-") as tmp:
        path = os.path.join(tmp, "gen.charmi")
        with open(path, "w", encoding="utf-8") as f:
            f.write(source)
        best = float("inf")
        for _ in range(3):
            best = min(best, check_cpu(path))
            if best < budget:
                break
        return best


def check_cpu(path: str) -> float:
    before = resource.getrusage(resource.RUSAGE_CHILDREN)
    r = subprocess.run([*compiler.command(), "check", path, "--stdlib", os.path.join(ROOT, "std")],
                       capture_output=True, text=True, timeout=300)
    after = resource.getrusage(resource.RUSAGE_CHILDREN)
    if r.returncode != 0:
        raise AssertionError(f"check failed ({r.returncode}):\n{r.stderr[:2000]}")
    return (after.ru_utime - before.ru_utime) + (after.ru_stime - before.ru_stime)


@performance
class NameLookupScaling(unittest.TestCase):
    def test_many_comptime_names_check_in_linear_time(self) -> None:
        best = best_cpu(generated(N_FNS), BUDGET)
        self.assertLess(best, BUDGET, f"check of {N_FNS} generic functions took {best:.2f} s of CPU "
                        f"(budget {BUDGET} s): a name lookup scans every comptime entry again?")

    def test_many_instances_check_in_linear_time(self) -> None:
        best = best_cpu(generated_instances(N_INSTANCES), INSTANCE_BUDGET)
        self.assertLess(best, INSTANCE_BUDGET, f"check of {N_INSTANCES} instances of one generic function took "
                        f"{best:.2f} s of CPU (budget {INSTANCE_BUDGET} s): an instance scans every instance's "
                        f"binds or every link name again?")

if __name__ == "__main__":
    unittest.main()
