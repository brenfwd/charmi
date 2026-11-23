"""The language server and phase 11x's inference (decisions D-1831, D-1833): hover on a closure parameter written
without a type shows the type the expected `fn` type gives it; signature help at a call that leaves out a comptime
type argument (`mem.swap(&mut a, &mut b)`) highlights the parameter the argument fills, not `comptime T: type`; the
same for a closure bound `comptime F: fn(u32) bool` (D-2690), whose closure's parameters hover with the bound's types;
a function returning `impl fn(u32) u32` (D-3030) hovers with that result; a bound `fn(u32) _` (D-3031) gives the
closure's parameter its type and the call the closure's result; a `|var c|` capture hovers with its type."""

from __future__ import annotations

import unittest

from tests.lsp.lsp_client import LspClient, find, uri_for

PROGRAM = """\
import std.collections.List
import std.mem

fn apply(f: fn(u32, &i64) bool, x: u32) bool {
    let y: i64 = 2
    f(x, &y)
}

const Pt = struct { x: u32 }

fn show(comptime T: type, v: T) void { _ = v }

fn read(p: Pt) u32 { p.x }

fn apply_bound(comptime F: fn(u32) bool, x: u32, f: F) bool { f(x) }

fn make_adder(n: u32) impl fn(u32) u32 { fn |n| (k) { k +% n } }

fn apply_any(comptime F: fn(u32) _, x: u32, f: F) F.result { f(x) }

fn try_adder(n: u32) !impl fn(u32) u32 { Ok(fn |n| (k) { k +% n }) }
fn counter(c: u32) impl fn() u32 {
    fn |var c| () {
        c +%= 1
        c
    }
}

const Shape = interface { fn area(self: &Self) u32 }

const Sq = struct {
    side: u32,
    pub fn area(self: &Sq) u32 { self.side }
}

fn area_of(comptime S: Shape, s: &S, scale: u32) u32 { s.area() *% scale }

const StepErr = enum { Zero }
fn step_check(x: u32) StepErr!u32 { if x == 0 { Err(StepErr.Zero) } else { Ok(x) } }

pub fn main(env: Env) void {
    let ok = apply(fn (n, lim) { (n as i64) < *lim }, 1)
    let cap: u32 = 3
    let big = apply_bound(4, fn |cap| (m) { m > cap })
    _ = big
    let add = make_adder(2)
    _ = add(1)
    var tick = counter(3)
    _ = tick()
    let half = apply_any(6, fn (h) { (h / 2) as u64 })
    _ = half
    let fallible = fn (z: u32) { step_check(z)? +% 1 }
    let tried = apply_any(5, fn (w) { step_check(w)? +% 2 })
    _ = fallible
    _ = tried
    var a: u32 = 1
    var b: u32 = 2
    mem.swap(&mut a, &mut b)
    mem.swap(u32, &mut a, &mut b)
    const U = u32
    mem.swap(U, &mut a, &mut b)
    mem.swap()
    let pt = Pt { x: 1 }
    show(pt.x)
    show(read(pt))
    show(u32, 1)
    let sq = Sq { side: 2 }
    _ = area_of(&sq, 3)
    _ = ok
    env.finish()
}
"""


def hover_text(result) -> str:
    if result is None:
        return ""
    contents = result["contents"]
    if isinstance(contents, dict):
        return contents.get("value", "")
    return str(contents)


class ClosureInferenceLspTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.c = LspClient()
        cls.c.initialize()
        cls.uri = uri_for("closures_infer.charmi")
        cls.diags = cls.c.open(cls.uri, PROGRAM)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.c.shutdown_and_exit()

    def hover(self, needle: str, delta: int = 0) -> str:
        line, ch = find(PROGRAM, needle, 0, delta)
        return hover_text(self.c.request("textDocument/hover", self.c.pos(self.uri, line, ch)))

    def signature(self, needle: str, delta: int):
        line, ch = find(PROGRAM, needle, 0, delta)
        return self.c.request("textDocument/signatureHelp", self.c.pos(self.uri, line, ch))

    def active_label(self, sh) -> str:
        sig = sh["signatures"][sh["activeSignature"]]
        s, e = sig["parameters"][sh["activeParameter"]]["label"]
        return sig["label"][s:e]

    def test_only_the_unfinished_call_is_reported(self):
        # `mem.swap()` is the call being typed (signature help before its first argument)
        self.assertEqual([d["code"] for d in self.diags], ["T0101"])

    def test_hover_on_untyped_closure_parameter(self):
        self.assertIn("n: u32", self.hover("fn (n, lim)", len("fn (")))
        self.assertIn("lim: &i64", self.hover("fn (n, lim)", len("fn (n, ")))
        # a use in the body has the same type
        self.assertIn("lim: &i64", self.hover("*lim }", 1))

    def test_closure_bound(self):
        self.assertIn("m: u32", self.hover("fn |cap| (m)", len("fn |cap| (")))
        sh = self.signature("apply_bound(4, ", len("apply_bound("))
        self.assertEqual(self.active_label(sh), "x: u32")
        sh = self.signature("apply_bound(4, ", len("apply_bound(4, "))
        self.assertEqual(self.active_label(sh), "f: F")

    def test_closure_bound_result(self):
        # D-3031: `_` leaves the result to the closure; its parameter still has the bound's type
        self.assertIn("h: u32", self.hover("fn (h)", len("fn (")))
        self.assertIn("half: u64", self.hover("let half", len("let ")))
        # the call hovers as its instance: the result is the closure's
        self.assertIn(") u64", self.hover("apply_any(6", 1))
        # decision closure-try-infer: `?` in the body infers an error-union result, shown on the closure and the call
        self.assertIn("{ Zero }!u32", self.hover("let fallible", len("let ")))
        self.assertIn("{ Zero }!u32", self.hover("let tried", len("let ")))
        self.assertIn("{ Zero }!u32", self.hover("apply_any(5", 1))

    def test_impl_fn_result(self):
        # D-3030: the signature shows `impl fn(..)` as written; the returned closure's parameter has its type
        self.assertIn("impl fn(u32) u32", self.hover("make_adder(2)", 1))
        self.assertIn("k: u32", self.hover("fn |n| (k)", len("fn |n| (")))
        # `!impl fn(..) R`: the `impl` is part of the written result
        sig = self.hover("try_adder(n", 1)
        self.assertIn("!impl fn(u32) u32", sig)
        self.assertNotIn("impl !", sig)

    def test_var_capture(self):
        # decision closure-var-capture: a `|var c|` capture hovers with its type in the list and in the body, and
        # the returned closure's `var` binding has its type
        self.assertIn("c: u32", self.hover("fn |var c|", len("fn |var ")))
        self.assertIn("c: u32", self.hover("c +%= 1", 0))
        self.assertIn("impl fn() u32", self.hover("counter(3)", 1))

    def test_constrained_type_argument_left_out(self):
        # `comptime S: Shape` is inferred from `s: &S` (lane infer-type-args): the first argument fills `s`
        sh = self.signature("area_of(&sq, 3)", len("area_of("))
        self.assertIn("comptime S: Shape", sh["signatures"][0]["label"])
        self.assertEqual(self.active_label(sh), "s: &S")
        sh = self.signature("area_of(&sq, 3)", len("area_of(&sq, "))
        self.assertEqual(self.active_label(sh), "scale: u32")
        # hover on the call shows the instance with the inferred type
        self.assertIn("comptime S: type = Sq, s: &Sq", self.hover("area_of(&sq, 3)"))

    def test_signature_help_with_the_type_argument_left_out(self):
        sh = self.signature("mem.swap(&mut a, &mut b)", len("mem.swap("))
        self.assertIn("comptime T: type", sh["signatures"][0]["label"])
        self.assertEqual(self.active_label(sh), "a: &mut T")
        sh = self.signature("mem.swap(&mut a, &mut b)", len("mem.swap(&mut a, "))
        self.assertEqual(self.active_label(sh), "b: &mut T")

    def test_signature_help_with_the_type_argument_written(self):
        sh = self.signature("mem.swap(u32, ", len("mem.swap("))
        self.assertEqual(self.active_label(sh), "comptime T: type")
        sh = self.signature("mem.swap(u32, ", len("mem.swap(u32, "))
        self.assertEqual(self.active_label(sh), "a: &mut T")
        # a local constant may be a type: not taken as a value
        sh = self.signature("mem.swap(U, ", len("mem.swap("))
        self.assertEqual(self.active_label(sh), "comptime T: type")

    def test_signature_help_with_a_call_or_field_as_the_first_argument(self):
        # a call of a function and a field access are values (D-2738); a type written out is not
        for needle in ("show(pt.x)", "show(read(pt))"):
            sh = self.signature(needle, len("show("))
            self.assertIn("comptime T: type", sh["signatures"][0]["label"])
            self.assertEqual(self.active_label(sh), "v: T", needle)
        sh = self.signature("show(u32, 1)", len("show("))
        self.assertEqual(self.active_label(sh), "comptime T: type")

    def test_signature_help_before_the_first_argument(self):
        sh = self.signature("mem.swap()", len("mem.swap("))
        self.assertEqual(self.active_label(sh), "a: &mut T")


if __name__ == "__main__":
    unittest.main()
