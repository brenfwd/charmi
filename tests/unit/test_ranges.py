"""Unit tests for charmi0/ranges.py: the interval analysis on CIR and the
no-panic arithmetic obligations P001-P004 (phase 3a; spec 5.2, 8.1 step 6,
8.3; decisions D-113..D-117).

* ``IntervalTests``: the lattice (join, meet, widen, narrow) and the
  transfer functions of every operator, the latter checked by brute force
  against every concrete value of small intervals;
* ``StateTests``: the copy-on-write states (a copy or a join never changes
  the states it was made from);
* ``SourceTests``: each interval source of spec 5.2, branch narrowing, loop
  widening and narrowing, the kill rules (``&mut`` borrows, calls, raw
  memory), and the diagnostics (codes, spans, notes, helps);
* ``CodegenTests``: ``nsw`` / ``nuw`` only on proven operations, no
  ``exact``, no ``llvm.assume``, unmasked shifts only when proven;
* ``PerformanceTests``: a 5,000-line function checks in under 5 s on an idle
  machine (the tests allow ``PERF_LIMIT`` CPU seconds for a loaded CI host).
"""

from __future__ import annotations

import textwrap
import time
import unittest

from charmi0 import borrow, cir, codegen, linearity, lower, parser, ranges, resolve, sema
from charmi0 import types as T
from charmi0.diagnostics import Diagnostics, SourceFile

from tests.unit.test_phase2b import fn_named
from tests.procs import performance  # noqa: E402


# ---------------------------------------------------------------------------
# Helpers


def analyze(tc: unittest.TestCase, text: str) -> tuple[cir.Program, Diagnostics]:
    """Front end (which must succeed but for P-codes), lowering, and the three
    CIR checkers; the diagnostics of all of them."""
    src = SourceFile("ranges.charmi", textwrap.dedent(text))
    diags = Diagnostics()
    module = parser.parse(src, diags)
    scope = resolve.resolve(module, diags)
    prog = sema.check(module, scope, diags)
    for d in diags.items:
        tc.assertIn(d.code, ("P001", "P002", "P003", "P004"), diags.render("short"))
    cprog = lower.lower_program(prog, diags)
    linearity.check_program(cprog, diags)
    borrow.check_program(cprog, diags)
    ranges.check_program(cprog, diags)
    return cprog, diags


def errors(diags: Diagnostics) -> list[tuple[str, int]]:
    out = []
    for d in diags.items:
        out.append((d.code, d.span.line))
    out.sort()
    return out


def sited_ops(fn: cir.Function) -> list[tuple[str, str, bool]]:
    """(operator as written, CIR op, proven) of every operation with a
    no-panic obligation, in block order."""
    out = []
    for b in fn.reachable_blocks:
        for inst in b.insts:
            if isinstance(inst, cir.Assign):
                rv = inst.value
                if (isinstance(rv, cir.BinOp) or isinstance(rv, cir.UnOp)) and rv.site is not None:
                    out.append((rv.site.text, rv.op, inst.proven))
    return out


def all_values(iv: tuple[int, int]) -> range:
    return range(iv[0], iv[1] + 1)


def small_intervals(lo: int, hi: int) -> list[tuple[int, int]]:
    out = []
    a = lo
    while a <= hi:
        b = a
        while b <= hi:
            out.append((a, b))
            b += 1
        a += 1
    return out


def trunc_div(a: int, b: int) -> int:
    q = abs(a) // abs(b)
    if (a < 0) != (b < 0):
        return -q
    return q


def wrap(v: int, bits: int, signed: bool) -> int:
    v = v & ((1 << bits) - 1)
    if signed and v >= 1 << (bits - 1):
        v -= 1 << bits
    return v


# ---------------------------------------------------------------------------
# The interval lattice and transfer functions


