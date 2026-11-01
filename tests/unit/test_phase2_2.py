"""Unit tests for phase 2.2: the option-default operator ``opt ?? alt``
(spec 5.1, the spec 2 precedence table; decisions D-111).

Covers the lexer (``??`` is one token), the parser (binding power between
``..`` and ``or``, right-associativity, ``??T`` in type position, the
newline rule, S001 for a ``x??`` with no right-hand side), sema (the
``HMatch`` desugaring with ``match_span`` at the ``??``, the result type of
``?T ?? T`` / ``?T ?? ?T`` / ``?T ?? never``, coercions on the right, T028),
lowering (the right-hand side only on the ``None`` edge, the join's
``merge_span``) and the checkers (L003 at the ``??``, the left operand
moved out).  The review fixes: ``?T`` tails of blocks / ``if`` / ``match``,
``null`` / ``.None`` alternatives, independence from the expected type,
the T018 / T001 helps (D-111), and ``break`` / ``continue`` in heads and
``while`` conditions (D-112, T029).
"""

from __future__ import annotations

import textwrap
import unittest

from charmi0 import ast, cir, hir, lower
from charmi0 import types as T
from charmi0.diagnostics import Diagnostics, SourceFile
from charmi0.lexer import lex
from charmi0.parser import Parser, parse, sexp

from tests.unit.test_parser import SPEC
from tests.unit.test_phase2b import TICKET, all_diags, checked, fn_named, front, insts, lower_src
from tests.unit.test_sema import iter_exprs


def tokens(text: str) -> list[tuple[str, str]]:
    diags = Diagnostics()
    out = []
    for t in lex(SourceFile("t.charmi", text), diags):
        if t.kind != "eof":
            out.append((t.kind, t.text))
    return out


def E(text: str) -> str:
    diags = Diagnostics()
    src = SourceFile("t.charmi", text)
    p = Parser(src, lex(src, diags), diags)
    e = p.parse_expr(0, False)
    if not p.at_eof() or diags.items:
        raise AssertionError(f"{text!r}: {diags.render('short')}")
    return sexp(e)


def parse_diags(text: str) -> Diagnostics:
    diags = Diagnostics()
    parse(SourceFile("t.charmi", textwrap.dedent(text)), diags)
    return diags


def text_of(span) -> str:
    return span.file.text[span.start:span.end]


def coalesce_matches(f: hir.HFunction) -> list[hir.HMatch]:
    """The `??` matches of ``f`` in source order."""
    ms = [h for h in iter_exprs(f.body) if isinstance(h, hir.HMatch) and text_of(h.match_span) == "??"]
    return sorted(ms, key=lambda m: m.match_span.start)


class LexerTests(unittest.TestCase):
    def test_double_question_is_one_token(self):
        self.assertEqual(tokens("a ?? b"), [("ident", "a"), ("punct", "??"), ("ident", "b")])
        # `x??` is never two postfix `?` (spec 5.1)
        self.assertEqual(tokens("x??"), [("ident", "x"), ("punct", "??")])
        # longest match: `???` is `??` then `?`; `? ?` stays two tokens
        self.assertEqual(tokens("???"), [("punct", "??"), ("punct", "?")])
        self.assertEqual(tokens("????u8"), [("punct", "??"), ("punct", "??"), ("ident", "u8")])
        self.assertEqual(tokens("x? ?"), [("ident", "x"), ("punct", "?"), ("punct", "?")])
        self.assertEqual(tokens("(x?)?"), [("punct", "("), ("ident", "x"), ("punct", "?"), ("punct", ")"),
                                           ("punct", "?")])


