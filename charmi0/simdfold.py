"""Lane-by-lane evaluation of the vector operations (spec 3.6; phase 5.3,
decisions D-319, D-323).

A vector value at compile time is a ``comptime.VVector``: its type and a
tuple of lane values -- Python ints (the lane type's signed or unsigned
value), floats (an ``f32`` lane is always rounded to ``f32``, D-056) or
bools.  Every function here maps lane values to lane values with the
*scalar* rules of the matching operation (mathfold.py's exact float
functions, comptime.py's integer helpers), so a ``const`` vector is the
same as the computation compiled for any target (except the payload and
sign of a NaN, which D-270 leaves unspecified).  Plain functions over
lists; no interpreter state.  ``lane_op`` returns None for an operation it
does not know (a compiler bug the caller reports).
"""

from __future__ import annotations

import math

from . import mathfold as MF
from . import types as T


def wrap(v: int, ty: T.IntType) -> int:
    mask = (1 << ty.bits) - 1
    u = v & mask
    if ty.signed and u >= (1 << (ty.bits - 1)):
        u -= 1 << ty.bits
    return u


def trunc_div(a: int, b: int) -> int:
    q = abs(a) // abs(b)
    if (a < 0) != (b < 0):
        return -q
    return q


def round_lane(v: float, ty: T.FloatType) -> float:
    if ty.bits == 32:
        return MF.round_f32(v)
    return v


def float_arith(op: str, a: float, b: float) -> float:
    """IEEE ``+ - * /`` in f64 (exact before the one rounding)."""
    if op == "add":
        return a + b
    if op == "sub":
        return a - b
    if op == "mul":
        return a * b
    if b == 0.0:
        if a == 0.0 or math.isnan(a):
            return math.nan
        neg = (math.copysign(1.0, a) < 0) != (math.copysign(1.0, b) < 0)
        return -math.inf if neg else math.inf
    return a / b


def cmp(op: str, a: object, b: object) -> bool:
    """IEEE comparisons (every one but ``ne`` is false with a NaN)."""
    if op == "eq":
        return a == b
    if op == "ne":
        return a != b
    assert isinstance(a, (int, float)) and isinstance(b, (int, float))
    if op == "lt":
        return a < b
    if op == "le":
        return a <= b
    if op == "gt":
        return a > b
    return a >= b


CMP_NAMES: tuple[str, ...] = ("eq", "ne", "lt", "le", "gt", "ge")

FLOAT_UNARY: dict[str, str] = {"sqrt": "float.sqrt", "floor": "float.floor", "ceil": "float.ceil",
                               "trunc": "float.trunc", "round": "float.round", "round_even": "float.round_even",
                               "abs": "float.abs"}
FLOAT_BINARY: dict[str, str] = {"copysign": "float.copysign", "minimum": "float.minimum",
                                "maximum": "float.maximum"}
INT_UNARY: dict[str, str] = {"count_ones": "math.count_ones", "leading_zeros": "math.leading_zeros",
                             "trailing_zeros": "math.trailing_zeros", "byte_swap": "math.byte_swap",
                             "reverse_bits": "math.reverse_bits"}


def lane_op(op: str, lanes: list[list], elem: T.Type) -> list | None:
    """The lanes of the lane-wise operation ``op`` over the argument
    vectors' lanes ``lanes`` (one list per vector argument), all of lane type
    ``elem`` (the result's lane type is ``bool`` for a comparison)."""
    n = len(lanes[0])
    out: list = []
    k = 0
    while k < n:
        a = lanes[0][k]
        b = lanes[1][k] if len(lanes) > 1 else None
        c = lanes[2][k] if len(lanes) > 2 else None
        r = one_lane(op, a, b, c, elem)
        if r is None:
            return None
        out.append(r)
        k += 1
    return out


