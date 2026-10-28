"""Unit tests for the slice-2b review fixes.

Covers: pointer payloads of tagged enums in codegen; layouts and kind
queries that stay linear in the type depth (cached layouts, one visit per
nominal type); inhabitedness in exhaustiveness and reachability (D-073);
the batched usefulness check and the T023 reporting rule (D-074); L006 at
the `_` of a destructuring pattern; the `.Variant` line-start help (D-075);
nested `T` to `?T` (D-076); variant `let` patterns with a diverging
initializer (D-077); `== None` (D-078); and the no-cascade rule for calls
whose receiver or method failed.
"""

from __future__ import annotations

import random
import unittest

from charmi0 import cir, codegen, hir, lower, patterns
from charmi0 import types as T

from tests.unit.test_phase2b import all_diags, checked, fn_named, front, lower_src
from tests.unit.test_sema import iter_exprs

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


def codes(diags) -> list[str]:
    out = []
    for d in diags.items:
        out.append(d.code)
    return out


def spans_of(diags, code: str) -> list[tuple[int, int]]:
    out = []
    for d in diags.items:
        if d.code == code:
            out.append((d.span.line, d.span.col))
    return out


def empty_enum(name: str = "Void") -> T.EnumType:
    return T.EnumType(name)


# ---------------------------------------------------------------------------
# codegen: pointer payloads


class PointerPayloadCodegenTests(unittest.TestCase):
    def ir_of(self, text: str) -> str:
        ir_text = codegen.generate(lower_src(self, text), codegen.Options())
        codegen.parse_and_verify(ir_text)
        return ir_text

    def test_reference_payload_in_a_result(self):
        ir_text = self.ir_of("""
            fn f(x: &u32) u8!&u32 { Ok(x) }
            fn g(r: u8!&u32) u32 { match r { Ok(p) => *p, Err(e) => e as u32 } }
            """)
        self.assertIn("{i8, [1 x i64]}", ir_text)

    def test_raw_pointer_payload_and_nested_niche(self):
        self.ir_of("""
            const P = enum { Ptr(*u8), Nil }
            fn f(p: *u8) P { P.Ptr(p) }
            fn g(p: ?*u8) ??*u8 { p }
            fn h(x: &u32) ??&u32 { Some(Some(x)) }
            fn k(xs: []u8) u8!?&u8 { Ok(xs.get(0)) }
            """)


# ---------------------------------------------------------------------------
# types: layouts and kinds stay linear in the depth


class DeepTypeTests(unittest.TestCase):
    def test_deep_option_chain(self):
        t: T.Type = T.U32
        i = 0
        while i < 300:
            t = T.make_option(t)
            i += 1
        # Each level adds a 4-byte tag slot in front of a 4-aligned payload.
        self.assertEqual(T.size_of(t), 4 + 4 * 300)
        self.assertEqual(T.align_of(t), 4)
        self.assertFalse(T.is_linear(t))

    def test_shared_struct_fields_at_every_level(self):
        tk = T.StructType("Tk", declared_linear=True)
        tk.fields = [T.StructField("id", T.U32)]
        prev = T.StructType("D0")
        prev.fields = [T.StructField("a", T.make_option(T.U8)), T.StructField("t", T.make_option(tk))]
        i = 1
        while i <= 60:
            st = T.StructType(f"D{i}")
            st.fields = [T.StructField("a", T.make_option(prev)), T.StructField("b", T.make_option(prev))]
            prev = st
            i += 1
        # 2^60 paths through the type, 62 distinct struct and option types.
        self.assertGreater(T.size_of(prev), 1 << 60)
        self.assertTrue(T.is_linear(prev))
        self.assertFalse(T.contains_ref(prev))
        self.assertFalse(T.contains_mut_ref(prev))
        self.assertFalse(patterns.inhabited(prev) is False)
        self.assertIsNotNone(prev.layout_info)

    def test_struct_field_order_is_a_copy(self):
        st = T.StructType("S")
        st.fields = [T.StructField("a", T.U8), T.StructField("b", T.U64)]
        order = T.struct_field_order(st)
        self.assertEqual(order, [1, 0])
        order.append(7)
        self.assertEqual(T.struct_field_order(st), [1, 0])


