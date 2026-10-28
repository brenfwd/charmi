"""Unit tests for the slice-2c review fixes (decisions D-082, D-083).

Covers: L010 and places behind references (reads, borrows, by-reference
matches and `&mut` field writes through a reference are not mentions; a
constant-folded `ts.len` still is; one report per span; names of places);
T025 for jumps that would run a nested `defer` inside a `defer` block, and
the resulting bound on the lowered size of nested defers; the B001 message
for an element reference of a `&mut` loop kept into a later iteration (the
hidden reference's ``referent``, the holder and where it was stored); S001
for an open range in a head; the N004 help for `&xs.enumerate()`.
"""

from __future__ import annotations

import textwrap
import unittest

from charmi0 import cir, hir, linearity, parser
from charmi0 import types as T
from charmi0.diagnostics import Diagnostics, SourceFile

from tests.unit.test_phase2c import TICKET, all_diags, checked, codes, front, lower_src


def line_of(text: str, needle: str) -> int:
    """1-based line of ``needle`` in the source ``front`` compiles (the
    TICKET prelude plus the dedented test text)."""
    full = textwrap.dedent(TICKET + text)
    lines = full.split("\n")
    i = 0
    while i < len(lines):
        if needle in lines[i]:
            return i + 1
        i += 1
    raise AssertionError(f"{needle!r} not in the source")


def cir_size(prog: cir.Program) -> int:
    n = 0
    for f in prog.functions:
        for b in f.reachable_blocks:
            n += len(b.insts) + 1
    return n


# ---------------------------------------------------------------------------
# L010 and references


class L010PlaceTests(unittest.TestCase):
    def test_reads_through_references_are_not_mentions(self):
        checked(self, """
            const Holder = linear struct {
                inner: Ticket,
                ts: [2]Ticket,
            }
            fn f(r: &Ticket, m: &mut Ticket, o: &?Ticket, h: &Holder, ts: &[2]Ticket) u32 {
                var s: u32 = 0
                defer { s = r.id }
                defer { let p = &r.id
                    s = *p }
                defer { m.id = s }
                defer { s = m.id +% m.peek() }
                defer {
                    match o {
                        Some(t) => { s = t.id },
                        None => {},
                    }
                }
                defer { s = h.inner.id +% h.ts[1].peek() }
                defer { let _n = h.ts.len  let _k = ts.len }
                for t in ts {
                    defer { s = s +% t.id }
                }
                s
            }
            """)

    def test_folded_len_still_names_the_array(self):
        text = """
            fn f(ts: [2]Ticket) u32 {
                defer { let _a = ts.len }
                var n: u32 = 0
                for t in ts { n = n +% t.redeem() }
                n
            }
            """
        _prog, diags = front(text)
        self.assertEqual(codes(diags), ["L010"])
        d = diags.items[0]
        self.assertEqual(d.message, "`defer` block mentions the linear value `ts`")
        self.assertEqual(d.span.line, line_of(text, "ts.len"))
        self.assertEqual([l.message for l in d.secondary], ["in this `defer`"])

    def test_one_report_per_span_and_place_names(self):
        text = """
            const Holder = linear struct {
                inner: Ticket,
                pub fn done(self: Holder) u32 {
                    let Holder { inner } = self
                    inner.redeem()
                }
            }
            fn f(h: Holder, p: *Ticket) u32 {
                var t = Ticket { id: 1 }
                var s: u32 = 0
                defer { t.id |= 1 }
                defer { s = h.inner.id }
                defer { unsafe { s = (*p).id } }
                t.redeem() +% h.done() +% s
            }
            """
        _prog, diags = front(text)
        self.assertEqual(codes(diags), ["L010", "L010", "L010"])
        msgs = [d.message for d in diags.items]
        self.assertEqual(msgs, ["`defer` block mentions the linear value `t`",
                                "`defer` block mentions the linear value `h.inner`",
                                "`defer` block mentions the linear value `*p`"])

    def test_moving_out_through_a_reference_is_still_rejected(self):
        _prog, diags = front("""
            fn f(r: &Ticket) u32 {
                defer { let _x = r.id  let _ = (*r).redeem() }
                0
            }
            """)
        self.assertEqual(codes(diags), ["L011"])


