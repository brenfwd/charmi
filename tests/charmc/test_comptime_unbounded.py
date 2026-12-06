"""Comptime has no step quota (decisions D-3596): a runaway evaluation is stopped by the memory cap, whose C0002
names every comptime call site; `@set_eval_quota` is gone (N0001 with a delete-the-line help).

    uv run python -m unittest tests.charmc.test_comptime_unbounded   (CHARMC=path overrides the binary)
"""

from __future__ import annotations

import os
import subprocess
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, ROOT)
from tests import compiler as _compiler  # noqa: E402
from tests.charmc.test_charmi_cmd import CharmiTest, TIMEOUT  # noqa: E402

# 200,000,000 cells at once: over the 128 Mi-cell cap at the first hold, so the test needs no memory.
OVER_CAP = """fn grow(n: usize) usize {
    var a = [0u64] ** 200000000
    a[0] = n as u64
    a.len
}

fn middle() usize { grow(1) }

fn outer() usize { middle() }

const X: usize = outer()

pub fn main() void {}
"""


class ComptimeUnboundedTest(CharmiTest):
    def check(self, program: str) -> subprocess.CompletedProcess:
        src = os.path.join(self.work, "main.charmi")
        with open(src, "w", encoding="utf-8") as f:
            f.write(program)
        env = dict(os.environ, HOME=self.home, CHARMI_NO_CACHE="1")
        return subprocess.run([*_compiler.command(), "check", src], cwd=self.work, env=env,
                              stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=TIMEOUT)

    def test_memory_cap_names_the_comptime_stack(self) -> None:
        r = self.check(OVER_CAP)
        out = r.stdout + r.stderr
        self.assertNotEqual(r.returncode, 0, out)
        self.assertIn("error[C0002]: compile-time evaluation exceeds the memory bound", out)
        # The allocation, each comptime call site outward, and the constant being evaluated.
        self.assertIn("main.charmi:2:", out)
        self.assertEqual(out.count("in this call, evaluated at compile time"), 2, out)
        self.assertIn("evaluating the constant `X`", out)

    def test_set_eval_quota_is_removed(self) -> None:
        r = self.check("const N: u32 = {\n    @set_eval_quota(10)\n    1\n}\n\npub fn main() void {}\n")
        out = r.stdout + r.stderr
        self.assertIn("error[N0001]: `@set_eval_quota` was removed: comptime has no quota", out)
        self.assertIn("delete this line", out)


if __name__ == "__main__":
    unittest.main()
