"""Unit tests for slice 2a (primitive and aggregate data types).

Covers the stage contracts the new features rely on: sema's typed HIR
(``HFloatLit``, typed char literals, ``HTupleLit``/``HArrayLit``,
``HIndex``, ``HMakeSlice``, ``HRawAddr``, ``HBitCast``, ``HPatTuple``, raw
pointer coercions, ``null``), the CIR produced by lowering (``ProjIndex``,
``MakeAggregate``, ``RepeatArray``, ``MakeSlice``, ``RawAddr``,
``BitCast``, elementwise tuple equality), the checkers' treatment of array
elements and slices, codegen's IR shapes, and the shared layout functions.
Decisions D-055..D-066.
"""

from __future__ import annotations

import math
import textwrap
import unittest

import llvmlite.binding as llvm

from charmi0 import borrow, cir, codegen, hir, linearity, lower, parser, ranges, resolve, sema
from charmi0 import types as T
from charmi0.diagnostics import Diagnostics, SourceFile

from tests.unit.test_lower import Verifier
from tests.unit.test_sema import HirValidator, SemaTestCase, iter_exprs


def front(text: str):
    src = SourceFile("p2a.charmi", textwrap.dedent(text))
    diags = Diagnostics()
    module = parser.parse(src, diags)
    scope = resolve.resolve(module, diags)
    prog = sema.check(module, scope, diags)
    return prog, diags


def lower_src(tc: unittest.TestCase, text: str) -> cir.Program:
    prog, diags = front(text)
    tc.assertFalse(diags.has_errors, diags.render("short"))
    cprog = lower.lower_program(prog, diags)
    tc.assertFalse(diags.has_errors, diags.render("short"))
    for f in cprog.functions:
        Verifier(tc, f).run()
    return cprog


def check_src(text: str) -> list[tuple[str, int]]:
    """Front end + lowering + both CIR checkers; (code, line) pairs."""
    prog, diags = front(text)
    if diags.has_errors:
        return diags.codes()
    cprog = lower.lower_program(prog, diags)
    linearity.check_program(cprog, diags)
    borrow.check_program(cprog, diags)
    return diags.codes()


def cir_text(cprog: cir.Program, name: str) -> str:
    for f in cprog.functions:
        if f.name == name:
            return cir.format_function(f)
    raise AssertionError(f"no function {name}")


def ir_of(tc: unittest.TestCase, text: str, analyze: bool = False) -> str:
    cprog = lower_src(tc, text)
    if analyze:
        # The range analysis marks the operations it proves (D-117, D-123).
        diags = Diagnostics()
        ranges.check_program(cprog, diags)
        tc.assertFalse(diags.has_errors, diags.render("short"))
    return codegen.generate(cprog, codegen.Options())


# ---------------------------------------------------------------------------
# types.py