class ParserTests(unittest.TestCase):
    def test_precedence_level_12_right_associative(self):
        cases = [
            ("a ?? b", "(?? a b)"),
            ("a ?? b ?? c", "(?? a (?? b c))"),
            ("a or b ?? c", "(?? (or a b) c)"),
            ("a ?? b or c", "(?? a (or b c))"),
            ("a and b ?? c == d", "(?? (and a b) (== c d))"),
            ("a ?? b + c", "(?? a (+ b c))"),
            ("x as ?u8 ?? 5", "(?? (as x (optional u8)) 5)"),
            # `..` stays the loosest (D-021)
            ("a ?? b .. c", "(.. (?? a b) c)"),
            ("0..n ?? 3", "(.. 0 (?? n 3))"),
            ("x? ?? y", "(?? (? x) y)"),
            ("(x?)?", "(? (paren (? x)))"),
            ("a ?? return b", "(?? a (return b))"),
            ("a ?? break", "(?? a (break))"),
            ("a ?? continue", "(?? a (continue))"),
        ]
        for text, want in cases:
            with self.subTest(text=text):
                self.assertEqual(E(text), want)

    def test_old_precedence_table_unchanged(self):
        cases = [
            ("a + b * c", "(+ a (* b c))"),
            ("a or b and c", "(or a (and b c))"),
            ("byte & 0x80 == 0", "(== (& byte 128) 0)"),
            ("a * b as u64", "(* a (as b u64))"),
            ("a + 1..b or c", "(.. (+ a 1) (or b c))"),
        ]
        for text, want in cases:
            with self.subTest(text=text):
                self.assertEqual(E(text), want)

    def test_type_prefix_is_two_option_markers(self):
        cases = [
            ("??u8", "(optional (optional u8))"),
            ("???u8", "(optional (optional (optional u8)))"),
            ("??&u32", "(optional (optional (& u32)))"),
            ("[2]??u8", "(arraytype 2 (optional (optional u8)))"),
            ("[]??u8", "(slicetype (optional (optional u8)))"),
            ("fn(??u8) ??u8", "(fntype (params (optional (optional u8))) (optional (optional u8)))"),
        ]
        for text, want in cases:
            with self.subTest(text=text):
                self.assertEqual(E(text), want)
        mod = parse(SourceFile("t.charmi", "fn f(o: ??u8) ??u8 { o }\n"), Diagnostics())
        fn = mod.items[0]
        assert isinstance(fn, ast.FnDecl)
        self.assertEqual(sexp(fn.ret), "(optional (optional u8))")
        inner = fn.ret.inner
        assert isinstance(inner, ast.OptionalType)
        self.assertEqual((inner.span.start - fn.ret.span.start, inner.span.end), (1, fn.ret.span.end))

    def test_op_span_is_the_token(self):
        diags = Diagnostics()
        src = SourceFile("t.charmi", "a ?? b")
        e = Parser(src, lex(src, diags), diags).parse_expr(0, False)
        assert isinstance(e, ast.Binary) and e.op_span is not None
        self.assertEqual((e.op_span.start, e.op_span.end), (2, 4))

    def test_newline_before_double_question_continues(self):
        # D-002: `??` is not a line-breaking operator
        diags = Diagnostics()
        mod = parse(SourceFile("t.charmi", "fn f() {\n  let a = b\n    ?? c\n}\n"), diags)
        self.assertEqual(diags.codes(), [])
        fn = mod.items[0]
        assert isinstance(fn, ast.FnDecl) and fn.body is not None
        self.assertEqual(sexp(fn.body), "(block (let a _ (?? b c)))")
        mod2 = parse(SourceFile("t.charmi", "fn f() {\n  let a = b ??\n    c\n}\n"), Diagnostics())
        self.assertEqual(sexp(mod2.items[0].body), "(block (let a _ (?? b c)))")

    def test_missing_right_hand_side_is_s001_with_help(self):
        diags = parse_diags("""\
            fn f(x: ??u8) ?u8 {
                x??
            }
            fn g(x: ??u8) ?u8 {
                let v = x??
                let w = 1
                v
            }
            """)
        self.assertEqual(diags.codes(), [("S001", 2), ("S001", 5)])
        d = diags.items[0]
        self.assertEqual(text_of(d.span), "??")
        self.assertIn("right-hand side of `??`", d.message)
        self.assertIn("(x?)?", d.help or "")
        self.assertIn("keyword `let`", diags.items[1].message)
        # at end of file it is the usual S005
        self.assertEqual(parse_diags("fn f(x: ??u8) ?u8 {\n  x??").codes(), [("S005", 1)])


    def test_spec_3_5_line_parses(self):
        # docs/spec.md 3.5 (`write_all`): its `??` line (3.6's vector examples
        # have `?? break` lines too, parsed by the spec example tests).
        with open(SPEC, "r", encoding="utf-8") as f:
            lines = [ln.strip() for ln in f.read().split("\n")
                     if " ?? " in ln and ln.startswith("    ") and "rest.slice" in ln]
        self.assertEqual(lines, ["rest = rest.slice(n, rest.len) ?? return Err(IoError.Short)"])
        diags = Diagnostics()
        mod = parse(SourceFile("t.charmi", "fn f() {\n" + lines[0] + "\n}\n"), diags)
        self.assertEqual(diags.codes(), [])
        self.assertEqual(sexp(mod.items[0].body),
                         "(block (= rest (?? (call (. rest slice) n (. rest len)) "
                         "(return (call Err (. IoError Short))))))")