class IntervalTests(unittest.TestCase):
    def test_join_meet_subset(self):
        self.assertEqual(ranges.join_iv((0, 3), (5, 9)), (0, 9))
        self.assertEqual(ranges.join_iv((-4, 2), (-1, 1)), (-4, 2))
        self.assertEqual(ranges.join_iv(ranges.EMPTY, (2, 3)), (2, 3))
        self.assertEqual(ranges.join_iv((2, 3), ranges.EMPTY), (2, 3))
        self.assertEqual(ranges.meet_iv((0, 5), (3, 9)), (3, 5))
        self.assertTrue(ranges.is_empty(ranges.meet_iv((0, 2), (3, 9))))
        self.assertTrue(ranges.subset_iv((1, 2), (0, 2)))
        self.assertFalse(ranges.subset_iv((0, 3), (0, 2)))
        self.assertTrue(ranges.subset_iv(ranges.EMPTY, (0, 0)))

    def test_widen_jumps_to_the_type_bounds(self):
        u8 = (0, 255)
        self.assertEqual(ranges.widen_iv((0, 1), (0, 2), u8), (0, 255))  # the upper bound grew
        self.assertEqual(ranges.widen_iv((3, 9), (2, 9), u8), (0, 9))  # the lower one did
        self.assertEqual(ranges.widen_iv((0, 9), (2, 5), u8), (0, 9))  # nothing grew: stable
        self.assertEqual(ranges.widen_iv(ranges.EMPTY, (4, 4), u8), (4, 4))
        # Every widening chain is finite: at most two jumps per interval.
        cur = (0, 0)
        steps = 0
        k = 1
        while steps < 10:
            nxt = ranges.widen_iv(cur, ranges.join_iv(cur, (0, k)), u8)
            if nxt == cur:
                break
            cur = nxt
            k += 1
            steps += 1
        self.assertEqual(cur, (0, 255))
        self.assertLessEqual(steps, 2)

    def test_narrow_only_refines_widened_bounds(self):
        u8 = (0, 255)
        self.assertEqual(ranges.narrow_iv((0, 255), (0, 10), u8), (0, 10))  # widened bound: take the new
        self.assertEqual(ranges.narrow_iv((0, 20), (0, 10), u8), (0, 20))  # a finite bound is kept
        self.assertEqual(ranges.narrow_iv((0, 255), (3, 7), u8), (3, 7))  # both were at a bound
        self.assertEqual(ranges.narrow_iv((5, 255), (6, 7), u8), (5, 7))
        self.assertTrue(ranges.is_empty(ranges.narrow_iv((0, 255), ranges.EMPTY, u8)))
        # The result always contains the meet of the two (both are sound).
        for old in small_intervals(0, 6):
            for new in small_intervals(0, 6):
                n = ranges.narrow_iv(old, new, (0, 6))
                m = ranges.meet_iv(old, new)
                self.assertTrue(ranges.subset_iv(m, n), (old, new, n))

    def test_widen_then_narrow_recovers_a_loop_exit_bound(self):
        # `var i: u8 = 0; while i < 10 { i += 1 }`: the header sees [0, 0],
        # [0, 1], [0, 2], then widens to [0, 255]; one descending step
        # through the body (`i < 10` then `+ 1`) gives [0, 10] back.
        u8 = (0, 255)
        head = (0, 0)
        updates = 0
        while True:
            body = ranges.meet_iv(head, (0, 9))
            back = ranges.add_iv(body, (1, 1))
            new = ranges.join_iv(head, back)
            if updates >= ranges.WIDEN_DELAY:
                new = ranges.widen_iv(head, new, u8)
            if new == head:
                break
            head = new
            updates += 1
        self.assertEqual(head, (0, 255))
        body = ranges.meet_iv(head, (0, 9))
        head = ranges.narrow_iv(head, ranges.join_iv((0, 0), ranges.add_iv(body, (1, 1))), u8)
        self.assertEqual(head, (0, 10))
        self.assertEqual(ranges.meet_iv(head, (10, 255)), (10, 10))  # after the exit test

    def test_add_sub_mul_neg_are_exact(self):
        for a in small_intervals(-3, 3):
            for b in small_intervals(-3, 3):
                for op, f in (("add", ranges.add_iv), ("sub", ranges.sub_iv), ("mul", ranges.mul_iv)):
                    iv = f(a, b)
                    seen = set()
                    for x in all_values(a):
                        for y in all_values(b):
                            v = x + y if op == "add" else x - y if op == "sub" else x * y
                            seen.add(v)
                    self.assertEqual(iv, (min(seen), max(seen)), (op, a, b))
            self.assertEqual(ranges.neg_iv(a), (-a[1], -a[0]))

    def test_div_rem_contain_every_result(self):
        for a in small_intervals(-6, 6):
            for b in small_intervals(-4, 4):
                if b[0] <= 0 <= b[1]:
                    continue  # P002: never analyzed with such a divisor
                q = ranges.div_iv(a, b)
                r = ranges.rem_iv(a, b)
                for x in all_values(a):
                    for y in all_values(b):
                        qv = trunc_div(x, y)
                        self.assertTrue(q[0] <= qv <= q[1], (a, b, x, y, q))
                        rv = x - y * qv
                        self.assertTrue(r[0] <= rv <= r[1], (a, b, x, y, r))
        self.assertEqual(ranges.rem_iv((0, 1000), (10, 10)), (0, 9))  # `% 10`
        self.assertEqual(ranges.rem_iv((-50, 50), (7, 7)), (-6, 6))
        self.assertEqual(ranges.rem_iv((2, 5), (10, 10)), (2, 5))  # already below the divisor
        self.assertEqual(ranges.div_iv((0, 255), (2, 2)), (0, 127))

    def test_bitwise_ops_contain_every_result(self):
        for bits, signed in ((4, False), (4, True)):
            if signed:
                bound = (-(1 << (bits - 1)), (1 << (bits - 1)) - 1)
            else:
                bound = (0, (1 << bits) - 1)
            ivs = small_intervals(bound[0], bound[1])
            for a in ivs:
                for b in ivs:
                    and_r = ranges.and_iv(a, b, bound)
                    or_r = ranges.or_xor_iv(a, b, True, bound)
                    xor_r = ranges.or_xor_iv(a, b, False, bound)
                    for x in all_values(a):
                        for y in all_values(b):
                            self.assertTrue(and_r[0] <= (x & y) <= and_r[1], (a, b, x, y, and_r))
                            self.assertTrue(or_r[0] <= (x | y) <= or_r[1], (a, b, x, y, or_r))
                            self.assertTrue(xor_r[0] <= (x ^ y) <= xor_r[1], (a, b, x, y, xor_r))
        self.assertEqual(ranges.and_iv((0, 4294967295), (0x7f, 0x7f), (0, 4294967295)), (0, 0x7f))  # a mask

    def test_shifts_contain_every_result(self):
        for bits, signed in ((4, False), (4, True)):
            if signed:
                bound = (-(1 << (bits - 1)), (1 << (bits - 1)) - 1)
            else:
                bound = (0, (1 << bits) - 1)
            for a in small_intervals(bound[0], bound[1]):
                for s in small_intervals(0, bits - 1):
                    l = ranges.shl_iv(a, s, bound)
                    r = ranges.shr_iv(a, s)
                    for x in all_values(a):
                        for k in all_values(s):
                            lv = wrap(x << k, bits, signed)  # LLVM `shl` wraps
                            self.assertTrue(l[0] <= lv <= l[1], (a, s, x, k, l))
                            rv = x >> k  # `ashr` for signed, `lshr` for unsigned values
                            self.assertTrue(r[0] <= rv <= r[1], (a, s, x, k, r))
        self.assertEqual(ranges.shr_iv((0, 18446744073709551615), (40, 40)), (0, 16777215))
        self.assertEqual(ranges.shl_iv((0, 127), (0, 4), (0, 4294967295)), (0, 2032))

    def test_exclude_cuts_only_an_end(self):
        self.assertEqual(ranges.exclude((0, 255), (0, 0)), (1, 255))
        self.assertEqual(ranges.exclude((0, 255), (255, 255)), (0, 254))
        self.assertEqual(ranges.exclude((-5, 5), (0, 0)), (-5, 5))  # a hole in the middle: not representable
        self.assertTrue(ranges.is_empty(ranges.exclude((3, 3), (3, 3))))
        self.assertEqual(ranges.exclude((0, 9), (2, 4)), (0, 9))  # not a single value


