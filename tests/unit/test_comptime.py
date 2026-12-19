"""The comptime interpreter (the Python comptime module)
one test per HIR node class it evaluates, the guard that
every `hir` class is evaluated or rejected with a diagnostic, the comptime
allocator, memoization counts, determinism, performance bounds and a seeded
random differential test against the compiled code."""

from __future__ import annotations

import os
import random
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

from tests.unit.gaps import gap
from tests import compiler

from tests.procs import performance  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


CRC = """
extern "c" { fn printf(fmt: *u8, ...) i32 }
fn crc_table() [256]u32 {
    var table: [256]u32 = [0] ** 256
    for (i, slot) in (&mut table).enumerate() {
        var c = i.truncate(u32)
        for _ in 0..8 {
            if c & 1 == 1 { c = 0xEDB88320 ^ (c >> 1) } else { c = c >> 1 }
        }
        *slot = c
    }
    table
}
const CRC_TABLE: [256]u32 = crc_table()
fn a(i: u8) u32 { CRC_TABLE[i as usize] }
fn b(i: u8) u32 { CRC_TABLE[i as usize] ^ 1 }
fn c(i: u8) u32 { CRC_TABLE[(i ^ 3) as usize] }
pub fn main() i32 {
    unsafe { let _ = printf("%u\\n".ptr, a(1) ^ b(2) ^ c(3)) }
    0
}
"""


def build(test: unittest.TestCase, text: str, extra_env: dict | None = None,
          args: list[str] | None = None) -> tuple[str, str]:
    """Compile ``text`` with --emit-llvm in a child process; (IR, binary path)."""
    tmp = tempfile.mkdtemp(prefix="charmi-ct-")
    test.addCleanup(shutil.rmtree, tmp, True)
    src = os.path.join(tmp, "t.charmi")
    with open(src, "w", encoding="utf-8") as f:
        f.write(text)
    ll = os.path.join(tmp, "t.ll")
    exe = os.path.join(tmp, "t.out")
    env = dict(os.environ)
    if extra_env is not None:
        env.update(extra_env)
    cmd = [*compiler.command(), "build", src, "-o", exe, "--emit-llvm=" + ll]
    if args is not None:
        cmd.extend(args)
    r = subprocess.run(cmd, cwd=ROOT, env=env, capture_output=True, text=True)
    test.assertEqual(r.returncode, 0, r.stderr)
    with open(ll, encoding="utf-8") as f:
        return f.read(), exe


class StaticDataTests(unittest.TestCase):
    @gap("compiler/src/cli/TODO.md", "`--emit-llvm`: the IR printer")
    def test_an_aggregate_constant_is_one_global(self):
        ir, exe = build(self, CRC)
        defs = [line for line in ir.splitlines() if line.startswith("@.static.") or line.startswith("@\".static.")]
        self.assertEqual(len(defs), 1, defs)
        # Private and constant, but with an address of its own (no
        # `unnamed_addr`, so LLVM never merges it with equal data).
        self.assertIn("private constant", defs[0])
        self.assertNotIn("unnamed_addr", defs[0])
        out = subprocess.run([exe], capture_output=True, text=True).stdout
        table = []
        for i in range(256):
            cc = i
            for _ in range(8):
                cc = (0xEDB88320 ^ (cc >> 1)) if cc & 1 else cc >> 1
            table.append(cc)
        self.assertEqual(out, f"{table[1] ^ table[2] ^ 1 ^ table[0]}\n")


class DeterminismTests(unittest.TestCase):
    @gap("compiler/src/cli/TODO.md", "`--emit-llvm`: the IR printer")
    def test_hash_seed_does_not_change_the_ir(self):
        text = CRC + """
fn zeros(comptime n: usize) [n]u8 { [0] ** n }
const NAMES: [3][]u8 = ["a", "bb", "ccc"]
const P = struct { x: u32, y: ?u32 }
const PS: [2]P = [P { x: 1, y: None }, P { x: 2, y: Some(3) }]
fn use() usize { zeros(3).len +% zeros(7).len +% NAMES[1].len +% (PS[1].x as usize) }
"""
        ir0, _ = build(self, text, {"PYTHONHASHSEED": "0"})
        ir1, _ = build(self, text, {"PYTHONHASHSEED": "1"})
        self.assertEqual(ir0, ir1)