class LayoutTests(unittest.TestCase):
    def test_sizes_and_alignments(self):
        self.assertEqual((T.size_of(T.U8), T.align_of(T.U8)), (1, 1))
        self.assertEqual((T.size_of(T.I128), T.align_of(T.I128)), (16, 16))
        self.assertEqual((T.size_of(T.F32), T.size_of(T.F64)), (4, 8))
        self.assertEqual(T.size_of(T.SliceType(T.U8)), 16)
        self.assertEqual(T.size_of(T.ArrayType(T.U16, 5)), 10)
        self.assertEqual(T.size_of(T.TupleType((T.U8, T.U32))), 8)
        self.assertEqual(T.size_of(T.TupleType((T.U8, T.U32, T.U8))), 12)
        st = T.StructType("S")
        st.fields = [T.StructField("a", T.U8), T.StructField("b", T.U32), T.StructField("c", T.U8)]
        self.assertEqual(T.size_of(st), 8)  # reordered by alignment (D-010)
        self.assertEqual(T.size_of(T.VOID), 0)

    def test_layout_matches_llvm(self):
        """``types.size_of`` agrees with LLVM's data layout for the types
        codegen emits (``@bit_cast`` relies on it)."""
        tm = codegen.create_target_machine(codegen.Options())
        td = tm.target_data
        st = T.StructType("Mixed")
        st.fields = [T.StructField("a", T.U8), T.StructField("b", T.I128), T.StructField("c", T.F32)]
        prog = cir.Program([], [], [st])
        gen = codegen.ModuleGen(prog, codegen.Options(), tm.triple, str(td))
        cases = [T.I8, T.U16, T.I128, T.F32, T.F64, T.SliceType(T.U8), T.ArrayType(T.U64, 3),
                 T.TupleType((T.U8, T.U32, T.U8)), T.TupleType((T.BOOL, T.I128)), st,
                 T.ArrayType(T.TupleType((T.U16, T.U8)), 4), T.RawPtrType(T.U8, False, True)]
        from llvmlite import ir
        i = 0
        for ty in cases:
            gv = ir.GlobalVariable(gen.module, gen.mem_type(ty), name=f"g{i}")
            gv.initializer = ir.Constant(gen.mem_type(ty), None)
            i += 1
        parsed = llvm.parse_assembly(str(gen.module))
        i = 0
        for ty in cases:
            gty = parsed.get_global_variable(f"g{i}").global_value_type
            self.assertEqual(T.size_of(ty), td.get_abi_size(gty), str(ty))
            i += 1

    def test_plain_data_and_kinds(self):
        self.assertTrue(T.is_plain_data(T.ArrayType(T.F32, 2)))
        self.assertTrue(T.is_plain_data(T.RawPtrType(T.U8, True, True)))
        self.assertFalse(T.is_plain_data(T.BOOL))
        self.assertFalse(T.is_plain_data(T.RefType(T.U8, False)))
        self.assertFalse(T.is_plain_data(T.TupleType((T.U8, T.U8))))
        tk = T.StructType("Tk", declared_linear=True)
        self.assertTrue(T.is_linear(T.TupleType((T.I32, tk))))
        self.assertTrue(T.is_linear(T.ArrayType(tk, 2)))
        self.assertFalse(T.is_linear(T.ArrayType(tk, 0)))
        self.assertTrue(T.is_copyable(T.SliceType(T.U8)))
        self.assertEqual(str(T.RawPtrType(T.U8, True, True)), "?*mut u8")

    def test_one_tuple_display(self):
        # `(i32)` in source is a parenthesized `i32`, so the 1-tuple type
        # prints with its trailing comma, as written (D-059).
        self.assertEqual(str(T.TupleType((T.I32,))), "(i32,)")
        self.assertEqual(str(T.TupleType((T.I32, T.U8))), "(i32, u8)")
        self.assertEqual(str(T.ArrayType(T.TupleType((T.BOOL,)), 2)), "[2](bool,)")

    def test_round_f32(self):
        self.assertEqual(sema.round_f32(0.1), 0.10000000149011612)
        self.assertEqual(sema.round_f32(16777217.0), 16777216.0)
        self.assertTrue(math.isinf(sema.round_f32(1e39)))
        self.assertTrue(math.isnan(sema.fold_float("/", 0.0, 0.0)))
        self.assertEqual(sema.fold_float("/", -1.0, 0.0), -math.inf)
        self.assertEqual(sema.fold_float("/", 1.0, -0.0), -math.inf)
        self.assertTrue(sema.int_to_float_lossless(T.I32, T.F64))
        self.assertFalse(sema.int_to_float_lossless(T.I32, T.F32))
        self.assertTrue(sema.int_to_float_lossless(T.U16, T.F32))
        self.assertFalse(sema.int_to_float_lossless(T.U64, T.F64))


# ---------------------------------------------------------------------------
# sema