# ---------------------------------------------------------------------------
# States


class StateTests(unittest.TestCase):
    def setUp(self) -> None:
        self.fb = cir.FunctionBuilder("f", "charmi.f", T.VOID)
        self.a = self.fb.new_local(T.U8, "user", "a").id
        self.b = self.fb.new_local(T.U8, "user", "b").id
        self.fr = ranges.FunctionRanges(self.fb.fn, Diagnostics())

    def test_copy_is_copy_on_write(self):
        st = ranges.State()
        self.fr.set_val(st, self.a, (), (0, 9))
        self.fr.set_val(st, self.b, (), (1, 1))
        cp = st.copy()
        self.assertIs(cp.vals[self.a], st.vals[self.a])  # shared until written
        self.fr.set_val(cp, self.a, (), (0, 3))
        self.assertEqual(st.vals[self.a][()], (0, 9))
        self.assertEqual(cp.vals[self.a][()], (0, 3))
        self.fr.set_val(st, self.b, (), (2, 2))  # the original lost ownership by copying
        self.assertEqual(cp.vals[self.b][()], (1, 1))
        self.fr.kill(cp, cir.Place(self.b))
        self.assertEqual(st.vals[self.b][()], (2, 2))
        self.assertNotIn(self.b, cp.vals)

    def test_join_never_changes_its_inputs(self):
        s1 = ranges.State()
        s2 = ranges.State()
        self.fr.set_val(s1, self.a, (), (0, 3))
        self.fr.set_val(s2, self.a, (), (5, 9))
        self.fr.set_val(s1, self.b, (), (7, 7))
        s2.vals[self.b] = s1.vals[self.b]
        s1.owned.discard(self.b)
        j = self.fr.join(s1, s2)
        self.assertEqual(j.vals[self.a][()], (0, 9))
        self.assertIs(j.vals[self.b], s1.vals[self.b])  # equal facts stay shared
        self.fr.set_val(j, self.b, (), (8, 8))
        self.fr.set_val(s1, self.a, (), (1, 1))
        self.assertEqual(s1.vals[self.b][()], (7, 7))
        self.assertEqual(s2.vals[self.b][()], (7, 7))
        self.assertEqual(j.vals[self.a][()], (0, 9))

    def test_empty_payload_is_no_contradiction(self):
        # D-118: a variant payload's EMPTY means "the enum holds another
        # variant"; meeting it with a payload interval is no contradiction.
        o = self.fb.new_local(T.make_option(T.U8), "user", "o").id
        payload = (ranges.variant_code(0),)
        st = ranges.State()
        self.fr.set_val(st, o, payload, (5, 5))
        self.assertTrue(self.fr.assume(st, {(o, payload): ranges.EMPTY}))
        self.assertEqual(st.vals[o][payload], ranges.EMPTY)
        st2 = ranges.State()
        self.fr.set_val(st2, self.a, (), (5, 5))
        self.assertFalse(self.fr.assume(st2, {(self.a, ()): (7, 9)}))  # a plain value: contradiction

    def test_near_join_matches_far_join(self):
        # D-118: states with one anchor join on their dirty entries only;
        # the result is the same as the full join of unrelated states.
        base = ranges.State()
        self.fr.set_val(base, self.a, (), (0, 9))
        self.fr.set_val(base, self.b, (), (3, 3))
        base.rebase()  # an anchor of its own: nothing dirty
        s1 = base.copy()
        s2 = base.copy()
        self.assertEqual(s1.anchor, s2.anchor)
        self.fr.set_val(s1, self.a, (), (0, 2))
        self.fr.set_val(s2, self.a, (), (5, 6))
        near = self.fr.join(s1, s2)
        self.assertEqual(near.anchor, s1.anchor)
        self.assertEqual(near.vdirty, {self.a})
        self.assertIs(near.vals[self.b], base.vals[self.b])  # untouched: shared
        far1 = ranges.State()
        far2 = ranges.State()
        for st, src in ((far1, s1), (far2, s2)):
            for local, d in src.vals.items():
                for key, iv in d.items():
                    self.fr.set_val(st, local, key, iv)
        far = self.fr.join(far1, far2)
        self.assertNotEqual(far.anchor, far1.anchor)
        self.assertEqual(near.vals, far.vals)
        self.assertEqual(near.vals[self.a][()], (0, 6))
        self.assertTrue(ranges.states_equal(near, self.fr.join(s1, s2)))
        s1.rebase()
        self.assertNotEqual(s1.anchor, s2.anchor)
        self.assertEqual(self.fr.join(s1, s2).vals, far.vals)

    def test_copy_classes_reroot(self):
        # The copies of a value stay linked when their root is reassigned.
        c = self.fb.new_local(T.U8, "user", "c").id
        st = ranges.State()
        self.fr.link_same(st, (self.b, ()), (self.a, ()))
        self.fr.link_same(st, (c, ()), (self.a, ()))
        self.fr.kill(st, cir.Place(self.a))
        self.assertEqual(st.same, {(c, ()): (self.b, ())})  # b is the root now
        self.fr.kill(st, cir.Place(self.b))
        self.assertEqual(st.same, {})

    def test_type_bounds_are_not_stored(self):
        st = ranges.State()
        self.fr.set_val(st, self.a, (), (0, 255))
        self.assertNotIn(self.a, st.vals)
        self.fr.set_val(st, self.a, (), (0, 300))  # clipped to the type
        self.assertNotIn(self.a, st.vals)


