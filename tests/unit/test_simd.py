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

from charmi0 import cir, codegen, driver, simdfold, targets  # noqa: E402
from charmi0 import types as T  # noqa: E402
from charmi0.diagnostics import Diagnostics  # noqa: E402

TRIPLES = ("x86_64-unknown-linux-gnu", "aarch64-unknown-linux-gnu")
LANE_TYPES = (T.I8, T.U16, T.I32, T.U64, T.F32, T.F64, T.BOOL)


def vector_types() -> list[T.VectorType]:
    out: list[T.VectorType] = []
    for e in LANE_TYPES:
        n = 2
        while n <= 64:
            if T.vector_shape_error(n, e) == "":
                out.append(T.VectorType(n, e))
            n *= 2
    return out


def llvm_lane(e: T.Type) -> ir.Type:
    if isinstance(e, T.FloatType):
        return ir.FloatType() if e.bits == 32 else ir.DoubleType()
    if isinstance(e, T.BoolType):
        return ir.IntType(1)
    assert isinstance(e, T.IntType)
    return ir.IntType(e.bits)


class LayoutTests(unittest.TestCase):
    def test_size_and_align_match_llvm(self):
        codegen.init_llvm(True)
        types = vector_types()
        self.assertIn(T.VectorType(2, T.BOOL), types)
        self.assertIn(T.VectorType(8, T.BOOL), types)
        self.assertIn(T.VectorType(64, T.BOOL), types)
        for triple in TRIPLES:
            tm = llvm.Target.from_triple(triple).create_target_machine()
            td = tm.target_data
            for vt in types:
                llty = ir.VectorType(llvm_lane(vt.elem), vt.lanes)
                mod = llvm.parse_assembly(f"@g = global {llty} zeroinitializer")
                gty = mod.get_global_variable("g").global_value_type
                with self.subTest(triple=triple, ty=str(vt)):
                    self.assertEqual(T.size_of(vt), td.get_abi_size(gty))
                    self.assertEqual(T.align_of(vt), td.get_abi_alignment(gty))

    def test_option_payload_align_matches_llvm(self):
        # `?Vector(8, f32)` and friends: the payload area is aligned as Charmi
        # lays it out (a `<k x i64>` unit past i128; review 5.3, D-329).
        codegen.init_llvm(True)
        for triple in TRIPLES:
            tm = llvm.Target.from_triple(triple).create_target_machine()
            td = tm.target_data
            mg = codegen.ModuleGen(cir.Program([], [], []), codegen.Options(), triple, str(td))
            for vt in [T.VectorType(8, T.F32), T.VectorType(16, T.F32), T.VectorType(4, T.U32),
                       T.VectorType(64, T.U8), T.VectorType(32, T.BOOL)]:
                ot = T.make_option(vt)
                llty = mg.enum_type(ot)
                mod = llvm.parse_assembly(f"@g = global {llty} zeroinitializer")
                gty = mod.get_global_variable("g").global_value_type
                with self.subTest(triple=triple, ty=str(ot)):
                    self.assertEqual(T.size_of(ot), td.get_abi_size(gty))
                    self.assertEqual(T.align_of(ot), td.get_abi_alignment(gty))
                    lay = T.enum_layout(ot)
                    self.assertEqual(lay.payload_offset, td.get_element_offset(gty, 1))

    def test_wide_vectors_pass_by_pointer(self):
        # A vector wider than 16 bytes (or a mask of more than 16 lanes), also
        # in a struct, tuple or array, crosses a Charmi call through memory:
        # its register convention depends on the CPU features (D-329).
        self.assertTrue(codegen.by_pointer(T.VectorType(8, T.I32)))
        self.assertFalse(codegen.by_pointer(T.VectorType(4, T.I32)))
        self.assertTrue(codegen.by_pointer(T.VectorType(32, T.BOOL)))
        self.assertFalse(codegen.by_pointer(T.VectorType(16, T.BOOL)))
        self.assertTrue(codegen.by_pointer(T.TupleType((T.U8, T.VectorType(8, T.F32)))))
        self.assertTrue(codegen.by_pointer(T.ArrayType(T.VectorType(4, T.F64), 1)))
        self.assertFalse(codegen.by_pointer(T.ArrayType(T.VectorType(4, T.F64), 0)))
        self.assertFalse(codegen.by_pointer(T.make_option(T.VectorType(8, T.F32))))  # integer units

    def test_shape_rules(self):
        self.assertEqual(T.vector_shape_error(4, T.F32), "")
        self.assertIn("power of two", T.vector_shape_error(3, T.U8))
        self.assertIn("512 bits", T.vector_shape_error(16, T.F64))
        self.assertIn("8 to 64 bits", T.vector_shape_error(2, T.I128))
        self.assertIn("base type `u8`", T.vector_shape_error(4, T.RangeType(T.U8, 0, 10)))
        self.assertEqual(str(T.VectorType(4, T.F32)), "Vector(4, f32)")
        self.assertEqual(T.VectorType(4, T.F32), T.VectorType(4, T.F32))  # structural
        self.assertFalse(T.is_linear(T.VectorType(4, T.F32)))
        self.assertTrue(T.is_copyable(T.VectorType(4, T.F32)))