# ---------------------------------------------------------------------------
# T025 and the size of nested defers


def nested_defers(depth: int, jumps: bool) -> str:
    """``depth`` levels of `defer { for q in 0..2 { <next> ... } }`; with
    ``jumps`` each loop body also has a `break` and a `continue` after its
    nested defer (the review's exponential case)."""
    lines = ["fn f(c: u32) u32 {", "    var n: u32 = 0", "    {"]
    ind = "        "
    d = 0
    while d < depth:
        lines.append(ind + "defer {")
        lines.append(ind + "    for q" + str(d) + " in 0u32..2 {")
        ind = ind + "        "
        d += 1
    lines.append(ind + "n = n +% 1")
    d = depth - 1
    while d >= 0:
        ind = ind[:len(ind) - 8]
        if jumps:
            lines.append(ind + "        if c == q" + str(d) + " { break }")
            lines.append(ind + "        if c == q" + str(d) + " +% 1 { continue }")
        lines.append(ind + "    }")
        lines.append(ind + "}")
        d -= 1
    lines.append("        if c == 9 { return n }")
    lines.append("    }")
    lines.append("    n")
    lines.append("}")
    return "\n".join(lines) + "\n"


class NestedDeferJumpTests(unittest.TestCase):
    def test_t025_message_and_labels(self):
        text = """
            fn f(c: u32) u32 {
                var n: u32 = 0
                defer {
                    for q in 0u32..3 {
                        if c == q { break }
                        defer { n = n +% 1 }
                        for k in 0u32..2 { if k == c { continue } }
                        if c == q +% 1 { continue }
                    }
                }
                n
            }
            """
        _prog, diags = front(text)
        self.assertEqual(codes(diags), ["T025"])
        d = diags.items[0]
        self.assertEqual(d.message, "`continue` cannot run a nested `defer` inside a `defer` block")
        self.assertEqual(d.span.line, line_of(text, "q +% 1 { continue }"))
        self.assertEqual(len(d.secondary), 1)
        self.assertEqual(d.secondary[0].span.line, line_of(text, "defer { n = n +% 1 }"))
        self.assertIn("D-082", d.help)

    def test_jumps_in_ordinary_loops_are_fine(self):
        checked(self, """
            fn f(c: u32) u32 {
                var n: u32 = 0
                for q in 0u32..3 {
                    defer { n = n +% 1 }
                    if c == q { break }
                    if c == q +% 1 { continue }
                }
                n
            }
            """)

    def test_the_exponential_case_is_rejected(self):
        _prog, diags = front(nested_defers(6, True))
        self.assertEqual(codes(diags), ["T025"] * 10)

    def test_nested_defers_lower_to_linear_size(self):
        sizes = []
        for depth in (4, 8, 16):
            sizes.append(cir_size(lower_src(self, nested_defers(depth, False))))
        # Twice the nesting, about twice the code (each level is copied once
        # per copy of its enclosing deferred block).
        self.assertLess(sizes[1], sizes[0] * 3)
        self.assertLess(sizes[2], sizes[1] * 3)


# ---------------------------------------------------------------------------
# B001 for element references kept across iterations


