"""Unit tests for phase 3c: inferred error sets (spec 5.1 `!T`, `fnname.Error`,
`?` widening, `error.Name`; decisions D-124).

Covers the types (``ErrorSetInfo``, the readable display, no layout or
cached layout before resolution, ``collect_error_sets``), sema (the set made
by the signature, the flattened union in first-contribution order, merged
same-name members, the fixpoint over cycles, ``HErrWiden`` / ``HErrorName``,
T030 / T031 messages, no cascades from a set whose function had errors,
checking a body early when a set is needed and deep chains of such
checks), lowering (widening as a ``match`` that rebuilds every variant by
name) and codegen (a call returning ``never`` is a ``noreturn`` call site,
D-125).
"""

from __future__ import annotations

import sys
import time
import unittest

from charmi0 import cir, codegen, driver, hir
from charmi0 import types as T
from charmi0.diagnostics import Diagnostics

from tests.unit.test_phase2b import all_diags, checked, fn_named, front, insts, lower_src
from tests.unit.test_sema import iter_exprs

PARSE = """
const DigitError = enum { BadDigit(u8), Empty }
const LenError = enum { TooLong(usize), Empty }

fn digit(c: u8) !u32 {
    if c < 48 { return Err(DigitError.BadDigit(c)) }
    Ok(1)
}

fn parse(s: []u8) !u32 {
    if s.len == 0 { return Err(LenError.Empty) }
    if s.len > 4 { return Err(error.Huge) }
    let d = digit(s.len.truncate(u8))?
    Ok(d)
}
"""


def error_set(prog: hir.HProgram, fn: str) -> T.EnumType:
    f = fn_named(prog, fn)
    assert T.is_result(f.ret)
    es = f.ret.args[1]
    assert isinstance(es, T.EnumType) and es.error_set is not None
    return es


def names(et: T.EnumType) -> list[str]:
    return [v.name for v in et.variants]


def codes(diags: Diagnostics) -> list[tuple[str, int]]:
    return sorted(diags.codes())


class TypeTests(unittest.TestCase):
    def make_set(self, name: str, variants: list[str], resolved: bool) -> T.EnumType:
        et = T.EnumType(name=name, tag_type=T.U8)
        et.error_set = T.ErrorSetInfo(None, name)
        for v in variants:
            et.variants.append(T.EnumVariant(v, None))
        et.error_set.resolved = resolved
        return et

    def test_display(self):
        s = self.make_set("parse.Error", ["BadDigit", "TooLong"], True)
        self.assertEqual(str(s), "parse.Error { BadDigit, TooLong }")
        self.assertEqual(str(T.make_result(T.U32, s)), "parse.Error { BadDigit, TooLong }!u32")
        self.assertEqual(str(T.make_option(T.make_result(T.U32, s))), "?(parse.Error { BadDigit, TooLong }!u32)")
        self.assertEqual(str(self.make_set("f.Error", [], True)), "f.Error {}")
        self.assertEqual(str(self.make_set("g.Error", ["A"], False)), "g.Error")  # not resolved yet
        many = self.make_set("h.Error", [f"E{i}" for i in range(10)], True)
        self.assertEqual(str(many), "h.Error { E0, E1, E2, E3, E4, E5, E6, E7, ... }")

    def test_no_layout_until_resolved_and_none_is_not_cached(self):
        s = self.make_set("p.Error", [], False)
        s.variants.append(T.EnumVariant("Code", T.U64))
        r = T.make_result(T.U8, s)
        self.assertIsNone(T.enum_layout(s))
        self.assertIsNone(T.enum_layout(r))
        self.assertFalse(s.layout_known)
        self.assertFalse(r.layout_known)
        s.error_set.resolved = True
        self.assertEqual(T.size_of(s), 16)
        self.assertEqual(T.size_of(r), 24)

    def test_collect_error_sets(self):
        s = self.make_set("p.Error", [], True)
        t = self.make_set("q.Error", [], True)
        ty = T.TupleType((T.RefType(T.make_result(T.U8, s), False), T.FnType((t,), T.make_option(s), False)))
        out: list[T.EnumType] = []
        T.collect_error_sets(ty, out, set())
        self.assertEqual(out, [s, t])

    def test_sources_are_recorded_once(self):
        info = T.ErrorSetInfo(None, "f")
        e = T.EnumType(name="E")
        info.add_source("enum", e, "", None)
        info.add_source("enum", e, "", None)
        info.add_source("name", None, "X", None)
        info.add_source("name", None, "X", None)
        info.add_source("name", None, "Y", None)
        self.assertEqual([(s.kind, s.name) for s in info.sources], [("enum", ""), ("name", "X"), ("name", "Y")])