# ---------------------------------------------------------------------------
# The analysis on source programs


class SourceTests(unittest.TestCase):
    def accepts(self, text: str) -> cir.Program:
        cprog, diags = analyze(self, text)
        self.assertEqual(diags.items, [], diags.render("short"))
        return cprog

    def rejects(self, text: str, expected: list[tuple[str, int]]) -> Diagnostics:
        _cprog, diags = analyze(self, text)
        self.assertEqual(errors(diags), sorted(expected), diags.render("short"))
        return diags

    def test_literals_constants_and_declared_types(self):
        cprog = self.accepts("""
            const K: u32 = 1000
            fn f(a: u8, b: i8) u32 {
                let x = (a as u32) * K
                let y: i16 = (b as i16) * 2
                x + y.truncate(u32) % 7
            }
            """)
        self.assertEqual(sited_ops(fn_named(cprog, "f")), [("*", "mul", True), ("*", "mul", True),
                                                            ("%", "rem", False), ("+", "add", True)])

    def test_comparisons_narrow_both_operands_and_both_edges(self):
        self.accepts("""
            fn f(a: u32, b: u32) u32 {
                if a < 1000 and b <= a { a + b } else { 0 }
            }
            fn g(a: i32) i32 {
                if 10 > a and a >= -10 { a * a } else { 1 }
            }
            fn h(a: u8) u8 {
                if a > 200 { 0 } else { a + 55 }          // the else edge: a <= 200
            }
            fn k(a: u8) u8 {
                if a == 255 { 0 } else { a + 1 }          // != cuts an end
            }
            """)

    def test_or_and_negation(self):
        self.accepts("""
            fn f(a: u32) u32 {
                if a > 100 or a == 0 { 0 } else { (a - 1) * 1000 }
            }
            fn g(a: u32) u32 {
                if not (a >= 50) { a * 2 } else { 0 }
            }
            fn h(a: u8) u8 {
                let small = a < 100
                if small { a + 100 } else { 0 }
            }
            fn k(a: u8, b: u8) u8 {
                if not (a > 10 or b > 10) { a * b } else { 0 }
            }
            """)

    def test_while_condition_and_match_arms(self):
        self.accepts("""
            fn f(n: u32) u32 {
                var i: u32 = 0
                var s: u32 = 0
                while i < n and i < 1000 {
                    s = s +% i * i
                    i += 1
                }
                s
            }
            fn g(x: u32) u32 {
                match x {
                    0 => 7,
                    5 => x * 1000,
                    _ => x - 1,                           // x != 0 here
                }
            }
            fn h(x: ?u8) u8 {
                match x {
                    Some(255) => 0,
                    Some(v) => v + 1,
                    None => 0,
                }
            }
            """)

    def test_lengths_and_for_counters(self):
        cprog = self.accepts("""
            fn f(s: []u8) usize {
                let a = [1u8, 2, 3, 4]
                (a.len + 1) * (s.len + 1).min(1000)
            }
            fn g(n: u32) u32 {
                var t: u32 = 0
                for i in 0..n { t = t +% (i + 1) }
                for j in 3u32..10 { t = t +% j * j }
                for (k, x) in "abc".enumerate() { t = t +% (k + 1).truncate(u32) +% x as u32 }
                t
            }
            """)
        ops = sited_ops(fn_named(cprog, "g"))
        self.assertEqual([p for (_t, _o, p) in ops], [True, True, True])

    def test_min_max_clamp_rem_mask_shift_widening(self):
        self.accepts("""
            fn f(a: u32, b: u32, c: i32, d: u64, e: i64) u64 {
                let x = a.min(100) + b.min(200)
                let y = a.max(5) - 5
                let z = c.clamp(-10, 10) * 3
                let r = a % 10 + 1
                let m = (a & 0xff) * 2
                let s = (d >> 40) + 1
                let w = (r as u64) * 1000
                let q = e % 7 - 1
                (x + y.min(1)) as u64 + (z + 30).truncate(u64) + r as u64 + m as u64 + s + w + (q + 7).truncate(u64)
            }
            """)

    def test_checked_and_try_from_payloads(self):
        self.accepts("""
            fn f(a: u32, b: u32) u32 {
                match a.checked_add(b) {
                    Some(s) => s / 2 + 1,
                    None => 0,
                }
            }
            fn g(a: u64) u16 {
                match u8.try_from(a) {
                    Some(v) => (v as u16) * 2,
                    None => 0,
                }
            }
            fn h(a: u32) ?u32 {
                let v = u8.try_from(a)?
                Some(v as u32 + 1)
            }
            fn k(a: u8) u8 {
                let s = a.checked_add(10) ?? return 0
                s - 10
            }
            """)

    def test_arms_of_a_joined_enum_are_checked(self):
        # D-118 (phase 3a review): the arm of the variant a join left possible
        # is reachable and carries its obligations; the payload intervals of
        # both paths are joined.
        diags = self.rejects("""
            const E = enum { A(u8), B(u8) }
            fn f(c: bool, d: u8) u8 {
                var o: ?u8 = None
                if c { o = Some(5) }
                match o {
                    Some(v) => v + 250,
                    None => 100 / d,                      // P002
                }
            }
            fn g(c: bool, n: u8) u8 {
                let e = if c { E.A(5) } else { E.B(250) }
                let v = match e {
                    E.A(x) => x,
                    E.B(y) => y,
                }
                v + 10 + n.min(0)                         // P001: v may be 250
            }
            fn h(a: u8, b: u8) u8 {
                a.checked_add(b) ?? a - 1                 // P001: a may be 0
            }
            """, [("P002", 8), ("P001", 17), ("P001", 20)])
        self.assertIn("[5, 250]", [d for d in diags.items if d.span.line == 17][0].notes[0])

    def test_copies_narrow_their_whole_class(self):
        # D-113 / D-118: every copy of a value is narrowed by a test of any of
        # them, also a copy taken before the test, and tuple / struct fields
        # built from places.
        self.accepts("""
            const P = struct { a: u8, b: u8 }
            fn f(xs: []u8) usize {
                let n = xs.len
                if xs.len == 0 { return 0 }
                n - 1
            }
            fn g(x: u8) u8 {
                let y = x
                let z = y
                if z < 10 { y + x + 236 } else { 0 }
            }
            fn h(x: u8, y: u8, a: u8, b: u8) u8 {
                if a < 5 and b < 5 {
                    if (x, y) == (a, b) { return x * y + 230 }
                }
                0
            }
            fn k(x: u8, y: u8) u8 {
                let p = P { a: x, b: y }
                if p.a < 10 and p.b < 10 { x * y + 174 } else { 0 }
            }
            """)

    def test_shift_amount_messages(self):
        # Phase 3a review: a negative amount is not called "not less than the
        # bit width".
        diags = self.rejects("""
            fn f(x: u8, n: i32) u8 {
                let m: i32 = -1
                let a = x << m
                let b = if n < 0 { x >> n } else { 0 }
                let c = if n < 8 { x << n } else { 0 }
                a | b | c | x >> -1
            }
            """, [("P004", 4), ("P004", 5), ("P004", 6), ("P004", 7)])
        msgs = {}
        for d in diags.items:
            msgs[d.span.line] = d.message
        self.assertEqual(msgs[4], "shift amount -1 is negative")
        self.assertEqual(msgs[5], "shift amount is negative")
        self.assertEqual(msgs[6], "shift amount is not proven non-negative")
        self.assertEqual(msgs[7], "shift amount -1 is negative")  # sema's constant amount

    def test_widened_loop_counter_is_p001(self):
        diags = self.rejects("""
            fn f(a: u32) u32 {
                var n: u32 = 0
                loop {
                    if a == n { break }
                    n += 1
                }
                n
            }
            """, [("P001", 6)])
        d = diags.items[0]
        self.assertIn("`+=`", d.message)
        self.assertIn("[0, 4294967295]", d.notes[0])  # widened to the type bounds

    def test_narrowing_after_the_loop_exit(self):
        cprog = self.accepts("""
            fn f() u8 {
                var i: u8 = 0
                while i < 10 { i += 5 }
                i + 241                                   // i is 10..14
            }
            fn g(n: u32) u32 {
                var i = n
                while i > 0 { i -= 1 }
                i + 1                                     // i is 0
            }
            """)
        self.assertEqual(sited_ops(fn_named(cprog, "f")), [("+=", "add", True), ("+", "add", True)])
        self.rejects("""
            fn f() u8 {
                var i: u8 = 0
                while i < 10 { i += 5 }
                i + 242
            }
            """, [("P001", 5)])

    def test_narrowed_exits_reach_the_loops_after_them(self):
        # Each loop is narrowed as soon as it is stable, before its exit
        # states flow on: `i` is exactly 10 through the three later loops
        # (a global descending pass could not recover it there: [10, MAX]
        # is already a fixpoint of a loop that does not change `i`).
        cprog = self.accepts("""
            fn f(n: u32) u32 {
                var i: u32 = 0
                while i < 10 { i += 1 }
                var j = n
                while j > 0 { j -= 1 }
                var k: u32 = 0
                while k < n { k += 1 }
                for _ in 0..n { j = j +% 1 }
                i * 400000000 + j.min(1) + k.min(1)
            }
            fn g(n: u32) u32 {
                var t: u32 = 0
                var a: u32 = 0
                while a < 4 {
                    var b: u32 = 0
                    while b < 4 { b += 1 }
                    t = t +% b * 1000000000             // b is 4 here
                    a += 1
                }
                a * 1000000000                          // a is 4 here
            }
            """)
        ops = sited_ops(fn_named(cprog, "f"))
        self.assertEqual(ops[len(ops) - 3], ("*", "mul", True))

    def test_failed_narrowing_and_unsigned_decrement(self):
        self.rejects("""
            fn f(x: u8) u8 {
                if x < 10 { }
                x + 250                                   // no fact survives the join
            }
            fn g(x: u32) u32 {
                x - 1
            }
            fn h(a: u8, b: u8, c: u8) u8 {
                if a < c { b - a } else { 0 }             // a fact about `a` and `c` only
            }
            """, [("P001", 4), ("P001", 7), ("P001", 10)])

    def test_mut_borrows_and_calls_kill_facts(self):
        self.rejects("""
            fn bump(r: &mut u8) void { *r = 255 }
            const S = struct {
                x: u8,
                fn set(self: &mut S) void { self.x = 255 }
            }
            fn f() u8 {
                var x: u8 = 0
                bump(&mut x)
                x + 1
            }
            fn g(r: &mut u8) u8 {
                if *r < 10 {
                    bump(r)
                    *r + 250
                } else { 0 }
            }
            fn h() u8 {
                var s = S { x: 0 }
                s.set()
                s.x + 1
            }
            fn k() u8 {
                var x: u8 = 0
                var c = fn |&mut x| () void { x = 255 }
                c()
                x + 1
            }
            fn m() u8 {
                var a = [0u8, 0]
                for p in &mut a { *p = 255 }
                a[0] + 1
            }
            """, [("P001", 10), ("P001", 15), ("P001", 21), ("P001", 27), ("P001", 32)])

    def test_shared_references_keep_their_facts(self):
        cprog = self.accepts("""
            fn f(r: &u8) u8 {
                if *r < 10 { *r + 245 } else { 0 }
            }
            fn g(p: &(u8, u8)) u8 {
                if p.0 < 10 and p.1 < 10 { p.0 * p.1 } else { 0 }
            }
            fn h(x: u8) u8 {
                let y = x                                 // a copy: narrowing it narrows x
                if y < 10 { x + 245 } else { 0 }
            }
            """)
        self.assertEqual(sited_ops(fn_named(cprog, "f")), [("+", "add", True)])

    def test_reassignment_kills_facts_and_preds(self):
        self.rejects("""
            const S = struct { c: bool }
            fn f(n: u8) u8 {
                var x: u8 = n
                let c = x < 10
                x = 200
                if c { x + 100 } else { 0 }
            }
            fn g(n: u8) u8 {
                var x: u8 = n
                let s = S { c: x < 10 }
                x = 255
                if s.c { x + 1 } else { 0 }
            }
            fn h(n: u8) u8 {
                var x: u8 = n
                let y = x
                x = 250
                if y < 10 { x + 10 } else { 0 }
            }
            """, [("P001", 7), ("P001", 13), ("P001", 19)])

    def test_raw_memory_is_never_tracked(self):
        self.rejects("""
            fn f() u8 {
                var x: u8 = 0
                let p = &mut x as *mut u8
                unsafe { *p = 255 }
                x + 1
            }
            fn g() u8 {
                var a = [0u8, 1]
                let p = a.ptr
                unsafe { *(p as *mut u8) = 255 }
                a[0] + 1
            }
            """, [("P001", 6), ("P001", 12)])

    def test_dead_code_has_no_obligation(self):
        self.accepts("""
            fn f(a: u32) u32 {
                if a < 10 {
                    if a > 20 { return a * a * a * a }    // never runs
                }
                0
            }
            """)

    def test_division_obligations(self):
        diags = self.rejects("""
            fn f(a: u32, d: u32) u32 {
                if d == 0 { return 0 }
                a / d + a % d.max(1)
            }
            fn g(a: i32, d: i32) i32 {
                if d != 0 { a / d } else { 0 }            // P002: 0 is inside [MIN, MAX]
            }
            fn h(a: i32, d: i32) i32 {
                if d < 0 { a % d } else { 0 }             // P003: a may be MIN, d -1
            }
            fn k(a: i32, d: i32) i32 {
                if d < -1 { a / d } else if d > 0 { a % d } else if a > -100 { a / d.min(-1) } else { 0 }
            }
            fn m(a: u32, d: u32) u32 {
                a / d                                     // P002
            }
            """, [("P001", 4), ("P002", 7), ("P002", 16), ("P003", 10)])
        p2 = [d for d in diags.items if d.code == "P002" and d.span.line == 7][0]
        self.assertIn("`d > 0` or `d < 0`", " ".join(p2.notes))
        self.assertIn("checked_div", p2.help)
        p3 = [d for d in diags.items if d.code == "P003"][0]
        self.assertIn("i32", p3.message)
        self.assertIn("checked_rem", p3.help)

    def test_shift_obligations(self):
        diags = self.rejects("""
            fn f(a: u32, n: u32, k: u8) u32 {
                let x = if n < 32 { a << n } else { 0 }
                let y = a >> (k & 31)
                let z = a << (n % 32)
                x | y | z | a << n                        // P004
            }
            fn g(a: u64, n: i32) u64 {
                if n < 64 { a << n } else { 0 }           // P004: n may be negative
            }
            """, [("P004", 6), ("P004", 9)])
        d = [d for d in diags.items if d.span.line == 9][0]
        self.assertIn("[-2147483648, 63]", d.notes[0])
        self.assertIn("shl_wrapping", d.help)

    def test_negation(self):
        self.rejects("""
            fn f(x: i8) i8 { -x }
            fn g(x: i8) i8 { if x > -128 { -x } else { 0 } }
            """, [("P001", 2)])

    def test_p001_reports_the_operator_with_intervals_and_helps(self):
        diags = self.rejects("""
            fn f(a: u8, b: u8) u8 {
                let c = a.min(200)
                c + b
            }
            """, [("P001", 4)])
        d = diags.items[0]
        self.assertEqual(d.message, "`+` is not proven free of overflow")
        self.assertEqual((d.span.line, d.span.col, d.span.end - d.span.start), (4, 7, 1))
        self.assertIn("[0, 200] and [0, 255]", d.notes[0])
        self.assertIn("[0, 455]", d.notes[0])
        self.assertIn("`+%`", d.help)
        self.assertIn("checked_add", d.help)
        self.assertIn("saturating_add", d.help)

    def test_compound_assignment_keeps_sema_help(self):
        diags = self.rejects("""
            fn f(a: u32, b: u32) u32 {
                var v = a
                v *= b
                v
            }
            """, [("P001", 4)])
        d = diags.items[0]
        self.assertIn("`*=`", d.message)
        self.assertIn("`v = v *% b`", d.help)
        self.assertIn("saturating_mul", d.help)

    def test_defer_bodies_report_once(self):
        self.rejects("""
            extern "c" { fn printf(fmt: *u8, ...) i32 }
            fn f(n: u8) void {
                var x: u8 = 0
                defer { unsafe { printf("%d\\n".ptr, x + 1) } }
                if n == 3 { return }                      // x + 1 is proven on this exit,
                x = n                                     // not on the other one
            }
            """, [("P001", 5)])

    def test_saturating_and_wrapping_shifts_need_no_proof(self):
        self.accepts("""
            fn f(a: u8, b: i8, n: u32, m: i64) i32 {
                let s = a.saturating_add(200).saturating_mul(3).saturating_sub(7)
                let t = b.saturating_sub(100).saturating_mul(-3)
                let u = (a as u32).shl_wrapping(n).shr_wrapping(m)
                (s as i32) + (t as i32) + (u % 1000).truncate(i32)
            }
            """)

    def test_constant_receiver_of_a_wrapping_shift_is_i32(self):
        # The amount's type says nothing about the shifted value's (D-115,
        # D-116): a `u8` amount still shifts an `i32` constant.
        self.accepts("""
            fn f(k: u8) i32 { (1).shl_wrapping(k) }
            fn g(k: u64) i32 { (-1).shr_wrapping(k) }
            """)


