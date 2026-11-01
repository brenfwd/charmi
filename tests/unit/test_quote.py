"""`Tokens`, `Ast(K)` and `quote` (spec 6.4; phase 4e, decisions
D-170..D-179): the types, template parsing and evaluation, spans through
quote / splice / slice / concat / parse, equality and the canonical text of
instance keys, copy-on-write, `parse_fragment` per kind, determinism and
performance bounds."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

from charmi0 import comptime as CT
from charmi0 import hir, macros, parser, resolve, sema
from charmi0 import types as T
from charmi0.diagnostics import Diagnostics, SourceFile, Span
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


def const_value(test: unittest.TestCase, text: str, name: str) -> resolve.ConstValue:
    c, _, diags = front(text)
    test.assertEqual(diags.items, [], diags.render("short"))
    sym = c.entry.lookup(name)
    assert isinstance(sym, resolve.ConstSymbol) and sym.value is not None
    return sym.value


def tokens_of_text(text: str, path: str = "x.charmi") -> macros.MTokens:
    """A ``Tokens`` value of the tokens of ``text`` (no groups: flat; the
    lexer's raw brace groups of phase 4f are flattened back)."""
    src = SourceFile(path, text)
    d = Diagnostics()
    toks = parser.flatten_groups(lex(src, d))[0]
    trees: list = []
    for t in toks:
        if t.kind != "eof":
            trees.append(macros.MTok(t, ""))
    return macros.tokens_of(trees, None)


def line_col(sp: Span) -> tuple[str, int, int]:
    return (sp.file.path, sp.line, sp.col)


class TypeTests(unittest.TestCase):
    def test_ast_types_are_memoized_and_distinct(self):
        self.assertIs(T.ast_type("Expr"), T.ast_type("Expr"))
        self.assertIsNot(T.ast_type("Expr"), T.ast_type("Type"))
        self.assertNotEqual(T.ast_type("Expr"), T.ast_type("Type"))
        self.assertEqual(str(T.ast_type("Pattern")), "Ast(.Pattern)")
        for k in T.AST_KIND_NAMES:
            self.assertTrue(T.ast_type(k).is_comptime_only())

    def test_code_types_are_comptime_only_and_free(self):
        for t in (T.TOKENS, T.TOKEN, T.GROUP, T.SPAN, T.ast_type("Expr")):
            self.assertTrue(t.is_comptime_only(), str(t))
            self.assertTrue(sema.contains_comptime_only(t), str(t))
            self.assertFalse(T.is_linear(t), str(t))
            self.assertTrue(T.is_copyable(t), str(t))
        self.assertTrue(sema.contains_comptime_only(T.SliceType(T.TOKENS, False)))

    def test_soft_names_are_one_list(self):
        self.assertEqual(set(macros.META_TYPE_NAMES), resolve.SOFT_BUILTIN_NAMES)
        for name in macros.META_TYPE_NAMES:
            self.assertTrue(resolve.is_builtin_name(name), name)

    def test_builtin_types(self):
        mb = macros.MetaBuiltins()
        self.assertEqual([v.name for v in mb.ast_kind.variants], list(T.AST_KIND_NAMES))
        self.assertEqual([v.name for v in mb.token_tree.variants], ["Token", "Group"])
        self.assertIs(mb.token_tree.variants[0].payload, T.TOKEN)
        self.assertTrue(mb.token_tree.comptime_only)
        self.assertTrue(mb.call_node.comptime_only)
        self.assertEqual([f.name for f in mb.parse_error.fields], ["span", "message"])
        self.assertFalse(mb.ast_kind.comptime_only)
        self.assertIsNone(mb.by_name("Ast"))  # a type constructor, not a type
        for name in macros.META_TYPE_NAMES:
            if name != "Ast":
                self.assertIsNotNone(mb.by_name(name), name)

    def test_user_declarations_win(self):
        # A user `Token` / `Span` / `Group` keeps working (decisions D-170).
        text = """
            const Token = struct { id: u32 }
            const Span = enum { A, B }
            fn f(t: Token, s: Span) u32 { t.id }
            pub fn main() i32 { 0 }
            """
        _, _, diags = front(text)
        self.assertEqual(diags.items, [], diags.render("short"))

    def test_ast_requires_an_ast_kind(self):
        _, _, diags = front("fn f(comptime a: Ast(5)) Tokens { quote {} }\npub fn main() i32 { 0 }")
        self.assertEqual(diags.codes(), [("T001", 1)])


class TemplateTests(unittest.TestCase):
    def test_quote_is_a_template_in_hir(self):
        c, _, diags = front("const Q = quote { a ( b $$ ) }\n")
        self.assertEqual(diags.items, [], diags.render("short"))
        sym = c.entry.lookup("Q")
        assert isinstance(sym, resolve.ConstSymbol) and sym.value is not None
        v = sym.value.value
        assert isinstance(v, macros.MTokens)
        self.assertEqual(macros.to_text(v), "a ( b $ )")
        self.assertEqual(v.length, 2)
        g = v.tree(1)
        assert isinstance(g, macros.MGroup)
        self.assertEqual(g.delim, "Paren")
        self.assertEqual(macros.to_text(g.tokens), "b $")

    def test_hygiene_context_is_the_defining_function(self):
        c, _, diags = front("fn mk() Tokens { quote { x } }\nconst Q = mk()\nconst R = quote { x }\n")
        self.assertEqual(diags.items, [], diags.render("short"))
        q = c.entry.lookup("Q").value.value  # type: ignore[union-attr]
        r = c.entry.lookup("R").value.value  # type: ignore[union-attr]
        self.assertEqual(q.tree(0).ctx, "mk")
        self.assertEqual(r.tree(0).ctx, "")
        # different contexts: different instance keys (4f's hygiene)
        self.assertNotEqual(macros.canonical(q), macros.canonical(r))

    def test_splices_are_checked_in_the_enclosing_scope(self):
        _, _, diags = front("fn f(comptime a: Tokens) Tokens { quote { $a $b } }\n")
        self.assertEqual(diags.codes(), [("N001", 1)])


class EvaluationTests(unittest.TestCase):
    def tokens(self, text: str, name: str = "X") -> macros.MTokens:
        v = const_value(self, text, name).value
        assert isinstance(v, macros.MTokens)
        return v

    def test_literal_tokens_keep_their_definition_spans(self):
        text = "const X = quote {\n  a\n    b\n}\n"
        t = self.tokens(text)
        self.assertEqual([line_col(macros.tree_first_span(t.tree(k))) for k in range(2)],
                         [("test.charmi", 2, 3), ("test.charmi", 3, 5)])
        self.assertTrue(t.tree(0).tok.nl_before)

    def test_spliced_tokens_keep_their_own_spans(self):
        text = "const A = quote {\n  inner\n}\nconst X = quote { [ $A ] }\n"
        t = self.tokens(text)
        g = t.tree(0)
        assert isinstance(g, macros.MGroup)
        self.assertEqual(line_col(g.open_span), ("test.charmi", 4, 19))
        self.assertEqual(line_col(macros.tree_first_span(g.tokens.tree(0))), ("test.charmi", 2, 3))
        # the spliced token takes the line position of its `$` (not first on a line)
        self.assertFalse(g.tokens.tree(0).tok.nl_before)

    def test_spans_survive_slice_concat_and_parse(self):
        text = """
const A = quote {
  x + 1
}
const B = quote { y }
const S = A.slice(1, 3) ?? quote {}
const C = B.concat(A)
fn parsed() Tokens {
    match A.parse(.Expr) {
        Ok(e) => match e.as_binary() {
            Some(b) => b.rhs.to_tokens(),
            None => quote {},
        },
        Err(_) => quote {},
    }
}
const P = parsed()
const SP: Span = A.span()
"""
        s = self.tokens(text, "S")
        self.assertEqual(line_col(macros.tree_first_span(s.tree(0))), ("test.charmi", 3, 5))
        c = self.tokens(text, "C")
        self.assertEqual([line_col(macros.tree_first_span(c.tree(k))) for k in range(4)],
                         [("test.charmi", 5, 19), ("test.charmi", 3, 3), ("test.charmi", 3, 5),
                          ("test.charmi", 3, 7)])
        p = self.tokens(text, "P")
        self.assertEqual(line_col(macros.tree_first_span(p.tree(0))), ("test.charmi", 3, 7))
        sp = const_value(self, text, "SP").value
        assert isinstance(sp, Span)
        self.assertEqual((line_col(sp), sp.end - sp.start), (("test.charmi", 3, 3), len("x + 1")))

    def test_empty_tokens_carry_the_span_of_their_expression(self):
        text = "const E = quote {}\nconst SP: Span = E.span()\n"
        sp = const_value(self, text, "SP").value
        assert isinstance(sp, Span)
        self.assertEqual(line_col(sp), ("test.charmi", 1, 11))

    def test_an_ast_splice_is_one_invisible_group(self):
        text = """
fn f() ParseError!Tokens {
    let a = quote { x + 1 }.parse(.Expr)?
    Ok(quote { $a * 2 })
}
const X = match f() { Ok(t) => t, Err(_) => quote {} }
"""
        t = self.tokens(text)
        g = t.tree(0)
        assert isinstance(g, macros.MGroup)
        self.assertEqual((g.delim, g.ast_kind, macros.to_text(g.tokens)), ("None", "Expr", "x + 1"))
        res = macros.parse_tokens(t, "Expr", g.open_span)
        assert isinstance(res, macros.MAst)
        b = macros.as_binary(res)
        assert b is not None
        self.assertEqual(b[0].tok.text, "*")
        self.assertEqual(macros.to_text(b[1].to_tokens()), "x + 1")

    def test_value_semantics(self):
        a = tokens_of_text("a")
        b = a
        a2 = a.appended("t1")
        self.assertEqual(b.length, 1)
        self.assertEqual(a2.length, 2)
        # appending to the older value again copies (the list is shared)
        b2 = b.appended("t2")
        self.assertEqual(b2.length, 2)
        self.assertEqual(b2.tree(1), "t2")
        self.assertEqual(a2.tree(1), "t1")
        s = a2.sliced(0, 1, None)
        s2 = s.appended("t3")
        self.assertEqual((a2.tree(1), s2.tree(1)), ("t1", "t3"))

    def test_value_semantics_in_charmi(self):
        text = """
fn f() Tokens {
    var a = quote { p }
    let b = a
    let q = match quote { q }.get(0) { Some(t) => t, None => return quote {} }
    a.push(q)
    b
}
const X = f()
"""
        self.assertEqual(macros.to_text(self.tokens(text)), "p")


class EqualityTests(unittest.TestCase):
    """Instance keys are equal exactly for values the program cannot tell
    apart (spec 6.1 "by value equality"; decisions D-179, amending D-177):
    spans, newlines and the `AstKind` of an invisible group are part of a
    code value."""

    def test_canonical_includes_spans_and_newlines(self):
        a = tokens_of_text("a + ( b )", "one.charmi")
        self.assertEqual(macros.canonical(a), macros.canonical(tokens_of_text("a + ( b )", "one.charmi")))
        self.assertNotEqual(macros.canonical(a), macros.canonical(tokens_of_text("a + ( b )", "two.charmi")))
        self.assertNotEqual(macros.canonical(a), macros.canonical(tokens_of_text("a  + ( b )", "one.charmi")))
        # Same offsets, a newline before `+`: D-002 makes it parse otherwise.
        self.assertNotEqual(macros.canonical(tokens_of_text("a\n+ (b)", "one.charmi")),
                            macros.canonical(tokens_of_text("a + (b)", "one.charmi")))
        c = tokens_of_text("a + ( c )", "one.charmi")
        self.assertNotEqual(macros.canonical(a), macros.canonical(c))

    def test_canonical_distinguishes_kind_escapes_groups_and_ast_kinds(self):
        self.assertNotEqual(macros.canonical(tokens_of_text("x")), macros.canonical(tokens_of_text("\"x\"")))
        self.assertNotEqual(macros.canonical(tokens_of_text("\\}")), macros.canonical(tokens_of_text("}")))
        flat = tokens_of_text("( a )")
        g = macros.MGroup("Paren", tokens_of_text("a"), None, None, flat.tree(0).tok.span,
                          flat.tree(2).tok.span, False)
        self.assertNotEqual(macros.canonical(flat), macros.canonical(macros.tokens_of([g], None)))
        # An invisible group parses as its `AstKind` (`(x + 1)` for an
        # `Expr`, bare tokens for a `Stmt`), so the kind is part of the key.
        inner = tokens_of_text("x + 1")
        sp = inner.tree(0).tok.span
        e = macros.MGroup("None", inner, None, None, sp, sp, False, "Expr")
        st = macros.MGroup("None", inner, None, None, sp, sp, False, "Stmt")
        self.assertNotEqual(macros.canonical(e), macros.canonical(st))

    def test_canonical_text_is_deterministic(self):
        # No `id()` / `hash()`: the text is the same in any process; long
        # keys are compacted with SHA-256.
        self.assertEqual(CT.canonical_text(tokens_of_text("a"), T.TOKENS), "[tIdent:1:a:@0:@8:x.charmi:0-1]")
        self.assertEqual(macros.canonical(tokens_of_text("a\n b")),
                         "[tIdent:1:a:@0:@8:x.charmi:0-1,tIdent:1:b:n@0:@8:x.charmi:3-4]")
        t = tokens_of_text("f ( x , y ) [ 1 ]")
        self.assertEqual(CT.canonical_text(t, T.TOKENS),
                         "#7585e04f711f495be95830b723cd20564494cf4537e9ac2d8604cde34abe10b9")

    def test_shared_groups_are_keyed_once(self):
        # `t = quote { ( $t ) ( $t ) }` 60 times: 2^60 tokens, but a key
        # (and a size) costs time linear in the distinct groups.
        text = """
fn big() Tokens {
    var t = quote { x }
    var i: usize = 0
    while i < 60 {
        t = quote { ( $t ) ( $t ) }
        i += 1
    }
    t
}
fn use_it(comptime t: Tokens, x: i32) i32 { x }
pub fn main() i32 { use_it(big(), 0) }
"""
        t0 = time.process_time()
        _, prog, diags = front(text)
        self.assertEqual(diags.items, [], diags.render("short"))
        self.assertLess(time.process_time() - t0, 2.0)
        names = [f.symbol for f in prog.functions if f.symbol.startswith("charmi.use_it(")]
        self.assertEqual(len(names), 1, names)

    def test_one_value_is_one_instance_and_two_sites_are_two(self):
        text = """
fn width(comptime t: Tokens, x: i32) i32 {
    const N: usize = comptime { t.len() }
    x +% N.truncate(i32)
}
const Q = quote { p q r }
fn a() i32 {
    // One value used twice: one instance.
    let x = width(Q, 1)
    let y = width(Q, 2)
    x +% y
}
fn c() i32 {
    // Equal-looking trees at two sites have different spans, which the
    // instance could read (`t.span().line`): two instances.
    width(quote { p q }, 3) +% width(quote { p q }, 4)
}
pub fn main() i32 { a() +% c() }
"""
        _, prog, diags = front(text)
        self.assertEqual(diags.items, [], diags.render("short"))
        names = [f.symbol for f in prog.functions if f.symbol.startswith("charmi.width(")]
        self.assertEqual(len(names), 3, names)

    def test_another_hygiene_context_is_another_instance(self):
        text = """
fn width(comptime t: Tokens, x: i32) i32 { x }
fn a() i32 { width(quote { p }, 1) }
fn b() i32 { width(quote { p }, 2) }
pub fn main() i32 { a() +% b() }
"""
        _, prog, diags = front(text)
        self.assertEqual(diags.items, [], diags.render("short"))
        names = [f.symbol for f in prog.functions if f.symbol.startswith("charmi.width(")]
        self.assertEqual(len(names), 2, names)


class ReviewMessageTests(unittest.TestCase):
    """Messages of the phase 4e review (decisions D-179)."""

    def errors(self, text: str, path: str = "test.charmi") -> list:
        _, _, diags = front(text, path)
        return [d for d in diags.items if d.severity == "error"]

    def test_a_macro_function_is_no_function_value(self):
        errs = self.errors("fn count(comptime t: Tokens) usize { t.len() }\n"
                           "pub fn main() i32 { let f = count  0 }\n")
        self.assertEqual([d.code for d in errs], ["T015"])
        self.assertIn("is a macro function", errs[0].message)
        self.assertNotIn("usize", errs[0].message)

    def test_types_spelled_alike_are_told_apart(self):
        errs = self.errors("const Tokens = struct { n: i32 }\nconst Q: Tokens = quote { a }\n")
        self.assertEqual([d.code for d in errs], ["T001"])
        self.assertEqual(errs[0].notes, ["expected `Tokens` declared at test.charmi:1:7, found `Tokens`, the "
                                         "built-in type of code values (spec 6.4)"])

    def test_the_run_time_part_of_a_code_constant(self):
        errs = self.errors("const Q = quote { a }\npub fn main() i32 { let n = Q.len()  0 }\n")
        self.assertEqual([d.code for d in errs], ["C008"])
        assert errs[0].help is not None
        self.assertIn("`const N: usize = Q.len()`", errs[0].help)
        self.assertNotIn("Q.0", errs[0].help)

    def test_a_value_spliced_in_a_repetition(self):
        errs = self.errors("fn a() Tokens {\n    let bytes: []u8 = \"abc\"\n    quote { $( $bytes )* }\n}\n"
                           "const A: []u8 = a().to_text()\n")
        self.assertEqual([d.code for d in errs], ["M004"])
        assert errs[0].help is not None
        self.assertIn("each element of the slice", errs[0].help)
        self.assertNotIn("std.meta.lit(bytes)", errs[0].help)

    def test_an_on_demand_import_does_not_supply_a_builtin_name(self):
        d = tempfile.mkdtemp()
        try:
            os.makedirs(os.path.join(d, "lex"))
            with open(os.path.join(d, "lex", "defs.charmi"), "w", encoding="utf-8") as f:
                f.write("pub const Token = struct { pub kind: i32 }\n")
            main = os.path.join(d, "main.charmi")
            text = "import lex.defs.*\npub fn main() i32 { let t = Token { kind: 3 }  t.kind }\n"
            with open(main, "w", encoding="utf-8") as f:
                f.write(text)
            errs = self.errors(text, main)
        finally:
            shutil.rmtree(d)
        self.assertEqual([e.code for e in errs], ["T009"])
        self.assertEqual(len(errs[0].notes), 1)
        self.assertIn("`import lex.defs.*` has an item `Token` too", errs[0].notes[0])
        self.assertIn("`import lex.defs.Token`", errs[0].notes[0])


class FragmentTests(unittest.TestCase):
    def parse(self, text: str, kind: str) -> object:
        return macros.parse_tokens(tokens_of_text(text), kind, Span(SourceFile("f", "f"), 0, 1))

    def test_each_kind(self):
        cases = [("a * (b + 1)", "Expr", "Binary"), ("P { x: 1 }", "Expr", "StructLit"),
                 ("let x: u8 = 1", "Stmt", "Let"), ("x += 1", "Stmt", "Assign"), ("{ a b }", "Block", "Block"),
                 ("fn f() u8 { 1 }", "Item", "FnDecl"), ("const C = 1", "Item", "ConstDecl"),
                 ("[]?u8", "Type", "SliceType"), ("E!u8", "Type", "ErrorUnionType"),
                 ("Some(x)", "Pattern", "EnumPat"), ("(a, _)", "Pattern", "TuplePat")]
        for text, kind, node_kind in cases:
            res = self.parse(text, kind)
            assert isinstance(res, macros.MAst), (text, res.message if isinstance(res, macros.ParseFailure) else "")
            self.assertEqual(macros.node_kind_name(res.node), node_kind, text)
            self.assertEqual(macros.to_text(res.to_tokens()), macros.to_text(tokens_of_text(text)), text)

    def test_trailing_tokens_are_an_error_at_the_first_one(self):
        res = self.parse("a b c", "Expr")
        assert isinstance(res, macros.ParseFailure)
        self.assertEqual(res.span.col, 3)
        self.assertIn("after the expression", res.message)
        res2 = self.parse("let x = 1 y", "Stmt")
        assert isinstance(res2, macros.ParseFailure)
        self.assertEqual(res2.span.col, 11)
        res3 = self.parse("{ a } { b }", "Block")
        assert isinstance(res3, macros.ParseFailure)
        self.assertEqual(res3.span.col, 7)

    def test_an_unexpected_end_is_at_the_end_of_the_last_token(self):
        res = self.parse("a +", "Expr")
        assert isinstance(res, macros.ParseFailure)
        self.assertEqual((res.span.col, res.span.end - res.span.start), (4, 0))
        self.assertEqual(res.message, "unexpected end of the tokens")

    def test_newline_rules_apply_as_in_source(self):
        # A `(` on a new line does not continue the expression as a call
        # (D-002): `f` then `(x)` -- two statements, not one call.
        res = self.parse("f\n(x)", "Expr")
        assert isinstance(res, macros.ParseFailure)
        ok = self.parse("f(x)", "Expr")
        assert isinstance(ok, macros.MAst)
        self.assertEqual(macros.node_kind_name(ok.node), "Call")

    def test_children_and_accessors(self):
        res = self.parse("f(a.b, 1)", "Expr")
        assert isinstance(res, macros.MAst)
        kids = macros.children(res)
        self.assertEqual([(k.kind, macros.to_text(k.to_tokens())) for k in kids],
                         [("Expr", "f"), ("Expr", "a . b"), ("Expr", "1")])
        call = macros.as_call(res)
        assert call is not None
        self.assertEqual(macros.as_ident(call[0]).tok.text, "f")  # type: ignore[union-attr]
        fl = macros.as_field(call[1][0])
        assert fl is not None
        self.assertEqual(fl[1].tok.text, "b")
        self.assertEqual(macros.as_lit(call[1][1]).tok.text, "1")  # type: ignore[union-attr]
        let = self.parse("let x: u8 = 1", "Stmt")
        assert isinstance(let, macros.MAst)
        self.assertEqual([k.kind for k in macros.children(let)], ["Pattern", "Type", "Expr"])


class LitTests(unittest.TestCase):
    def test_renderings(self):
        sp = Span(SourceFile("f", "f"), 0, 1)
        self.assertEqual(macros.tree_text(macros.lit_int(5, None, sp, "")), "5")
        self.assertEqual(macros.tree_text(macros.lit_int(5, "u8", sp, "")), "5u8")
        self.assertEqual(macros.tree_text(macros.lit_int(-5, "i32", sp, "")), "( - 5i32 )")
        self.assertEqual(macros.tree_text(macros.lit_float(0.1, 64, None, sp, "")), "0.1")  # type: ignore[arg-type]
        f32 = macros.f32_round(0.1)
        self.assertEqual(macros.tree_text(macros.lit_float(f32, 32, "f32", sp, "")), "0.1f32")  # type: ignore[arg-type]
        self.assertEqual(macros.tree_text(macros.lit_float(1e100, 64, None, sp, "")), "1e100")  # type: ignore[arg-type]
        self.assertEqual(macros.tree_text(macros.lit_float(2.0, 64, None, sp, "")), "2.0")  # type: ignore[arg-type]
        self.assertIsNone(macros.lit_float(float("inf"), 64, None, sp, ""))
        self.assertIsNone(macros.lit_float(float("nan"), 64, None, sp, ""))
        self.assertEqual(macros.lit_str(b"a\"b\n\x01", sp, "").tok.text, '"a\\"b\\n\\x01"')  # type: ignore[union-attr]
        self.assertIsNone(macros.lit_str(b"\xff", sp, ""))
        # every rendering lexes back to the same value
        for text in ("0.1", "1e100", "2.0", "5u8"):
            toks = lex(SourceFile("l", text), Diagnostics())
            self.assertEqual(toks[0].text, text)


def build(test: unittest.TestCase, path: str, extra_env: dict) -> str:
    """Compile ``path`` with --emit-llvm in a child process; the IR."""
    tmp = tempfile.mkdtemp(prefix="charmi0-quote-")
    test.addCleanup(shutil.rmtree, tmp, True)
    ll = os.path.join(tmp, "t.ll")
    exe = os.path.join(tmp, "t.out")
    env = dict(os.environ)
    env.update(extra_env)
    cmd = [sys.executable, "-m", "charmi0", "build", path, "-o", exe, "--emit-llvm=" + ll]
    r = subprocess.run(cmd, cwd=ROOT, env=env, capture_output=True, text=True)
    test.assertEqual(r.returncode, 0, r.stderr)
    with open(ll, encoding="utf-8") as f:
        return f.read()


class DeterminismTests(unittest.TestCase):
    def test_emitted_ir_does_not_depend_on_the_hash_seed(self):
        # The 4e run tests (spec 8.6, decisions D-177).
        for name in ("quote_tokens", "quote_splices", "ast_values"):
            path = os.path.join(ROOT, "tests", "run", name + ".charmi")
            ir0 = build(self, path, {"PYTHONHASHSEED": "0"})
            ir1 = build(self, path, {"PYTHONHASHSEED": "1"})
            self.assertEqual(ir0, ir1, name)


@performance
class PerformanceTests(unittest.TestCase):
    """Bounds recorded in decisions D-177 (CPU time of this process, the
    fastest of up to three runs, robust on a loaded machine)."""

    def best_time(self, text: str, limit: float) -> float:
        best = float("inf")
        for _ in range(3):
            t0 = time.process_time()
            _, _, diags = front(text)
            best = min(best, time.process_time() - t0)
            self.assertEqual(diags.items, [], diags.render("short"))
            if best < limit:
                break
        return best

    def test_ten_thousand_pushes(self):
        text = """
fn build() Tokens {
    var out = quote {}
    let x = match quote { x }.get(0) { Some(t) => t, None => return quote {} }
    var i: usize = 0
    while i < 10000 {
        out.push(x)
        i += 1
    }
    out
}
const N: usize = build().len()
"""
        self.assertLess(self.best_time(text, 2.0), 2.0)

    def test_a_repetition_over_ten_thousand_elements(self):
        text = """
const XS = [quote { x }] ** 10000
const N: usize = comptime { let xs = &XS
    quote { $( $xs , )* }.len() }
"""
        self.assertLess(self.best_time(text, 2.0), 2.0)

    def test_ten_thousand_concats(self):
        # `out = out.concat(x)` appends in place (decisions D-179).
        text = """
fn build() Tokens {
    var t = quote {}
    var i: usize = 0
    while i < 10000 {
        t = t.concat(quote { a + 1 })
        i += 1
    }
    t
}
const N: usize = build().len()
"""
        self.assertLess(self.best_time(text, 2.0), 2.0)

    def test_walking_a_shared_tree_is_charged_first(self):
        # 2^40 tokens built cheaply: `to_text` / `parse` are charged from
        # the memoized size before they walk, so they stop at C002 at once.
        for use in ("big().to_text().len", "match big().parse(.Expr) { Ok(_) => 1, Err(_) => 0 }"):
            text = """
fn big() Tokens {
    var t = quote { x }
    var i: usize = 0
    while i < 40 {
        t = quote { ( $t ) ( $t ) }
        i += 1
    }
    t
}
const S: usize = """ + use + "\n"
            t0 = time.process_time()
            _, _, diags = front(text)
            self.assertLess(time.process_time() - t0, 2.0)
            self.assertEqual([d.code for d in diags.items], ["C002"], diags.render("short"))

    def test_parsing_twenty_thousand_tokens(self):
        # `fn f() { a+a+...+a }`: 20,000 tokens and more, parsed as one `Item`.
        body = " + ".join(["a"] * 10000)
        text = "const N: usize = comptime { match quote { fn f() { " + body + \
            " } }.parse(.Item) { Ok(i) => i.to_tokens().len(), Err(_) => 0 } }\n"
        self.assertLess(self.best_time(text, 2.0), 2.0)


if __name__ == "__main__":
    unittest.main()
