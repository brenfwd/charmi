"""Comptime string literals are one object each, however often they are evaluated: indexing an `@embed_file`
constant (`&[N]u8`, frozen into a string literal) in a comptime loop as `DATA[i]` made a fresh copy of all N bytes
per index before (O(N) per read: 75 KB reached 8 GB).  The tests count the objects the evaluator made
(``ct_string_objects`` in the ``CHARMI_PHASE_TIMES`` line), never time or memory.

    uv run python -m unittest tests.charmc.test_comptime_string_objects   (CHARMC=path overrides the binary)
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

DATA_BYTES = 4096

# `count(n)` reads `DATA[i]` and `DATA.len` n times each.
PROGRAM = """const DATA = @embed_file("data.txt")

fn count(n: usize) usize {
    @set_eval_quota(100000000)
    var hits: usize = 0
    var i: usize = 0
    while i < n and i < DATA.len {
        if DATA[i] == 123 { hits +%= 1 }
        i +%= 1
    }
    hits
}

const N: usize = count(READS)

pub fn main() void {}
"""


class ComptimeStringObjectsTest(CharmiTest):
    def objects(self, reads: int) -> int:
        """The string objects the evaluator made for `count(reads)`."""
        with open(os.path.join(self.work, "data.txt"), "w", encoding="utf-8") as f:
            f.write("{" * DATA_BYTES)
        src = os.path.join(self.work, "main.charmi")
        with open(src, "w", encoding="utf-8") as f:
            f.write(PROGRAM.replace("READS", str(reads)))
        phase = os.path.join(self.tmp, "phase.jsonl")
        env = dict(os.environ)
        env["HOME"] = self.home
        env["XDG_CACHE_HOME"] = os.path.join(self.home, ".cache")
        env["CHARMI_PHASE_TIMES"] = phase
        # Both counts are of whole evaluations: no `ct` cache hit may stand in for one.
        env["CHARMI_NO_CACHE"] = "1"
        r = subprocess.run([*_compiler.command(), "check", src], cwd=self.work, env=env,
                           stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=TIMEOUT)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        with open(phase) as f:
            lines = f.read().splitlines()
        os.remove(phase)
        return sum(json.loads(line).get("counters", {}).get("ct_string_objects", 0) for line in lines)

    def test_indexing_an_embed_makes_no_copies(self) -> None:
        # Each `DATA[i]` / `DATA.len` made a new object of all 4096 bytes before; now the reads share one.
        once = self.objects(1)
        self.assertGreaterEqual(once, 1)
        self.assertEqual(self.objects(DATA_BYTES), once)


if __name__ == "__main__":
    unittest.main()