class InferenceTests(unittest.TestCase):
    def test_flattened_union_in_contribution_order(self):
        prog = checked(self, PARSE + "pub fn main() i32 { 0 }")
        self.assertEqual(names(error_set(prog, "digit")), ["BadDigit", "Empty"])
        # LenError first, then `error.Huge`, then digit's set; `Empty` of
        # both enums (no payload) is one member.
        parse = error_set(prog, "parse")
        self.assertEqual(names(parse), ["TooLong", "Empty", "Huge", "BadDigit"])
        self.assertEqual(str(parse), "parse.Error { TooLong, Empty, Huge, BadDigit }")
        self.assertEqual(parse.variants[0].payload, T.USIZE)
        self.assertEqual(parse.variants[3].payload, T.U8)
        self.assertEqual(parse.name, "parse.Error")
        self.assertTrue(parse.pub_destructure)
        self.assertFalse(T.is_linear(parse))

    def test_widening_and_error_names_in_hir(self):
        prog = checked(self, PARSE + "pub fn main() i32 { 0 }")
        f = fn_named(prog, "parse")
        widen = [h for h in iter_exprs(f.body) if isinstance(h, hir.HErrWiden)]
        named = [h for h in iter_exprs(f.body) if isinstance(h, hir.HErrorName)]
        self.assertEqual(len(widen), 2)  # `Err(LenError.Empty)` and the `?`
        self.assertEqual([h.name for h in named], ["Huge"])
        parse_set = error_set(prog, "parse")
        for h in widen:
            self.assertIs(h.ty, parse_set)

    def test_result_widening_of_a_returned_call(self):
        prog = checked(self, PARSE + """
            fn outer(s: []u8) !u32 { parse(s) }
            pub fn main() i32 { 0 }
        """)
        f = fn_named(prog, "outer")
        widen = [h for h in iter_exprs(f.body) if isinstance(h, hir.HErrWiden)]
        self.assertEqual(len(widen), 1)
        self.assertTrue(T.is_result(widen[0].ty))
        self.assertEqual(names(error_set(prog, "outer")), names(error_set(prog, "parse")))

    def test_mutual_recursion_is_a_fixpoint(self):
        prog = checked(self, """
            const A = enum { InA }
            unsafe fn f(n: u32) !u32 { if n == 0 { return Err(A.InA) } g(n - 1) }
            unsafe fn g(n: u32) !u32 { if n == 1 { return Err(error.InG) } let v = h(n)?
                Ok(v) }
            unsafe fn h(n: u32) !u32 { if n == 2 { return Err(error.InH) } f(n) }
            pub fn main() i32 { 0 }
        """)
        sets = [error_set(prog, n) for n in ("f", "g", "h")]
        for s in sets:
            self.assertEqual(sorted(names(s)), ["InA", "InG", "InH"])
        self.assertEqual(names(sets[0]), ["InA", "InG", "InH"])  # each in its own order
        self.assertEqual(names(sets[1]), ["InG", "InH", "InA"])

    def test_a_body_is_checked_when_its_set_is_needed(self):
        # `main` (first in source) needs `later.Error` before `later`'s body
        # comes up in source order.
        prog = checked(self, """
            pub fn main() i32 {
                match later(1) { Ok(_) => 0, Err(.Late) => 1 }
            }
            fn later(x: u32) !u32 { if x == 0 { return Err(error.Late) } Ok(x) }
        """)
        self.assertEqual(names(error_set(prog, "later")), ["Late"])
        self.assertEqual([f.name for f in prog.functions], ["main", "later"])  # program order kept

    def test_deep_chain_of_early_checks(self):
        # Callers first: each body needs the next one's set, so the checks
        # nest 150 deep.
        n = 150
        lines = ["const E = enum { Bad }"]
        i = 0
        while i < n:
            if i == n - 1:
                lines.append(f"fn c{i}(x: u32) !u32 {{ if x == 0 {{ return Err(E.Bad) }} Ok(x) }}")
            else:
                lines.append(f"fn c{i}(x: u32) !u32 {{ let v = c{i + 1}(x)?\n Ok(v) }}")
            i += 1
        lines.append("pub fn main() i32 { match c0(1) { Ok(_) => 0, Err(.Bad) => 1 } }")
        old = sys.getrecursionlimit()
        sys.setrecursionlimit(driver.RECURSION_LIMIT)  # as the driver does (D-045)
        try:
            start = time.process_time()  # CPU time: robust on a loaded host
            diags = all_diags("\n".join(lines))
        finally:
            sys.setrecursionlimit(old)
        self.assertFalse(diags.has_errors, diags.render("short"))
        self.assertLess(time.process_time() - start, 30)

    def test_linear_payloads_and_linear_enums_make_the_set_linear(self):
        prog = checked(self, """
            const Tok = linear struct { id: u32 }
            const WithTok = enum { Held(Tok) }
            const Pending = linear enum { Waiting }
            fn a(t: Tok) !u32 { Err(WithTok.Held(t)) }
            fn b() !u32 { Err(Pending.Waiting) }
            fn c() !u32 { Err(error.Plain) }
            pub fn main() i32 { 0 }
        """)
        self.assertTrue(T.is_linear(error_set(prog, "a")))
        self.assertTrue(T.is_linear(error_set(prog, "b")))
        self.assertTrue(error_set(prog, "b").declared_linear)
        self.assertFalse(T.is_linear(error_set(prog, "c")))


