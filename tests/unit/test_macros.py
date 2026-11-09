"""Unit tests for phase 4f: raw brace arguments, splicing and hygiene (spec
6.4; decisions D-180..D-189): the conversion of a raw group to `Tokens` /
`Ast(K)` (``macros.raw_trees``), M001's spans, the hygiene contexts of an
expansion (``stamp``, ``resolve.hkey``, ``std.meta.ident`` / ``gensym``),
the spans of expanded code (``diagnostics.Span.expansion``), the `unsafe`
sites for `charmi audit` (``hir.unsafe_sites``), determinism and the
performance bounds."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

from tests import compiler

from charmi0 import hir, macros, parser, resolve, sema
from charmi0.diagnostics import Diagnostics, SourceFile
from charmi0.lexer import lex
from tests.procs import performance  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def front(text: str, path: str = "test.charmi") -> tuple[sema.Checker, hir.HProgram, Diagnostics]:
    diags = Diagnostics()
    module = parser.parse(SourceFile(path, text), diags)
    scope = resolve.resolve(module, diags)
    c = sema.Checker(module, scope, diags)
    prog = c.run()
    return c, prog, diags


def group_of(text: str) -> object:
    """The first raw group token of ``text``."""
    toks = lex(SourceFile("g.charmi", text), Diagnostics())
    for t in toks:
        if t.kind == "group":
            return t
    raise AssertionError("no group in " + text)


def shape(t: macros.MTokens) -> list:
    out: list = []
    k = 0
    while k < t.length:
        tree = t.tree(k)
        if isinstance(tree, macros.MTok):
            out.append(tree.tok.text)
        else:
            assert isinstance(tree, macros.MGroup)
            out.append([tree.delim] + shape(tree.tokens))
        k += 1
    return out


class ConversionTests(unittest.TestCase):
    def convert(self, text: str, ctx: str = "") -> macros.MTokens:
        g = group_of(text)
        return macros.raw_trees(g.value, ctx, g.span)

    def test_balanced_groups_become_groups(self):
        t = self.convert("f({ a (b, [c]) { d { e } } })")
        self.assertEqual(shape(t), ["a", ["Paren", "b", ",", ["Bracket", "c"]], ["Brace", "d", ["Brace", "e"]]])

    def test_unbalanced_parens_stay_punct(self):
        self.assertEqual(shape(self.convert("f({ ( a })")), ["(", "a"])
        self.assertEqual(shape(self.convert("f({ a ) b })")), ["a", ")", "b"])
        self.assertEqual(shape(self.convert("f({ [ a { ) } ] })")), [["Bracket", "a", ["Brace", ")"]]])

    def test_escaped_braces_and_backslashes(self):
        t = self.convert("f({ \\{ x \\} \\\\ })")
        self.assertEqual(shape(t), ["\\{", "x", "\\}", "\\\\"])
        k = 0
        while k < t.length:
            tree = t.tree(k)
            assert isinstance(tree, macros.MTok)
            if tree.tok.text != "x":
                self.assertTrue(tree.tok.escaped)
            k += 1

    def test_rule_6_tokens_are_punct_with_the_callers_context(self):
        t = self.convert("html() { <b>@#</b> }", "#7")
        kinds = []
        k = 0
        while k < t.length:
            tree = t.tree(k)
            assert isinstance(tree, macros.MTok)
            kinds.append(macros.LEXER_KINDS[tree.tok.kind])
            self.assertEqual(tree.ctx, "#7")
            k += 1
        self.assertEqual(kinds, ["Punct", "Ident", "Punct", "Punct", "Punct", "Punct", "Punct", "Ident", "Punct"])

    def test_deep_nesting_converts_without_recursion(self):
        n = 10000
        t = self.convert("f({" + "(" * n + "x" + ")" * n + "})")
        depth = 0
        cur = t
        while cur.length == 1 and isinstance(cur.tree(0), macros.MGroup):
            g = cur.tree(0)
            assert isinstance(g, macros.MGroup)
            cur = g.tokens
            depth += 1
        self.assertEqual(depth, n)


class ArgumentErrorTests(unittest.TestCase):
    def test_m001_at_the_offending_token_with_a_label_at_the_group(self):
        _, _, diags = front("""