def one_lane(op: str, a: object, b: object, c: object, elem: T.Type) -> object:
    if op in CMP_NAMES:
        return cmp(op, a, b)
    if isinstance(elem, T.BoolType):
        assert isinstance(a, bool)
        if op == "and":
            return a and bool(b)
        if op == "or":
            return a or bool(b)
        if op == "xor":
            return a != bool(b)
        if op == "bitnot":
            return not a
        return None
    if isinstance(elem, T.FloatType):
        assert isinstance(a, float)
        if op in ("add", "sub", "mul", "div"):
            assert isinstance(b, float)
            return round_lane(float_arith(op, a, b), elem)
        if op == "neg":
            return -a
        if op in FLOAT_UNARY:
            return MF.fold_float(FLOAT_UNARY[op], [a], elem.bits)
        if op in FLOAT_BINARY:
            return MF.fold_float(FLOAT_BINARY[op], [a, b], elem.bits)
        if op == "fma":
            return MF.fold_float("float.fma", [a, b, c], elem.bits)
        return None
    assert isinstance(elem, T.IntType) and isinstance(a, int)
    if op in INT_UNARY:
        return MF.fold_int(INT_UNARY[op], a, elem.bits, elem.signed)
    if op == "bitnot":
        return wrap(~a, elem)
    assert isinstance(b, int) or op == "clamp"
    if op == "add_wrap" or op == "add":
        return wrap(a + b, elem)
    if op == "sub_wrap" or op == "sub":
        return wrap(a - b, elem)
    if op == "mul_wrap" or op == "mul":
        return wrap(a * b, elem)
    if op == "and":
        return wrap(a & b, elem)
    if op == "or":
        return wrap(a | b, elem)
    if op == "xor":
        return wrap(a ^ b, elem)
    if op == "div":
        if b == 0:
            return 0  # unreachable: sema proves no zero lane (the caller checks `div_ok`)
        return wrap(trunc_div(a, b), elem)
    if op == "rem":
        if b == 0:
            return 0
        return wrap(a - b * trunc_div(a, b), elem)
    if op == "shl" or op == "shl_wrapping":
        return wrap(a << (b & (elem.bits - 1)), elem)
    if op == "shr" or op == "shr_wrapping":
        u = a
        return wrap(u >> (b & (elem.bits - 1)), elem)  # arithmetic for signed, logical for unsigned
    if op == "min":
        return min(a, b)
    if op == "max":
        return max(a, b)
    if op == "clamp":
        assert isinstance(b, int) and isinstance(c, int)
        return min(max(a, b), c)
    if op == "saturating_add" or op == "saturating_sub" or op == "saturating_mul":
        v = a + b
        if op == "saturating_sub":
            v = a - b
        elif op == "saturating_mul":
            v = a * b
        if v < elem.min:
            return elem.min
        if v > elem.max:
            return elem.max
        return v
    return None


def overflows(op: str, a: list, b: list, elem: T.IntType) -> bool:
    """Whether ``checked_add`` / ``checked_sub`` / ``checked_mul`` overflows
    in some lane."""
    k = 0
    while k < len(a):
        v = a[k] * b[k]
        if op == "checked_add":
            v = a[k] + b[k]
        elif op == "checked_sub":
            v = a[k] - b[k]
        if not elem.contains(v):
            return True
        k += 1
    return False


def div_ok(a: list, b: list, elem: T.IntType) -> bool:
    """``checked_div`` / ``checked_rem`` succeed: no zero divisor lane and
    no ``MIN / -1`` lane."""
    k = 0
    while k < len(a):
        if b[k] == 0:
            return False
        if elem.signed and b[k] == -1 and a[k] == elem.min:
            return False
        k += 1
    return True


def reduce(op: str, lanes: list, elem: T.Type) -> object:
    """``reduce_*`` in lane order (the float sums and products start at
    ``-0.0`` / ``1.0`` and are not reassociated, as compiled)."""
    if isinstance(elem, T.FloatType):
        if op == "reduce_add":
            acc = -0.0
            for x in lanes:
                acc = round_lane(acc + x, elem)
            return acc
        if op == "reduce_mul":
            acc2 = 1.0
            for x in lanes:
                acc2 = round_lane(acc2 * x, elem)
            return acc2
        name = "float.minimum" if op == "reduce_minimum" else "float.maximum"
        acc3 = lanes[0]
        k = 1
        while k < len(lanes):
            acc3 = MF.fold_float(name, [acc3, lanes[k]], elem.bits)
            k += 1
        return acc3
    if isinstance(elem, T.BoolType):
        r = lanes[0]
        k = 1
        while k < len(lanes):
            if op == "reduce_and":
                r = r and lanes[k]
            elif op == "reduce_or":
                r = r or lanes[k]
            else:
                r = r != lanes[k]
            k += 1
        return bool(r)
    assert isinstance(elem, T.IntType)
    acc4 = lanes[0]
    k = 1
    while k < len(lanes):
        x = lanes[k]
        if op == "reduce_add_wrapping":
            acc4 = wrap(acc4 + x, elem)
        elif op == "reduce_mul_wrapping":
            acc4 = wrap(acc4 * x, elem)
        elif op == "reduce_min":
            acc4 = min(acc4, x)
        elif op == "reduce_max":
            acc4 = max(acc4, x)
        elif op == "reduce_and":
            acc4 = wrap(acc4 & x, elem)
        elif op == "reduce_or":
            acc4 = wrap(acc4 | x, elem)
        else:
            acc4 = wrap(acc4 ^ x, elem)
        k += 1
    return acc4


