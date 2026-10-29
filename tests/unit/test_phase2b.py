"""Unit tests for slice 2b (enums, match, Option/Result, `?`).

Covers the contracts the corpus tests rely on: enum layout in ``types``
(tag, payload area, the ``?&T`` niche) and its agreement with LLVM; the
pattern-matrix algorithm (``patterns``: witnesses, unreachable
alternatives); sema's HIR (``HMakeEnum`` for spec 3.4's ``T`` to ``?T``,
``?*T`` as a pointer, the ``?`` desugaring, ``is_some`` as a by-reference
match, D-040 name resolution in patterns, Option/Result memoization);
lowering's CIR (``Discriminant`` tests, the untested last alternative,
payload moves and ``Destructure(variant)``, reference bindings,
``IndexRef``, ``OverflowOp``); the checkers' enum rules (D-070) and contract
checks; codegen shapes; and -O2 results of the new run tests.
Decisions D-067..D-072.
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import textwrap
import unittest

import llvmlite.binding as llvm

from charmi0 import cir, codegen, hir, linearity, lower, parser, patterns, resolve, sema
from charmi0 import types as T
from charmi0.diagnostics import Diagnostics, SourceFile

from tests.unit.test_lower import Verifier
from tests.unit.test_sema import HirValidator, iter_exprs

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

TICKET = """
const Ticket = linear struct {
    id: u32,
    pub fn new(id: u32) Ticket { Ticket { id: id } }
    pub fn redeem(self: Ticket) u32 {
        let Ticket { id } = self
        id
    }
}
"""


def front(text: str):
    src = SourceFile("p2b.charmi", textwrap.dedent(text))
    diags = Diagnostics()
    module = parser.parse(src, diags)
    scope = resolve.resolve(module, diags)
    prog = sema.check(module, scope, diags)
    return prog, diags


def checked(tc: unittest.TestCase, text: str) -> hir.HProgram:
    prog, diags = front(text)
    tc.assertFalse(diags.has_errors, diags.render("short"))
    problems = HirValidator().program(prog)
    tc.assertEqual(problems, [])
    return prog


def lower_src(tc: unittest.TestCase, text: str) -> cir.Program:
    prog = checked(tc, text)
    diags = Diagnostics()
    cprog = lower.lower_program(prog, diags)
    tc.assertFalse(diags.has_errors, diags.render("short"))
    for f in cprog.functions:
        Verifier(tc, f).run()
    return cprog


def all_diags(text: str) -> Diagnostics:
    """Front end, lowering and the three CIR checkers (when sema succeeded:
    linearity, borrow and, from phase 3a, the range analysis)."""
    from charmi0 import borrow, ranges
    prog, diags = front(text)
    if diags.has_errors:
        return diags
    cprog = lower.lower_program(prog, diags)
    linearity.check_program(cprog, diags)
    borrow.check_program(cprog, diags)
    ranges.check_program(cprog, diags)
    return diags


def messages(diags: Diagnostics, code: str) -> list[str]:
    out = []
    for d in diags.items:
        if d.code == code:
            out.append(d.message)
    return out


def fn_named(prog, name: str):
    for f in prog.functions:
        if f.name == name:
            return f
    raise AssertionError(f"no function {name}")


def insts(fn: cir.Function) -> list:
    out = []
    for b in fn.reachable_blocks:
        for i in b.insts:
            out.append(i)
    return out


# ---------------------------------------------------------------------------
# types.py: layout (decisions D-067)


class LayoutTests(unittest.TestCase):
    def test_tag_and_payload_area(self):
        opt_u8 = T.make_option(T.U8)
        self.assertEqual((T.size_of(opt_u8), T.align_of(opt_u8)), (2, 1))
        opt_u32 = T.make_option(T.U32)
        self.assertEqual((T.size_of(opt_u32), T.align_of(opt_u32)), (8, 4))
        lay = T.enum_layout(opt_u32)
        self.assertEqual((lay.unit_bits, lay.units, lay.payload_offset), (32, 1, 4))
        res = T.make_result(T.U64, T.U8)
        self.assertEqual((T.size_of(res), T.align_of(res)), (16, 8))
        opt_wide = T.make_option(T.I128)
        self.assertEqual((T.size_of(opt_wide), T.align_of(opt_wide)), (32, 16))
        opt_void = T.make_option(T.VOID)
        self.assertEqual((T.size_of(opt_void), T.enum_layout(opt_void).units), (1, 0))

    def test_explicit_tag_type(self):
        e = T.EnumType("Wide", tag_type=T.U32)
        e.variants = [T.EnumVariant("A", None), T.EnumVariant("B", None)]
        self.assertEqual((T.size_of(e), T.align_of(e)), (4, 4))
        e2 = T.EnumType("Mixed", tag_type=T.U16)
        e2.variants = [T.EnumVariant("A", T.U8), T.EnumVariant("B", T.ArrayType(T.U8, 3))]
        # tag (2 bytes), payload area of 3 bytes at alignment 1 -> 5, rounded to 6
        self.assertEqual((T.size_of(e2), T.align_of(e2)), (6, 2))

    def test_niche_for_references_and_nullable_pointers(self):
        opt_ref = T.make_option(T.RefType(T.U8, False))
        self.assertTrue(opt_ref.niche)
        self.assertEqual((T.size_of(opt_ref), T.align_of(opt_ref)), (8, 8))
        self.assertTrue(T.make_option(T.RefType(T.U8, True)).niche)
        self.assertFalse(T.make_option(T.U64).niche)
        nullable = T.RawPtrType(T.U8, False, True)
        self.assertTrue(T.is_niche(nullable))
        self.assertTrue(T.is_option(nullable))
        self.assertEqual(T.variant_payload(nullable, T.SOME_VARIANT), T.RawPtrType(T.U8, False))
        self.assertIsNone(T.variant_payload(nullable, T.NONE_VARIANT))

    def test_kinds(self):
        tk = T.StructType("Tk", declared_linear=True)
        tk.fields = [T.StructField("id", T.U32)]
        self.assertTrue(T.is_linear(T.make_option(tk)))
        self.assertTrue(T.is_linear(T.make_result(T.U32, tk)))
        self.assertFalse(T.is_linear(T.make_option(T.U32)))
        self.assertTrue(T.is_affine(T.make_option(T.RefType(T.U8, True))))
        self.assertTrue(T.is_copyable(T.make_option(T.RefType(T.U8, False))))

    def test_names(self):
        self.assertEqual(str(T.make_option(T.U8)), "?u8")
        e = T.EnumType("E")
        self.assertEqual(str(T.make_result(T.U32, e)), "E!u32")
        self.assertEqual(str(T.make_option(T.make_result(T.U32, e))), "?(E!u32)")

    def test_layout_matches_llvm(self):
        tm = codegen.create_target_machine(codegen.Options())
        td = tm.target_data
        prog = cir.Program([], [], [])
        gen = codegen.ModuleGen(prog, codegen.Options(), tm.triple, str(td))
        big = T.EnumType("Big")
        big.variants = [T.EnumVariant("A", T.U8), T.EnumVariant("B", T.ArrayType(T.U64, 20)),
                        T.EnumVariant("C", None)]
        big.tag_type = T.U8
        cases = [T.make_option(T.U8), T.make_option(T.U32), T.make_result(T.U64, T.U8),
                 T.make_option(T.I128), T.make_option(T.VOID), big, T.make_option(T.RefType(T.U8, False)),
                 T.make_option(T.TupleType((T.U8, T.F64))), T.TupleType((T.make_option(T.U16), T.U8))]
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


# ---------------------------------------------------------------------------
# patterns.py (decisions D-068)


class PatternMatrixTests(unittest.TestCase):
    def setUp(self):
        self.opt_bool = T.make_option(T.BOOL)

    def some(self, sub):
        return hir.HPatVariant(None, self.opt_bool, T.SOME_VARIANT, sub)

    def lit(self, v, ty=T.BOOL):
        return hir.HPatLit(None, ty, v)

    def test_witness_names_a_missing_pattern(self):
        none = hir.HPatVariant(None, self.opt_bool, T.NONE_VARIANT, None)
        self.assertEqual(patterns.missing_pattern([self.some(self.lit(1)), none], self.opt_bool), "Some(false)")
        self.assertEqual(patterns.missing_pattern([self.some(hir.HPatWild(None, T.BOOL))], self.opt_bool), "None")
        self.assertIsNone(patterns.missing_pattern([self.some(self.lit(1)), self.some(self.lit(0)), none],
                                                   self.opt_bool))
        self.assertIsNone(patterns.missing_pattern([hir.HPatWild(None, self.opt_bool)], self.opt_bool))
        self.assertEqual(patterns.missing_pattern([], self.opt_bool), "_")

    def test_integers_need_a_wildcard_unless_8_bit_and_complete(self):
        lits = [self.lit(0, T.I32), self.lit(1, T.I32), self.lit(3, T.I32)]
        self.assertEqual(patterns.missing_pattern(lits, T.I32), "2")
        all_u8 = []
        v = 0
        while v < 256:
            all_u8.append(self.lit(v, T.U8))
            v += 1
        self.assertIsNone(patterns.missing_pattern(all_u8, T.U8))
        self.assertEqual(patterns.missing_pattern(all_u8[1:], T.U8), "0")

    def test_tuples_and_structs(self):
        tt = T.TupleType((T.BOOL, T.BOOL))
        p1 = hir.HPatTuple(None, tt, [self.lit(1), hir.HPatWild(None, T.BOOL)])
        p2 = hir.HPatTuple(None, tt, [hir.HPatWild(None, T.BOOL), self.lit(1)])
        self.assertEqual(patterns.missing_pattern([p1, p2], tt), "(false, false)")
        st = T.StructType("P")
        st.fields = [T.StructField("a", T.BOOL), T.StructField("b", T.U8)]
        sp = hir.HPatStruct(None, st, st, [self.lit(1), hir.HPatWild(None, T.U8)])
        self.assertEqual(patterns.missing_pattern([sp], st), "P { a: false, b: _ }")

    def test_unreachable_alternatives(self):
        wild = hir.HPatWild(None, self.opt_bool)
        none = hir.HPatVariant(None, self.opt_bool, T.NONE_VARIANT, None)
        alts = [self.some(self.lit(1)), wild, none, self.some(self.lit(1))]
        self.assertEqual(patterns.unreachable_alternatives(alts, self.opt_bool), [2, 3])
        self.assertEqual(patterns.unreachable_alternatives([self.some(hir.HPatWild(None, T.BOOL)),
                                                            self.some(self.lit(0))], self.opt_bool), [1])

    def test_empty_enum_is_exhaustive_without_arms(self):
        e = T.EnumType("Never", tag_type=T.U8)
        self.assertIsNone(patterns.missing_pattern([], e))

    def test_messages_through_sema(self):
        _prog, diags = front("""
            const Color = enum { Red, Green, Blue }
            fn f(c: Color, o: ?(Color!u8)) u32 {
                let a: u32 = match c { .Red => 1, .Green => 2 }
                let b: u32 = match o { Some(Ok(_)) => 1, None => 0 }
                a +% b
            }
            """)
        self.assertEqual(messages(diags, "T022"), [
            "`match` is not exhaustive: pattern `Color.Blue` is not covered",
            "`match` is not exhaustive: pattern `Some(Err(_))` is not covered",
        ])
        _prog, diags = front("""
            fn f(o: ?u32) u32 {
                let Some(x) = o
                x
            }
            """)
        self.assertEqual(messages(diags, "T016"), ["refutable pattern in `let`: `None` is not covered"])


# ---------------------------------------------------------------------------
# sema (decisions D-067..D-072)


class SemaShapeTests(unittest.TestCase):
    def test_value_to_option_coercion_is_make_enum(self):
        prog = checked(self, """
            fn f(x: u32) ?u32 {
                let a: ?u32 = 5
                if x > 3 { return x }
                a
            }
            """)
        body = fn_named(prog, "f").body
        makes = [h for h in iter_exprs(body) if isinstance(h, hir.HMakeEnum)]
        self.assertEqual(len(makes), 2)
        for m in makes:
            self.assertEqual(m.variant, T.SOME_VARIANT)
            self.assertEqual(m.ty.builtin, "Option")

    def test_option_instances_are_memoized(self):
        prog = checked(self, """
            fn f(a: ?u32, b: ?u32, r: u8!u32) ?u32 { a }
            """)
        f = fn_named(prog, "f")
        self.assertIs(f.params[0].ty, f.params[1].ty)
        self.assertIs(f.ret, f.params[0].ty)
        self.assertIn(f.params[0].ty, prog.enums)
        self.assertIn(f.params[2].ty, prog.enums)

    def test_nullable_pointer_variants_are_pointers(self):
        prog = checked(self, """
            fn f(p: *u8) ?*u8 {
                let none: ?*u8 = None
                if none == null { return Some(p) }
                none
            }
            """)
        exprs = iter_exprs(fn_named(prog, "f").body)
        self.assertFalse(any(isinstance(h, hir.HMakeEnum) for h in exprs))
        self.assertTrue(any(isinstance(h, hir.HNullLit) for h in exprs))
        self.assertTrue(any(isinstance(h, hir.HCoerce) and h.kind == "ptr" for h in exprs))

    def test_try_desugars_to_match_returning_at_the_question_mark(self):
        prog = checked(self, """
            const E = enum { Bad }
            fn g() E!u32 { Ok(1) }
            fn f() E!u32 {
                let v = g()?
                Ok(v)
            }
            """)
        f = fn_named(prog, "f")
        matches = [h for h in iter_exprs(f.body) if isinstance(h, hir.HMatch)]
        self.assertEqual(len(matches), 1)
        m = matches[0]
        self.assertEqual(m.ref_mode, "")
        self.assertEqual(m.match_span.file.text[m.match_span.start:m.match_span.end], "?")
        fail = m.arms[1].body
        self.assertIsInstance(fail, hir.HReturn)
        self.assertEqual(fail.span, m.match_span)
        self.assertIsInstance(fail.value, hir.HMakeEnum)
        self.assertIs(fail.value.ty, f.ret)

    def test_queries_are_by_reference_matches(self):
        prog = checked(self, TICKET + """
            fn f(o: ?Ticket) u32 {
                let held = o.is_some()
                match o { Some(t) => t.redeem(), None => 0 }
            }
            """)
        matches = [h for h in iter_exprs(fn_named(prog, "f").body) if isinstance(h, hir.HMatch)]
        self.assertEqual(matches[0].ref_mode, "")
        self.assertEqual(matches[1].ref_mode, "ref")
        self.assertEqual(matches[1].ty, T.BOOL)

    def test_reference_scrutinee_binds_references(self):
        prog = checked(self, """
            fn f(o: &mut ?u32, p: &?u32) void {
                match o { Some(v) => { *v = 1 }, None => {} }
                match p { Some(w) => {}, None => {} }
            }
            """)
        f = fn_named(prog, "f")
        v = [l for l in f.locals if l.name == "v"][0]
        w = [l for l in f.locals if l.name == "w"][0]
        self.assertEqual(v.ty, T.RefType(T.U32, True))
        self.assertEqual(w.ty, T.RefType(T.U32, False))

    def test_names_in_patterns(self):
        """D-040: a bare name that is a constant or a built-in variant in
        scope is that constant / variant; anything else binds."""
        prog = checked(self, """
            const MAX = 9
            fn f(x: u32, o: ?u32) u32 {
                let a: u32 = match x { MAX => 1, other => other }
                let b = match o { None => 0, Some(n) => n }
                a +% b
            }
            """)
        matches = [h for h in iter_exprs(fn_named(prog, "f").body) if isinstance(h, hir.HMatch)]
        self.assertIsInstance(matches[0].arms[0].pats[0], hir.HPatLit)
        self.assertIsInstance(matches[0].arms[1].pats[0], hir.HPatBind)
        self.assertIsInstance(matches[1].arms[0].pats[0], hir.HPatVariant)

    def test_or_patterns_expand_and_share_bindings(self):
        prog = checked(self, """
            fn f(r: u32!u32, p: (?u8, bool)) u32 {
                let a = match r { Ok(n) | Err(n) => n }
                let b: u32 = match p { (Some(1 | 2), true) => 1, _ => 0 }
                a +% b
            }
            """)
        matches = [h for h in iter_exprs(fn_named(prog, "f").body) if isinstance(h, hir.HMatch)]
        first = matches[0].arms[0].pats
        self.assertEqual(len(first), 2)
        self.assertIs(first[0].sub.local, first[1].sub.local)
        self.assertEqual(len(matches[1].arms[0].pats), 2)

    def test_checked_and_conversion_shapes(self):
        prog = checked(self, """
            fn f(a: u8, b: i32, xs: []u16) void {
                let c = a.checked_add(1)
                let d = u8.try_from(b)
                let e = b.truncate(u8)
                let g = xs.get(0)
                let h = xs.slice(0, 1)
                let k = u8.try_from(300)
                let m = 250u8.checked_add(10)
            }
            """)
        f = fn_named(prog, "f")
        tys = {}
        for loc in f.locals:
            tys[loc.name] = str(loc.ty)
        self.assertEqual((tys["c"], tys["d"], tys["e"], tys["g"], tys["h"]), ("?u8", "?u8", "u8", "?&u16", "?[]u16"))
        exprs = iter_exprs(f.body)
        self.assertTrue(any(isinstance(h, hir.HCheckedArith) for h in exprs))
        self.assertTrue(any(isinstance(h, hir.HIntConvert) and h.kind == "try_from" for h in exprs))
        # constant operands fold to `None`
        nones = [h for h in exprs if isinstance(h, hir.HMakeEnum) and h.variant == T.NONE_VARIANT]
        self.assertEqual(len(nones), 2)


# ---------------------------------------------------------------------------
# lowering (decisions D-068, D-070)


class LowerShapeTests(unittest.TestCase):
    def test_last_alternative_is_not_tested(self):
        cprog = lower_src(self, """
            const C = enum { A, B, D }
            fn f(c: C) u32 { match c { .A => 1, .B => 2, .D => 3 } }
            """)
        discs = [i for i in insts(fn_named(cprog, "f")) if isinstance(i, cir.Assign)
                 and isinstance(i.value, cir.Discriminant)]
        self.assertEqual(len(discs), 2)

    def test_payload_moves_and_variant_destructure(self):
        cprog = lower_src(self, TICKET + """
            fn f(r: Ticket!u32) u32 {
                match r { Ok(n) => n, Err(t) => t.redeem() }
            }
            """)
        text = cir.format_function(fn_named(cprog, "f"))
        self.assertIn("copy %r.0.<Ok>", text)
        self.assertIn("destructure %r.0 (as Ok)", text)
        self.assertIn("move %r.0.<Err>", text)
        self.assertNotIn("destructure %r.0 (as Err)", text)

    def test_reference_bindings_are_refs(self):
        cprog = lower_src(self, """
            fn f(o: &mut ?u32) void {
                match o { Some(v) => { *v = 1 }, None => {} }
            }
            """)
        refs = [i for i in insts(fn_named(cprog, "f")) if isinstance(i, cir.Assign) and isinstance(i.value, cir.Ref)]
        self.assertEqual(len(refs), 1)
        self.assertTrue(refs[0].value.mut)
        self.assertIsInstance(refs[0].value.place.proj[-1], cir.ProjVariant)

    def test_helpers_lower_to_explicit_tests(self):
        cprog = lower_src(self, """
            fn f(xs: []u8, a: u8) void {
                let g = xs.get(1)
                let c = a.checked_mul(3)
            }
            """)
        kinds = [type(i.value).__name__ for i in insts(fn_named(cprog, "f")) if isinstance(i, cir.Assign)]
        self.assertIn("IndexRef", kinds)
        self.assertIn("OverflowOp", kinds)
        self.assertIn("MakeEnum", kinds)


# ---------------------------------------------------------------------------
# CIR checkers (decision D-070)


class CheckerTests(unittest.TestCase):
    def test_destructure_of_a_linear_payload_variant_is_a_contract_violation(self):
        tk = T.StructType("Tk", declared_linear=True)
        tk.fields = [T.StructField("id", T.U32)]
        opt = T.make_option(tk)
        b = cir.FunctionBuilder("bad", "bad", T.VOID)
        o = b.new_local(opt, "param", name="o")
        b.emit(cir.Destructure(cir.Place(o.id), None, T.SOME_VARIANT))
        b.emit(cir.StorageDead(o.id))
        b.terminate(cir.Return(None))
        with self.assertRaises(ValueError):
            linearity.check_function(b.fn, Diagnostics())
        b2 = cir.FunctionBuilder("bad2", "bad2", T.VOID)
        o2 = b2.new_local(opt, "param", name="o")
        b2.emit(cir.Destructure(cir.Place(o2.id), None))  # no variant
        b2.terminate(cir.Return(None))
        with self.assertRaises(ValueError):
            linearity.check_function(b2.fn, Diagnostics())

    def test_moving_a_payload_consumes_the_enum(self):
        diags = all_diags(TICKET + """
            fn f(o: ?Ticket) u32 {
                let a = match o { Some(t) => t.redeem(), None => 0 }
                let b = match o { Some(t) => t.redeem(), None => 0 }
                a +% b
            }
            """)
        self.assertEqual([c for c, _ in diags.codes()], ["L002"])
        self.assertEqual(diags.items[0].message, "linear value `o` is matched after being consumed")

    def test_unit_variant_consumes_a_linear_enum_in_its_methods(self):
        diags = all_diags("""
            const L = linear enum {
                A, B(u32),
                pub fn done(self: Self) u32 { match self { .A => 0, .B(n) => n } }
            }
            """)
        self.assertFalse(diags.has_errors, diags.render("short"))

    def test_question_mark_reports_at_the_question_mark(self):
        diags = all_diags(TICKET + """
            const E = enum { Bad }
            fn g() E!u32 { Ok(1) }
            fn f() E!u32 {
                let t = Ticket.new(1)
                let v = g()?
                Ok(v +% t.redeem())
            }
            """)
        self.assertEqual([c for c, _ in diags.codes()], ["L001"])
        sp = diags.items[0].span
        self.assertEqual(sp.file.text[sp.start:sp.end], "?")


# ---------------------------------------------------------------------------
# codegen (decision D-067, D-072)


class CodegenShapeTests(unittest.TestCase):
    def ir_of(self, text: str) -> str:
        return codegen.generate(lower_src(self, text), codegen.Options())

    def test_reference_option_is_a_pointer(self):
        ir_text = self.ir_of("""
            fn f(o: ?&u8) u8 { match o { Some(r) => *r, None => 0 } }
            """)
        self.assertIn("define internal i8 @\"charmi.f\"(ptr", ir_text.replace("i8* ", "ptr "))
        self.assertIn("icmp eq", ir_text)

    def test_tagged_enum_is_tag_plus_payload_area(self):
        ir_text = self.ir_of("""
            fn f(o: ?u32) u32 { match o { Some(v) => v, None => 0 } }
            """)
        self.assertIn("{i8, [1 x i32]}", ir_text)

    def test_checked_ops_use_overflow_intrinsics(self):
        ir_text = self.ir_of("""
            fn f(a: u8, b: i64) bool {
                let x = a.checked_add(1)
                let y = b.checked_mul(2)
                x.is_some() and y.is_none()
            }
            """)
        self.assertIn("declare {i8, i1} @\"llvm.uadd.with.overflow.i8\"", ir_text)
        self.assertIn("declare {i64, i1} @\"llvm.smul.with.overflow.i64\"", ir_text)


class OptimizedRunTests(unittest.TestCase):
    """The phase-2b run tests print the same at -O2 as their expect-output
    (the harness builds at -O0)."""

    FILES = ["enums", "option_result", "linear_enums", "send_all", "no_panic_helpers",
             "enum_pointer_payloads", "deep_enum_nesting", "uninhabited_match", "variant_forms"]

    def test_o2_matches_expectations(self):
        sys.path.insert(0, os.path.join(ROOT, "tests"))
        try:
            import run_tests
        finally:
            sys.path.pop(0)
        with tempfile.TemporaryDirectory() as tmp:
            for name in self.FILES:
                path = os.path.join(ROOT, "tests", "run", name + ".charmi")
                with open(path, encoding="utf-8") as fh:
                    exp = run_tests.parse_expectations(fh.read())
                exe = os.path.join(tmp, name)
                build = subprocess.run([sys.executable, "-m", "charmi0", "build", path, "-O2", "-o", exe],
                                       cwd=ROOT, capture_output=True, text=True)
                self.assertEqual(build.returncode, 0, build.stderr)
                proc = subprocess.run([exe], capture_output=True, text=True)
                self.assertEqual(proc.stdout, exp.output, name)


class CorpusHirTests(unittest.TestCase):
    def test_new_run_tests_have_valid_hir(self):
        for name in OptimizedRunTests.FILES:
            path = os.path.join(ROOT, "tests", "run", name + ".charmi")
            with open(path, encoding="utf-8") as fh:
                text = fh.read()
            src = SourceFile(path, text)
            diags = Diagnostics()
            module = parser.parse(src, diags)
            scope = resolve.resolve(module, diags)
            prog = sema.check(module, scope, diags)
            self.assertFalse(diags.has_errors, diags.render("short"))
            self.assertEqual(HirValidator().program(prog), [], name)


if __name__ == "__main__":
    unittest.main()