# ---------------------------------------------------------------------------
# patterns: inhabitedness (D-073), batched usefulness (D-074)


def wild(ty):
    return hir.HPatWild(None, ty)


def variant(ty, k, sub=None):
    return hir.HPatVariant(None, ty, k, sub)


def lit(v, ty=T.BOOL):
    return hir.HPatLit(None, ty, v)


class InhabitedTests(unittest.TestCase):
    def test_inhabited(self):
        void = empty_enum()
        self.assertFalse(patterns.inhabited(void))
        self.assertFalse(patterns.inhabited(T.NEVER))
        self.assertTrue(patterns.inhabited(T.make_option(void)))
        self.assertFalse(patterns.inhabited(T.TupleType((void, T.U32))))
        only = T.EnumType("Only")
        only.variants = [T.EnumVariant("A", void)]
        self.assertFalse(patterns.inhabited(only))
        self.assertTrue(patterns.inhabited(T.ArrayType(void, 0)))
        self.assertFalse(patterns.inhabited(T.ArrayType(void, 2)))
        self.assertTrue(patterns.inhabited(T.RefType(void, False)))
        self.assertTrue(patterns.inhabited(T.RawPtrType(void, False)))

    def test_uninhabited_variants_are_optional(self):
        void = empty_enum()
        res = T.make_result(T.U32, void)
        self.assertIsNone(patterns.missing_pattern([variant(res, T.OK_VARIANT, wild(T.U32))], res))
        self.assertEqual(patterns.missing_pattern([], res), "_")
        self.assertEqual(patterns.missing_pattern([variant(res, T.ERR_VARIANT, wild(void))], res), "Ok(_)")
        self.assertEqual(patterns.unreachable_alternatives(
            [variant(res, T.OK_VARIANT, wild(T.U32)), variant(res, T.ERR_VARIANT, wild(void))], res), [])
        self.assertEqual(patterns.unreachable_alternatives([wild(res), variant(res, T.ERR_VARIANT, wild(void))], res),
                         [1])
        opt = T.make_option(void)
        self.assertIsNone(patterns.missing_pattern([variant(opt, T.NONE_VARIANT)], opt))
        self.assertEqual(patterns.missing_pattern([variant(opt, T.SOME_VARIANT, wild(void))], opt), "None")
        tup = T.TupleType((void, T.U32))
        self.assertIsNone(patterns.missing_pattern([], tup))
        self.assertEqual(patterns.unreachable_alternatives([hir.HPatTuple(None, tup, [wild(void), wild(T.U32)])],
                                                           tup), [])

    def test_witness_skips_uninhabited_variants(self):
        void = empty_enum()
        e = T.EnumType("Shape")
        e.variants = [T.EnumVariant("Dot", None), T.EnumVariant("Gone", void), T.EnumVariant("Line", T.U32)]
        self.assertEqual(patterns.missing_pattern([variant(e, 0)], e), "Shape.Line(_)")


