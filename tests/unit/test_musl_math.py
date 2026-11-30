"""std.math.float's transcendentals are the vendored musl's (spec 03 "Deterministic transcendentals", D-3574).

* The IR of a program calling each function calls the renamed `musl_NAME` symbol, never an LLVM intrinsic
  (`llvm.cos`, which LLVM may expand into the C library's `cos`) or the C library's own name.
* The `musl` entry of third_party/deps.toml builds with no fused multiply-add: the flags that keep musl's exp, log
  and pow off their fma branch are in its recipe.
"""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tools"))

from tests import compiler  # noqa: E402
from tests.unit.test_ffi import charmc  # noqa: E402
import cdep_build  # noqa: E402

UNARY = "exp exp2 expm1 ln ln1p log2 log10 cbrt sin cos tan asin acos atan sinh cosh tanh".split()
BINARY = "pow hypot atan2".split()
C_NAME = {"ln": "log", "ln1p": "log1p"}


def program() -> str:
    lines = ["import std.math.float", "", "pub fn main() i32 {", "    var s: f64 = 0.0", "    var t: f32 = 0.0"]
    for name in UNARY:
        lines += [f"    s += float.{name}(s + 0.5)", f"    t += float.{name}_f32(t + 0.5)"]
    for name in BINARY:
        lines += [f"    s += float.{name}(s + 0.5, 1.5)", f"    t += float.{name}_f32(t + 0.5, 1.5)"]
    lines += ["    if s > 0.0 and t > 0.0 { 1 } else { 0 }", "}", ""]
    return "\n".join(lines)


class IrTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        compiler.skip_without_charmc(cls)
        cls.tmp = tempfile.mkdtemp()
        with open(os.path.join(cls.tmp, "prog.charmi"), "w", encoding="utf-8") as f:
            f.write(program())
        r = charmc(["build", "prog.charmi", "--emit-obj", "o.o", "--emit-llvm"], cls.tmp)
        assert r.returncode == 0, r.stderr
        with open(os.path.join(cls.tmp, "prog.ll"), encoding="utf-8") as f:
            cls.ir = f.read()

    @classmethod
    def tearDownClass(cls) -> None:
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_every_function_calls_the_vendored_symbol(self):
        for name in UNARY + BINARY:
            c = C_NAME.get(name, name)
            for symbol in (f"@musl_{c}(", f"@musl_{c}f("):
                with self.subTest(symbol):
                    self.assertIn(symbol, self.ir)

    def test_no_intrinsic_or_c_library_name_remains(self):
        for name in UNARY + BINARY:
            c = C_NAME.get(name, name)
            for symbol in (f"@llvm.{c}.", f"@{c}(", f"@{c}f("):
                with self.subTest(symbol):
                    self.assertNotIn(symbol, self.ir)


class RecipeTests(unittest.TestCase):
    def test_musl_builds_without_fused_multiply_add(self):
        flags = cdep_build.lib_of("musl").flags()
        for flag in ("-ffp-contract=off", "-U__FP_FAST_FMA", "-U__FP_FAST_FMAF"):
            self.assertIn(flag, flags)


if __name__ == "__main__":
    unittest.main()