# --- LLVM's constant folding as the oracle ----------------------------------

INT_BINOPS = ("add_wrap", "sub_wrap", "mul_wrap", "and", "or", "xor", "min", "max", "saturating_add",
              "saturating_sub", "shl_wrapping", "shr_wrapping", "div", "rem")
FLOAT_BINOPS = ("add", "sub", "mul", "div", "minimum", "maximum", "copysign")
FLOAT_UNOPS = ("sqrt", "floor", "ceil", "trunc", "round", "round_even", "abs", "neg")
INT_UNOPS = ("count_ones", "leading_zeros", "trailing_zeros", "byte_swap", "reverse_bits", "bitnot")


def suffix(vt: T.VectorType) -> str:
    e = vt.elem
    if isinstance(e, T.FloatType):
        return f"v{vt.lanes}f{e.bits}"
    return f"v{vt.lanes}i{T.lane_bits(vt)}"


def const_vec(vt: T.VectorType, lanes: list) -> ir.Constant:
    lt = llvm_lane(vt.elem)
    vals = []
    for x in lanes:
        if isinstance(vt.elem, T.FloatType):
            vals.append(ir.Constant(lt, x))
        else:
            vals.append(ir.Constant(lt, x & ((1 << T.lane_bits(vt)) - 1)))
    return ir.Constant(ir.VectorType(lt, vt.lanes), vals)


