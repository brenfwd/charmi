"""`@in_comptime()`: the program's code has only the run-time path.

`if @in_comptime() { pure } else { extern }` is lowered without its comptime branch, so the function's IR calls the
extern and has no branch on the builtin, at -O0 as at -O2.

Run: ``uv run python -m unittest tests.unit.test_in_comptime -v``
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
import unittest

from tests.unit.gaps import gap
from tests import compiler

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

PROGRAM = """\
extern "c" {
    fn memcmp(a: *u8, b: *u8, n: usize) i32
}

fn pure_same(a: []u8, b: []u8) bool {
    for (i, x) in a.enumerate() {
        if b.get(i) is Some(y) and *y == x { continue }
        return false
    }
    true
}

fn same(a: []u8, b: []u8) bool {
    if @in_comptime() { pure_same(a, b) } else { unsafe { memcmp(a.ptr, b.ptr, a.len) == 0 } }
}

const FOLDED: bool = same("ab", "ab")

pub fn main() i32 {
    let s: []u8 = "ab"
    if FOLDED and same(s, "ab") { 7 } else { 1 }
}
"""


class InComptimeIrTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp(prefix="charmi-in-comptime-")

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def same_ir(self, level: str) -> str:
        src = os.path.join(self.tmp, "same.charmi")
        with open(src, "w", encoding="utf-8") as f:
            f.write(PROGRAM)
        exe = os.path.join(self.tmp, "same" + level)
        ll = exe + ".ll"
        proc = subprocess.run(compiler.command() + ["build", src, "-" + level, "-o", exe, "--emit-llvm=" + ll,
                                                    "--error-format=short"],
                              cwd=ROOT, capture_output=True, text=True, timeout=120)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(subprocess.run([exe], timeout=30).returncode, 7)
        with open(ll, encoding="utf-8") as f:
            m = re.search(r"^define [^\n]*@charmi\.same\(.*?^}", f.read(), re.M | re.S)
        self.assertIsNotNone(m)
        return m.group(0)

    @gap("compiler/src/cli/TODO.md", "`--emit-llvm`: the IR printer")
    def test_o0_has_only_the_run_time_path(self):
        body = self.same_ir("O0")
        self.assertIn("@memcmp", body)
        self.assertNotIn("pure_same", body)
        self.assertNotIn("br i1", body)

    @gap("compiler/src/cli/TODO.md", "`--emit-llvm`: the IR printer")
    def test_o2_has_only_the_run_time_path(self):
        body = self.same_ir("O2")
        self.assertIn("@memcmp", body)
        self.assertNotIn("pure_same", body)
        self.assertNotIn("br i1", body)


if __name__ == "__main__":
    unittest.main()
