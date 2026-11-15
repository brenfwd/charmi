"""Phase A of D-1953: charmc's AES and carry-less multiply intrinsics (`x86.aesenc`, `x86.aesenclast`, `x86.clmul`,
`aarch64.aese`, `aarch64.aesmc`, `aarch64.pmull64`).  `@intrinsic` is reserved for std and std does not declare them
until the seed is refreshed (phase B), so the program in tests/unit/aes_clmul/ is compiled against a copy of std whose
std.arch.x86 and std.arch.aarch64 gain the declarations.  It runs FIPS-197 Appendix C.1 at compile time for both
instruction sets and by instruction on a CPU that has them."""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import unittest

from tests import compiler

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
DIR = os.path.join(ROOT, "tests", "unit", "aes_clmul")

X86 = '''
@intrinsic("x86.aesenc")
@target_features("aes")
pub fn aesenc(state: Vector(16, u8), round_key: Vector(16, u8)) Vector(16, u8)
@intrinsic("x86.aesenclast")
@target_features("aes")
pub fn aesenclast(state: Vector(16, u8), round_key: Vector(16, u8)) Vector(16, u8)
@intrinsic("x86.clmul")
@target_features("pclmul")
pub fn clmul(a: u64, b: u64) Vector(2, u64)
'''

AARCH64 = '''
@intrinsic("aarch64.aese")
@target_features("aes")
pub fn aese(data: Vector(16, u8), key: Vector(16, u8)) Vector(16, u8)
@intrinsic("aarch64.aesmc")
@target_features("aes")
pub fn aesmc(data: Vector(16, u8)) Vector(16, u8)
@intrinsic("aarch64.pmull64")
@target_features("aes")
pub fn pmull64(a: u64, b: u64) Vector(2, u64)
'''


class AesClmul(unittest.TestCase):
    def test_fips197_and_clmul(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            std = os.path.join(d, "std")
            shutil.copytree(os.path.join(ROOT, "std"), std)
            for name, extra in (("x86", X86), ("aarch64", AARCH64)):
                with open(os.path.join(std, "arch", name + ".charmi"), "a") as f:
                    f.write(extra)
            main = os.path.join(d, "main.charmi")
            shutil.copy(os.path.join(DIR, "main.charmi"), main)
            proc = subprocess.run(
                compiler.command() + ["run", main, "--stdlib", std], cwd=d, stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT, text=True, timeout=600)
            want = ("aes x86 ct: true\naes arm ct: true\n"
                    "clmul ct: true true true true\naes hw: true\nclmul hw: true\n")
            self.assertEqual(proc.stdout, want, proc.stdout)


if __name__ == "__main__":
    unittest.main()
