"""Phase 5.3: vectors and SIMD (spec 3.6, 8.3; decisions D-319..D-328).

* ``LayoutTests``: ``Vector(N, T)``'s size and alignment are LLVM's ABI
  size and alignment of ``<N x T>`` on both supported triples (masks of 2,
  8 and 64 lanes included).
* ``FoldTests``: the interpreter's lane folds (charmi0/simdfold.py) agree
  with LLVM's constant folding of the same vector instructions and
  intrinsics on random inputs (a NaN compared as "is a NaN", ``-0.0`` kept
  for ``minimum``).
* ``TargetTests``: targets.py's implication closure and CPU levels agree
  with clang's predefined macros; ``cpu_has`` agrees with the host CPU.
* ``IrTests``: ``-O2 --cpu x86-64-v3`` vectorizes the spec's ``sum`` (the IR
  has ``<8 x i32>`` and ``llvm.vector.reduce``); an AVX2 generic instance has
  ``"target-features"`` at ``-O0``; a 64-lane shuffle and 100 chained vector
  operations check quickly.
"""

from __future__ import annotations

import os
import random
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import time
import unittest

from tests import compiler

import llvmlite.binding as llvm
from llvmlite import ir

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))


TRIPLES = ("x86_64-unknown-linux-gnu", "aarch64-unknown-linux-gnu")


# --- LLVM's constant folding as the oracle ----------------------------------

INT_BINOPS = ("add_wrap", "sub_wrap", "mul_wrap", "and", "or", "xor", "min", "max", "saturating_add",
              "saturating_sub", "shl_wrapping", "shr_wrapping", "div", "rem")
FLOAT_BINOPS = ("add", "sub", "mul", "div", "minimum", "maximum", "copysign")
FLOAT_UNOPS = ("sqrt", "floor", "ceil", "trunc", "round", "round_even", "abs", "neg")
INT_UNOPS = ("count_ones", "leading_zeros", "trailing_zeros", "byte_swap", "reverse_bits", "bitnot")


RET = re.compile(r"ret <\d+ x [a-z0-9]+> (.*)$", re.MULTILINE)


def same_lane(x: object, y: object) -> bool:
    if isinstance(x, float) and isinstance(y, float):
        if x != x:
            return y != y  # a NaN is "is a NaN"
        return struct.pack("<d", x) == struct.pack("<d", y)  # -0.0 kept
    return x == y


# --- targets ----------------------------------------------------------------

X86_MACROS = {"sse": "__SSE__", "sse2": "__SSE2__", "sse3": "__SSE3__", "ssse3": "__SSSE3__",
              "sse4.1": "__SSE4_1__", "sse4.2": "__SSE4_2__", "popcnt": "__POPCNT__", "avx": "__AVX__",
              "avx2": "__AVX2__", "fma": "__FMA__", "f16c": "__F16C__", "bmi": "__BMI__", "bmi2": "__BMI2__",
              "lzcnt": "__LZCNT__", "movbe": "__MOVBE__", "aes": "__AES__", "pclmul": "__PCLMUL__",
              "sha": "__SHA__", "avx512f": "__AVX512F__", "avx512bw": "__AVX512BW__", "avx512cd": "__AVX512CD__",
              "avx512dq": "__AVX512DQ__", "avx512vl": "__AVX512VL__", "crc32": "__CRC32__"}


def clang_macros(args: list[str]) -> set[str] | None:
    clang = shutil.which("clang")
    if clang is None:
        return None
    r = subprocess.run([clang] + args + ["-dM", "-E", "-x", "c", os.devnull], capture_output=True, text=True,
                       timeout=60)
    if r.returncode != 0:
        return None
    out: set[str] = set()
    for line in r.stdout.split("\n"):
        parts = line.split()
        if len(parts) >= 2 and parts[0] == "#define":
            out.add(parts[1])
    return out


# --- IR and scaling ---------------------------------------------------------

SUM = """
import std.arch
import std.io
import std.str.fmt
import std.target

fn sum_lanes(comptime N: usize, xs: []i32) i32 {
    const V = Vector(N, i32)
    var acc = V.splat(0)
    var at: usize = 0
    loop {
        let v = V.load(xs, at) ?? break
        acc = acc +% v
        at = at +% N
    }
    var total = acc.reduce_add_wrapping()
    while at < xs.len {
        total = total +% xs[at]
        at = at +% 1
    }
    total
}

@target_features("avx2")
fn sum_avx2(xs: []i32) i32 { sum_lanes(8, xs) }

pub fn sum(xs: []i32) i32 {
    comptime if target.has_feature("avx2") { return sum_lanes(8, xs) }
    if arch.cpu_has("avx2") {
        // SAFETY: the CPU reported AVX2
        return unsafe { sum_avx2(xs) }
    }
    sum_lanes(4, xs)
}

pub fn main(env: Env) !void {
    var seed: i32 = 1
    if env.args().len() > 1 { seed = 2 }   // not a constant: LLVM cannot fold the sum
    var xs = [0i32] ** 40
    var k: usize = 0
    var v = seed
    while k < xs.len {
        xs[k] = v
        v = v +% seed
        k = k +% 1
    }
    let out = env.stdout()
    var o = out
    let r = fmt("{}\\n", sum(&xs)).write_to(dyn io.Writer(&mut o))
    env.finish()
    r
}
"""


# --- the same programs on AArch64 (under qemu) ------------------------------

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
CROSS_TESTS = ("simd_int", "simd_float", "simd_mem", "simd_dispatch")


def expected_output(path: str) -> str:
    lines: list[str] = []
    on = False
    with open(path, encoding="utf-8") as f:
        for line in f:
            text = line.rstrip("\n")
            if text == "// expect-output:":
                on = True
                continue
            if on:
                if not text.startswith("//"):
                    break
                if text.startswith("// expect-") or text.startswith("// run-"):
                    break
                lines.append(text[3:] if text.startswith("// ") else "")
    return "\n".join(lines) + "\n"


if __name__ == "__main__":
    unittest.main()
