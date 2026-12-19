"""A comptime loop's per-iteration cost stays flat.

`for line in str.lines(src)` at comptime once made a memory object for every
binding of every call on every round and never reused one: 60 objects a line,
1.2 GB over 13.5k lines.  Dead locals no place expression named are reused
now (`Evaluator.free_objs`).  The measure is the evaluator's own counters
(`CHARMI_MEM_STATS`), never time.
"""

from __future__ import annotations

import os
import re
import subprocess
import tempfile
import unittest

from tests.unit.gaps import gap
from tests import compiler

STAT = re.compile(r"^charmi ct: objects (\d+) aggs (\d+) enums (\d+) steps (\d+) branches (\d+)$", re.M)

PROGRAM = """import std.str
const SRC: []u8 = @embed_file("lines.txt")
fn count(src: []u8) usize {
    var n: usize = 0
    for line in str.lines(src) { n +%= line.len }
    n
}
const N: usize = count(SRC)
pub fn main(env: Env) void {
    defer env.finish()
    _ = N
}
"""

# Objects per line at the fix: about 15 (60 before it).
OBJECTS_PER_LINE_MAX = 25


def objects_for(lines: int) -> int:
    with tempfile.TemporaryDirectory() as d:
        with open(os.path.join(d, "lines.txt"), "w") as f:
            f.write("".join(f"line {i} of the input\n" for i in range(lines)))
        with open(os.path.join(d, "main.charmi"), "w") as f:
            f.write(PROGRAM)
        env = dict(os.environ, CHARMI_MEM_STATS="1", CHARMI_NO_CACHE="1")
        r = subprocess.run([*compiler.command(), "check", "main.charmi"], cwd=d, env=env,
                           capture_output=True, text=True, timeout=600)
        if r.returncode != 0:
            raise AssertionError(r.stderr)
        return max(int(m.group(1)) for m in STAT.finditer(r.stderr))


class ComptimeIterCost(unittest.TestCase):

    @gap("compiler/src/sema/consteval/TODO.md", "compile-time memory and values: C0003, T0011 where the program is valid")
    def test_lines_loop_objects_per_line(self) -> None:
        small, large = objects_for(100), objects_for(1000)
        per_line = (large - small) / 900
        self.assertLess(per_line, OBJECTS_PER_LINE_MAX,
                        f"{per_line:.1f} evaluator objects per line ({small} at 100 lines, {large} at 1000)")


if __name__ == "__main__":
    unittest.main()
