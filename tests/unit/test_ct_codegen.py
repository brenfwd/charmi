"""std.ct's masks survive -O2 as masks.

LLVM recognizes ``b ^ (m & (a ^ b))`` and ``x == 0 ? -1 : 0`` and may turn
them into a ``select`` or a conditional branch.  ``std.ct`` passes every mask
through ``barrier`` (an empty ``asm`` holding the value in a register), so
the -O2 machine code (x86-64, ``objdump -d``) of ``ct.select``,
``ct.eq_mask`` + ``ct.select``, ``ct.lt_mask`` and ``ct.swap`` on a
``distinct(.secret) u64`` has no conditional jump.  A
control, a plain ``if`` on a public value, must show one, so the check is
known to see them.
No timing is measured.
"""

from __future__ import annotations

import os
import platform
import re
import shutil
import subprocess
import tempfile
import unittest

from tests.unit.gaps import gap
from tests import compiler

PROGRAM = """\
import std.ct

const Word = distinct(.secret) u64

@export("charmi_ct_select_probe")
pub fn select_probe(m: Word, a: Word, b: Word) Word { ct.select(m, a, b) }

@export("charmi_ct_eq_select_probe")
pub fn eq_select_probe(x: Word, y: Word, a: Word, b: Word) Word {
    ct.select(ct.eq_mask(x, y), a, b)
}

@export("charmi_ct_lt_select_probe")
pub fn lt_select_probe(x: Word, y: Word, a: Word, b: Word) Word {
    ct.select(ct.lt_mask(x, y), a, b)
}

@export("charmi_ct_swap_probe")
pub fn swap_probe(m: Word, a: Word, b: Word) Word {
    var x = a
    var y = b
    ct.swap(m, &mut x, &mut y)
    x ^ (y << 1)
}

// The control: an early-exit loop on public values, which compiles to conditional jumps.
@export("charmi_public_if_probe")
pub fn public_if_probe(c: u64, a: u64, b: u64) u64 {
    var i: u64 = 0
    while i < c {
        if (a ^ i) == b { return i }
        i = i +% 1
    }
    c
}

pub fn main() i32 { 0 }
"""

PROBES = ["charmi_ct_select_probe", "charmi_ct_eq_select_probe", "charmi_ct_lt_select_probe", "charmi_ct_swap_probe"]

# x86-64: a conditional jump, what a mask must not become (`jmp` is unconditional; `setcc` and
# `cmovcc` take constant time and are allowed).
DATA_DEPENDENT = re.compile(r"^\s*[0-9a-f]+:\s+(j(?!mp)[a-z]+)\s", re.M)


def disassembly(dump: str, symbol: str) -> str:
    """The instructions of `symbol` in `objdump -d` output."""
    m = re.search(r"^[0-9a-f]+ <" + re.escape(symbol) + r">:\n(.*?)(?:\n\n|\Z)", dump, re.M | re.S)
    if m is None:
        raise AssertionError(f"no code for {symbol} in the object")
    return m.group(1)


@unittest.skipUnless(platform.machine() in ("x86_64", "AMD64") and shutil.which("objdump"), "x86-64 with objdump only")
class CtCodegenTests(unittest.TestCase):
    ir = ""
    dump = ""

    @gap("compiler/src/cli/TODO.md", "`--emit-llvm`: the IR printer")
    @classmethod
    def setUpClass(cls) -> None:
        with tempfile.TemporaryDirectory(prefix="charmi-ct-") as tmp:
            src = os.path.join(tmp, "probe.charmi")
            with open(src, "w") as fh:
                fh.write(PROGRAM)
            ll = os.path.join(tmp, "probe.ll")
            obj = os.path.join(tmp, "p.o")
            r = subprocess.run([*compiler.command(), "build", src, "-O2", "--emit-llvm=" + ll, "--emit-obj", obj],
                               capture_output=True, text=True, timeout=600)
            if r.returncode != 0:
                raise AssertionError(r.stdout + r.stderr)
            with open(ll) as fh:
                cls.ir = fh.read()
            d = subprocess.run(["objdump", "-d", "--no-show-raw-insn", obj], capture_output=True, text=True,
                               timeout=120)
            if d.returncode != 0:
                raise AssertionError(d.stderr)
            cls.dump = d.stdout

    def test_the_barrier_is_emitted(self) -> None:
        self.assertIn('asm "", "=r,0"', self.ir)

    def test_masked_selects_stay_branch_free(self) -> None:
        # The -O2 machine code: no conditional jump in any of them.
        for symbol in PROBES:
            with self.subTest(symbol=symbol):
                code = disassembly(self.dump, symbol)
                self.assertEqual(DATA_DEPENDENT.findall(code), [], code)

    def test_the_check_sees_a_branch_or_select(self) -> None:
        code = disassembly(self.dump, "charmi_public_if_probe")
        self.assertNotEqual(DATA_DEPENDENT.findall(code), [], code)


WIDE_PROGRAM = """\
import std.ct

const Wide = distinct(.secret) u128

@export("charmi_ct_wide_select_probe")
pub fn wide_select_probe(m: Wide, a: Wide, b: Wide) Wide { ct.select(m, a, b) }

pub fn main() i32 { 0 }
"""


class WideBarrierTests(unittest.TestCase):
    @gap("compiler/src/cli/TODO.md", "`--target T`: cross builds")
    def test_a_128_bit_barrier_builds_for_wasm32(self) -> None:
        # wasm32 has no 128-bit register for the `asm` operand: the barrier passes two halves.
        with tempfile.TemporaryDirectory(prefix="charmi-ct-") as tmp:
            src = os.path.join(tmp, "wide.charmi")
            with open(src, "w") as fh:
                fh.write(WIDE_PROGRAM)
            ll = os.path.join(tmp, "wide.ll")
            r = subprocess.run([*compiler.command(), "build", src, "-O2", "--target", "wasm32-wasi",
                                "--emit-llvm=" + ll, "--emit-obj", os.path.join(tmp, "w.o")],
                               capture_output=True, text=True, timeout=600)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            with open(ll) as fh:
                self.assertIn('asm "", "=r,0"(i64', fh.read())


if __name__ == "__main__":
    unittest.main()
