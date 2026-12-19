"""Std.math against Python's exact integers and floats
.

* The integer helpers (powers, roots, logs, gcd / lcm, abs, the division
  flavours, midpoint, powers of two, rotations, bit counts, byte swaps and
  reversals) for u8, i8, u32, i32, u64, i64, u128 and i128 over seeded
  operands (edge values and random ones) against Python integers and
  ``math.isqrt``: one compiled program prints every result, the expected
  lines come from Python.
* The IEEE-exact float operations (sqrt, floor, ceil, trunc, round,
  round_even, abs, copysign, minimum, maximum, fma and their f32 twins)
  over seeded bit patterns, specials included: the run-time result, the
  comptime result (a ``const`` table built by a comptime loop) and Python's
  result agree bit for bit (NaNs compare as "a NaN").
"""

from __future__ import annotations

import math
import os
import random
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest

from tests.unit.gaps import gap
from tests import compiler
from fractions import Fraction

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
TYPES = [("u8", 8, False), ("i8", 8, True), ("u32", 32, False), ("i32", 32, True), ("u64", 64, False),
         ("i64", 64, True), ("u128", 128, False), ("i128", 128, True)]


def wrap(v: int, bits: int, signed: bool) -> int:
    v &= (1 << bits) - 1
    if signed and v >= 1 << (bits - 1):
        v -= 1 << bits
    return v


def fits(v: int, bits: int, signed: bool) -> bool:
    if signed:
        return -(1 << (bits - 1)) <= v < 1 << (bits - 1)
    return 0 <= v < 1 << bits


def enc(v: object, bits: int, signed: bool) -> str:
    """The program's text for a result: N, or 32 hex digits of the value mod 2^128."""
    if v is None:
        return "N"
    assert isinstance(v, int)
    return "%032x" % (v & ((1 << 128) - 1))