class KeptElementBorrowTests(unittest.TestCase):
    def test_for_loop_names_the_array_and_the_holder(self):
        text = """
            fn f() i32 {
                var xs = [1, 2, 3]
                var z = 0
                var prev = &mut z
                for x in &mut xs {
                    *prev = *prev +% *x
                    prev = x
                }
                xs[0]
            }
            """
        diags = all_diags(text)
        self.assertEqual(codes(diags), ["B001"])
        d = diags.items[0]
        self.assertEqual(d.message, "cannot borrow `xs` for the next element while an element reference from "
                                    "an earlier iteration is still in use")
        self.assertNotIn("temporary", d.message + d.label)
        self.assertEqual(d.span.line, line_of(text, "for x in &mut xs"))
        self.assertEqual([(l.span.line, l.message) for l in d.secondary],
                         [(line_of(text, "prev = x"),
                           "the element reference of an earlier iteration is kept in `prev` here")])
        self.assertEqual(len(d.notes), 1)
        self.assertIn("`prev` is used later", d.notes[0])
        self.assertIn("D-080", d.help)

    def test_mut_param_iterable_is_named_through_the_deref(self):
        diags = all_diags("""
            fn g(xs: &mut [3]i32) i32 {
                var d = 2
                var keep = &mut d
                for x in xs {
                    if *x == 1 { keep = x }
                }
                *keep
            }
            """)
        self.assertEqual(codes(diags), ["B001"])
        self.assertIn("cannot borrow `*xs` for the next element", diags.items[0].message)

    def test_plain_loop_borrowing_again(self):
        text = """
            fn f() i32 {
                var v = 1
                var d = 2
                var keep = &mut d
                var i = 0
                while i < 3 {
                    let r = &mut v
                    if i == 1 { keep = r }
                    i = i +% 1
                }
                *keep
            }
            """
        diags = all_diags(text)
        self.assertEqual(codes(diags), ["B001"])
        d = diags.items[0]
        self.assertEqual(d.message, "cannot mutably borrow `v` again while the borrow from an earlier iteration "
                                    "is still in use")
        self.assertEqual([l.span.line for l in d.secondary], [line_of(text, "keep = r")])
        self.assertIsNone(d.help)

    def test_overwritten_holder_is_accepted(self):
        diags = all_diags("""
            fn f() i32 {
                var xs = [1, 2, 3]
                var dummy = 7
                var a: &mut i32 = &mut dummy
                for x in &mut xs {
                    a = x
                }
                *a = 5
                xs[2]
            }
            """)
        self.assertEqual(codes(diags), [])

    def test_place_name_uses_the_referent(self):
        b = cir.FunctionBuilder("f", "f", T.VOID)
        arr = T.ArrayType(T.I32, 3)
        tmp = b.new_local(T.RefType(arr, True), "temp")
        self.assertEqual(linearity.place_name(b.fn, cir.Place(tmp.id).deref()), "*temporary")
        tmp.referent = "xs"
        self.assertEqual(linearity.place_name(b.fn, cir.Place(tmp.id).deref()), "xs")
        tmp.referent = "*r"
        self.assertEqual(linearity.place_name(b.fn, cir.Place(tmp.id).deref()), "*r")
        self.assertEqual(linearity.place_name(b.fn, cir.Place(tmp.id)), "temporary")


# ---------------------------------------------------------------------------
# Heads: open ranges, `&xs.enumerate()`


class HeadDiagnosticTests(unittest.TestCase):
    def parse(self, text: str):
        src = SourceFile("h.charmi", textwrap.dedent(text))
        diags = Diagnostics()
        module = parser.parse(src, diags)
        return module, diags

    def test_open_range_in_a_for_head(self):
        module, diags = self.parse("""
            fn f() i32 {
                var n = 0
                for i in 0.. {
                    n = n +% i
                }
                n
            }
            """)
        self.assertEqual([(d.code, d.span.line, d.span.col) for d in diags.items], [("S001", 4, 15)])
        self.assertEqual(diags.items[0].message, "a `for` range needs an upper bound")
        self.assertIn("D-079", diags.items[0].help)
        # The body is still parsed as the loop's body.
        fn = module.items[0]
        self.assertEqual(len(fn.body.stmts), 2)

    def test_open_range_in_other_heads(self):
        _module, diags = self.parse("fn f(n: i32) void { while n < 0.. { } if n == 1.. { } }\n")
        self.assertEqual([d.message for d in diags.items], ["a range needs an upper bound"] * 2)

    def test_ref_enumerate_help(self):
        _prog, diags = front("""
            fn f(xs: [2]i32) i32 {
                for (i, x) in &xs.enumerate() { let _ = i  let _ = x }
                0
            }
            """)
        self.assertEqual(codes(diags), ["N004"])
        h = diags.items[0].help
        self.assertIn("`&xs.enumerate()` means `&(xs.enumerate())`", h)
        self.assertIn("`(&xs).enumerate()`", h)
        self.assertNotIn("only available as the iterable", h)

    def test_enumerate_elsewhere_keeps_its_help(self):
        _prog, diags = front("""
            fn f(xs: [2]i32) usize {
                let _e = xs.enumerate()
                0
            }
            """)
        self.assertEqual(codes(diags), ["N004"])
        self.assertIn("only available as the iterable of a `for` loop", diags.items[0].help)


if __name__ == "__main__":
    unittest.main()