fn ensure(comptime cond: Ast(.Expr)) Tokens { quote { if not ($cond) { return 1 } } }
fn f(x: i32) i32 {
    ensure({ x <= })
    0
}
pub fn main() i32 { f(1) }
""")
        self.assertEqual([d.code for d in diags.items], ["M001"])
        d = diags.items[0]
        self.assertEqual((d.span.line, d.span.col), (4, 19))  # the group's `}` (D-181)
        self.assertEqual(len(d.secondary), 1)
        self.assertIn("parsed as `Expr` for parameter `cond` of `ensure`", d.secondary[0].message)

    def test_dot_tuple_is_removed(self):
        # phase 5.1c (D-293): `.{..}` is S001 wherever it is written, once
        _, _, diags = front("""
fn pair(t: (i32, i32)) i32 { t.0 }
pub fn main() i32 { pair(.{1, 2}) }
""")
        self.assertEqual([d.code for d in diags.items][:1], ["S001"], diags.render("short"))
        self.assertIn("anonymous tuples `.{..}` were removed", diags.items[0].message)

    def test_variadic_arguments_are_code(self):
        # phase 5.1c (D-292): each argument of a `..Ast(.Expr)` / `..Tokens`
        # parameter is the code written, never evaluated by the call (a
        # run-time local is fine); a tuple is one argument, a `{ .. }` one
        # block; the count is the slice's length
        _, _, diags = front("""
import std.meta
fn count(comptime xs: ..Tokens) Tokens { let n = meta.lit(xs.len) quote { $n } }
fn sum(comptime xs: ..Ast(.Expr)) Tokens { quote { 0 $( + $xs )* } }
pub fn main() i32 {
    let y = 4
    let a = count(x + 1, (1, 2), { z + })
    let b = sum(1, y, 2 * y,)
    let c = count()
    a.truncate(i32) +% b +% c.truncate(i32)
}
""")
        self.assertEqual(diags.items, [], diags.render("short"))

    def test_block_reading_for_ordinary_parameters(self):
        _, _, diags = front("""
fn twice(x: i32) i32 { x *% 2 }
pub fn main() i32 { twice({ let y = 3
    y }) }
""")
        self.assertEqual(diags.items, [], diags.render("short"))


class HygieneTests(unittest.TestCase):
    def test_keys(self):
        self.assertEqual(resolve.hkey("tmp", 0), "tmp")
        self.assertEqual(resolve.hkey("tmp", 3), "tmp#3")
        self.assertTrue(macros.is_definition_ctx("m"))
        self.assertFalse(macros.is_definition_ctx(""))
        self.assertFalse(macros.is_definition_ctx("#2"))
        self.assertEqual(macros.ctx_id("#12"), 12)
        self.assertEqual(macros.ctx_id(""), 0)

    def test_stamp_replaces_definition_contexts_only(self):
        sp = SourceFile("s", "abc")
        from charmi0.diagnostics import Span
        from charmi0.lexer import Token
        a = macros.MTok(Token(kind="ident", text="a", span=Span(sp, 0, 1)), "m")
        b = macros.MTok(Token(kind="ident", text="b", span=Span(sp, 1, 2)), "")
        c = macros.MTok(Token(kind="ident", text="c", span=Span(sp, 2, 3)), "#4")
        g = macros.MGroup("Paren", macros.tokens_of([a], None), None, None, a.tok.span, a.tok.span, False)
        out = macros.stamp(macros.tokens_of([a, b, c, g], None), "#9")
        ctxs = [out.tree(0).ctx, out.tree(1).ctx, out.tree(2).ctx]  # type: ignore[union-attr]
        self.assertEqual(ctxs, ["#9", "", "#4"])
        inner = out.tree(3)
        assert isinstance(inner, macros.MGroup)
        self.assertEqual(inner.tokens.tree(0).ctx, "#9")  # type: ignore[union-attr]

    def test_expansion_contexts_and_gensym_numbering(self):
        c, _, diags = front("""