def emit(b: ir.IRBuilder, mod: ir.Module, op: str, vt: T.VectorType, a: ir.Value, c: ir.Value | None) -> ir.Value:
    elem = vt.elem
    vty = a.type
    signed = isinstance(elem, T.IntType) and elem.signed

    def intr(name: str, args: list) -> ir.Value:
        fn = mod.globals.get(name)
        if fn is None:
            fn = ir.Function(mod, ir.FunctionType(vty, [x.type for x in args]), name=name)
        return b.call(fn, args)

    s = suffix(vt)
    if isinstance(elem, T.FloatType):
        if op == "add":
            return b.fadd(a, c)
        if op == "sub":
            return b.fsub(a, c)
        if op == "mul":
            return b.fmul(a, c)
        if op == "div":
            return b.fdiv(a, c)
        if op == "neg":
            return b.fneg(a)
        names = {"sqrt": "sqrt", "floor": "floor", "ceil": "ceil", "trunc": "trunc", "round": "round",
                 "round_even": "roundeven", "abs": "fabs", "minimum": "minimum", "maximum": "maximum",
                 "copysign": "copysign"}
        args = [a] if c is None else [a, c]
        return intr(f"llvm.{names[op]}.{s}", args)
    bits = T.lane_bits(vt)
    if op == "add_wrap":
        return b.add(a, c)
    if op == "sub_wrap":
        return b.sub(a, c)
    if op == "mul_wrap":
        return b.mul(a, c)
    if op == "and":
        return b.and_(a, c)
    if op == "or":
        return b.or_(a, c)
    if op == "xor":
        return b.xor(a, c)
    if op == "bitnot":
        return b.xor(a, ir.Constant(vty, [(1 << bits) - 1] * vt.lanes))
    if op == "div":
        return b.sdiv(a, c) if signed else b.udiv(a, c)
    if op == "rem":
        return b.srem(a, c) if signed else b.urem(a, c)
    if op == "min" or op == "max":
        pred = "<=" if op == "min" else ">="
        cmpv = b.icmp_signed(pred, a, c) if signed else b.icmp_unsigned(pred, a, c)
        return b.select(cmpv, a, c)
    if op == "saturating_add" or op == "saturating_sub":
        k = "add" if op == "saturating_add" else "sub"
        return intr(f"llvm.{'s' if signed else 'u'}{k}.sat.{s}", [a, c])
    if op == "shl_wrapping" or op == "shr_wrapping":
        m = b.and_(c, ir.Constant(vty, [bits - 1] * vt.lanes))
        if op == "shl_wrapping":
            return b.shl(a, m)
        return b.ashr(a, m) if signed else b.lshr(a, m)
    if op == "count_ones":
        return intr(f"llvm.ctpop.{s}", [a])
    if op == "leading_zeros" or op == "trailing_zeros":
        name = "ctlz" if op == "leading_zeros" else "cttz"
        fn = mod.globals.get(f"llvm.{name}.{s}")
        if fn is None:
            fn = ir.Function(mod, ir.FunctionType(vty, [vty, ir.IntType(1)]), name=f"llvm.{name}.{s}")
        return b.call(fn, [a, ir.Constant(ir.IntType(1), 0)])
    if op == "byte_swap":
        if bits == 8:
            return a
        return intr(f"llvm.bswap.{s}", [a])
    if op == "reverse_bits":
        return intr(f"llvm.bitreverse.{s}", [a])
    raise ValueError(op)


RET = re.compile(r"ret <\d+ x [a-z0-9]+> (.*)$", re.MULTILINE)


def parse_const(text: str, vt: T.VectorType) -> list:
    """The lanes of the constant a folded function returns."""
    m = RET.search(text)
    assert m is not None, text
    body = m.group(1).strip()
    if body == "zeroinitializer":
        return [0.0 if isinstance(vt.elem, T.FloatType) else 0] * vt.lanes
    if body.startswith("splat ("):
        inner = body[len("splat ("):body.rindex(")")]
        lane = inner.split(" ", 1)[1]
        return [parse_lane(lane, vt)] * vt.lanes
    assert body.startswith("<") and body.endswith(">"), body
    parts = body[1:-1].split(",")
    out = []
    for p in parts:
        lane = p.strip().split(" ", 1)[1]
        out.append(parse_lane(lane, vt))
    return out


def parse_lane(text: str, vt: T.VectorType) -> object:
    text = text.strip()
    e = vt.elem
    if isinstance(e, T.FloatType):
        if text.startswith("0x"):
            raw = int(text, 16)
            return struct.unpack("<d", raw.to_bytes(8, "little"))[0]
        return float(text)
    if text == "true":
        v = 1
    elif text == "false":
        v = 0
    elif text == "poison" or text == "undef":
        return None
    else:
        v = int(text)
    assert isinstance(e, T.IntType)
    return simdfold.wrap(v, e)


def llvm_fold(op: str, vt: T.VectorType, a: list, c: list | None) -> list:
    codegen.init_llvm(False)
    mod = ir.Module()
    vty = ir.VectorType(llvm_lane(vt.elem), vt.lanes)
    fn = ir.Function(mod, ir.FunctionType(vty, []), name="f")
    b = ir.IRBuilder(fn.append_basic_block())
    av = const_vec(vt, a)
    cv = None if c is None else const_vec(vt, c)
    # Through memory, so llvmlite does not refuse constant operands.
    pa = b.alloca(vty)
    b.store(av, pa)
    x = b.load(pa)
    y = None
    if cv is not None:
        pc = b.alloca(vty)
        b.store(cv, pc)
        y = b.load(pc)
    b.ret(emit(b, mod, op, vt, x, y))
    parsed = llvm.parse_assembly(str(mod))
    tm = codegen.create_target_machine(codegen.Options(2))
    parsed.triple = tm.triple
    parsed.data_layout = str(tm.target_data)
    codegen.optimize(parsed, tm, 2, False)
    return parse_const(str(parsed), vt)