class SemaTests(unittest.TestCase):
    def test_desugars_to_match_at_the_operator(self):
        prog = checked(self, """
            fn f(o: ?u32) u32 {
                o ?? 5
            }
            """)
        f = fn_named(prog, "f")
        ms = coalesce_matches(f)
        self.assertEqual(len(ms), 1)
        m = ms[0]
        self.assertEqual(m.ref_mode, "")
        self.assertEqual(m.ty, T.U32)
        self.assertIsInstance(m.scrutinee, hir.HLocalRef)
        some, none = m.arms
        self.assertIsInstance(some.pats[0], hir.HPatVariant)
        self.assertEqual(some.pats[0].variant, T.SOME_VARIANT)
        self.assertIsInstance(some.body, hir.HLocalRef)
        self.assertTrue(hir.is_internal_local(some.body.local))
        self.assertEqual(none.pats[0].variant, T.NONE_VARIANT)
        self.assertIsInstance(none.body, hir.HIntLit)
        self.assertEqual((none.body.ty, none.body.value), (T.U32, 5))

    def test_result_types(self):
        prog = checked(self, """
            fn plain(o: ?u32, d: u32) u32 { o ?? d }
            fn chain(a: ?u32, b: ?u32) ?u32 { a ?? b }
            fn diverge(o: ?u32) ?u32 {
                let v = o ?? return None
                Some(v)
            }
            fn expected_opt(o: ?u32) ?u32 {
                let x: ?u32 = o ?? 7
                x
            }
            fn nested(o: ??u8) ?u8 { o ?? None }
            fn none_rhs(o: ?u8) ?u8 { o ?? None }
            """)
        m = coalesce_matches(fn_named(prog, "plain"))[0]
        self.assertEqual(m.ty, T.U32)
        m = coalesce_matches(fn_named(prog, "chain"))[0]
        self.assertTrue(T.is_option(m.ty))
        self.assertIsInstance(m.arms[0].body, hir.HMakeEnum)  # `Some($some)` rebuilt
        m = coalesce_matches(fn_named(prog, "diverge"))[0]
        self.assertEqual(m.ty, T.U32)
        self.assertIsInstance(m.arms[1].body, hir.HReturn)
        # The `??`'s own expected type is never consulted (D-111): `o ?? 7`
        # is a `u32`, which the `let` then coerces to `?u32`.
        m = coalesce_matches(fn_named(prog, "expected_opt"))[0]
        self.assertEqual(m.ty, T.U32)
        self.assertIsInstance(m.arms[1].body, hir.HIntLit)
        lets = [s for s in fn_named(prog, "expected_opt").body.stmts if isinstance(s, hir.HLet)]
        self.assertIsInstance(lets[0].init, hir.HMakeEnum)
        self.assertIs(lets[0].init.payload, m)
        m = coalesce_matches(fn_named(prog, "nested"))[0]
        self.assertEqual(str(m.ty), "?u8")  # `None` is the payload's `None`
        m = coalesce_matches(fn_named(prog, "none_rhs"))[0]
        self.assertEqual(str(m.ty), "?u8")

    def test_right_hand_side_coercions(self):
        prog = checked(self, """
            fn r(xs: []u8, z: &u8) u8 { *(xs.get(0) ?? z) }
            fn m(xs: []u8) u8 {
                var z: u8 = 3
                *(xs.get(0) ?? &mut z)
            }
            fn s(xs: []u8) []u8 { xs.slice(1, 2) ?? "" }
            fn p(o: ?*u8, q: *u8) *u8 { o ?? q }
            fn pp(o: ?*u8, q: ?*u8) ?*u8 { o ?? q }
            """)
        m = coalesce_matches(fn_named(prog, "m"))[0]
        self.assertEqual(str(m.ty), "&u8")
        self.assertIsInstance(m.arms[1].body, hir.HCoerce)
        self.assertEqual(m.arms[1].body.kind, "mut_to_shared")
        m = coalesce_matches(fn_named(prog, "s"))[0]
        self.assertEqual(str(m.ty), "[]u8")
        self.assertIsInstance(m.arms[1].body, hir.HMakeSlice)
        m = coalesce_matches(fn_named(prog, "p"))[0]
        self.assertEqual(str(m.ty), "*u8")
        m = coalesce_matches(fn_named(prog, "pp"))[0]
        self.assertIsInstance(m.arms[0].body, hir.HCoerce)  # `Some(p)` of a `?*T` is a pointer
        self.assertEqual(m.arms[0].body.kind, "ptr")

    def test_t028_messages(self):
        prog, diags = front("""
            const E = enum { Bad }
            fn g() E!u32 { Ok(1) }
            fn a() u32 { g() ?? 0 }
            fn b(x: u32) u32 { x ?? 0 }
            fn c(r: &?u32) u32 { r ?? 0 }
            fn d() ?u32 { g() ?? None }
            """)
        self.assertEqual(diags.codes(), [("T028", 4), ("T028", 5), ("T028", 6), ("T028", 7)])
        for d in diags.items:
            self.assertEqual(text_of(d.span), "??")
            self.assertEqual(len(d.secondary), 1)
        self.assertIn("error union `E!u32`", diags.items[0].message)
        self.assertIn("`?`", diags.items[0].help or "")
        self.assertIn("linear payloads", diags.items[0].help or "")
        self.assertIn("found `u32`", diags.items[1].message)
        self.assertIn("*r ?? alt", diags.items[2].help or "")

    def test_rhs_option_mismatch_help(self):
        _, diags = front("fn f(a: ?u32, b: ?u8) u32 { a ?? b }\n")
        self.assertEqual(diags.codes(), [("T001", 1)])
        self.assertIn("`?u32`", diags.items[0].help or "")

    def test_never_left_operand(self):
        prog = checked(self, """
            fn f() u32 {
                let v: u32 = (return 1) ?? 2
                v
            }
            """)
        self.assertEqual(coalesce_matches(fn_named(prog, "f")), [])

    def test_not_a_constant(self):
        # Phase 4a: a constant's initializer is checked in full (decisions
        # D-143), so `5 ?? 1` is T028 like anywhere else.
        _, diags = front("const C: u32 = 5 ?? 1\n")
        self.assertEqual(diags.codes(), [("T028", 1)])


