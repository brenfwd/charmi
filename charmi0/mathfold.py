"""Exact evaluation of the math intrinsics of phase 5g (decisions D-270).

The integer bit operations ("math.count_ones", ...) and the IEEE-exact float
operations ("float.sqrt", ...) have the meaning of the LLVM intrinsic of the
same name.  Compiled code and the comptime interpreter must agree bit for
bit, so everything here is exact integer / ``fractions.Fraction`` arithmetic
or an IEEE-exact Python float operation (never a libm function).  Plain
functions over ints and floats; the interpreter (comptime.py) calls
``fold_int`` and ``fold_float``.
"""

from __future__ import annotations

import math
import struct
from fractions import Fraction


def mask(bits: int) -> int:
    return (1 << bits) - 1


def fold_int(name: str, x: int, bits: int, signed: bool) -> int:
    """``math.count_ones`` / ``leading_zeros`` / ``trailing_zeros`` (a
    ``u32`` result) and ``math.byte_swap`` / ``reverse_bits`` (the same
    integer type) of ``x``, a value of the integer type with ``bits`` bits;
    the bit pattern of a negative ``x`` is its two's complement."""
    u = x & mask(bits)
    if name == "math.count_ones":
        return bin(u).count("1")
    if name == "math.leading_zeros":
        return bits - u.bit_length()
    if name == "math.trailing_zeros":
        if u == 0:
            return bits
        return (u & -u).bit_length() - 1
    if name == "math.byte_swap":
        out = 0
        k = 0
        while k < bits // 8:
            out = (out << 8) | ((u >> (8 * k)) & 0xFF)
            k += 1
    elif name == "math.reverse_bits":
        out = 0
        k = 0
        while k < bits:
            out = (out << 1) | ((u >> k) & 1)
            k += 1
    else:
        raise ValueError(name)
    if signed and out >= 1 << (bits - 1):
        out -= 1 << bits
    return out


def round_f32(v: float) -> float:
    if math.isnan(v) or math.isinf(v):
        return v
    try:
        return struct.unpack("<f", struct.pack("<f", v))[0]
    except OverflowError:
        return math.copysign(math.inf, v)


def fraction_to_float(fr: Fraction, bits: int) -> float:
    """``fr`` rounded once to the nearest float of ``bits`` (32 or 64) bits,
    ties to even; infinity on overflow.  Never through a wider float."""
    if fr == 0:
        return 0.0
    neg = fr < 0
    a = -fr if neg else fr
    mbits = 24 if bits == 32 else 53
    emin = -126 if bits == 32 else -1022
    emax = 127 if bits == 32 else 1023
    # e: the exponent with 2^e <= a < 2^(e+1)
    e = a.numerator.bit_length() - a.denominator.bit_length()
    if Fraction(2) ** e > a:
        e -= 1
    elif Fraction(2) ** (e + 1) <= a:
        e += 1
    if e < emin:
        e = emin  # subnormal: the quantum stays 2^(emin - mbits + 1)
    quantum = Fraction(2) ** (e - mbits + 1)
    q = a / quantum
    n = q.numerator // q.denominator
    rem = q - n
    if rem > Fraction(1, 2) or (rem == Fraction(1, 2) and n % 2 == 1):
        n += 1
    if n >= (1 << mbits):
        # rounded up to the next binade
        n >>= 1
        e += 1
        quantum *= 2
        if e > emax:
            return -math.inf if neg else math.inf
        out = n * quantum
    else:
        out = n * quantum
    if e > emax:
        return -math.inf if neg else math.inf
    f = float(out)  # exact: out is representable
    return -f if neg else f


def float_round_half_away(x: float) -> float:
    if math.isnan(x) or math.isinf(x) or x == 0.0:
        return x
    a = abs(x)
    if a >= 4503599627370496.0:
        return x
    f = math.floor(a)
    if a - f >= 0.5:
        f += 1
    return math.copysign(float(f), x)


def float_round_even(x: float) -> float:
    if math.isnan(x) or math.isinf(x) or x == 0.0:
        return x
    return math.copysign(float(round(abs(x))), x)


