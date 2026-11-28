#!/usr/bin/env python3
"""Writes tests/run/std_math_musl/src/table.charmi: for each transcendental of std.math.float, about 50 hard inputs (f64)
or 20 (f32) and the bits musl 1.2.5 returns, taken by running the vendored C (third_party/deps.toml `[musl]`, the
host archive of tools/cdep_build.py) in a small C program.

    uv run python tools/gen_musl_math_table.py [OUT.charmi]

The inputs are fixed lists plus a seeded generator, so a rerun gives the same file.  A row whose result is NaN is
left out: the sign bit of a NaN made by `0/0` is the CPU's (x86-64 sets it, aarch64 does not), and the language only
promises a NaN (the test checks `is_nan` for those inputs separately).
"""

from __future__ import annotations

import os
import random
import struct
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)

import cdep_build  # noqa: E402

DEFAULT_OUT = os.path.join(ROOT, "tests", "run", "std_math_musl", "src", "table.charmi")
UNARY = "exp exp2 expm1 ln ln1p log2 log10 cbrt sin cos tan asin acos atan sinh cosh tanh".split()
BINARY = "pow hypot atan2".split()
C_NAME = {"ln": "log", "ln1p": "log1p"}  # Charmi name -> musl name
F64_ROWS = 50
F32_ROWS = 20
SEED = 0x6d75736c

TUFF_ANGLE = 0x4016007021BE9CD8  # std.math.float.cos was 1 ulp off musl here (Tuff worldgen; musl and the libm crate give ...BA01)
SPECIALS = [0.0, -0.0, 1.0, -1.0, 0.5, -0.5, 2.0, 3.0, 0.1, 0.7, 10.0, 100.0, 1e-10, 1e-300, 5e-324, 1e300, 710.0,
            -745.0, 709.78, 1e22, 1.7976931348623157e308, 2.0 ** -28, 2.0 ** -27, 2.0 ** 52, 2.0 ** 1000]


def pi_multiples() -> list[float]:
    """Arguments near multiples of pi/4, where argument reduction is hardest."""
    out = []
    for k in (1, 2, 3, 4, 5, 6, 7, 8, 100, 1000, 100000):
        x = k * 0.7853981633974483
        out += [x, struct.unpack("<d", struct.pack("<Q", struct.unpack("<Q", struct.pack("<d", x))[0] + 1))[0]]
    return out


def bits64(x: float) -> int:
    return struct.unpack("<Q", struct.pack("<d", x))[0]


def bits32(x: float) -> int:
    return struct.unpack("<I", struct.pack("<f", x))[0]


def inputs(rng: random.Random, count: int, single: bool) -> list[int]:
    """Bit patterns (u64 for f64, u32 for f32): the Tuff angle, the specials, then seeded values over many binades."""
    pack = bits32 if single else bits64
    vals = [TUFF_ANGLE] if not single else []
    pool = SPECIALS + pi_multiples()
    for x in pool:
        if single and abs(x) not in (0.0,) and not (1e-30 < abs(x) < 1e30):
            continue
        vals.append(pack(x))
    while len(vals) < count:
        vals.append(pack(rng.choice((-1, 1)) * rng.uniform(0.0, 1.0) * 2.0 ** rng.randint(-20 if single else -40, 10)))
    return vals[:count]


def c_source(table: dict[str, tuple[bool, bool, list[tuple[int, ...]]]]) -> str:
    out = ["#include <stdio.h>", "#include <stdint.h>", "#include <string.h>",
           "static double d(uint64_t b) { double x; memcpy(&x, &b, 8); return x; }",
           "static float f(uint32_t b) { float x; memcpy(&x, &b, 4); return x; }",
           "static uint64_t u(double x) { uint64_t b; memcpy(&b, &x, 8); return b; }",
           "static uint32_t w(float x) { uint32_t b; memcpy(&b, &x, 4); return b; }"]
    for name, (single, binary, rows) in table.items():
        c = C_NAME.get(name.removesuffix("_f32"), name.removesuffix("_f32")) + ("f" if single else "")
        ty = "float" if single else "double"
        out.append(f"{ty} musl_{c}({', '.join([ty] * (2 if binary else 1))});")
    out.append("int main(void) {")
    for name, (single, binary, rows) in table.items():
        c = C_NAME.get(name.removesuffix("_f32"), name.removesuffix("_f32")) + ("f" if single else "")
        for row in rows:
            conv = "f" if single else "d"
            res = "w" if single else "u"
            fmt = "%08x" if single else "%016llx"
            args = ", ".join(f"{conv}({a:#x}ull)" for a in row)
            out.append(f'  {{ {"uint32_t" if single else "uint64_t"} r = {res}(musl_{c}({args})); '
                       f'printf("{name} {" ".join(f"{a:x}" for a in row)} %llx\\n", (unsigned long long)r); }}')
    out.append("  return 0; }")
    return "\n".join(out) + "\n"


def main() -> None:
    out_path = sys.argv[1] if len(sys.argv) > 1 else DEFAULT_OUT
    rng = random.Random(SEED)
    table: dict[str, tuple[bool, bool, list[tuple[int, ...]]]] = {}
    for single in (False, True):
        count = F32_ROWS if single else F64_ROWS
        for name in UNARY + BINARY:
            binary = name in BINARY
            xs = inputs(rng, count, single)
            rows = [(x, y) for x, y in zip(xs, inputs(rng, count, single))] if binary else [(x,) for x in xs]
            table[name + ("_f32" if single else "")] = (single, binary, rows)
    lib = os.path.join(cdep_build.host_lib_dir("musl"), "libmuslm.a")
    with tempfile.TemporaryDirectory(prefix="musl-table-") as tmp:
        src, exe = os.path.join(tmp, "t.c"), os.path.join(tmp, "t")
        with open(src, "w", encoding="utf-8") as f:
            f.write(c_source(table))
        subprocess.run(["clang", "-O0", "-ffp-contract=off", "-o", exe, src, lib, "-lm"], check=True)
        text = subprocess.run([exe], check=True, capture_output=True, text=True).stdout
    results: dict[str, list[list[int]]] = {name: [] for name in table}
    for line in text.splitlines():
        name, *words = line.split()
        single = table[name][0]
        values = [int(w, 16) for w in words]
        result = values[-1]
        nan = (result & 0x7f800000) == 0x7f800000 and result & 0x7fffff if single else \
              (result & 0x7ff0000000000000) == 0x7ff0000000000000 and result & 0xfffffffffffff
        if not nan:
            results[name].append(values)
    lines = ["// generated by tools/gen_musl_math_table.py from the vendored musl 1.2.5 C (the test is tests/run/std_math_musl/src/main.charmi)",
             "// each row: the argument bits, then the result bits, as musl returns them", ""]
    for name, rows in results.items():
        single = table[name][0]
        ty = "u32" if single else "u64"
        width = 8 if single else 16
        lines.append(f"pub const {name.upper()}: [_][{len(rows[0])}]{ty} = [")
        lines += ["    [" + ", ".join(f"0x{v:0{width}X}" for v in row) + "]," for row in rows]
        lines.append("]\n")
    with open(out_path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))
    sys.stdout.write(f"{out_path}: {sum(len(r) for r in results.values())} rows\n")


if __name__ == "__main__":
    main()