class AlternativeTests(unittest.TestCase):
    """The review fixes of D-111's typing rule: `?T` tails of blocks / `if`
    / `match`, the option constructors `null` / `.None` / `.Some(x)`, and
    the independence from the `??`'s expected type."""

    def test_option_tails_make_an_option(self):
        prog = checked(self, """
            fn blk(a: ?u32, b: ?u32) u32 {
                let r = a ?? { b }
                r ?? 0
            }
            fn uns(a: ?u32, b: ?u32) u32 {
                let r = a ?? unsafe { b }
                r ?? 0
            }
            fn cond(a: ?u32, b: ?u32, c: bool) u32 {
                let r = a ?? (if c { b } else { b })
                r ?? 0
            }
            fn arms(a: ?u32, b: ?u32) u32 {
                let r = a ?? match b { Some(v) => Some(v +% 1), None => None }
                r ?? 0
            }
            fn none_tail(a: ?u32) u32 {
                let r = a ?? { None }
                r ?? 0
            }
            fn plain_tail(a: ?u32) u32 { a ?? { 5 } }
            """)
        for name in ("blk", "uns", "cond", "arms", "none_tail"):
            with self.subTest(fn=name):
                ms = coalesce_matches(fn_named(prog, name))
                self.assertEqual([str(m.ty) for m in ms], ["?u32", "u32"])
                self.assertIsInstance(ms[0].arms[0].body, hir.HMakeEnum)  # `Some($some)` rebuilt
        m = coalesce_matches(fn_named(prog, "plain_tail"))[0]
        self.assertEqual(m.ty, T.U32)
        self.assertEqual(m.arms[1].body.ty, T.U32)

    def test_mixed_tails_wrap_the_payload_ones(self):
        prog = checked(self, """
            fn f(a: ?u32, b: ?u32, c: bool) u32 {
                let r = a ?? if c { b } else { 5 }
                let s = a ?? match c { true => 6, false => b }
                (r ?? 0) +% (s ?? 0)
            }
            """)
        ms = coalesce_matches(fn_named(prog, "f"))
        self.assertEqual([str(m.ty) for m in ms[:2]], ["?u32", "?u32"])
        alt = ms[0].arms[1].body
        assert isinstance(alt, hir.HIf)
        self.assertEqual((str(alt.ty), str(alt.then.ty), str(alt.else_.ty)), ("?u32", "?u32", "?u32"))
        assert isinstance(alt.else_, hir.HBlock)
        self.assertIsInstance(alt.else_.tail, hir.HMakeEnum)  # `{ Some(5) }`
        alt2 = ms[1].arms[1].body
        assert isinstance(alt2, hir.HMatch)
        self.assertEqual(str(alt2.ty), "?u32")
        self.assertIsInstance(alt2.arms[0].body, hir.HMakeEnum)  # `Some(6)`
        self.assertIsInstance(alt2.arms[1].body, hir.HLocalRef)  # `b` as it is

    def test_option_constructor_forms(self):
        prog = checked(self, """
            const Mode = enum { None, Fast }
            fn null_alt(p: ?*u8) ?*u8 {
                let c = p ?? null
                c
            }
            fn dot_none(o: ?u32) ?u32 {
                let c = o ?? .None
                c
            }
            fn dot_some(o: ?u32) ?u32 {
                let c = o ?? .Some(3)
                c
            }
            fn own_variant(m: ?Mode) Mode {
                let c = m ?? .None
                c
            }
            """)
        m = coalesce_matches(fn_named(prog, "null_alt"))[0]
        self.assertEqual(str(m.ty), "?*u8")
        self.assertIsInstance(m.arms[1].body, hir.HNullLit)
        self.assertEqual(str(coalesce_matches(fn_named(prog, "dot_none"))[0].ty), "?u32")
        self.assertEqual(str(coalesce_matches(fn_named(prog, "dot_some"))[0].ty), "?u32")
        # `.None` is the payload's own variant when it has one
        self.assertEqual(str(coalesce_matches(fn_named(prog, "own_variant"))[0].ty), "Mode")

    def test_expected_type_does_not_change_the_value(self):
        # `x ?? None` with `x: ??u8` is always the payload's `None` (a
        # `?u8`); an annotation only coerces that result (D-111).
        prog = checked(self, """
            fn tail(x: ??u8) ??u8 { x ?? None }
            fn annotated(x: ??u8) ??u8 {
                let b: ??u8 = x ?? None
                b
            }
            fn plain(x: ??u8) ??u8 {
                let tmp = x ?? None
                let a: ??u8 = tmp
                a
            }
            """)
        for name in ("tail", "annotated", "plain"):
            with self.subTest(fn=name):
                m = coalesce_matches(fn_named(prog, name))[0]
                self.assertEqual(str(m.ty), "?u8")
                self.assertEqual(str(m.arms[1].body.ty), "?u8")
        body = fn_named(prog, "tail").body
        self.assertIsInstance(body.tail, hir.HMakeEnum)  # `Some(x ?? None)`