def same_lane(x: object, y: object) -> bool:
    if isinstance(x, float) and isinstance(y, float):
        if x != x:
            return y != y  # a NaN is "is a NaN"
        return struct.pack("<d", x) == struct.pack("<d", y)  # -0.0 kept
    return x == y


def random_lane(rng: random.Random, e: T.Type) -> object:
    if isinstance(e, T.FloatType):
        pick = rng.randrange(10)
        specials = [0.0, -0.0, float("inf"), -float("inf"), float("nan"), 1.5, -2.5, 0.5]
        if pick < 3:
            v = specials[rng.randrange(len(specials))]
        else:
            v = rng.uniform(-1e6, 1e6)
        return simdfold.round_lane(v, e)
    assert isinstance(e, T.IntType)
    pick = rng.randrange(6)
    if pick == 0:
        return e.min
    if pick == 1:
        return e.max
    if pick == 2:
        return rng.randrange(-3, 4) if e.signed else rng.randrange(0, 4)
    return rng.randrange(e.min, e.max + 1)


class FoldTests(unittest.TestCase):
    def check(self, op: str, vt: T.VectorType, rng: random.Random, binary: bool) -> None:
        a = [random_lane(rng, vt.elem) for _ in range(vt.lanes)]
        c = [random_lane(rng, vt.elem) for _ in range(vt.lanes)] if binary else None
        elem = vt.elem
        if op in ("div", "rem") and c is not None and isinstance(elem, T.IntType):
            k = 0
            while k < len(c):  # defined lanes only (sema / div_ok prove it)
                if c[k] == 0 or (elem.signed and c[k] == -1 and a[k] == elem.min):
                    c[k] = 1
                k += 1
        if op == "sqrt":
            # LLVM leaves the square root of a negative number, an infinity
            # or a NaN unfolded.
            a = [abs(x) if x == x and abs(x) != float("inf") else 2.0 for x in a]
        lanes = [a] if c is None else [a, c]
        fold_op = "bitnot" if op == "bitnot" else op
        if op == "neg":
            mine = [-x for x in a]
        else:
            mine = simdfold.lane_op(fold_op, lanes, vt.elem)
        theirs = llvm_fold(op, vt, a, c)
        assert mine is not None
        for k in range(vt.lanes):
            if theirs[k] is None:
                continue
            self.assertTrue(same_lane(mine[k], theirs[k]),
                            f"{op} on {vt}: lane {k} of {a} {c}: fold {mine[k]!r}, LLVM {theirs[k]!r}")

    def test_integer_lanes(self):
        rng = random.Random(53)
        for vt in (T.VectorType(4, T.I32), T.VectorType(16, T.U8), T.VectorType(2, T.I64), T.VectorType(8, T.I16)):
            for op in INT_BINOPS:
                with self.subTest(op=op, ty=str(vt)):
                    self.check(op, vt, rng, True)
            for op in INT_UNOPS:
                with self.subTest(op=op, ty=str(vt)):
                    self.check(op, vt, rng, False)

    def test_float_lanes(self):
        rng = random.Random(70)
        for vt in (T.VectorType(4, T.F32), T.VectorType(2, T.F64)):
            for _round in range(3):
                for op in FLOAT_BINOPS:
                    with self.subTest(op=op, ty=str(vt)):
                        self.check(op, vt, rng, True)
                for op in FLOAT_UNOPS:
                    with self.subTest(op=op, ty=str(vt)):
                        self.check(op, vt, rng, False)

    def test_minimum_of_signed_zeros(self):
        vt = T.VectorType(2, T.F64)
        mine = simdfold.lane_op("minimum", [[0.0, -0.0], [-0.0, 0.0]], T.F64)
        theirs = llvm_fold("minimum", vt, [0.0, -0.0], [-0.0, 0.0])
        assert mine is not None
        for k in range(2):
            self.assertTrue(same_lane(mine[k], -0.0))
            self.assertTrue(same_lane(theirs[k], -0.0))

    def test_arch_folds(self):
        self.assertEqual(simdfold.crc_step(0, 0x31, 1, simdfold.CRC32C_POLY),
                         simdfold.crc_step(0, 0x31, 1, simdfold.CRC32C_POLY))
        c = 0xFFFFFFFF
        for ch in b"123456789":
            c = simdfold.crc_step(c, ch, 1, simdfold.CRC32C_POLY)
        self.assertEqual(c ^ 0xFFFFFFFF, 0xE3069283)
        c = 0xFFFFFFFF
        for ch in b"123456789":
            c = simdfold.crc_step(c, ch, 1, simdfold.CRC32_POLY)
        self.assertEqual(c ^ 0xFFFFFFFF, 0xCBF43926)
        self.assertEqual(simdfold.pshufb(list(range(16)), [128, 15, 0x8F, 3] + [0] * 12)[:4], [0, 15, 0, 3])
        self.assertEqual(simdfold.tbl1(list(range(16)), [16, 15, 255, 3] + [0] * 12)[:4], [0, 15, 0, 3])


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


