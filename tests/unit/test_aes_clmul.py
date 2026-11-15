"""D-3042: charmc's AES and carry-less multiply intrinsics (`x86.aesenc`, `x86.aesenclast`, `x86.clmul`,
`aarch64.aese`, `aarch64.aesmc`, `aarch64.pmull64`).  std.arch.x86 and std.arch.aarch64 declare them (phase B).
The program in tests/unit/aes_clmul/ runs FIPS-197 Appendix C.1 at compile time for both instruction sets and by instruction on a CPU that has them."""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import unittest

from tests import compiler

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
DIR = os.path.join(ROOT, "tests", "unit", "aes_clmul")


class AesClmul(unittest.TestCase):
    def test_fips197_and_clmul(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            main = os.path.join(d, "main.charmi")
            shutil.copy(os.path.join(DIR, "main.charmi"), main)
            proc = subprocess.run(
                compiler.command() + ["run", main], cwd=d, stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT, text=True, timeout=600)
            want = ("aes x86 ct: true\naes arm ct: true\n"
                    "clmul ct: true true true true\naes hw: true\nclmul hw: true\n")
            self.assertEqual(proc.stdout, want, proc.stdout)


if __name__ == "__main__":
    unittest.main()