class UsefulnessTests(unittest.TestCase):
    def test_one_arm_per_column_is_fast(self):
        # (true, _, ...), (false, _, ...), (_, true, ...), ... over 24 columns:
        # all but the first two arms are unreachable.  Splitting every
        # complete column would take 2^24 steps.
        n = 24
        tt = T.TupleType(tuple([T.BOOL] * n))
        alts = []
        c = 0
        while c < n:
            for v in (1, 0):
                elems = []
                i = 0
                while i < n:
                    elems.append(lit(v) if i == c else wild(T.BOOL))
                    i += 1
                alts.append(hir.HPatTuple(None, tt, elems))
            c += 1
        self.assertEqual(patterns.unreachable_alternatives(alts, tt), list(range(2, 2 * n)))
        self.assertIsNone(patterns.missing_pattern(alts, tt))

    def test_many_alternatives_are_fast(self):
        # 4 x 1024 distinct alternatives of a 10-column bool tuple.
        n = 10
        tt = T.TupleType(tuple([T.BOOL] * n))
        alts = []
        rep = 0
        while rep < 4:
            m = 0
            while m < (1 << n):
                elems = []
                i = 0
                while i < n:
                    elems.append(lit((m >> i) & 1))
                    i += 1
                alts.append(hir.HPatTuple(None, tt, elems))
                m += 1
            rep += 1
        self.assertEqual(patterns.unreachable_alternatives(alts, tt), list(range(1024, 4096)))

    def test_matches_brute_force(self):
        """Usefulness and exhaustiveness agree with enumerating values; for
        reachability an empty enum has one value only a wildcard matches
        (D-073), for exhaustiveness none."""
        void = empty_enum("Nv")
        tri = T.EnumType("Tri")
        tri.variants = [T.EnumVariant("A", None), T.EnumVariant("B", T.BOOL), T.EnumVariant("C", void)]
        types = [T.BOOL, T.make_option(T.BOOL), T.make_result(T.BOOL, T.make_option(T.BOOL)),
                 T.TupleType((T.BOOL, T.make_option(T.BOOL))), void, T.make_option(void),
                 T.make_result(T.BOOL, void), T.TupleType((void, T.BOOL)), tri,
                 T.TupleType((tri, T.BOOL, T.make_option(T.make_option(T.BOOL))))]
        rng = random.Random(7)
        it = 0
        while it < 600:
            ty = rng.choice(types)
            pats = []
            k = rng.randint(0, 6)
            while len(pats) < k:
                pats.append(gen_pattern(rng, ty, 0))
            ghosts = values_of(ty, True)
            real = values_of(ty, False)
            dead = []
            j = 0
            while j < len(pats):
                useful = False
                for v in ghosts:
                    if pattern_matches(pats[j], v) and not any(pattern_matches(q, v) for q in pats[:j]):
                        useful = True
                if not useful:
                    dead.append(j)
                j += 1
            self.assertEqual(patterns.unreachable_alternatives(pats, ty), dead, str(ty))
            exhaustive = all(any(pattern_matches(q, v) for q in pats) for v in real)
            self.assertEqual(patterns.missing_pattern(pats, ty) is None, exhaustive, str(ty))
            it += 1


GHOST = ("ghost",)


def values_of(ty, ghosts: bool) -> list:
    if isinstance(ty, T.BoolType):
        return [0, 1]
    if isinstance(ty, T.EnumType):
        if len(ty.variants) == 0:
            return [GHOST] if ghosts else []
        out = []
        k = 0
        while k < len(ty.variants):
            pt = ty.variants[k].payload
            if pt is None:
                out.append(("v", k, None))
            else:
                for pv in values_of(pt, ghosts):
                    out.append(("v", k, pv))
            k += 1
        return out
    assert isinstance(ty, T.TupleType)
    combos: list = [()]
    for e in ty.elems:
        nxt = []
        for c in combos:
            for ev in values_of(e, ghosts):
                nxt.append(c + (ev,))
        combos = nxt
    return combos


def gen_pattern(rng: random.Random, ty, depth: int):
    if rng.random() < 0.25 or depth > 3:
        return wild(ty)
    if isinstance(ty, T.BoolType):
        return lit(rng.randint(0, 1))
    if isinstance(ty, T.EnumType):
        if len(ty.variants) == 0:
            return wild(ty)
        k = rng.randrange(len(ty.variants))
        pt = ty.variants[k].payload
        sub = None if pt is None else gen_pattern(rng, pt, depth + 1)
        return variant(ty, k, sub)
    assert isinstance(ty, T.TupleType)
    elems = []
    for e in ty.elems:
        elems.append(gen_pattern(rng, e, depth + 1))
    return hir.HPatTuple(None, ty, elems)


def pattern_matches(p, v) -> bool:
    if patterns.is_wild(p):
        return True
    if v == GHOST:
        return False
    if isinstance(p, hir.HPatLit):
        return p.value == v
    if isinstance(p, hir.HPatVariant):
        if v[1] != p.variant:
            return False
        return p.sub is None or pattern_matches(p.sub, v[2])
    assert isinstance(p, hir.HPatTuple)
    i = 0
    while i < len(p.elems):
        if not pattern_matches(p.elems[i], v[i]):
            return False
        i += 1
    return True


# ---------------------------------------------------------------------------
# sema: reporting rules and coercions