class TargetTests(unittest.TestCase):
    def test_closure_matches_clang_flags(self):
        for feat in ("avx2", "sse4.2", "fma", "avx512bw", "ssse3"):
            macros = clang_macros(["--target=x86_64-linux-gnu", "-m" + feat])
            if macros is None:
                self.skipTest("clang is not installed")
            assert macros is not None
            ours = targets.closure("x86_64", ["sse", "sse2", feat])
            with self.subTest(feature=feat):
                for f, m in X86_MACROS.items():
                    if f == "crc32" and m not in macros and "crc32" in ours:
                        continue  # older clangs do not define __CRC32__
                    if f == "popcnt" and feat != "popcnt":
                        # clang's driver adds `popcnt` to `-msse4.2`; LLVM's
                        # feature `+sse4.2` does not imply it (`llc` emits no
                        # popcnt for it), and charmi0 follows LLVM (D-324).
                        continue
                    self.assertEqual(f in ours, m in macros, (feat, f, m))

    def test_cpu_levels_match_clang(self):
        for cpu in ("x86-64", "x86-64-v2", "x86-64-v3", "x86-64-v4"):
            macros = clang_macros(["--target=x86_64-linux-gnu", "-march=" + cpu])
            if macros is None:
                self.skipTest("clang is not installed")
            assert macros is not None
            ours = targets.resolve_target("x86_64-unknown-linux-gnu", cpu, None).features
            with self.subTest(cpu=cpu):
                for f in ours:
                    if f in X86_MACROS and f != "crc32":
                        self.assertIn(X86_MACROS[f], macros, (cpu, f))
                for f in ("avx", "avx2", "avx512f", "sse4.2", "ssse3"):
                    self.assertEqual(f in ours, X86_MACROS[f] in macros, (cpu, f))

    def test_aarch64_crc(self):
        macros = clang_macros(["--target=aarch64-linux-gnu", "-march=armv8-a+crc"])
        if macros is None:
            self.skipTest("clang is not installed")
        assert macros is not None
        self.assertIn("__ARM_FEATURE_CRC32", macros)
        base = clang_macros(["--target=aarch64-linux-gnu", "-march=armv8-a+nocrc"])
        assert base is not None
        self.assertNotIn("__ARM_FEATURE_CRC32", base)
        self.assertIn("__ARM_NEON", base)
        t = targets.resolve_target("aarch64-unknown-linux-gnu", None, "+crc")
        self.assertTrue(t.has("crc") and t.has("neon") and not t.has("avx"))

    def test_feature_flags(self):
        t = targets.resolve_target("x86_64-unknown-linux-gnu", "x86-64-v3", "-avx")
        self.assertFalse(t.has("avx") or t.has("avx2") or t.has("fma"))
        self.assertTrue(t.has("sse4.2"))
        self.assertEqual(t.llvm_cpu, "x86-64-v3")
        self.assertEqual(t.llvm_features, "-avx")
        with self.assertRaises(targets.TargetError):
            targets.resolve_target("x86_64-unknown-linux-gnu", "pentium9", None)
        with self.assertRaises(targets.TargetError):
            targets.resolve_target("x86_64-unknown-linux-gnu", None, "+crc")  # another architecture's
        with self.assertRaises(targets.TargetError):
            targets.resolve_target("x86_64-unknown-linux-gnu", None, "avx2")  # no sign
        self.assertEqual(targets.minimal("x86_64", ["avx", "avx2", "sse4.2"]), ["avx2"])
        # The calling convention's registers cannot be removed (D-329).
        for arch_triple, name in (("x86_64-unknown-linux-gnu", "-sse2"), ("x86_64-unknown-linux-gnu", "-sse"),
                                  ("aarch64-unknown-linux-gnu", "-neon")):
            with self.subTest(flag=name):
                with self.assertRaises(targets.TargetError):
                    targets.resolve_target(arch_triple, None, name)
        self.assertFalse(targets.resolve_target("x86_64-unknown-linux-gnu", None, "-sse3").has("ssse3"))

    def test_libm_is_linked_for_expanded_intrinsics(self):
        # LLVM may expand these into libm calls (D-329).
        self.assertTrue(driver.needs_libm('declare <4 x float> @"llvm.round.v4f32"(<4 x float>)'))
        self.assertTrue(driver.needs_libm("declare <2 x double> @llvm.fma.v2f64(<2 x double>)"))
        self.assertFalse(driver.needs_libm('declare <4 x float> @"llvm.sqrt.v4f32"(<4 x float>)'))

    def test_cpu_has_matches_the_host(self):
        if targets.arch_of_triple(targets.host_triple_guess()) != "x86_64":
            self.skipTest("an x86-64 host check")
        feats = ("sse2", "ssse3", "sse4.2", "popcnt", "avx", "avx2", "fma", "bmi2", "avx512f")
        lines = "\n".join(f'    fmt("{f} {{}}\\n", arch.cpu_has("{f}")).write_to(w)?' for f in feats)
        src = ("import std.arch\nimport std.io\nimport std.str.fmt\n"
               "pub fn main(env: Env) !void {\n    let out = env.stdout()\n    var o = out\n"
               "    let r = run(dyn io.Writer(&mut o))\n    env.finish()\n    r\n}\n"
               "fn run(w: dyn io.Writer) io.IoError!void {\n" + lines + "\n    Ok({})\n}\n")
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "has.charmi")
            with open(path, "w", encoding="utf-8") as f:
                f.write(src)
            exe = os.path.join(d, "has")
            diags = Diagnostics()
            res = driver.compile_file(path, driver.Options(output=exe), diags)
            self.assertTrue(res.ok, diags.render("short"))
            r = subprocess.run([exe], capture_output=True, text=True, timeout=60)
            self.assertEqual(r.returncode, 0, r.stderr)
        host = llvm.get_host_cpu_features()
        got: dict[str, bool] = {}
        for line in r.stdout.strip().split("\n"):
            name, val = line.split()
            got[name] = val == "true"
        for f in feats:
            if f in host:
                with self.subTest(feature=f):
                    self.assertEqual(got[f], bool(host[f]), f)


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