class SemaShapeTests(SemaTestCase):
    def test_literal_types(self):
        prog = self.ok("""
            fn f() void {
                let a = 1.5
                let b = 2.0f32
                let c: f32 = 0.1
                let d = 'a'
                let e: u8 = 'a' as u8
                let g = b'z'
                let h = "hey"
                let k = -0.5
            }
            """)
        f = self.fn(prog, "f")
        self.assertEqual(self.let_init(f, "a").ty, T.F64)
        self.assertEqual(self.let_init(f, "b").ty, T.F32)
        c = self.let_init(f, "c")
        self.assertIsInstance(c, hir.HFloatLit)
        self.assertEqual(c.value, sema.round_f32(0.1))
        self.assertEqual(self.let_init(f, "d").ty, T.U32)
        e = self.let_init(f, "e")
        self.assertEqual((e.ty, e.value), (T.U8, 97))
        self.assertEqual(self.let_init(f, "g").ty, T.U8)
        self.assertEqual(self.let_init(f, "h").ty, T.RefType(T.ArrayType(T.U8, 3), False))
        self.assertEqual(self.let_init(f, "k").value, -0.5)

    def test_char_literals_are_typed_constants(self):
        # Char literals are `u32` and byte literals `u8` (spec 2) with no
        # implicit conversion (spec 3.4); `as` converts a literal whose value
        # fits (decisions D-062).
        prog = self.ok("""
            fn f(x: u8, y: i64) bool {
                let a = [b'a', x, b'c']
                let b = ['a', 'b']
                let c = [1, y]
                let d = y == 'z' as i64
                let e = ['a' as u8, x]
                d
            }
            """)
        f = self.fn(prog, "f")
        self.assertEqual(self.let_init(f, "a").ty, T.ArrayType(T.U8, 3))
        self.assertEqual(self.let_init(f, "b").ty, T.ArrayType(T.U32, 2))
        self.assertEqual(self.let_init(f, "c").ty, T.ArrayType(T.I64, 2))
        d = self.let_init(f, "d")
        self.assertEqual((d.rhs.ty, d.rhs.value), (T.I64, 122))
        self.assertEqual(self.let_init(f, "e").ty, T.ArrayType(T.U8, 2))
        self.expect("""
            fn g(x: u8, y: i64) bool {
                let a = ['a', x]                    // <- T001
                let b: u8 = 'a'                     // <- T001
                let c: i64 = b'a'                   // <- T001
                let d = x == 'z'                    // <- T007
                y == 'z'                            // <- T007
            }
            """)

    def test_aggregates(self):
        prog = self.ok("""
            fn f(t: (i32, bool), xs: [3]u8, r: &[2]i64) i64 {
                let a = (1, true, 2.5)
                let b: (u8, i64) = (1, 2)
                let c = [1, 2, 3]
                let d: [2]u16 = [7, 8]
                let e = [0] ** 16
                let (g, h) = t
                let k = xs[2]
                let m = xs.len
                let n = r[1]
                let s: []u8 = &xs
                let u = xs[1..3]
                n
            }
            """)
        f = self.fn(prog, "f")
        self.assertEqual(self.let_init(f, "a").ty, T.TupleType((T.I32, T.BOOL, T.F64)))
        self.assertEqual(self.let_init(f, "b").ty, T.TupleType((T.U8, T.I64)))
        self.assertEqual(self.let_init(f, "c").ty, T.ArrayType(T.I32, 3))
        self.assertEqual(self.let_init(f, "d").ty, T.ArrayType(T.U16, 2))
        e = self.let_init(f, "e")
        self.assertIsInstance(e, hir.HArrayRepeat)
        self.assertEqual((e.ty, e.count), (T.ArrayType(T.I32, 16), 16))
        k = self.let_init(f, "k")
        self.assertIsInstance(k, hir.HIndex)
        self.assertEqual((k.ty, k.index.value), (T.U8, 2))
        m = self.let_init(f, "m")
        self.assertIsInstance(m, hir.HIntLit)
        self.assertEqual((m.ty, m.value), (T.USIZE, 3))
        n = self.let_init(f, "n")
        self.assertIsInstance(n, hir.HIndex)
        self.assertIsInstance(n.base, hir.HDeref)  # auto-deref through `&[2]i64`
        s = self.let_init(f, "s")
        self.assertIsInstance(s, hir.HMakeSlice)
        self.assertEqual((s.start, s.length), (0, 3))
        u = self.let_init(f, "u")
        self.assertIsInstance(u, hir.HMakeSlice)
        self.assertEqual((u.ty, u.start, u.length), (T.SliceType(T.U8), 1, 2))
        lets = [s2 for s2 in f.body.stmts if isinstance(s2, hir.HLet)]
        pats = [s2.pattern for s2 in lets if isinstance(s2.pattern, hir.HPatTuple)]
        self.assertEqual(len(pats), 1)

    def test_pointers(self):
        prog = self.ok("""
            fn f(p: *mut i32, x: &i32) bool {
                let a: *i32 = p
                let b: ?*i32 = a
                let c: ?*mut i32 = null
                let d = x as *i32
                var buf = [1u8, 2]
                let e = unsafe { buf.ptr }
                let g = unsafe { "s".ptr }
                let h = unsafe { p.add(2) }
                let k = unsafe { @bit_cast(u32, 1.0f32) }
                b == null
            }
            """)
        f = self.fn(prog, "f")
        a = self.let_init(f, "a")
        self.assertIsInstance(a, hir.HCoerce)
        self.assertEqual(a.kind, "ptr")
        self.assertEqual(self.let_init(f, "b").ty, T.RawPtrType(T.I32, False, True))
        self.assertIsInstance(self.let_init(f, "c"), hir.HNullLit)
        self.assertIsInstance(self.let_init(f, "d"), hir.HCast)
        e = self.let_init(f, "e").tail
        self.assertIsInstance(e, hir.HRawAddr)
        self.assertEqual(e.ty, T.RawPtrType(T.U8, True))  # `var` array: `*mut u8`
        g = self.let_init(f, "g").tail
        self.assertEqual(g.ty, T.RawPtrType(T.U8, False))  # behind `&`: `*u8`
        h = self.let_init(f, "h").tail
        self.assertEqual((h.op, h.ty), ("ptr_add", T.RawPtrType(T.I32, True)))
        self.assertIsInstance(self.let_init(f, "k").tail, hir.HBitCast)

    def test_validator_on_phase2a_corpus(self):
        """Every phase-2a run test passes sema with valid HIR."""
        import os
        root = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "run")
        names = ["int_widths", "floats", "chars_bools", "never_positions", "tuples", "arrays",
                 "slices_strings", "raw_pointers", "bit_cast_unsafe"]
        for name in names:
            with open(os.path.join(root, name + ".charmi"), encoding="utf-8") as fh:
                text = fh.read()
            prog, diags = front(text)
            self.assertFalse(diags.has_errors, name + ": " + diags.render("short"))
            self.assertEqual(HirValidator().program(prog), [], name)
            for fn in prog.functions:
                for x in iter_exprs(fn.body):
                    self.assertNotIsInstance(x.ty, (T.ComptimeIntType, T.ComptimeFloatType), name)

    def test_never_in_aggregates_diverges(self):
        # A statement whose always-evaluated operand diverges makes the block
        # diverge (decisions D-063), so no tail is needed.
        self.ok("""
            fn f() i32 {
                let t = (1, return 2)
            }
            fn g(a: i32) i32 {
                let xs = [a, return 3]
            }
            fn h(a: i32) i32 {
                a +% return 4
            }
            """)
        self.expect("""
            fn f(c: bool) i32 {
                let t = (1, if c { return 2 } else { 3 })
            }                                       // <- T001
            """)

    def test_rejections(self):
        # Phase 3b (D-119): a runtime index is P005 on CIR, after sema (the
        # type errors here keep lowering from running); a constant index
        # past the end is P005 in sema.
        self.expect("""
            fn f(xs: [3]i32, i: usize, s: []u8, p: ?*u8) void {
                let a = xs[i]
                let b = xs[3]                       // <- P005
                let c = s[0]
                let d = 'λ' as u8                   // <- T004
                let e = 1.0 % 2.0                   // <- T007
                let g = unsafe { *p }               // <- T007
                let h = *s.ptr                      // <- U001 U001
                let k = (1, 2).2                    // <- N003
                let (m, n) = (1, 2, 3)              // <- T016
            }
            """)