class SemaReviewTests(unittest.TestCase):
    def test_one_t023_per_unreachable_arm(self):
        _, diags = front("""
            fn f(t: (bool, bool)) u32 {
                match t {
                    _ => 0,
                    (true | false, true | false) => 1,
                }
            }
            const C = enum { R, G, B }
            fn g(c: C) u32 {
                match c {
                    .R => 0,
                    .G | .R | .B | .R => 1,
                }
            }
            """)
        # One for the whole arm of f; in g the two `.R` alternatives.
        self.assertEqual(codes(diags), ["T023", "T023", "T023"])
        self.assertEqual(spans_of(diags, "T023"), [(5, 9), (12, 14), (12, 24)])

    def test_variant_named_binding_does_not_cascade(self):
        _, diags = front("""
            const Color = enum { Red, Green }
            fn f(c: Color) u32 { match c { Red => 1, Green => 2 } }
            """)
        self.assertEqual(codes(diags), ["T016", "T016"])

    def test_no_n006_after_a_failed_receiver(self):
        _, diags = front("""
            fn f() i32 {
                let v = nope
                v.truncate(i32)
            }
            fn g(x: f64) u8 { x.truncate(u8) }
            fn h() i32 { nope2(i32, ?u8) }
            fn k() i32 { (return 3).truncate(i32) }
            """)
        self.assertEqual(codes(diags), ["N001", "T015", "N001"])

    def test_nested_option_coercion(self):
        prog = checked(self, """
            fn f(v: u8) ??u8 {
                let x: ??u8 = 5
                v
            }
            """)
        f = fn_named(prog, "f")
        lets = [s for s in f.body.stmts if isinstance(s, hir.HLet)]
        init = lets[0].init
        self.assertIsInstance(init, hir.HMakeEnum)
        self.assertIsInstance(init.payload, hir.HMakeEnum)
        self.assertIsInstance(init.payload.payload, hir.HIntLit)
        self.assertEqual(init.payload.payload.ty, T.U8)
        self.assertIsInstance(f.body.tail, hir.HMakeEnum)

    def test_eq_none_on_a_nullable_pointer(self):
        prog = checked(self, """
            fn f(p: ?*u8) bool { p == None and None != p }
            """)
        nulls = [x for x in iter_exprs(fn_named(prog, "f").body) if isinstance(x, hir.HNullLit)]
        self.assertEqual(len(nulls), 2)
        _, diags = front("""
            fn g(o: ?u32) bool { o == None }
            """)
        self.assertEqual(codes(diags), ["T007"])
        self.assertIn("is_none()", diags.items[0].help)

    def test_line_start_variant_help(self):
        _, diags = front("""
            const Color = enum { Red, Green }
            fn a(b: bool) Color {
                if b { return .Green }
                .Red
            }
            """)
        self.assertEqual(codes(diags), ["T014"])
        self.assertEqual(diags.items[0].span.line, 5)
        self.assertIn("(.Red)", diags.items[0].help)

    def test_variant_let_with_a_diverging_initializer(self):
        checked(self, """
            const W = enum { Only(u32) }
            fn f() u32 {
                let W.Only(x) = return 1
                x
            }
            """)
        _, diags = front("""
            fn g() u32 {
                let Some(a) = return 1
                a
            }
            """)
        self.assertEqual(codes(diags), ["T016"])
        self.assertIn("`None` is not covered", diags.items[0].message)


# ---------------------------------------------------------------------------
# lowering + linearity: L006 at the `_`


class WildPartTests(unittest.TestCase):
    def test_destructure_records_wild_spans(self):
        cprog = lower_src(self, TICKET + """
            fn f(p: (Ticket, u32)) u32 {
                let (t, _) = p
                t.redeem()
            }
            """)
        f = None
        for fn in cprog.functions:
            if fn.name == "f":
                f = fn
        self.assertIsNotNone(f)
        found = []
        for b in f.reachable_blocks:
            for inst in b.insts:
                if isinstance(inst, cir.Destructure):
                    found.append(sorted(inst.wild_spans.keys()))
        self.assertEqual(found, [[1]])

    def test_one_l006_per_arm_at_the_wildcard(self):
        diags = all_diags(TICKET + """
            fn f(p: (Ticket, u32)) u32 {
                match p {
                    (_, 0) => 0,
                    (_, n) => n,
                }
            }
            """)
        self.assertEqual(sorted(spans_of(diags, "L006")), [(13, 22), (14, 22)])


if __name__ == "__main__":
    unittest.main()