class DiagnosticTests(unittest.TestCase):
    def test_untyped_left_operand_t018(self):
        _, diags = front("""
            const C = enum { A, B }
            fn f(x: ??u32) u32 { x ?? None ?? 3 }
            fn g() u32 { None ?? 3 }
            fn h(p: *u8) *u8 { null ?? p }
            fn k() C { .A ?? .B }
            """)
        self.assertEqual(diags.codes(), [("T018", 3), ("T018", 4), ("T018", 5), ("T018", 6)])
        grouped, plain, null, dot = diags.items
        self.assertEqual(text_of(grouped.span), "None")
        self.assertIn("right-associative", grouped.help or "")
        self.assertIn("`(a ?? None) ?? d`", grouped.help or "")
        self.assertIn("typed on its own", plain.help or "")
        self.assertNotIn("right-associative", plain.help or "")
        self.assertIn("`null`", null.message)
        self.assertIn("`.A`", dot.message)
        # parenthesized, the grouping is explicit
        _, diags = front("fn f(x: ??u32) u32 { (x ?? None) ?? 3 }\n")
        self.assertEqual(diags.codes(), [])

    def test_precedence_help_and_no_cascade(self):
        _, diags = front("""
            fn f(o: ?u32) bool { o ?? 0 == 1 }
            fn g(o: ?u32, y: bool) bool { o ?? 1 > 0 and y }
            """)
        self.assertEqual(diags.codes(), [("T001", 2), ("T001", 3)])
        eq, conj = diags.items
        self.assertEqual(text_of(eq.span), "0 == 1")
        self.assertIn("`(a ?? b) == c`", eq.help or "")
        self.assertIn("`(a ?? b) and c`", conj.help or "")
        # a mismatched alternative leaves the `??` untyped: no T028 later
        _, diags = front("""
            fn f(o: ?u32) u32 {
                let c = o ?? true
                c ?? 1
            }
            """)
        self.assertEqual(diags.codes(), [("T001", 3)])

    def test_defaulted_literal_help(self):
        _, diags = front("""
            fn f() u8 {
                let x: u8 = Some(1) ?? 2
                x
            }
            fn g() ?u8 { Some(1u8) ?? None }
            fn h() i64 { Some(-1) ?? 2 }
            """)
        self.assertEqual(diags.codes(), [("T001", 3), ("T001", 7)])
        d = diags.items[0]
        self.assertEqual(text_of(d.span), "Some(1) ?? 2")
        self.assertIn("found `i32`", d.message)
        self.assertEqual([text_of(l.span) for l in d.secondary], ["1"])
        self.assertIn("`1u8`", d.help or "")
        self.assertIn("`-1i64`", diags.items[1].help or "")