def build(src: str, opts: driver.Options) -> tuple[driver.Result, Diagnostics]:
    d = tempfile.mkdtemp()
    try:
        path = os.path.join(d, "p.charmi")
        with open(path, "w", encoding="utf-8") as f:
            f.write(src)
        diags = Diagnostics()
        return driver.compile_file(path, opts, diags), diags
    finally:
        shutil.rmtree(d, ignore_errors=True)


class IrTests(unittest.TestCase):
    def test_o2_v3_vectorizes(self):
        opts = driver.Options(opt_level=2, target_info=targets.resolve_target(None, "x86-64-v3", None))
        if targets.arch_of_triple(targets.host_triple_guess()) != "x86_64":
            self.skipTest("an x86-64 CPU name")
        res, diags = build(SUM, opts)
        self.assertIsNotNone(res.ir_text, diags.render("short"))
        assert res.ir_text is not None
        mod = codegen.parse_and_verify(res.ir_text)
        tm = codegen.create_target_machine(opts.codegen_options())
        mod.triple = tm.triple
        mod.data_layout = str(tm.target_data)
        codegen.optimize(mod, tm, 2, False)
        text = str(mod)
        self.assertIn("<8 x i32>", text)
        self.assertIn("llvm.vector.reduce", text)
        self.assertNotIn("sum_avx2", text)  # `comptime if target.has_feature("avx2")` took the static path

    def test_o0_avx2_instance_has_the_features(self):
        res, diags = build(SUM, driver.Options(opt_level=0, target_info=targets.resolve_target(
            "x86_64-unknown-linux-gnu", None, None)))
        self.assertIsNotNone(res.ir_text, diags.render("short"))
        assert res.ir_text is not None
        text = res.ir_text
        m = re.search(r'define internal i32 @"charmi.sum_lanes\(8\).tf.avx2"\(.*\) (.*)$', text, re.MULTILINE)
        self.assertIsNotNone(m, text[:2000])
        assert m is not None
        attrs = m.group(1)  # llvmlite writes the attributes inline
        self.assertIn('"target-features"="', attrs)
        self.assertIn("+avx2", attrs)
        self.assertNotIn("+avx512f", attrs)
        plain = re.search(r'define internal i32 @"charmi.sum_lanes\(4\)"\(.*\) (.*)$', text, re.MULTILINE)
        assert plain is not None
        self.assertNotIn("target-features", plain.group(1))
        body = text[m.start():text.index("\n}\n", m.start())]
        self.assertIn("<8 x i32>", body)
        self.assertIn("@\"charmi:cpu_detect\"", text)

    def test_aarch64_skips_the_x86_function(self):
        res, diags = build(SUM, driver.Options(opt_level=0, target_triple="aarch64-unknown-linux-gnu",
                                        target_info=targets.resolve_target("aarch64-unknown-linux-gnu", None, None)))
        self.assertIsNotNone(res.ir_text, diags.render("short"))
        assert res.ir_text is not None
        self.assertNotIn("sum_avx2", res.ir_text)
        self.assertNotIn("tf.avx2", res.ir_text)
        # `cpu_has("avx2")` is a constant `false` there: no run-time test, no detection.
        self.assertNotIn("cpu_detect", res.ir_text)
        res2, diags2 = build("import std.arch\npub fn main() i32 {\n    if arch.cpu_has(\"crc\") { return 0 }\n    0\n}\n",
                             driver.Options(opt_level=0, target_triple="aarch64-unknown-linux-gnu",
                                            target_info=targets.resolve_target("aarch64-unknown-linux-gnu", None,
                                                                               None)))
        self.assertIsNotNone(res2.ir_text, diags2.render("short"))
        assert res2.ir_text is not None
        self.assertIn("getauxval", res2.ir_text)

    def test_aarch64_view_of_x86_method_in_a_dead_branch(self):
        # A `dyn` view of a type whose method is x86-only, made inside `if
        # cpu_has("avx2")` (a constant `false` on AArch64) compiles; the
        # method is not emitted (a table's slot for it is null; D-329).
        src = ("import std.arch\n"
               "const Shape = interface {\n    fn area(self: &Self) u32\n}\n"
               "const Sq = struct {\n    pub side: u32,\n    @target_features(\"avx2\")\n"
               "    pub fn area(self: &Sq) u32 { self.side *% self.side }\n}\n"
               "fn via_dyn(s: dyn &Shape) u32 { s.area() }\n"
               "pub fn main() i32 {\n    let q = Sq { side: 3 }\n"
               "    if arch.cpu_has(\"avx2\") {\n        // SAFETY: tested\n"
               "        return unsafe { via_dyn(dyn Shape(&q)) }.truncate(i32)\n    }\n    0\n}\n")
        a64 = "aarch64-unknown-linux-gnu"
        res, diags = build(src, driver.Options(opt_level=0, target_triple=a64,
                                               target_info=targets.resolve_target(a64, None, None)))
        self.assertIsNotNone(res.ir_text, diags.render("short"))
        assert res.ir_text is not None
        self.assertNotIn("Sq.area", res.ir_text)

    def test_frame_sizes_still_reported(self):
        """P007's frame sizes (D-130) cover the feature-compiled functions and
        the CPU detection (which runs before `main`, outside its bound)."""
        with tempfile.TemporaryDirectory() as d:
            res, diags = build(SUM, driver.Options(opt_level=0, output=os.path.join(d, "sum"),
                                                   target_triple="x86_64-unknown-linux-gnu"))
            self.assertTrue(res.ok, diags.render("short"))
        for name in ("charmi.sum_avx2", "charmi.sum_lanes(8).tf.avx2", "charmi.sum_lanes(4)", "charmi:cpu_detect"):
            self.assertIn(name, res.frame_sizes)
        self.assertGreater(res.stack_bound, res.frame_sizes["charmi.sum_lanes(8).tf.avx2"])

    def test_scaling(self):
        idx = ", ".join(str(63 - k) for k in range(64))
        ops = "\n".join("    v = (v +% V.splat(" + str(k) + ")) ^ v.swizzle(REV)" for k in range(100))
        src = ("const V = Vector(64, u8)\n"
               f"const REV = [{idx}]\n"
               "fn f(a: V, b: V) V {\n"
               "    var v = a.shuffle(b, [" + ", ".join(str(2 * k) for k in range(64)) + "])\n"
               + ops + "\n    v\n}\n"
               "pub fn main() i32 {\n    let r = f(V.splat(1), V.splat(2))\n    (r[0] as i32) -% (r[0] as i32)\n}\n")
        start = time.process_time()
        res, diags = build(src, driver.Options(check_only=True))
        took = time.process_time() - start
        self.assertFalse(diags.has_errors, diags.render("short"))
        self.assertLess(took, 2.0)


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