# ---------------------------------------------------------------------------
# Codegen: flags only for proven operations (D-117)


class CodegenTests(unittest.TestCase):
    def ir(self, text: str) -> str:
        cprog, diags = analyze(self, text)
        self.assertEqual(diags.items, [], diags.render("short"))
        return codegen.generate(cprog, codegen.Options())

    def fn_ir(self, ir_text: str, name: str) -> str:
        start = ir_text.index(f"@\"charmi.{name}\"(")
        start = ir_text.rindex("define", 0, start)
        return ir_text[start:ir_text.index("\n}\n", start)]

    def test_nsw_nuw_only_when_proven(self):
        ir_text = self.ir("""
            fn s(a: i8) i32 { (a as i32) * 100 - 5 }
            fn u(a: u8) u32 { (a as u32) + 1 }
            fn w(a: u32, b: u32) u32 { a +% b *% a -% 1 }
            fn n(a: i8) i16 { -(a as i16) }
            pub fn main() i32 { 0 }
            """)
        s = self.fn_ir(ir_text, "s")
        self.assertIn("mul nsw i32", s)
        self.assertIn("sub nsw i32", s)
        self.assertNotIn("nuw", s)
        u = self.fn_ir(ir_text, "u")
        self.assertIn("add nuw i32", u)
        self.assertNotIn("nsw", u)
        w = self.fn_ir(ir_text, "w")
        self.assertNotIn("nsw", w)
        self.assertNotIn("nuw", w)
        self.assertIn("sub nsw i16 0", self.fn_ir(ir_text, "n"))
        self.assertNotIn(" exact ", ir_text)
        self.assertNotIn("llvm.assume", ir_text)

    def test_proven_shifts_are_unmasked(self):
        ir_text = self.ir("""
            fn p(a: u32, n: u32) u32 { if n < 32 { a << n } else { 0 } }
            fn q(a: u32, n: u64) u32 { a.shl_wrapping(n) }
            fn r(a: i16, n: u8) i16 { if n < 16 { a >> n } else { 0 } }
            pub fn main() i32 { 0 }
            """)
        p = self.fn_ir(ir_text, "p")
        self.assertIn("shl i32", p)
        self.assertNotIn("and i32", p)
        q = self.fn_ir(ir_text, "q")
        self.assertIn("and i64", q)  # shl_wrapping: the explicit mask, then a proven shift
        self.assertIn("trunc i64", q)
        self.assertEqual(q.count(" and "), 1)
        r = self.fn_ir(ir_text, "r")
        self.assertIn("zext i8", r)
        self.assertIn("ashr i16", r)
        self.assertNotIn("and i16", r)

    def test_divisions_are_never_exact(self):
        ir_text = self.ir("""
            fn d(a: u32) u32 { (a & 0xf0) / 16 }
            pub fn main() i32 { 0 }
            """)
        self.assertIn("udiv i32", ir_text)
        self.assertNotIn("exact", ir_text)