class WhileConditionTests(unittest.TestCase):
    """Decisions D-112: `break` / `return` in a head take no `{` value,
    and `break` / `continue` in a `while` condition are T029."""

    def test_head_break_return_take_no_block(self):
        cases = [
            ("while o ?? break { x }", "(while (?? o (break)) (block (tail x)))"),
            ("if o ?? return { 1 } else { 0 }", "(if (?? o (return)) (block (tail 1)) (block (tail 0)))"),
            ("for x in xs ?? break { x }", "(for x (?? xs (break)) (block (tail x)))"),
            # outside a head, and parenthesized, a block is still the value
            ("loop { break { 5 } }", "(loop (block (tail (break (block (tail 5))))))"),
            ("while (o ?? break { 1 }) { x }", "(while (paren (?? o (break (block (tail 1))))) (block (tail x)))"),
        ]
        for text, want in cases:
            with self.subTest(text=text):
                self.assertEqual(E(text), want)

    def test_t029(self):
        _, diags = front("""
            fn f(o: ?bool) u32 {
                var n: u32 = 0
                while o ?? break { n = n +% 1 }
                loop {
                    while (o ?? continue) { n = n +% 1 }
                    while (o ?? break) and n < 3 { n = n +% 1 }
                    break
                }
                n
            }
            """)
        self.assertEqual(diags.codes(), [("T029", 4), ("T029", 6), ("T029", 7)])
        self.assertEqual(text_of(diags.items[0].span), "break")
        self.assertIn("cannot leave this `while`", diags.items[0].help or "")
        self.assertIn("enclosing loop", diags.items[1].help or "")

    def test_loops_and_closures_inside_the_condition(self):
        # a loop of the condition's own, or a closure, is not the condition
        prog = checked(self, """
            fn f(o: ?bool) u32 {
                var n: u32 = 0
                while loop { break o ?? false } { n = n +% 1  if n > 3 { break } }
                for x in 0..(o ?? true) as u32 { n = n +% x }
                n
            }
            """)
        self.assertIsNotNone(prog)
        _, diags = front("""
            fn f(o: ?bool) void {
                while (fn |o| () bool { o ?? break })() {}
            }
            """)
        self.assertEqual([c for (c, _) in diags.codes()], ["T011"])