def float_trunc(x: float) -> float:
    if math.isnan(x) or math.isinf(x) or x == 0.0:
        return x
    return math.copysign(float(math.trunc(x)), x)


def float_floor(x: float) -> float:
    if math.isnan(x) or math.isinf(x) or x == 0.0:
        return x
    r = float(math.floor(x))
    if r == 0.0:
        return math.copysign(0.0, x)
    return r


def float_ceil(x: float) -> float:
    if math.isnan(x) or math.isinf(x) or x == 0.0:
        return x
    r = float(math.ceil(x))
    if r == 0.0:
        return math.copysign(0.0, x)
    return r


def float_sqrt(x: float, bits: int) -> float:
    if math.isnan(x):
        return x
    if x < 0.0:
        return math.nan
    if x == 0.0 or math.isinf(x):
        return x
    # Exact: the integer square root with a sticky bit, rounded once.
    fr = Fraction(x)
    # sqrt(fr) = sqrt(n / d); scale so that the root has > 2 * mbits bits.
    n = fr.numerator
    d = fr.denominator
    shift = 2 * (64 + d.bit_length())
    num = n * (1 << (2 * shift)) // d  # floor(fr * 4^shift)
    r = math.isqrt(num)
    exact = r * r == num and (n * (1 << (2 * shift))) % d == 0
    approx = Fraction(r, 1 << shift)
    if not exact:
        # a value strictly between r and r + 1 (scaled): nudge by a sticky bit
        approx = Fraction(2 * r + 1, 1 << (shift + 1))
    return fraction_to_float(approx, bits)


def float_fma(a: float, b: float, c: float, bits: int) -> float:
    if math.isnan(a) or math.isnan(b) or math.isnan(c):
        return math.nan
    if math.isinf(a) or math.isinf(b) or math.isinf(c):
        return a * b + c
    exact = Fraction(a) * Fraction(b) + Fraction(c)
    if exact == 0:
        pneg = math.copysign(1.0, a) * math.copysign(1.0, b) < 0
        cneg = math.copysign(1.0, c) < 0
        if a * b == 0.0 and c == 0.0:
            return -0.0 if (pneg and cneg) else 0.0
        return 0.0
    return fraction_to_float(exact, bits)


def float_minimum(a: float, b: float) -> float:
    if math.isnan(a) or math.isnan(b):
        return math.nan
    if a == 0.0 and b == 0.0:
        if math.copysign(1.0, a) < 0 or math.copysign(1.0, b) < 0:
            return -0.0
        return 0.0
    return a if a < b else b


def float_maximum(a: float, b: float) -> float:
    if math.isnan(a) or math.isnan(b):
        return math.nan
    if a == 0.0 and b == 0.0:
        if math.copysign(1.0, a) > 0 or math.copysign(1.0, b) > 0:
            return 0.0
        return -0.0
    return a if a > b else b


def fold_float(name: str, args: list[float], bits: int) -> float:
    """The float intrinsic ``name`` over f32 / f64 values (an f32 argument
    is held as an exactly representable Python float); the result is
    rounded to ``bits``."""
    x = args[0]
    r = 0.0
    if name == "float.sqrt":
        r = float_sqrt(x, bits)
    elif name == "float.floor":
        r = float_floor(x)
    elif name == "float.ceil":
        r = float_ceil(x)
    elif name == "float.trunc":
        r = float_trunc(x)
    elif name == "float.round":
        r = float_round_half_away(x)
    elif name == "float.round_even":
        r = float_round_even(x)
    elif name == "float.abs":
        r = abs(x)
    elif name == "float.copysign":
        r = math.copysign(x, args[1])
    elif name == "float.minimum":
        r = float_minimum(x, args[1])
    elif name == "float.maximum":
        r = float_maximum(x, args[1])
    elif name == "float.fma":
        r = float_fma(x, args[1], args[2], bits)
    else:
        raise ValueError(name)
    if bits == 32:
        return round_f32(r)
    return r