# ---------------------------------------------------------------------------
# Performance: linear-ish, no path enumeration


def big_function(lines: int) -> str:
    """A function of about ``lines`` lines mixing straight-line narrowing,
    loops, nested ``for`` loops and many values live to the end."""
    out = ["fn big(a: u32, b: u32) u32 {", "    var t: u32 = 0", "    var k: u32 = a % 100"]
    i = 0
    while len(out) < lines - 300:
        kind = i % 3
        if kind == 0:
            out.append(f"    let v{i} = a % {i % 50 + 2} + {i % 7}")
            out.append(f"    if v{i} < 40 {{ t = t +% v{i} * 2 }} else {{ t = t +% 1 }}")
        elif kind == 1:
            out.append(f"    var j{i}: u32 = 0")
            out.append(f"    while j{i} < 10 {{")
            out.append("        if k < 50 { k += 1 } else { k = 0 }")
            out.append(f"        j{i} += 1")
            out.append("    }")
            out.append(f"    t = t +% j{i} * 3 +% k")
        else:
            out.append(f"    for c{i} in 0u32..4 {{")
            out.append(f"        for q{i} in 0u32..c{i} {{")
            out.append(f"            if q{i} < 3 and k < 90 {{ k += q{i} + 1 }} else {{ k = 0 }}")
            out.append("        }")
            out.append("    }")
        i += 1
    j = 0
    while j < i and len(out) < lines - 1:
        if j % 3 == 0:
            out.append(f"    t = t +% (v{j} + 1)")  # every v is live until here
        j += 1
    while len(out) < lines - 1:
        out.append(f"    t = t +% {len(out)}")
    out.append("    t +% k")
    out.append("}")
    return "\n".join(out) + "\n"