class LoweringTests(unittest.TestCase):
    def test_lazy_right_hand_side_and_merge_span(self):
        src = """
            fn d() u32 { 7 }
            fn f(o: ?u32) u32 {
                o ?? d()
            }
            """
        cprog = lower_src(self, src)
        f = fn_named(cprog, "f")
        joins = [b for b in f.reachable_blocks if b.merge_span is not None and text_of(b.merge_span) == "??"]
        self.assertTrue(len(joins) >= 1)
        # the call of `d` is in a block that only the `None` edge reaches
        entry = f.blocks[0]
        self.assertIsInstance(entry.term, cir.Branch)
        calls = [b for b in f.reachable_blocks for i in b.insts if isinstance(i, cir.Call)]
        self.assertEqual(len(calls), 1)
        self.assertIsNot(calls[0], entry)
        # ... which is the `None` (else) edge of the entry's discriminant test
        self.assertIsNot(calls[0], entry.term.then)

    def test_linear_payload_moved_out(self):
        cprog = lower_src(self, TICKET + """
            fn f(o: ?Ticket) Ticket {
                o ?? Ticket.new(1)
            }
            """)
        f = fn_named(cprog, "f")
        moves = [i for i in insts(f) if isinstance(i, cir.Assign) and isinstance(i.value, cir.Use)
                 and isinstance(i.value.operand, cir.Move) and i.value.operand.place.proj]
        self.assertTrue(any(isinstance(m.value.operand.place.proj[0], cir.ProjVariant) for m in moves))


class CheckerTests(unittest.TestCase):
    def test_l003_at_the_operator(self):
        diags = all_diags(TICKET + """
fn f(o: ?u32, t: Ticket) u32 {
    let v = o ?? t.redeem()
    v
}
""")
        self.assertEqual([d.code for d in diags.items], ["L003"])
        self.assertEqual(text_of(diags.items[0].span), "??")

    def test_linear_option_consumed(self):
        diags = all_diags(TICKET + """
fn f(o: ?Ticket) u32 {
    let a = o ?? Ticket.new(1)
    let b = o ?? Ticket.new(2)
    a.redeem() +% b.redeem()
}
""")
        self.assertEqual([d.code for d in diags.items], ["L002"])

    def test_accepted_programs(self):
        diags = all_diags(TICKET + """
fn f(o: ?Ticket, t: Ticket) u32 {
    let a = o ?? return t.redeem()
    a.redeem() +% t.redeem()
}
fn g(slot: ?&mut u32, spare: &mut u32) void {
    let r = slot ?? spare
    *r = 1
}
""")
        self.assertFalse(diags.has_errors, diags.render("short"))


if __name__ == "__main__":
    unittest.main()