# ---------------------------------------------------------------------------
# lowering


class LoweringTests(unittest.TestCase):
    def test_cir_shapes(self):
        cprog = lower_src(self, """
            fn f(t: (i32, bool), xs: [3]u8) u8 {
                var ys = [0u8] ** 4
                ys[1] = xs[2]
                let s: []u8 = &ys
                let n = s.len
                let (a, b) = t
                let e = t == (1, true)
                let w = unsafe { @bit_cast(i8, ys[1]) }
                let p = unsafe { ys.ptr }
                ys[1]
            }
            """)
        text = cir_text(cprog, "f")
        self.assertIn("repeat_array", text)
        self.assertIn("[2]", text)  # ProjIndex in a place
        self.assertIn("make_slice", text)
        self.assertIn("raw_addr", text)
        self.assertIn("bit_cast", text)
        self.assertIn("make_tuple", text)
        self.assertIn(".1", text)
        # Tuple equality is elementwise, combined with `and` (D-059).
        self.assertIn("eq copy", text)
        self.assertIn("and copy", text)

    def test_tuple_eq_three_elements(self):
        cprog = lower_src(self, """
            fn f(a: (i32, u8, bool), b: (i32, u8, bool)) bool { a != b }
            """)
        text = cir_text(cprog, "f")
        self.assertEqual(text.count("= ne "), 3)
        self.assertEqual(text.count("= or "), 2)

    def test_linear_tuple_and_array_lowering(self):
        cprog = lower_src(self, """
            const Tk = linear struct {
                id: u32,
                pub fn new(id: u32) Tk { Tk { id: id } }
                pub fn eat(self: Tk) u32 {
                    let Tk { id } = self
                    id
                }
            }
            fn f() u32 {
                let pair = (Tk.new(1), Tk.new(2))
                let (a, b) = pair
                let arr = [Tk.new(3), Tk.new(4)]
                let c = arr[0]
                let d = arr[1]
                a.eat() +% b.eat() +% c.eat() +% d.eat()
            }
            """)
        diags = Diagnostics()
        linearity.check_program(cprog, diags)
        borrow.check_program(cprog, diags)
        self.assertEqual(diags.items, [])


