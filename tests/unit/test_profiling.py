"""A built program is profiler-ready: frame pointers, CFI in `.eh_frame`, a `.symtab` with readable names.

Structural checks only (no profiler run).  Needs the LLVM-libc cache like the other static-link tests.
"""

from __future__ import annotations

import os
import re
import shutil
import sys
import tempfile
import unittest

from tests.unit.gaps import gap
from tests.unit.test_static import CI_MODE, charmi, real_libc, run_with_timeout, write

PROGRAM = """import std.env.Env

fn leaf(n: u64) u64 { n *% 3 +% 1 }

fn mid(n: u64) u64 { leaf(n) +% leaf(n +% 1) }

pub fn main(env: &Env) !void {
    env.stdout().println("{}", mid(7))
}
"""
# `push %rbp; mov %rsp,%rbp` (x86-64) / `stp x29, x30, [sp, ...]` (aarch64): the frame-pointer prologue.
PROLOGUE = re.compile(r"push[ql]?\s+%rbp\s.*mov[ql]?\s+%rsp,\s*%rbp|stp\s+x29,\s*x30", re.S)


def setUpModule() -> None:
    if not sys.platform.startswith("linux") or not shutil.which("llvm-objdump"):
        raise unittest.SkipTest("needs Linux and llvm-objdump")


class ProfilerReadyTests(unittest.TestCase):
    def build(self, tmp: str, flags: list[str]) -> str:
        if real_libc("x86_64") is None:
            if CI_MODE:
                self.fail("no LLVM-libc in the cache; ci.sh's static stage builds it")
            self.skipTest("no LLVM-libc (run `uv run python tools/llvm_libc_build.py`)")
        src = write(os.path.join(tmp, "p.charmi"), PROGRAM)
        exe = os.path.join(tmp, "p")
        r = charmi(["build", src, "--static"] + flags + ["-o", exe])
        self.assertEqual(r.returncode, 0, r.stderr)
        return exe

    def check_one(self, flags: list[str]) -> None:
        with tempfile.TemporaryDirectory(prefix="charmi-prof-") as tmp:
            exe = self.build(tmp, flags)
            names = run_with_timeout(["llvm-nm", "--defined-only", exe]).stdout
            self.assertTrue(re.search(r" t charmi:main\n", names), "main is in .symtab under a readable name")
            self.assertTrue(re.search(r" t charmi\.std\.env:std\.env\.report\n", names), "std functions are readable")
            self.assertFalse(re.search(r" t _ZN?\d*charmi", names), "charmi functions are not mangled")
            dis = run_with_timeout(["llvm-objdump", "-d", "--no-show-raw-insn", "--disassemble-symbols=charmi:main", exe]).stdout
            self.assertTrue(PROLOGUE.search(dis), "frame-pointer prologue")
            sections = run_with_timeout(["llvm-readelf", "-S", exe]).stdout
            self.assertTrue(".eh_frame" in sections and ".symtab" in sections, "sections")
            cfi = run_with_timeout(["llvm-dwarfdump", "--eh-frame", exe]).stdout
            self.assertGreater(cfi.count("FDE"), 5, "unwind info for the program's functions")

    @gap("compiler/src/cli/TODO.md", "`--static`, `--no-static`: static linking flags")
    def test_dev(self) -> None:
        self.check_one([])

    @gap("compiler/src/cli/TODO.md", "`--static`, `--no-static`: static linking flags")
    def test_release(self) -> None:
        self.check_one(["-O2"])


if __name__ == "__main__":
    unittest.main()
