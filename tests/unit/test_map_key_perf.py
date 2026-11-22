"""Phase 11s (D-2200): a `Map((u32, u32), V)` is not slower than the packed `Map(u64, V)` it replaces
(CPU time of the compiled program at -O2, best of three, so a loaded host does not fail it)."""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import unittest

from tests import compiler
from tests.procs import performance

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# The same inserts and lookups; only the key type and its construction differ.
PROGRAM = """\
import std.collections.Map
import std.heap

pub fn main() i32 {
    var m = Map(KEY, u64).init(heap.page())
    defer m.deinit()
    var sum: u64 = 0
    var round: u32 = 0
    while round < 60 {
        var i: u32 = 0
        while i < 20000 {
            let _ = m.insert(MAKE(i, round), (i as u64) +% 1)
            i = i +% 1
        }
        i = 0
        while i < 20000 {
            sum = sum +% (*(m.get(&MAKE(i, round)) ?? &0))
            i = i +% 1
        }
        round = round +% 1
    }
    if sum % 7 == 8 { 1 } else { 0 }
}
"""

MODES = {
    "tuple": ("(u32, u32)", "(%s, %s)"),
    "packed": ("u64", "(((%s as u64) << 32) | (%s as u64))"),
}


# The best of RUNS CPU times per mode: one run slowed by a loaded host (cache contention under the gate) does not
# decide the comparison.
RUNS = 7


class MapKeyPerf(unittest.TestCase):

    @performance
    def test_tuple_key_is_not_slower_than_packed_key(self) -> None:
        tmp = tempfile.mkdtemp(prefix="charmi-mapkey-")
        self.addCleanup(shutil.rmtree, tmp, True)
        times = {}
        for mode, (key, make) in MODES.items():
            src = os.path.join(tmp, mode + ".charmi")
            text = PROGRAM.replace("KEY", key)
            text = text.replace("MAKE(i, round)", make % ("i", "round"))
            with open(src, "w", encoding="utf-8") as fh:
                fh.write(text)
            exe = os.path.join(tmp, mode)
            r = subprocess.run([*compiler.command(), "build", src, "-O2", "-o", exe], cwd=ROOT,
                               capture_output=True, text=True, timeout=600)
            self.assertEqual(r.returncode, 0, r.stderr)
            best = None
            for _ in range(RUNS):
                before = os.times()
                r = subprocess.run([exe], capture_output=True, text=True, timeout=120)
                after = os.times()
                self.assertEqual(r.returncode, 0, r.stderr)
                t = (after.children_user - before.children_user) + (after.children_system - before.children_system)
                best = t if best is None else min(best, t)
            times[mode] = best
        self.assertLessEqual(times["tuple"], times["packed"] * 1.1 + 0.05, times)


if __name__ == "__main__":
    unittest.main()