# ---------------------------------------------------------------------------
# CIR checkers


class CheckerTests(unittest.TestCase):
    PRE = """
        const Tk = linear struct {
            id: u32,
            pub fn new(id: u32) Tk { Tk { id: id } }
            pub fn eat(self: Tk) u32 {
                let Tk { id } = self
                id
            }
        }
        """

    def test_array_elements_are_separate_nodes(self):
        codes = check_src(self.PRE + """
            fn f(flag: bool) u32 {
                let arr = [Tk.new(1), Tk.new(2), Tk.new(3)]
                let a = arr[2]
                if flag {
                    let b = arr[0]
                    let c = arr[1]
                    return a.eat() +% b.eat() +% c.eat()
                }
                let d = arr[1]
                a.eat() +% d.eat()
            }
            """)
        self.assertEqual(sorted(c for c, _ in codes), ["L001"])  # arr[0] not consumed

    def test_affine_array_elements(self):
        codes = check_src("""
            fn f(a: &mut i32, b: &mut i32) void {
                let refs = [a, b]
                let x = refs[0]
                let y = refs[0]
                *y = 1
            }
            """)
        self.assertEqual([c for c, _ in codes], ["L002"])

    def test_slice_keeps_array_borrowed(self):
        codes = check_src("""
            fn f() usize {
                var xs = [1, 2, 3]
                let s = xs[..]
                xs[2] = 0
                s.len
            }
            fn g() usize {
                var xs = [1, 2, 3]
                let n = xs[..].len
                xs[2] = 0
                n
            }
            """)
        self.assertEqual(codes, [("B002", 5)])

    def test_raw_addr_creates_no_loan(self):
        codes = check_src("""
            fn f() i32 {
                var xs = [1, 2, 3]
                let p = unsafe { xs.ptr }
                xs[0] = 5
                unsafe { *p }
            }
            fn g() i32 {
                var x = 1
                let m = &mut x
                let p = unsafe { (&x as *i32) }
                *m
            }
            """)
        self.assertEqual(codes, [("B001", 11)])  # `&x` (shared) while `m` is live

    def test_opaque_array_parts(self):
        # Arrays of more than MAX_TRACKED_ARRAY_LEN non-copyable elements are
        # one node (D-057, D-064): assigning a part needs the whole array
        # live (L002 otherwise) and does not revive it; a free part of a live
        # array may be overwritten; a linear part may not (L005).
        n = T.MAX_TRACKED_ARRAY_LEN + 1
        codes = check_src(self.PRE + f"""
            fn dup(p: [{n}]Tk) ([{n}]Tk, [{n}]Tk) {{
                var big = p
                let a = big
                big[0] = Tk.new(9)
                (a, big)
            }}
            fn free_part(p: [{n}](Tk, u8)) [{n}](Tk, u8) {{
                var big = p
                big[0].1 = 7
                big
            }}
            fn linear_part(p: [{n}]Tk) [{n}]Tk {{
                var big = p
                big[1] = Tk.new(3)
                big
            }}
            fn affine(p: [{n}]&mut i32, x: &mut i32) void {{
                var ms = p
                let a = ms
                ms[0] = x
            }}
            """)
        self.assertEqual(sorted(codes), [("L002", 14), ("L002", 15), ("L002", 30), ("L005", 24)])

    def test_untracked_deep_part_move_is_d003(self):
        # Nesting deeper than linearity.MAX_NODE_DEPTH is one node: moving a
        # part out of it is D003, an implementation limit (D-064).
        depth = linearity.MAX_NODE_DEPTH
        ty = "(Tk, Tk)"
        val = "(Tk.new(1), Tk.new(2))"
        for _ in range(depth):
            ty = "(" + ty + ",)"
            val = "(" + val + ",)"
        path = ".0" * depth
        codes = check_src(self.PRE + f"""
            fn f() u32 {{
                let t: {ty} = {val}
                let x = t{path}.0
                x.eat()
            }}
            """)
        self.assertIn(("D003", 13), codes)