class CrossTests(unittest.TestCase):
    def test_run_tests_match_on_aarch64(self):
        """tests/run/simd_*.charmi print the same on AArch64 at -O2 (built
        `--static` against LLVM-libc, phase 7d; zig cc links, qemu-aarch64
        runs them; skipped when either or the LLVM-libc cache is missing)."""
        from charmi0 import staticlink
        zig = shutil.which("zig")
        qemu = shutil.which("qemu-aarch64")
        if zig is None or qemu is None:
            self.skipTest("zig or qemu-aarch64 is not installed")
        if staticlink.find_libc("aarch64", None)[0] == "":
            self.skipTest("no AArch64 LLVM-libc in the cache (tools/llvm_libc_build.py)")
        env = dict(os.environ)
        env["CC"] = zig + " cc -target aarch64-linux-none"
        with tempfile.TemporaryDirectory() as d:
            for name in CROSS_TESTS:
                src = os.path.join(ROOT, "tests", "run", name + ".charmi")
                exe = os.path.join(d, name)
                b = subprocess.run([*compiler.command(), "build", src, "-o", exe, "-O2",
                                    "--static", "--target", "aarch64-unknown-linux-gnu"], cwd=ROOT, env=env,
                                   capture_output=True, text=True, timeout=300)
                with self.subTest(test=name):
                    self.assertEqual(b.returncode, 0, b.stdout + b.stderr)
                    r = subprocess.run([qemu, exe], capture_output=True, text=True, timeout=60)
                    self.assertEqual(r.returncode, 0, r.stderr)
                    self.assertEqual(r.stdout, expected_output(src))


if __name__ == "__main__":
    unittest.main()