class DiagnosticTests(unittest.TestCase):
    def test_t030_names_both_payloads(self):
        _, diags = front("""
            const A = enum { Io(u32) }
            const B = enum { Io(bool) }
            fn f(n: u32) !u32 { if n == 0 { return Err(A.Io(1)) } Err(B.Io(true)) }
            pub fn main() i32 { 0 }
        """)
        self.assertEqual(codes(diags), [("T030", 4)])
        d = diags.items[0]
        self.assertIn("conflicting variants `Io` in the inferred error set `f.Error`", d.message)
        self.assertEqual(d.notes, ["the set already has `Io(u32)`"])
        self.assertIn("`Io(bool)` from `B`", d.label)

    def test_t031_names_the_function_being_checked(self):
        _, diags = front("""
            fn f(n: u32) !u32 {
                match g(n) { Ok(v) => Ok(v), Err(e) => Err(e) }
            }
            fn g(n: u32) !u32 { if n == 0 { return Err(error.Zero) } f(n - 1) }
            pub fn main() i32 { 0 }
        """)
        self.assertEqual(codes(diags), [("T031", 3)])
        d = diags.items[0]
        self.assertIn("`g.Error` is not known yet here", d.message)
        self.assertEqual(d.notes[0], "`g.Error` takes errors from `f.Error`")
        self.assertIn("`f.Error` is the set of `f`, the function this is in: it is known only once this body "
                      "is checked", d.notes[1])
        self.assertEqual([lab.message for lab in d.secondary], ["`g.Error` takes errors from `f.Error` here"])
        self.assertEqual(d.secondary[0].span.line, 5)  # `f(n - 1)` in g

    def test_t031_for_a_functions_own_set(self):
        _, diags = front("""
            fn f(e: f.Error, n: u32) !u32 {
                if n == 0 { return Err(error.A) }
                match e { .A => Ok(1) }
            }
            pub fn main() i32 { 0 }
        """)
        self.assertEqual(codes(diags), [("T031", 2)])  # once per set and body: not again at the `match`
        d = diags.items[0]
        self.assertEqual(len(d.notes), 1)
        self.assertIn("`f.Error` is the set of `f`, the function this is in: a function cannot name or inspect "
                      "its own inferred error set in its signature or body", d.notes[0])
        self.assertNotIn("call each other", d.notes[0])
        self.assertIn("give it an error enum instead of `!T`", d.help)

    def test_t031_describes_a_dependency_without_a_call_cycle(self):
        # f needs h's set (it matches h's result); h's body, checked first,
        # names f.Error.  Neither calls a function that calls it back.
        _, diags = front("""
            fn f(n: u32) !u32 {
                if n == 0 { return Err(error.A) }
                match h(n) { Ok(v) => Ok(v), Err(_) => Ok(0) }
            }
            fn h(n: u32) !u32 {
                let e: f.Error = error.A
                Ok(n)
            }
            pub fn main() i32 { 0 }
        """)
        self.assertEqual(codes(diags), [("T031", 7)])
        d = diags.items[0]
        self.assertEqual(d.notes, [
            "`f.Error` is the set of `f`, whose body is being checked: it is known only once that check ends",
            "this use is in the body of `h`, checked first because the body of `f` needs `h.Error`",
        ])
        self.assertEqual([lab.message for lab in d.secondary],
                         ["the body of `f` needs `h.Error` here, so the body of `h` is checked first"])
        self.assertEqual(d.secondary[0].span.line, 4)
        self.assertIn("give `f` an error enum instead of `!T`", d.help)

    def test_constants_cannot_name_a_set_and_its_body_is_still_checked(self):
        prog, diags = front("""
            const C = f.Error.A
            const S = struct { x: u32, const K = f.Error.A }
            fn f(n: u32) !u32 {
                let x: bool = 5
                Err(error.A)
            }
            pub fn main() i32 { 0 }
        """)
        self.assertEqual(codes(diags), [("T001", 5), ("T015", 2), ("T015", 3)])
        for d in diags.items:
            if d.code == "T015":
                self.assertIn("`f.Error` can only be named in function signatures and bodies", d.message)
                self.assertIn("constants (of a module or a type) are evaluated before any function body", d.help)
        self.assertIsNotNone(fn_named(prog, "f").body)

    def test_extern_declarations_cannot_name_a_set(self):
        _, diags = front("""
            fn f(n: u32) !u32 { Err(error.A) }
            extern "c" { fn takes(e: f.Error) i32 }
            pub fn main() i32 { 0 }
        """)
        self.assertEqual(codes(diags), [("T015", 3)])
        d = diags.items[0]
        self.assertIn("`f.Error` cannot appear in an extern declaration", d.message)
        self.assertNotIn("function signatures", d.message)
        self.assertIn("C code cannot know the variants or the tag", d.help)

    def test_result_type_naming_a_later_set_is_resolved_first(self):
        prog = checked(self, """
            fn m() parse.Error { error.One }
            fn n() parse.Error!u32 { Err(.Two) }
            fn parse(x: u32) !u32 {
                if x == 1 { return Err(error.One) }
                if x == 2 { return Err(error.Two) }
                Ok(x)
            }
            pub fn main() i32 { 0 }
        """)
        self.assertEqual(names(error_set(prog, "parse")), ["One", "Two"])

    def test_no_cascade_from_a_set_whose_function_had_errors(self):
        _, diags = front("""
            fn broken(n: u32) !u32 {
                if n == 0 { return Err(Missing.Thing) }
                Ok(n)
            }
            fn user(n: u32) u32 {
                let e: broken.Error = error.Thing
                match broken(n) { Ok(v) => v, Err(.Thing) => 0, Err(.Other(x)) => x }
            }
            pub fn main() i32 { 0 }
        """)
        self.assertEqual(codes(diags), [("N001", 3)])

    def test_widening_only_into_the_functions_own_set(self):
        _, diags = front(PARSE + """
            fn explicit(s: []u8) DigitError!u32 { let v = digit(1)?
                Ok(v) }
            fn other_set(s: []u8) parse.Error!u32 { Err(LenError.Empty) }
            pub fn main() i32 { 0 }
        """)
        self.assertEqual([c for c, _ in codes(diags)], ["T001", "T001"])
        helps = sorted(d.help for d in diags.items)
        self.assertIn("explicit error type takes only its own errors", helps[0])
        self.assertIn("only inside the `!T` function it is inferred for", helps[1])


