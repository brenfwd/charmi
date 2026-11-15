"""Copy-on-write comptime aggregates (lane comptime-mem, w21 G2): a read of an aggregate shares it, and the first
write through a holder copies what the write walks through, one level at a time.  The tests count the copies the
evaluator made (``ct_copies`` in the ``CHARMI_PHASE_TIMES`` line), never time; the values themselves are checked by
tests/run/comptime_copy_on_write.charmi.

    uv run python -m unittest tests.charmc.test_comptime_cow   (CHARMC=path overrides the binary)
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, ROOT)
from tests import compiler as _compiler  # noqa: E402
from tests.charmc.test_charmi_cmd import CharmiTest, TIMEOUT  # noqa: E402

# `snapshots(n)` reads `a` whole n times; then writes `a.inner.x` twice.
PROGRAM = """const Inner = struct {
    x: i32,
    arr: [64]i32,
}

const Outer = struct {
    tag: i32,
    inner: Inner,
}

fn snapshots(n: u32, writes: u32) i32 {
    var a = Outer { tag: 0, inner: Inner { x: 1, arr: [0] ** 64 } }
    var sum: i32 = 0
    var i: u32 = 0
    while i < n {
        let b = a
        sum = sum +% b.inner.x
        i = i +% 1
    }
    var w: u32 = 0
    while w < writes {
        a.inner.x = a.inner.x +% 1
        w = w +% 1
    }
    sum +% a.inner.x
}

const S: i32 = snapshots(READS, WRITES)

pub fn main() void {}
"""


class ComptimeCopyOnWriteTest(CharmiTest):
    def copies(self, reads: int, writes: int) -> int:
        """The copies the evaluator made for `snapshots(reads, writes)`."""
        src = os.path.join(self.work, "main.charmi")
        with open(src, "w", encoding="utf-8") as f:
            f.write(PROGRAM.replace("READS", str(reads)).replace("WRITES", str(writes)))
        phase = os.path.join(self.tmp, "phase.jsonl")
        env = dict(os.environ)
        env["HOME"] = self.home
        env["XDG_CACHE_HOME"] = os.path.join(self.home, ".cache")
        env["CHARMI_PHASE_TIMES"] = phase
        r = subprocess.run([*_compiler.command(), "check", src], cwd=self.work, env=env,
                           stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=TIMEOUT)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        with open(phase) as f:
            lines = f.read().splitlines()
        os.remove(phase)
        return sum(json.loads(line).get("counters", {}).get("ct_copies", 0) for line in lines)

    def test_reads_copy_nothing(self) -> None:
        # Each `let b = a` copied `a` (66 cells) before; a shared read copies nothing.
        self.assertEqual(self.copies(1000, 0), 0)

    def test_the_first_write_copies_the_path_once(self) -> None:
        # The first write copies `a` and `a.inner` (both shared by the reads); later writes find them unshared.
        self.assertEqual(self.copies(1000, 1), 2)
        self.assertEqual(self.copies(1000, 50), 2)

    def test_no_read_no_copy(self) -> None:
        self.assertEqual(self.copies(0, 50), 0)


if __name__ == "__main__":
    unittest.main()