def flags_function(n: int) -> str:
    """``n`` bool flags, each set in a branch (one pred each, about 4n
    lines), all tested at the end: so every pred is live to the end."""
    out = ["fn flags(x: u8) u32 {", "    var t: u32 = 0"]
    i = 0
    while i < n:
        out.append(f"    let x{i} = x +% {i % 200}")
        out.append(f"    var b{i} = false")
        out.append(f"    if x{i} < 10 {{ b{i} = true }}")
        i += 1
    i = 0
    while i < n:
        out.append(f"    if b{i} {{ t = t +% (x{i} + 245) as u32 }}")
        i += 1
    out.append("    t")
    out.append("}")
    return "\n".join(out) + "\n"


def copies_function(n: int) -> str:
    """``n`` values with a copy each, all live to the end (about 4n lines):
    ``n`` live copy links."""
    out = ["fn copies(x: u8) u32 {", "    var t: u32 = 0"]
    i = 0
    while i < n:
        out.append(f"    let y{i} = x +% {i % 200}")
        out.append(f"    let z{i} = y{i}")
        out.append(f"    if z{i} < 10 {{ t = t +% (y{i} + 1) as u32 }}")
        i += 1
    i = 0
    while i < n:
        out.append(f"    t = t +% z{i} as u32 +% y{i} as u32")
        i += 1
    out.append("    t")
    out.append("}")
    return "\n".join(out) + "\n"