def operands(rng: random.Random, bits: int, signed: bool) -> list[int]:
    lo = -(1 << (bits - 1)) if signed else 0
    hi = (1 << (bits - 1)) - 1 if signed else (1 << bits) - 1
    pool = {0, 1, 2, 3, 7, 10, 255 if bits > 8 else 100, lo, hi, lo + 1, hi - 1, 1 << (bits // 2),
            (1 << (bits // 2)) - 1, (1 << (bits - 2)), (1 << (bits - 2)) + 1}
    if signed:
        pool |= {-1, -2, -3, -7, -10}
    pool = {p for p in pool if fits(p, bits, signed)}
    out = sorted(pool)
    for _ in range(14):
        out.append(rng.randint(lo, hi))
    for _ in range(6):
        out.append(rng.randint(lo, hi) >> rng.randint(0, bits - 1))
    return out


def pows(b: int, e: int, bits: int, signed: bool) -> tuple[object, int, int]:
    exact = b ** e
    checked = exact if fits(exact, bits, signed) else None
    lo = -(1 << (bits - 1)) if signed else 0
    hi = (1 << (bits - 1)) - 1 if signed else (1 << bits) - 1
    sat = min(max(exact, lo), hi)
    return checked, sat, wrap(exact, bits, signed)


def ref_lines(rng_seed: int) -> list[str]:
    out: list[str] = []
    for name, bits, signed in TYPES:
        rng = random.Random(rng_seed + bits + int(signed))
        ops = operands(rng, bits, signed)
        n = len(ops)
        mask = (1 << bits) - 1
        lo = -(1 << (bits - 1)) if signed else 0
        res: dict[str, list[str]] = {}

        def add(key: str, v: object) -> None:
            res.setdefault(key, []).append(enc(v, bits, signed))

        for a in ops:
            u = a & mask
            exps = [0, 1, 2, 3, 7, bits - 1, bits, 100]
            for e in exps:
                c, s, w = pows(a, e, bits, signed)
                add("checked_pow", c)
                add("saturating_pow", s)
                add("wrapping_pow", w)
            add("abs", None if (signed and a == lo) else abs(a))
            add("unsigned_abs", abs(a))
            add("checked_neg", -a if fits(-a, bits, signed) else None)
            add("ilog2", (a.bit_length() - 1) if a > 0 else None)
            add("ilog10", (len(str(a)) - 1) if a > 0 else None)
            add("is_power_of_two", 1 if (a > 0 and a & (a - 1) == 0) else 0)
            if a <= 1:
                npt: object = 1
            else:
                p = 1 << (a - 1).bit_length()
                npt = p if fits(p, bits, signed) else None
            add("next_power_of_two", npt)
            add("count_ones", bin(u).count("1"))
            add("leading_zeros", bits - u.bit_length())
            add("trailing_zeros", bits if u == 0 else (u & -u).bit_length() - 1)
            bs = int.from_bytes(u.to_bytes(bits // 8, "little"), "big")
            add("byte_swap", wrap(bs, bits, signed))
            rb = int(format(u, "0%db" % bits)[::-1], 2)
            add("reverse_bits", wrap(rb, bits, signed))
            for k in (0, 1, 5, bits - 1, bits, bits + 3):
                r = k % bits
                add("rotl", wrap(((u << r) | (u >> (bits - r))) & mask if r else u, bits, signed))
                add("rotr", wrap(((u >> r) | (u << (bits - r))) & mask if r else u, bits, signed))
                add("checked_shl", wrap(u << k, bits, signed) if k < bits else None)
                add("checked_shr", (a >> k) if k < bits else None)
            if not signed:
                add("isqrt", math.isqrt(a))
        for i in range(n):
            a = ops[i]
            for b in (ops[i], ops[(i * 7 + 3) % n], ops[(i * 5 + 1) % n]):
                add("abs_diff", abs(a - b))
                add("midpoint", (a + b) // 2)
                bad = b == 0 or (signed and a == lo and b == -1)
                if bad:
                    for k in ("div_floor", "div_ceil", "div_euclid", "rem_euclid"):
                        add(k, None)
                else:
                    q = abs(a) // abs(b)
                    if (a < 0) != (b < 0):
                        q = -q
                    r = a - q * b
                    add("div_floor", a // b)
                    ceil_q = -((-a) // b)
                    add("div_ceil", ceil_q)
                    # Euclidean: remainder in [0, |b|)
                    er = a % abs(b)
                    add("div_euclid", (a - er) // b)
                    add("rem_euclid", er)
                if not signed:
                    add("gcd", math.gcd(a, b))
                    if a == 0 or b == 0:
                        add("lcm", 0)
                    else:
                        l = a * b // math.gcd(a, b)
                        add("lcm", l if fits(l, bits, signed) else None)
        for key in KEYS:
            if key in res:
                out.append("%s %s %s" % (name, key, " ".join(res[key])))
    return out


KEYS = ["checked_pow", "saturating_pow", "wrapping_pow", "abs", "unsigned_abs", "checked_neg", "ilog2", "ilog10",
        "is_power_of_two", "next_power_of_two", "count_ones", "leading_zeros", "trailing_zeros", "byte_swap",
        "reverse_bits", "rotl", "rotr", "checked_shl", "checked_shr", "isqrt", "abs_diff", "midpoint", "div_floor",
        "div_ceil", "div_euclid", "rem_euclid", "gcd", "lcm"]


def program(rng_seed: int) -> str:
    src = ["import std.math", "extern \"c\" { fn printf(fmt: *u8, ...) i32 }", "",
           "fn put(comptime T: type, x: T) void {",
           "    let w = x.truncate(u128)",
           "    unsafe { printf(\" %016llx%016llx\".ptr, (w >> 64).truncate(u64), w.truncate(u64)) }",
           "}",
           "fn put_opt(comptime T: type, x: ?T) void {",
           "    match x {",
           "        Some(v) => put(T, v),",
           "        None => unsafe { printf(\" N\".ptr) },",
           "    }",
           "}",
           "fn head(a: []u8, b: []u8) void { unsafe { printf(\"%s %s\".ptr, a.ptr, b.ptr) } }",
           "fn nl() void { unsafe { printf(\"\\n\".ptr) } }", ""]
    for name, bits, signed in TYPES:
        rng = random.Random(rng_seed + bits + int(signed))
        ops = operands(rng, bits, signed)
        n = len(ops)
        src.append("const OPS_%s: [%d]%s = [%s]" % (name, n, name, ", ".join(
            ("(%d)" % v if v < 0 else str(v)) if v != -(1 << (bits - 1)) else "%s.MIN" % name for v in ops)))
        src.append("const B1_%s: [%d]%s = [%s]" % (name, n, name, ", ".join(
            ("%s.MIN" % name if ops[(i * 7 + 3) % n] == -(1 << (bits - 1)) and signed else str(ops[(i * 7 + 3) % n]))
            for i in range(n))))
        src.append("const B2_%s: [%d]%s = [%s]" % (name, n, name, ", ".join(
            ("%s.MIN" % name if ops[(i * 5 + 1) % n] == -(1 << (bits - 1)) and signed else str(ops[(i * 5 + 1) % n]))
            for i in range(n))))
        body: list[str] = []

        def line(key: str, loops: str) -> None:
            body.append("    head(\"%s\", \"%s\")" % (name, key))
            body.append(loops)
            body.append("    nl()")

        T = name
        line("checked_pow", "    for a in OPS_%s { for e in EXPS_%s { put_opt(%s, math.checked_pow(%s, a, e)) } }" % (T, T, T, T))
        line("saturating_pow", "    for a in OPS_%s { for e in EXPS_%s { put(%s, math.saturating_pow(%s, a, e)) } }" % (T, T, T, T))
        line("wrapping_pow", "    for a in OPS_%s { for e in EXPS_%s { put(%s, math.wrapping_pow(%s, a, e)) } }" % (T, T, T, T))
        if signed:
            line("abs", "    for a in OPS_%s { put_opt(%s, math.abs(%s, a)) }" % (T, T, T))
        else:
            line("abs", "    for a in OPS_%s { put(%s, a) }" % (T, T))
        U = "u%d" % bits
        line("unsigned_abs", "    for a in OPS_%s { put(%s, math.unsigned_abs(%s, a)) }" % (T, U, T))
        line("checked_neg", "    for a in OPS_%s { put_opt(%s, math.checked_neg(%s, a)) }" % (T, T, T))
        line("ilog2", "    for a in OPS_%s { match math.ilog2(%s, a) { Some(v) => put(u32, v), None => unsafe { printf(\" N\".ptr) } } }" % (T, T))
        line("ilog10", "    for a in OPS_%s { match math.ilog10(%s, a) { Some(v) => put(u32, v), None => unsafe { printf(\" N\".ptr) } } }" % (T, T))
        line("is_power_of_two", "    for a in OPS_%s { put(u32, if math.is_power_of_two(%s, a) { 1 } else { 0 }) }" % (T, T))
        line("next_power_of_two", "    for a in OPS_%s { put_opt(%s, math.next_power_of_two(%s, a)) }" % (T, T, T))
        line("count_ones", "    for a in OPS_%s { put(u32, math.count_ones(%s, a)) }" % (T, T))
        line("leading_zeros", "    for a in OPS_%s { put(u32, math.leading_zeros(%s, a)) }" % (T, T))
        line("trailing_zeros", "    for a in OPS_%s { put(u32, math.trailing_zeros(%s, a)) }" % (T, T))
        line("byte_swap", "    for a in OPS_%s { put(%s, math.byte_swap(%s, a)) }" % (T, T, T))
        line("reverse_bits", "    for a in OPS_%s { put(%s, math.reverse_bits(%s, a)) }" % (T, T, T))
        ks = "[%s]" % ", ".join(str(k) for k in (0, 1, 5, bits - 1, bits, bits + 3))
        # interleave per operand: for each a, each k
        body.append("    head(\"%s\", \"rotl\")" % name)
        body.append("    for a in OPS_%s { for k in SHIFTS_%s { put(%s, math.rotl(%s, a, k)) } }" % (T, T, T, T))
        body.append("    nl()")
        body.append("    head(\"%s\", \"rotr\")" % name)
        body.append("    for a in OPS_%s { for k in SHIFTS_%s { put(%s, math.rotr(%s, a, k)) } }" % (T, T, T, T))
        body.append("    nl()")
        body.append("    head(\"%s\", \"checked_shl\")" % name)
        body.append("    for a in OPS_%s { for k in SHIFTS_%s { put_opt(%s, math.checked_shl(%s, a, k)) } }" % (T, T, T, T))
        body.append("    nl()")
        body.append("    head(\"%s\", \"checked_shr\")" % name)
        body.append("    for a in OPS_%s { for k in SHIFTS_%s { put_opt(%s, math.checked_shr(%s, a, k)) } }" % (T, T, T, T))
        body.append("    nl()")
        if not signed:
            line("isqrt", "    for a in OPS_%s { put(%s, math.isqrt(%s, a) as %s) }" % (T, T, T, T))
        body.append("    head(\"%s\", \"abs_diff\")" % name)
        body.append("    for i in 0usize..%d { for b in [OPS_%s[i], B1_%s[i], B2_%s[i]] { put(%s, math.abs_diff(%s, OPS_%s[i], b)) } }" % (n, T, T, T, U, T, T))
        body.append("    nl()")
        body.append("    head(\"%s\", \"midpoint\")" % name)
        body.append("    for i in 0usize..%d { for b in [OPS_%s[i], B1_%s[i], B2_%s[i]] { put(%s, math.midpoint(%s, OPS_%s[i], b)) } }" % (n, T, T, T, T, T, T))
        body.append("    nl()")
        for fn in ("div_floor", "div_ceil", "div_euclid", "rem_euclid"):
            body.append("    head(\"%s\", \"%s\")" % (name, fn))
            body.append("    for i in 0usize..%d { for b in [OPS_%s[i], B1_%s[i], B2_%s[i]] { put_opt(%s, math.%s(%s, OPS_%s[i], b)) } }" % (n, T, T, T, T, fn, T, T))
            body.append("    nl()")
        if not signed:
            body.append("    head(\"%s\", \"gcd\")" % name)
            body.append("    for i in 0usize..%d { for b in [OPS_%s[i], B1_%s[i], B2_%s[i]] { put(%s, math.gcd(%s, OPS_%s[i], b)) } }" % (n, T, T, T, T, T, T))
            body.append("    nl()")
            body.append("    head(\"%s\", \"lcm\")" % name)
            body.append("    for i in 0usize..%d { for b in [OPS_%s[i], B1_%s[i], B2_%s[i]] { put_opt(%s, math.lcm(%s, OPS_%s[i], b)) } }" % (n, T, T, T, T, T, T))
            body.append("    nl()")
        src.append("const SHIFTS_%s: [6]u32 = %s" % (T, ks))
        src.append("const EXPS_%s: [8]u32 = [0, 1, 2, 3, 7, %d, %d, 100]" % (T, bits - 1, bits))
        src.append("fn run_%s() void {" % T)
        src.extend(body)
        src.append("}")
    src.append("pub fn main() i32 {")
    for name, bits, signed in TYPES:
        src.append("    run_%s()" % name)
    src.append("    0")
    src.append("}")
    return "\n".join(src) + "\n"


def f32_of_fraction(fr: Fraction) -> float:
    """Round an exact rational to the nearest f32 (ties to even), once."""
    if fr == 0:
        return 0.0
    neg = fr < 0
    a = -fr if neg else fr
    e = a.numerator.bit_length() - a.denominator.bit_length()
    while Fraction(2) ** e > a:
        e -= 1
    while Fraction(2) ** (e + 1) <= a:
        e += 1
    e = max(e, -126)
    q = a / Fraction(2) ** (e - 23)
    n = q.numerator // q.denominator
    rem = q - n
    if rem > Fraction(1, 2) or (rem == Fraction(1, 2) and n % 2 == 1):
        n += 1
    v = Fraction(n) * Fraction(2) ** (e - 23)
    if v >= Fraction(2) ** 128:
        return -math.inf if neg else math.inf
    f = float(v)
    return -f if neg else f


def to32(x: float) -> float:
    if math.isnan(x) or math.isinf(x):
        return x
    try:
        return struct.unpack("<f", struct.pack("<f", x))[0]
    except OverflowError:
        return math.copysign(math.inf, x)


def bits64(x: float) -> str:
    if math.isnan(x):
        return "nan"
    return "%016x" % struct.unpack("<Q", struct.pack("<d", x))[0]


def bits32(x: float) -> str:
    if math.isnan(x):
        return "nan"
    return "%08x" % struct.unpack("<I", struct.pack("<f", x))[0]


def ref_float(name: str, args: list[float], is32: bool) -> float:
    x = args[0]
    if name == "sqrt":
        return math.nan if (x < 0 and not math.isnan(x)) else (x if math.isnan(x) or math.isinf(x) or x == 0 else math.sqrt(x))
    if name == "floor":
        return x if math.isnan(x) or math.isinf(x) or x == 0 else math.copysign(float(math.floor(x)), x) if math.floor(x) == 0 else float(math.floor(x))
    if name == "ceil":
        return x if math.isnan(x) or math.isinf(x) or x == 0 else math.copysign(float(math.ceil(x)), x) if math.ceil(x) == 0 else float(math.ceil(x))
    if name == "trunc":
        return x if math.isnan(x) or math.isinf(x) or x == 0 else math.copysign(float(math.trunc(x)), x)
    if name == "round":
        if math.isnan(x) or math.isinf(x) or x == 0:
            return x
        a = abs(x)
        fl = math.floor(a)
        r = fl + 1 if Fraction(a) - fl >= Fraction(1, 2) else fl
        return math.copysign(float(r), x)
    if name == "round_even":
        if math.isnan(x) or math.isinf(x) or x == 0:
            return x
        return math.copysign(float(round(abs(Fraction(x)))), x)
    if name == "abs":
        return abs(x)
    y = args[1] if len(args) > 1 else 0.0
    if name == "copysign":
        return math.copysign(x, y)
    if name == "minimum" or name == "maximum":
        if math.isnan(x) or math.isnan(y):
            return math.nan
        if x == 0 and y == 0:
            neg = math.copysign(1, x) < 0 or math.copysign(1, y) < 0
            pos = math.copysign(1, x) > 0 or math.copysign(1, y) > 0
            if name == "minimum":
                return -0.0 if neg else 0.0
            return 0.0 if pos else -0.0
        return min(x, y) if name == "minimum" else max(x, y)
    if name == "fma":
        z = args[2]
        if any(math.isnan(v) for v in args):
            return math.nan
        if any(math.isinf(v) for v in args):
            return x * y + z
        exact = Fraction(x) * Fraction(y) + Fraction(z)
        if exact == 0:
            if x * y == 0 and z == 0:
                return -0.0 if (math.copysign(1, x) * math.copysign(1, y) < 0 and math.copysign(1, z) < 0) else 0.0
            return 0.0
        if is32:
            return f32_of_fraction(exact)
        try:
            return float(exact)
        except OverflowError:
            return math.inf if exact > 0 else -math.inf
    raise ValueError(name)


FLOAT_OPS = [("sqrt", 1), ("floor", 1), ("ceil", 1), ("trunc", 1), ("round", 1), ("round_even", 1), ("abs", 1),
             ("copysign", 2), ("minimum", 2), ("maximum", 2), ("fma", 3)]


def float_inputs(rng: random.Random, is32: bool, n: int) -> list[float]:
    specials = [0.0, -0.0, 1.0, -1.0, 0.5, -0.5, 1.5, 2.5, -2.5, 3.5, 0.49999999999999994, 4503599627370497.0,
                math.inf, -math.inf, math.nan, 1e-310, -1e-310, 5e-324, 1.7976931348623157e308, 2.0, 1e22, 0.1,
                16777217.0, 8388609.5, 1e-40]
    out: list[float] = []
    for v in specials:
        out.append(to32(v) if is32 else v)
    while len(out) < n:
        if is32:
            b = rng.getrandbits(32)
            x = struct.unpack("<f", struct.pack("<I", b))[0]
        else:
            b = rng.getrandbits(64)
            x = struct.unpack("<d", struct.pack("<Q", b))[0]
        if rng.random() < 0.5 and not math.isnan(x) and not math.isinf(x):
            x = math.copysign(math.fmod(abs(x), 1000.0), x)  # moderate magnitudes: rounding cases
            if is32:
                x = to32(x)
        out.append(x)
    return out


NF = 120


def float_program(seed: int) -> tuple[str, list[str]]:
    rng = random.Random(seed)
    src = ["import std.math.float", "extern \"c\" { fn printf(fmt: *u8, ...) i32 }", ""]
    expected: list[str] = []
    for width in (64, 32):
        is32 = width == 32
        ty = "f32" if is32 else "f64"
        ut = "u32" if is32 else "u64"
        suf = "_f32" if is32 else ""
        xs = float_inputs(rng, is32, NF)
        ys = [xs[(i * 7 + 3) % NF] for i in range(NF)]
        zs = [xs[(i * 5 + 1) % NF] for i in range(NF)]

        def lit(v: float) -> str:
            if math.isnan(v):
                return "%s.NAN" % ty
            if math.isinf(v):
                return ("%s.INF" % ty) if v > 0 else ("(-%s.INF)" % ty)
            bits = bits32(v) if is32 else bits64(v)
            return "(0x%s%s).bit_cast(%s)" % (bits, ut, ty)

        src.append("const X%d: [%d]%s = [%s]" % (width, NF, ty, ", ".join(lit(v) for v in xs)))
        src.append("const Y%d: [%d]%s = [%s]" % (width, NF, ty, ", ".join(lit(v) for v in ys)))
        src.append("const Z%d: [%d]%s = [%s]" % (width, NF, ty, ", ".join(lit(v) for v in zs)))
        for name, arity in FLOAT_OPS:
            call = "float.%s%s(%s)" % (name, suf, ", ".join(["X%d[i]" % width, "Y%d[i]" % width, "Z%d[i]" % width][:arity]))
            src.append("fn ct_%s_%d() [%d]%s {" % (name, width, NF, ut))
            src.append("    var out: [%d]%s = [0%s] ** %d" % (NF, ut, ut, NF))
            src.append("    for i in 0usize..%d { out[i] = (%s).bit_cast(%s) }" % (NF, call, ut))
            src.append("    out")
            src.append("}")
            src.append("const CT_%s_%d: [%d]%s = ct_%s_%d()" % (name.upper(), width, NF, ut, name, width))
        src.append("fn run_%d() void {" % width)
        for name, arity in FLOAT_OPS:
            call = "float.%s%s(%s)" % (name, suf, ", ".join(["X%d[i]" % width, "Y%d[i]" % width, "Z%d[i]" % width][:arity]))
            src.append("    unsafe { printf(\"%s %d\".ptr) }" % (name, width))
            src.append("    for i in 0usize..%d {" % NF)
            src.append("        let r = (%s).bit_cast(%s)" % (call, ut))
            src.append("        let c = CT_%s_%d[i]" % (name.upper(), width))
            fmt = "%08x" if is32 else "%016llx"
            src.append("        unsafe { printf(\" %s %s\".ptr, r, c) }" % (fmt, fmt))
            src.append("    }")
            src.append("    unsafe { printf(\"\\n\".ptr) }")
            row = [name + " " + str(width)]
            for i in range(NF):
                args = [xs[i], ys[i], zs[i]][:arity]
                v = ref_float(name, args, is32)
                if is32:
                    v = to32(v)
                b = bits32(v) if is32 else bits64(v)
                row.append(b)
            expected.append(row)
        src.append("}")
    src.append("pub fn main() i32 {")
    src.append("    run_64()")
    src.append("    run_32()")
    src.append("    0")
    src.append("}")
    return "\n".join(src) + "\n", expected


def build_and_run(tc: unittest.TestCase, text: str, opt: str) -> str:
    tmp = tempfile.mkdtemp(prefix="charmi-math-")
    try:
        src = os.path.join(tmp, "t.charmi")
        with open(src, "w") as fh:
            fh.write(text)
        exe = os.path.join(tmp, "prog")
        r = subprocess.run([*compiler.command(), "build", src, opt, "-o", exe], cwd=ROOT,
                           capture_output=True, text=True, timeout=900)
        tc.assertEqual(r.returncode, 0, r.stdout[-3000:] + r.stderr[-3000:])
        p = subprocess.run([exe], capture_output=True, text=True, timeout=300)
        tc.assertEqual(p.returncode, 0, p.stdout[-2000:] + p.stderr[-2000:])
        return p.stdout
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


class StdMathIntegers(unittest.TestCase):
    @gap("compiler/src/sema/consteval/TODO.md", "compile-time memory and values: C0003, T0011 where the program is valid")
    def test_integer_helpers_against_python(self) -> None:
        seed = 20261101
        want = ref_lines(seed)
        got = build_and_run(self, program(seed), "-O2").split("\n")
        # each output line is "<type> <fn>" followed by 32-hex-digit values or N
        norm = []
        for line in got:
            if line == "":
                continue
            parts = line.split(" ")
            norm.append(" ".join(parts[:2] + [p[-32:] if p != "N" else p for p in parts[2:]]))
        self.assertEqual(len(norm), len(want), "line counts differ")
        for g, w in zip(norm, want):
            gp = g.split(" ")
            wp = w.split(" ")
            self.assertEqual(gp[:2], wp[:2])
            self.assertEqual(len(gp), len(wp), gp[:2])
            for k, (a, b) in enumerate(zip(gp, wp)):
                self.assertEqual(a, b, "%s %s value %d" % (wp[0], wp[1], k - 2))


class StdMathFloats(unittest.TestCase):
    def test_exact_operations_bit_for_bit(self) -> None:
        text, expected = float_program(7)
        got = build_and_run(self, text, "-O2").split("\n")
        got = [g for g in got if g != ""]
        self.assertEqual(len(got), len(expected))
        for g, row in zip(got, expected):
            parts = g.split(" ")
            self.assertEqual(parts[0] + " " + parts[1], row[0])
            vals = parts[2:]
            self.assertEqual(len(vals), 2 * (len(row) - 1))
            for i in range(len(row) - 1):
                run, ct = vals[2 * i], vals[2 * i + 1]
                want = row[i + 1]
                width = int(row[0].split(" ")[1])
                digits = 8 if width == 32 else 16

                def canon(h: str) -> str:
                    v = int(h, 16)
                    exp_mask = 0x7F800000 if width == 32 else 0x7FF0000000000000
                    frac_mask = 0x007FFFFF if width == 32 else 0x000FFFFFFFFFFFFF
                    if (v & exp_mask) == exp_mask and (v & frac_mask) != 0:
                        return "nan"
                    return h.zfill(digits)

                tag = "%s[%d] x=input %d" % (row[0], i, i)
                self.assertEqual(canon(run), want, "run time " + tag)
                self.assertEqual(canon(ct), want, "comptime " + tag)


if __name__ == "__main__":
    unittest.main()