# ---------------------------------------------------------------------------
# codegen


class CodegenShapeTests(unittest.TestCase):
    def test_float_ops_have_no_fast_math(self):
        ir = ir_of(self, """
            fn f(a: f64, b: f32) bool {
                let c = a * 2.0 + a / 3.0 - a
                let d = -b
                c != a and d < b
            }
            """)
        for op in ("fadd", "fsub", "fmul", "fdiv", "fneg", "fcmp une", "fcmp olt"):
            self.assertIn(op, ir)
        for flag in ("fast", "nnan", "ninf", "nsz", "arcp", "contract", "reassoc"):
            self.assertNotIn(" " + flag + " ", ir)

    def test_geps_are_inbounds_only_when_proven(self):
        # Spec 8.3, D-123: raw pointer arithmetic is never `inbounds`; a
        # constant element of an array and a slice start proven at most the
        # length are.
        ir = ir_of(self, """
            fn f(p: *u32, xs: [4]u8) u8 {
                let q = unsafe { p.add(3).sub(1) }
                let s = xs[1..3]
                xs[2]
            }
            """, analyze=True)
        lines = [l for l in ir.splitlines() if "getelementptr" in l]
        raw = [l for l in lines if "getelementptr i32" in l]
        self.assertEqual(len(raw), 2, ir)
        for l in raw:
            self.assertNotIn("inbounds", l)
        self.assertTrue(any("inbounds [4 x i8]" in l for l in lines), ir)
        self.assertTrue(any("getelementptr inbounds i8" in l for l in lines), ir)

    def test_string_literal_is_nul_terminated_global(self):
        ir = ir_of(self, """
            fn f() []u8 { "abc" }
            """)
        self.assertIn('c"abc\\00"', ir)
        self.assertIn("{ptr, i64}", ir.replace(" ", "").replace("{ptr,i64}", "{ptr, i64}"))

    def test_repeat_is_a_loop(self):
        ir = ir_of(self, """
            fn f() [4096]u8 { [7u8] ** 4096 }
            """)
        self.assertIn("phi", ir)
        self.assertIn("icmp ult i64", ir)
        self.assertIn("getelementptr [1 x i8]", ir)
        self.assertNotIn("insertvalue [4096", ir)

    def test_large_aggregates_stay_in_memory(self):
        # D-065: no first-class LLVM value of an aggregate larger than
        # codegen.INDIRECT_BYTES: copies are memmove, params are pointers the
        # callee copies, results go through a leading sret pointer.
        ir = ir_of(self, """
            fn bump(xs: [4096]u8) [4096]u8 {
                var ys = xs
                ys[0] = 1
                ys
            }
            fn f() u8 {
                let a = [0u8] ** 4096
                let b = bump(a)
                let c = (b, 1u8)
                c.0[0]
            }
            """)
        self.assertIn("llvm.memmove.p0.p0.i64", ir)
        self.assertIn("llvm.memcpy.p0.p0.i64", ir)
        self.assertIn("define internal void @\"charmi.bump\"(ptr %\"sret\", ptr", ir)
        self.assertNotIn("load [4096 x i8]", ir)
        self.assertNotIn("store [4096 x i8]", ir)
        self.assertNotIn("insertvalue {[4096 x i8]", ir)
        small = ir_of(self, """
            fn id(xs: [4]u8) [4]u8 { xs }
            """)
        self.assertIn("define internal [4 x i8] @\"charmi.id\"([4 x i8]", small)

    def test_zero_sized_repeat_has_no_loop(self):
        ir = ir_of(self, """
            fn f() usize { let a = [{}] ** 4611686018427387904
                a.len }
            """)
        self.assertNotIn("phi", ir)

    def test_bit_cast_store_uses_destination_alignment(self):
        ir = ir_of(self, """
            fn f(v: u128) u64 { unsafe { @bit_cast([2]u64, v)[1] } }
            fn g(p: *u8) [2]u32 { unsafe { @bit_cast([2]u32, p) } }
            """)
        # The i128 goes into `[2 x i64]` memory (align 8), the pointer's
        # address into `[2 x i32]` memory (align 4).
        casts = [l.strip() for l in ir.splitlines() if l.strip().startswith("store i128 %")
                 or l.strip().startswith("store i64 %")]
        self.assertTrue(any(l.startswith("store i128") and l.endswith("align 8") for l in casts), casts)
        self.assertTrue(any(l.startswith("store i64") and l.endswith("align 4") for l in casts), casts)
        for l in casts:
            self.assertFalse(l.endswith("align 16"), l)

    def test_f32_literal_rounds_once(self):
        # D-056: `1.00000005960464477550f32` is just above the f32 midpoint
        # 1 + 2**-24; rounding through f64 lands on the midpoint and then on 1.0.
        self.assertEqual(struct_bits(sema.decimal_to_f32("1.00000005960464477550")), 0x3F800001)
        self.assertEqual(struct_bits(sema.decimal_to_f32("16777217")), 0x4B800000)  # tie: even
        self.assertEqual(struct_bits(sema.decimal_to_f32("3.4028235e38")), 0x7F7FFFFF)
        self.assertTrue(math.isinf(sema.decimal_to_f32("3.40282356779733661637539395458142568448e38")))
        self.assertEqual(struct_bits(sema.decimal_to_f32("1.401298464324817e-45")), 1)
        self.assertEqual(sema.decimal_to_f32("7e-46"), 0.0)

    def test_float_constants(self):
        ir = ir_of(self, """
            fn f() f32 { 0.1f32 }
            fn g() f64 { 1e308 * 10.0 }
            """)
        self.assertIn("0x3fb99999a0000000", ir)  # 0.1 rounded to f32 precision
        self.assertIn("0x7ff0000000000000", ir)  # folded to +inf (IEEE, no trap)


def struct_bits(v: float) -> int:
    return sema.f32_bits(v)


if __name__ == "__main__":
    unittest.main()