import std.meta
fn two() Tokens {
    let a = std.meta.gensym("t")
    let b = std.meta.gensym("t")
    quote { { let $a = 1  let $b = 2  $a +% $b } }
}
pub fn main() i32 { two() +% two() }
""")
        self.assertEqual(diags.items, [], diags.render("short"))
        kinds = [(e.kind, e.id) for e in c.expansions]
        self.assertEqual(kinds, [("macro", 1), ("gensym", 2), ("gensym", 3), ("macro", 4), ("gensym", 5),
                                 ("gensym", 6)])
        self.assertEqual(c.expansions[1].name, "t")
        self.assertIs(c.expansions[1].parent, c.expansions[0])

    def test_ident_takes_the_callers_context(self):
        c, _, diags = front("""
import std.meta
fn total() Tokens { let t = std.meta.ident("n")  quote { $t +% 1 } }
pub fn main() i32 { let n = 4  total() }
""")
        self.assertEqual(diags.items, [], diags.render("short"))


class SpanTests(unittest.TestCase):
    def test_macro_tokens_span_the_call_with_a_link(self):
        _, _, diags = front("""
fn bad() Tokens { quote { nope } }
pub fn main() i32 {
    bad()
}
""")
        self.assertEqual([d.code for d in diags.items], ["N001"])
        d = diags.items[0]
        self.assertEqual((d.span.line, d.span.col), (4, 5))
        self.assertIsNotNone(d.span.expansion)
        self.assertEqual(d.span.expansion.macro, "bad")  # type: ignore[union-attr]
        self.assertEqual(d.span.expansion.origin.line, 2)  # type: ignore[union-attr]
        self.assertIn("in this expansion of `bad`", d.notes)
        self.assertEqual(d.secondary[len(d.secondary) - 1].span.line, 2)

    def test_argument_tokens_keep_their_spans(self):
        _, _, diags = front("""
fn wrap(comptime e: Ast(.Expr)) Tokens { quote { { $e } } }
pub fn main() i32 {
    wrap({
        missing
    })
}
""")
        self.assertEqual([(d.code, d.span.line) for d in diags.items], [("N001", 5)])
        self.assertIsNone(diags.items[0].span.expansion)

    def test_keyword_and_operator_spans_keep_the_link(self):
        # Spans derived from a macro-made node's span (a `?`, a `match` or
        # `return` keyword, a capture's name) stay the call's, with the
        # label and note (D-184).
        _, _, diags = front("""
const E = enum { A, B }
fn f() !i32 { Ok(1) }
fn q() Tokens { quote { f()? } }
fn m() Tokens { quote { match E.A { .A => 1 } } }
fn cap() Tokens { quote { fn |k| (x: i32) i32 { x +% k } } }
fn bail() Tokens { quote { return 1 } }
fn g() i32 {
    defer { bail() }
    0
}
pub fn main() i32 {
    let a = q()
    let b = m()
    let c = cap()
    g()
}
""")
        got = [(d.code, d.span.line, d.span.col) for d in diags.items]
        self.assertEqual(got, [("T024", 9, 13), ("T001", 13, 13), ("T022", 14, 13), ("N001", 15, 13)])
        for d in diags.items:
            self.assertIsNotNone(d.span.expansion, d.code)
            self.assertEqual(len([n for n in d.notes if n.startswith("in this expansion of")]), 1, d.code)

    @unittest.expectedFailure  # charmc gap (docs/backlog.md, M4 port): the P001 help for macro-made code differs
    def test_help_texts_do_not_quote_the_call_for_macro_made_code(self):
        # P001 comes from range analysis: run the whole front end.
        tmp = tempfile.mkdtemp(prefix="charmi0-macros-")
        self.addCleanup(shutil.rmtree, tmp, True)
        path = os.path.join(tmp, "t.charmi")
        with open(path, "w", encoding="utf-8") as f:
            f.write("""fn bump(comptime v: Tokens) Tokens { quote { $v += 1 } }
