"""Phase 11h (D-1670): the slice comparison `a == b` is not slower than `mem.eql` (CPU time of the compiled
program at -O2, best of three, so a loaded host does not fail it)."""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import unittest

from tests import compiler
from tests.procs import performance

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

PROGRAM = """\
import std.mem

const N: usize = 100000

fn same_op(a: []u8, b: []u8) bool { a == b }
fn same_eql(a: []u8, b: []u8) bool { mem.eql(u8, a, b) }

pub fn main() i32 {
    var a = [0u8] ** N
    var b = [0u8] ** N
    var i: usize = 0
    while i < N {
        a[i] = (i % 251).truncate(u8)
        b[i] = (i % 251).truncate(u8)
        i = i +% 1
    }
    var hits: u32 = 0
    var rounds: u32 = 0
    while rounds < 4000 {
        if MODE(&a, &b) { hits = hits +% 1 }
        rounds = rounds +% 1
    }
    if hits == 4000 { 0 } else { 1 }
}
"""


class SliceEqualityPerf(unittest.TestCase):

    @performance
    def test_slice_equality_is_not_slower_than_mem_eql(self) -> None:
        tmp = tempfile.mkdtemp(prefix="charmi-eqperf-")
        self.addCleanup(shutil.rmtree, tmp, True)
        times = {}
        for mode in ("same_op", "same_eql"):
            src = os.path.join(tmp, mode + ".charmi")
            with open(src, "w", encoding="utf-8") as fh:
                fh.write(PROGRAM.replace("MODE", mode))
            exe = os.path.join(tmp, mode)
            r = subprocess.run([*compiler.command(), "build", src, "-O2", "-o", exe], cwd=ROOT,
                               capture_output=True, text=True, timeout=600)
            self.assertEqual(r.returncode, 0, r.stderr)
            best = None
            for _ in range(3):
                before = os.times()
                r = subprocess.run([exe], capture_output=True, text=True, timeout=120)
                after = os.times()
                self.assertEqual(r.returncode, 0, r.stderr)
                t = (after.children_user - before.children_user) + (after.children_system - before.children_system)
                best = t if best is None else min(best, t)
            times[mode] = best
        # `==` has no bounds checks, so it should not lose; allow a generous margin for timer noise.
        self.assertLessEqual(times["same_op"], times["same_eql"] * 1.5 + 0.05, times)


if __name__ == "__main__":
    unittest.main()