def nested_function(depth: int, lines: int) -> str:
    """``depth`` nested `while` loops around ``lines`` lines of `if`s and
    `for`s over 60 values live to the end."""
    out = ["fn nest(a: u32) u32 {"]
    n = 60
    i = 0
    while i < n:
        out.append(f"    var v{i}: u32 = a % {i + 2}")
        i += 1
    d = 0
    while d < depth:
        out.append(f"    var o{d}: u8 = 0")
        out.append(f"    while o{d} < 2 {{")
        out.append(f"        o{d} += 1")
        d += 1
    k = 0
    while len(out) < lines - n - depth - 3:
        a = k * 7 % n
        b = k * 13 % n
        if k % 3 == 2:
            out.append(f"    for q{k} in 0u32..4 {{ v{b} = (v{b} % 100) + q{k} }}")
        else:
            out.append(f"    if v{a} < 1000 {{ v{b} = v{a} * 3 + 1 }} else {{ v{b} = v{b} % 1000 }}")
        k += 1
    d = 0
    while d < depth:
        out.append("    }")
        d += 1
    out.append("    var t: u32 = 0")
    i = 0
    while i < n:
        out.append(f"    t = t +% v{i}")
        i += 1
    out.append("    t")
    out.append("}")
    return "\n".join(out) + "\n"


# CPU-time ceiling for the stress tests below.  On an idle machine each takes
# about 1.5-2 s of range analysis; the quadratic behaviour they guard against
# took 31 s (D-118).  The ceiling leaves room for a CI host that other jobs
# saturate, where the same code measured 3.5-6.7 s.
PERF_LIMIT = 10.0


@performance
class PerformanceTests(unittest.TestCase):
    def test_a_5000_line_function_checks_quickly(self):
        # CPU time of this process (robust against a loaded machine).  The
        # range analysis is linear in the number of blocks times the number
        # of live narrowed values (here hundreds, live to the end), with no
        # path enumeration; the whole front end + checkers take about 2 s.
        text = big_function(5000)
        self.assertGreaterEqual(text.count("\n"), 4990)
        self.assertLess(self.check_alone(text), PERF_LIMIT)

    def check_alone(self, text: str, limit: float = PERF_LIMIT) -> float:
        # Process CPU time still inflates when other jobs saturate the
        # machine (shared caches, frequency scaling), so a run over the limit
        # is retried, up to three runs, and the fastest one counts.
        best = float("inf")
        for _ in range(3):
            cprog, diags = analyze(self, text)
            self.assertEqual(diags.items, [], diags.render("short"))
            t0 = time.process_time()
            ranges.check_program(cprog, Diagnostics())
            best = min(best, time.process_time() - t0)
            if best < limit:
                break
        return best

    def test_many_live_bool_facts(self):
        # Phase 3a review: 1,200 flags whose preds are all live to the end (a
        # 4,800-line function).  Joins, kills and prunes visit what changed
        # and the preds that mention it (D-118), not every live pred: about
        # 1.5 s, it was 31 s.
        text = flags_function(1200)
        self.assertGreaterEqual(text.count("\n"), 4800)
        self.assertLess(self.check_alone(text), PERF_LIMIT)

    def test_many_live_copies(self):
        # 1,600 live copy links (6,400 lines): the links are indexed by local.
        self.assertLess(self.check_alone(copies_function(1600)), PERF_LIMIT)

    def test_work_grows_with_the_loop_nesting_depth_not_more(self):
        # Every nested loop re-runs what it contains about once more: the
        # blocks transferred per block grow linearly with the nesting depth
        # (D-118), with no path enumeration.
        per_block = []
        for depth in (0, 2, 4):
            cprog, diags = analyze(self, nested_function(depth, 1200))
            self.assertEqual(diags.items, [], diags.render("short"))
            fn = fn_named(cprog, "nest")
            fr = ranges.FunctionRanges(fn, Diagnostics())
            fr.run()
            per_block.append(fr.flows / len(fn.reachable_blocks))
        self.assertLess(per_block[0], 3.0)
        self.assertLess(per_block[1], per_block[0] + 2 * 1.5)
        self.assertLess(per_block[2], per_block[0] + 4 * 1.5)

if __name__ == "__main__":
    unittest.main()