fn get() i32 { 5 }
pub fn main() i32 {
    var i: i32 = get()
    bump({ i })
    0
}
""")
        r = subprocess.run([*compiler.command(), "check", path], cwd=ROOT, capture_output=True,
                           text=True)
        self.assertIn("error[P001]", r.stderr)
        self.assertIn("help: write `i = i +% 1` (there are no wrapping compound assignments)", r.stderr)

    def test_a_token_an_outer_macro_passed_in_is_the_outer_macros(self):
        _, _, diags = front("""
fn put(comptime t: Ast(.Type), comptime v: Ast(.Expr)) Tokens { quote { let q: $t = $v } }
fn wrap() Tokens { quote { put({ u8 }, { 300 }) } }
pub fn main() i32 {
    wrap()
    0
}
""")
        self.assertEqual([(d.code, d.span.line) for d in diags.items], [("T004", 5)])
        d = diags.items[0]
        self.assertEqual(d.span.expansion.macro, "wrap")  # type: ignore[union-attr]
        self.assertIn("in this expansion of `wrap`", d.notes)


class UnsafeSiteTests(unittest.TestCase):
    def test_sites_of_handwritten_generated_and_argument_unsafe(self):
        _, prog, diags = front("""
extern "c" { fn puts(s: *u8) i32 }
fn shout() Tokens { quote { unsafe { puts("a".ptr) } } }
fn pass(comptime e: Ast(.Expr)) Tokens { quote { $e } }
unsafe fn raw() i32 { 0 }
fn gen() Tokens { quote { unsafe fn made() i32 { 1 } } }
gen()
pub fn main() i32 {
    let a = unsafe { puts("b".ptr) }
    let b = shout()
    let c = pass({ unsafe { puts("c".ptr) } })
    let d = unsafe { raw() +% made() }
    a +% b +% c +% d
}
""")
        self.assertEqual(diags.items, [], diags.render("short"))
        sites = hir.unsafe_sites(prog)
        got = []
        for s in sites:
            origin = ""
            if s.origin is not None:
                origin = s.origin.macro
            got.append((s.kind, s.function, s.span.line, origin))
        self.assertIn(("fn", "raw", 5, ""), got)
        self.assertIn(("fn", "made", 7, "gen"), got)
        main_blocks = [g for g in got if g[1] == "main"]
        self.assertEqual(main_blocks, [("block", "main", 9, ""), ("block", "main", 10, "shout"),
                                       ("block", "main", 11, ""), ("block", "main", 12, "")])
        for s in sites:
            if s.origin is not None:
                self.assertEqual(s.origin.call.line, s.span.line)
                self.assertIsNotNone(s.origin.def_span)

    def test_unsafe_passed_through_another_macro_is_its_writers(self):
        # `outer`'s quote writes the `unsafe` keyword and passes it through
        # `inner` (a `quote { $e }`): the block is `outer`'s (D-188).
        _, prog, diags = front("""