def shuffle(a: list, b: list, idx: tuple) -> list:
    n = len(a)
    out: list = []
    for i in idx:
        if i < n:
            out.append(a[i])
        else:
            out.append(b[i - n])
    return out


def to_bits(lanes: list) -> int:
    v = 0
    k = 0
    while k < len(lanes):
        if lanes[k]:
            v |= 1 << k
        k += 1
    return v


def widen(x: object, src: T.Type, dst: T.Type) -> object:
    """The lossless ``as`` of one lane (integer widening, int to a float
    that holds it exactly, ``f32 as f64``)."""
    if isinstance(dst, T.FloatType):
        if isinstance(x, float):
            return x
        assert isinstance(x, int)
        return float(x)
    return x


def truncate(x: object, dst: T.IntType) -> int:
    assert isinstance(x, int)
    return wrap(x, dst)


def try_lane(x: object, src: T.Type, dst: T.Type) -> object:
    """``Vector(N, U).try_from(v)`` for one lane: the converted value, or
    None when it is out of range or not exactly representable: a NaN into
    an integer lane; float to float keeps NaN and the infinities, as scalar
    `try_from` does (decisions D-269, D-322, D-329)."""
    if isinstance(x, float) and math.isnan(x):
        if isinstance(dst, T.FloatType):
            return x
        return None
    if isinstance(dst, T.IntType):
        if isinstance(x, float):
            if math.isinf(x) or x != math.floor(x):
                return None
            i = int(x)
            if not dst.contains(i):
                return None
            return i
        assert isinstance(x, int)
        if not dst.contains(x):
            return None
        return x
    assert isinstance(dst, T.FloatType)
    if isinstance(x, float):
        if dst.bits >= 64 or math.isinf(x):
            return x
        g = MF.round_f32(x)
        if math.isinf(g) or g != x:
            return None
        return g
    assert isinstance(x, int)
    mbits = 24 if dst.bits == 32 else 53
    m = abs(x)
    if m != 0:
        # exact iff the significant bits fit the significand
        tz = (m & -m).bit_length() - 1
        if m.bit_length() - tz > mbits:
            return None
    return float(x)


# --- std.arch intrinsics at compile time (phase 5.3, D-326) ----------------


def pshufb(a: list, b: list) -> list:
    """x86 ``pshufb`` (SSSE3) on 16 byte lanes: lane i is 0 when bit 7 of
    ``b[i]`` is set, else ``a[b[i] & 15]``."""
    out: list = []
    for x in b:
        if x & 0x80:
            out.append(0)
        else:
            out.append(a[x & 15])
    return out


def tbl1(t: list, idx: list) -> list:
    """AArch64 ``tbl`` with one table register: lane i is ``t[idx[i]]``, 0
    for an index from 16."""
    out: list = []
    for x in idx:
        if x < 16:
            out.append(t[x])
        else:
            out.append(0)
    return out


CRC32C_POLY = 0x82F63B78  # Castagnoli, reflected (x86 `crc32`, AArch64 `crc32c*`)
CRC32_POLY = 0xEDB88320  # IEEE 802.3, reflected (AArch64 `crc32*`, std.hash's CRC32)


def crc_step(crc: int, x: int, nbytes: int, poly: int) -> int:
    """The reflected CRC-32 the instructions compute: ``nbytes`` of ``x``
    (lowest first) folded into ``crc``, with no inversion before or after."""
    c = crc & 0xFFFFFFFF
    k = 0
    while k < nbytes:
        c ^= (x >> (8 * k)) & 0xFF
        j = 0
        while j < 8:
            if c & 1:
                c = (c >> 1) ^ poly
            else:
                c = c >> 1
            j += 1
        k += 1
    return c