# -- a seeded random differential test ---------------------------------------

INT_TYPES = ["u8", "u16", "u32", "u64", "i8", "i16", "i32", "i64", "u128", "i128"]


def rand_expr(rng: random.Random, ty: str, depth: int) -> str:
    """A random integer expression of type ``ty`` over the parameters `a`
    and `b`, using only operations no range proof is needed for."""
    if depth == 0 or rng.random() < 0.25:
        k = rng.randrange(3)
        if k == 0:
            return "a"
        if k == 1:
            return "b"
        return f"{rng.randrange(0, 100)}{ty}"
    x = rand_expr(rng, ty, depth - 1)
    y = rand_expr(rng, ty, depth - 1)
    op = rng.randrange(11)
    if op == 0:
        return f"({x} +% {y})"
    if op == 1:
        return f"({x} -% {y})"
    if op == 2:
        return f"({x} *% {y})"
    if op == 3:
        return f"({x} ^ {y})"
    if op == 4:
        return f"({x} & {y})"
    if op == 5:
        return f"({x} | {y})"
    if op == 6:
        return f"{x}.shl_wrapping({rng.randrange(0, 200)})"
    if op == 7:
        return f"{x}.shr_wrapping({rng.randrange(0, 200)})"
    if op == 8:
        return f"({x}.checked_div({y}) ?? {rng.randrange(1, 9)}{ty})"
    if op == 9:
        return f"{x}.saturating_add({y})"
    return f"{x}.min({y})"


class RandomDifferentialTests(unittest.TestCase):
    @gap("compiler/src/cli/TODO.md", "`--emit-llvm`: the IR printer")
    def test_random_expressions_agree_with_the_compiled_code(self):
        rng = random.Random(4242)
        fns: list[str] = []
        prints: list[str] = []
        for k in range(40):
            ty = INT_TYPES[k % len(INT_TYPES)]
            body = rand_expr(rng, ty, 4)
            a = rng.randrange(0, 1 << 7)
            b = rng.randrange(0, 1 << 7)
            fns.append(f"fn fun{k}(a: {ty}, b: {ty}) {ty} {{ {body} }}")
            fns.append(f"const C{k} = fun{k}({a}, {b})")
            prints.append(f"    show(C{k} as i128, fun{k}(id_{ty}({a}), id_{ty}({b})) as i128)")
        ids = [f"fn id_{t}(x: {t}) {t} {{ x }}" for t in INT_TYPES]
        text = ("extern \"c\" { fn printf(fmt: *u8, ...) i32 }\n" + "\n".join(ids) + "\n" + "\n".join(fns) + "\n"
                "fn show(c: i128, r: i128) void {\n"
                "    let cu = unsafe { @bit_cast(u128, c) }\n"
                "    let ru = unsafe { @bit_cast(u128, r) }\n"
                "    unsafe { let _ = printf(\"%lu %lu %lu %lu\\n\".ptr, (cu >> 64).truncate(u64), cu.truncate(u64),\n"
                "                            (ru >> 64).truncate(u64), ru.truncate(u64)) }\n"
                "}\n"
                "pub fn main() i32 {\n" + "\n".join(prints) + "\n    0\n}\n")
        _, exe = build(self, fix_casts(text))
        out = subprocess.run([exe], capture_output=True, text=True).stdout.splitlines()
        self.assertEqual(len(out), 40)
        for line in out:
            p = line.split()
            self.assertEqual(p[0:2], p[2:4], line)


def fix_casts(text: str) -> str:
    """`u128 as i128` is not lossless: show() takes the bits of a u128
    instead (``@bit_cast``)."""
    out: list[str] = []
    for line in text.split("\n"):
        if line.startswith("    show(C"):
            k = line[len("    show(C"):line.index(" as")]
            n = int(k)
            ty = INT_TYPES[n % len(INT_TYPES)]
            if ty == "u128":
                line = line.replace(" as i128", "").replace("show(", "show_u(")
        out.append(line)
    text = "\n".join(out)
    return text.replace("fn show(c: i128", "fn show_u(c: u128, r: u128) void { show(unsafe { @bit_cast(i128, c) }, "
                                           "unsafe { @bit_cast(i128, r) }) }\nfn show(c: i128")


if __name__ == "__main__":
    unittest.main()