class LoweringTests(unittest.TestCase):
    def test_widening_rebuilds_each_variant_by_name(self):
        cprog = lower_src(self, PARSE + "pub fn main() i32 { 0 }")
        f = None
        for fn in cprog.functions:
            if fn.name == "parse":
                f = fn
        assert f is not None
        parse_ret = f.ret
        target = parse_ret.args[1]
        made = set()
        for inst in insts(f):
            if isinstance(inst, cir.Assign) and isinstance(inst.value, cir.MakeEnum) and inst.value.ty is target:
                made.add(target.variants[inst.value.variant].name)
        # `LenError` -> TooLong, Empty; `error.Huge`; digit's set -> BadDigit, Empty
        self.assertEqual(made, {"TooLong", "Empty", "Huge", "BadDigit"})

    def test_programs_with_sets_pass_the_checkers(self):
        diags = all_diags(PARSE + """
            fn top(s: []u8) !u32 { let v = parse(s)?
                Ok(v) }
            pub fn main() i32 {
                match top("12") {
                    Ok(_) => 0,
                    Err(.BadDigit(_)) => 1,
                    Err(.TooLong(_)) | Err(.Empty) | Err(.Huge) => 2,
                }
            }
        """)
        self.assertFalse(diags.has_errors, diags.render("short"))


class CodegenTests(unittest.TestCase):
    def test_calls_returning_never_are_noreturn_call_sites(self):
        cprog = lower_src(self, """
            extern "c" { fn exit(code: i32) never }
            fn stop() never { unsafe { exit(1) } }
            pub fn main() i32 {
                let f: fn() never = stop
                f()
            }
        """)
        ir = codegen.generate(cprog, codegen.Options())
        lines = [ln.strip() for ln in ir.splitlines()]
        found = False
        i = 0
        while i < len(lines) - 1:
            if lines[i].startswith("call void %") and lines[i + 1].startswith("unreachable"):
                self.assertIn("noreturn", lines[i])
                found = True
            i += 1
        self.assertTrue(found, ir)


if __name__ == "__main__":
    unittest.main()