extern "c" { fn puts(s: *u8) i32 }
fn inner(comptime e: Ast(.Expr)) Tokens { quote { $e } }
fn outer() Tokens { quote { inner({ unsafe { puts("o".ptr) } }) } }
fn kw(comptime k: Tokens) Tokens { quote { $k { puts("k".ptr) } } }
pub fn main() i32 {
    let c = outer()
    let d = kw({ unsafe })
    c +% d
}
""")
        self.assertEqual(diags.items, [], diags.render("short"))
        got = []
        for s in hir.unsafe_sites(prog):
            origin = ""
            if s.origin is not None:
                origin = s.origin.macro
                self.assertEqual(s.origin.def_span.line, 4)
            got.append((s.kind, s.function, s.span.line, origin))
        self.assertEqual(got, [("block", "main", 7, "outer"), ("block", "main", 8, "")])


def build(test: unittest.TestCase, path: str, cwd: str, extra_env: dict, extra: list[str]) -> str:
    tmp = tempfile.mkdtemp(prefix="charmi0-macros-")
    test.addCleanup(shutil.rmtree, tmp, True)
    ll = os.path.join(tmp, "t.ll")
    exe = os.path.join(tmp, "t.out")
    env = dict(os.environ)
    env.update(extra_env)
    cmd = [*compiler.command(), "build"]
    if path != "":
        cmd.append(path)
    cmd = cmd + ["-o", exe, "--emit-llvm=" + ll] + extra
    r = subprocess.run(cmd, cwd=cwd, env=env, capture_output=True, text=True)
    test.assertEqual(r.returncode, 0, r.stderr)
    with open(ll, encoding="utf-8") as f:
        return f.read()


class DeterminismTests(unittest.TestCase):
    def test_emitted_ir_does_not_depend_on_the_hash_seed(self):
        for name in ("macro_ensure", "macro_hygiene", "macro_splice_positions", "macro_raw_groups"):
            path = os.path.join(ROOT, "tests", "run", name + ".charmi")
            ir0 = build(self, path, ROOT, {"PYTHONHASHSEED": "0"}, [])
            ir1 = build(self, path, ROOT, {"PYTHONHASHSEED": "1"}, [])
            self.assertEqual(ir0, ir1, name)
        pkg = os.path.join(ROOT, "tests", "run", "macro_packet")
        ir0 = build(self, "", pkg, {"PYTHONHASHSEED": "0"}, ["--stdlib", "std"])
        ir1 = build(self, "", pkg, {"PYTHONHASHSEED": "1"}, ["--stdlib", "std"])
        self.assertEqual(ir0, ir1, "macro_packet")


@performance
class PerformanceTests(unittest.TestCase):
    """Bounds recorded in decisions D-186 (CPU time, the fastest of up to
    three runs, robust on a loaded machine)."""

    def best(self, fn: object, limit: float) -> float:
        best = float("inf")
        for _ in range(3):
            t0 = time.process_time()
            fn()  # type: ignore[operator]
            best = min(best, time.process_time() - t0)
            if best < limit:
                break
        return best

    def test_lexing_a_megabyte_group(self):
        text = "f({ " + "a + (b, c) [1] { x } " * 50000 + " })"

        def run() -> None:
            lex(SourceFile("big.charmi", text), Diagnostics())
        self.assertLess(self.best(run, 10.0), 10.0)

    def test_lexing_ten_thousand_deep_nesting(self):
        n = 10000
        text = "f({" + "{" * n + "}" * n + "})"

        def run() -> None:
            lex(SourceFile("deep.charmi", text), Diagnostics())
        self.assertLess(self.best(run, 2.0), 2.0)

    def test_thousand_ensure_expansions(self):
        lines = ["pub fn ensure(comptime cond: Ast(.Expr), comptime err: Ast(.Expr)) Tokens {",
                 "    return quote { if not ($cond) { return Err($err) } }", "}", "fn check(len: u32) !u32 {"]
        for i in range(1000):
            lines.append(f"    ensure({{ len != {i} }}, {{ error.Bad }})")
        lines.append("    Ok(len)")
        lines.append("}")
        lines.append("pub fn main() i32 { match check(5000) { Ok(_) => 0, Err(_) => 1 } }")
        text = "\n".join(lines) + "\n"

        def run() -> None:
            c, _, diags = front(text)
            self.assertEqual(diags.items, [], diags.render("short"))
            self.assertEqual(len(c.expansions), 1000)
        self.assertLess(self.best(run, 5.0), 5.0)


if __name__ == "__main__":
    unittest.main()
