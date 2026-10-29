"""Unit tests for phase 2.3: the pipeline operator ``lhs |> rhs`` and its
topic ``_`` (spec 2 "Pipelines", the spec 2 precedence table level 13;
decisions D-133).

Covers the lexer (``|>`` is one token, closure capture bars unchanged), the
parser (binding power between ``..`` and ``??``, left-associativity, the
whole right-hand side as the stage, a leading ``|>`` continuing a line),
sema (the ``HBlock`` desugaring with the hidden local ``_``, literal
topics, the ``&mut`` reborrow, ``_`` resolution to the nearest pipeline,
T033 / T034 / T035 and their no-cascade rules, unnamed parameters),
lowering (the topic is a user local named ``_`` ending at the ``|>``, the
left operand evaluated first) and the checkers (L001 at the ``|>`` with
its help, L002, L003, B003, the range analysis through the topic, L010
reported once), and the review fixes of decisions D-134 (``ReviewTests``).
"""

from __future__ import annotations

import textwrap
import unittest

from charmi0 import ast, cir, hir
from charmi0 import types as T
from charmi0.diagnostics import Diagnostics, SourceFile
from charmi0.lexer import lex
from charmi0.parser import Parser, parse, sexp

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


def text_of(span) -> str:
    return span.file.text[span.start:span.end]


def pipelines(f: hir.HFunction) -> list[hir.HBlock]:
    """The pipeline blocks of ``f`` (``end_span`` is a ``|>``), in source order."""
    out = [h for h in iter_exprs(f.body) if isinstance(h, hir.HBlock) and text_of(h.end_span) == "|>"]
    return sorted(out, key=lambda b: b.end_span.start)


def topic_refs(h: hir.HExpr) -> list[hir.HLocalRef]:
    return [x for x in iter_exprs(h) if isinstance(x, hir.HLocalRef) and x.local.topic]


def codes(text: str) -> list[tuple[str, int]]:
    _prog, diags = front(text)
    return diags.codes()


class LexerTests(unittest.TestCase):
    def test_pipe_is_one_token(self):
        self.assertEqual(tokens("a |> b"), [("ident", "a"), ("punct", "|>"), ("ident", "b")])
        self.assertEqual(tokens("a|>f(_)"), [("ident", "a"), ("punct", "|>"), ("ident", "f"), ("punct", "("),
                                             ("ident", "_"), ("punct", ")")])
        # `| >` with a space stays two tokens; `|>=` is `|>` then `=`
        self.assertEqual(tokens("a | > b"), [("ident", "a"), ("punct", "|"), ("punct", ">"), ("ident", "b")])
        self.assertEqual(tokens("|>="), [("punct", "|>"), ("punct", "=")])
        self.assertEqual(tokens("|="), [("punct", "|=")])

    def test_closure_bars_unchanged(self):
        # An empty capture list and `fn |x| (y: u32)` lex exactly as before.
        self.assertEqual(tokens("fn || ()"), [("kw", "fn"), ("punct", "|"), ("punct", "|"), ("punct", "("),
                                              ("punct", ")")])
        self.assertEqual(tokens("fn |x| (y"), [("kw", "fn"), ("punct", "|"), ("ident", "x"), ("punct", "|"),
                                               ("punct", "("), ("ident", "y")])
        self.assertEqual(tokens("fn |&mut x|"), [("kw", "fn"), ("punct", "|"), ("punct", "&"), ("kw", "mut"),
                                                 ("ident", "x"), ("punct", "|")])
        mod = parse(SourceFile("t.charmi", "fn f(a: u32) u32 { let g = fn |a| (y: u32) u32 { a |> _ +% y }\n"
                                           "  g(1) }\n"), Diagnostics())
        self.assertIn("(|> a (+% _ y))", sexp(mod.items[0]))


class ParserTests(unittest.TestCase):
    def test_precedence_level_13_left_associative(self):
        cases = [
            ("a |> f(_)", "(|> a (call f _))"),
            ("a |> f(_) |> g(_)", "(|> (|> a (call f _)) (call g _))"),
            # the whole arithmetic is the stage; `??` binds tighter
            ("x |> _ * 2 +% 1", "(|> x (+% (* _ 2) 1))"),
            ("o |> _ ?? 0", "(|> o (?? _ 0))"),
            ("a ?? b |> f(_)", "(|> (?? a b) (call f _))"),
            ("a or b |> _ and c", "(|> (or a b) (and _ c))"),
            ("x |> _ == 1", "(|> x (== _ 1))"),
            ("x |> _ as u64", "(|> x (as _ u64))"),
            # postfix operators belong to the stage
            ("x |> parse(_)? |> g(_)", "(|> (|> x (? (call parse _))) (call g _))"),
            ("x |> _.w *% _.h", "(|> x (*% (. _ w) (. _ h)))"),
            # `..` stays the loosest (D-021)
            ("0..n |> f(_)", "(.. 0 (|> n (call f _)))"),
            ("a |> f(_) .. b", "(.. (|> a (call f _)) b)"),
            # parentheses nest pipelines
            ("a |> (_ |> g(_, _))", "(|> a (paren (|> _ (call g _ _))))"),
        ]
        for text, want in cases:
            with self.subTest(text=text):
                self.assertEqual(E(text), want)

    def test_other_levels_unchanged(self):
        cases = [
            ("a + b * c", "(+ a (* b c))"),
            ("a or b and c", "(or a (and b c))"),
            ("byte & 0x80 == 0", "(== (& byte 128) 0)"),
            ("a * b as u64", "(* a (as b u64))"),
            ("a + 1..b or c", "(.. (+ a 1) (or b c))"),
            ("a ?? b ?? c", "(?? a (?? b c))"),
            ("a | b", "(| a b)"),
        ]
        for text, want in cases:
            with self.subTest(text=text):
                self.assertEqual(E(text), want)

    def test_leading_pipe_continues_the_expression(self):
        diags = Diagnostics()
        mod = parse(SourceFile("t.charmi", "fn f() {\n  let a = b\n    |> g(_)\n    |> h(_)\n  a\n}\n"), diags)
        self.assertEqual(diags.codes(), [])
        fn = mod.items[0]
        assert isinstance(fn, ast.FnDecl) and fn.body is not None
        self.assertEqual(sexp(fn.body), "(block (let a _ (|> (|> b (call g _)) (call h _))) (tail a))")
        # a trailing `|>` continues too
        mod2 = parse(SourceFile("t.charmi", "fn f() {\n  let a = b |>\n    g(_)\n}\n"), Diagnostics())
        self.assertEqual(sexp(mod2.items[0].body), "(block (let a _ (|> b (call g _))))")

    def test_op_span_is_the_token(self):
        diags = Diagnostics()
        src = SourceFile("t.charmi", "a |> f(_)")
        e = Parser(src, lex(src, diags), diags).parse_expr(0, False)
        assert isinstance(e, ast.Binary) and e.op_span is not None
        self.assertEqual(text_of(e.op_span), "|>")
        self.assertEqual(e.op, "|>")


class SemaTests(unittest.TestCase):
    def test_desugars_to_block_with_hidden_local(self):
        prog = checked(self, """
            fn double(x: u32) u32 { x *% 2 }
            fn f(a: u32) u32 {
                a |> double(_) |> _ +% _
            }
            """)
        f = fn_named(prog, "f")
        blocks = pipelines(f)
        self.assertEqual(len(blocks), 2)
        inner, outer = blocks
        for b in blocks:
            self.assertEqual(len(b.stmts), 1)
            let = b.stmts[0]
            assert isinstance(let, hir.HLet) and isinstance(let.pattern, hir.HPatBind)
            local = let.pattern.local
            self.assertTrue(local.topic)
            self.assertEqual(local.name, "_")
            self.assertFalse(local.mutable)
            self.assertEqual(local.ty, T.U32)
            self.assertEqual(b.ty, T.U32)
        # the inner pipeline is the outer one's left operand
        self.assertIs(outer.stmts[0].init, inner)
        self.assertEqual(text_of(inner.stmts[0].pattern.local.span), "a")
        # `_ +% _`: two references to the outer topic, at the `_`s
        refs = topic_refs(outer.tail)
        self.assertEqual(len(refs), 2)
        for r in refs:
            self.assertIs(r.local, outer.stmts[0].pattern.local)
            self.assertEqual(text_of(r.span), "_")

    def test_nearest_pipeline_owns_underscore(self):
        prog = checked(self, """
            fn add(a: u32, b: u32) u32 { a +% b }
            fn f(a: u32) u32 {
                a |> (_ |> add(_, _))
            }
            """)
        outer, inner = pipelines(fn_named(prog, "f"))
        self.assertEqual(text_of(outer.end_span), "|>")
        outer_local = outer.stmts[0].pattern.local
        inner_local = inner.stmts[0].pattern.local
        # the inner pipeline's left operand `_` is the outer topic
        init = inner.stmts[0].init
        assert isinstance(init, hir.HLocalRef)
        self.assertIs(init.local, outer_local)
        # the inner right-hand side's `_`s are the inner topic
        refs = topic_refs(inner.tail)
        self.assertEqual([r.local for r in refs], [inner_local, inner_local])

    def test_literal_topic_has_no_local(self):
        prog = checked(self, """
            const N = 4 |> _ * _
            fn small(x: u8) u32 { x as u32 }
            fn f() u32 {
                let n: u32 = N
                200 |> small(_) +% n
            }
            """)
        f = fn_named(prog, "f")
        self.assertEqual(pipelines(f), [])
        lits = [h for h in iter_exprs(f.body) if isinstance(h, hir.HIntLit) and text_of(h.span) == "_"]
        self.assertEqual(len(lits), 1)
        self.assertEqual((lits[0].ty, lits[0].value), (T.U8, 200))
        # the constant folded: `n` is initialized with 16
        sixteen = [h for h in iter_exprs(f.body) if isinstance(h, hir.HIntLit) and h.value == 16]
        self.assertEqual(len(sixteen), 1)

    def test_mut_place_is_reborrowed(self):
        prog = checked(self, """
            fn bump(r: &mut u32) void { *r = *r +% 1 }
            fn f(r: &mut u32) u32 {
                r |> bump(_)
                r |> bump(_)
                *r
            }
            """)
        blocks = pipelines(fn_named(prog, "f"))
        self.assertEqual(len(blocks), 2)
        for b in blocks:
            init = b.stmts[0].init
            assert isinstance(init, hir.HAddrOf) and init.mut
            assert isinstance(init.place, hir.HDeref) and isinstance(init.place.base, hir.HLocalRef)
            self.assertEqual(init.place.base.local.name, "r")

    def test_linear_left_operand_is_moved(self):
        prog = checked(self, TICKET + """
            fn f(t: Ticket) u32 {
                t |> _.redeem()
            }
            """)
        b = pipelines(fn_named(prog, "f"))[0]
        init = b.stmts[0].init
        assert isinstance(init, hir.HLocalRef)
        self.assertEqual(init.local.name, "t")
        self.assertTrue(T.is_linear(b.stmts[0].pattern.local.ty))

    def test_expected_type_reaches_the_stage(self):
        prog = checked(self, """
            fn f(a: u32) ?u32 {
                let o: ?u32 = a |> _ +% 1
                o
            }
            """)
        b = pipelines(fn_named(prog, "f"))[0]
        self.assertTrue(T.is_option(b.ty))
        assert isinstance(b.tail, hir.HMakeEnum)

    def test_diverging_left_operand(self):
        prog, diags = front("""
            fn g(x: u32) u32 { x }
            fn f() u32 {
                return 1 |> g(_)
            }
            fn h() u32 {
                (return 2) |> g(_)
            }
            """)
        self.assertEqual(diags.codes(), [])
        self.assertEqual(pipelines(fn_named(prog, "h")), [])

    def test_t033_messages_and_helps(self):
        _prog, diags = front("""
            fn double(x: u32) u32 { x *% 2 }
            fn a(x: u32) u32 { x |> double }
            fn b(x: u32) u32 { x |> double(3) }
            fn c(x: u32) u32 { x |> 7 }
            """)
        self.assertEqual(diags.codes(), [("T033", 3), ("T033", 4), ("T033", 5)])
        for d in diags.items:
            self.assertEqual(text_of(d.span), "|>")
            self.assertIn("does not use `_`", d.message)
        self.assertIn("`|> double(_)`", diags.items[0].help or "")
        self.assertIn("`|> double(_, ...)`", diags.items[1].help or "")
        self.assertIn("no currying", diags.items[2].help or "")
        self.assertEqual(text_of(diags.items[1].secondary[0].span), "double(3)")

    def test_t033_no_cascade(self):
        # another error in the right-hand side: no T033 on top of it
        self.assertEqual(codes("""
            fn f(x: u32) u32 { x |> missing(1) }
            """), [("N001", 2)])
        # an error in the left operand does not hide a missing `_`
        self.assertEqual(codes("""
            fn g(x: u32) u32 { x }
            fn f() u32 { missing |> g(1) }
            """), [("N001", 3), ("T033", 3)])
        # nor does it cascade into the stage
        self.assertEqual(codes("""
            fn g(x: u32) u32 { x }
            fn f() u32 { missing |> g(_) |> g(_) }
            """), [("N001", 3)])

    def test_t034_and_valid_underscores(self):
        _prog, diags = front("""
            fn g(x: u32) u32 { x }
            fn unnamed(_: u32, _: u32) u32 { 1 }
            fn f(o: ?u32) u32 {
                _ = g(1)
                let _ = g(2)
                var _ = 3
                let c = fn || (_: u32) u32 { 4 }
                match o {
                    Some(_) => unnamed(1, 2),
                    _ => c(1),
                }
            }
            fn bad() u32 { g(_) }
            """)
        self.assertEqual(diags.codes(), [("T034", 14)])
        d = diags.items[0]
        self.assertEqual(text_of(d.span), "_")
        self.assertIn("outside the right-hand side of a pipeline", d.message)
        self.assertIn("`_ = expr`", d.help or "")

    def test_t035_closure_and_capture(self):
        _prog, diags = front("""
            fn call0(f: fn() u32) u32 { f() }
            fn f(x: u32) u32 {
                x |> call0(fn || () u32 { _ })
            }
            fn g(x: u32) u32 {
                x |> call0(fn |_| () u32 { 1 })
            }
            fn h(x: u32) u32 {
                let k = fn |x| () u32 { x |> _ +% 1 }
                k()
            }
            """)
        self.assertEqual(diags.codes(), [("T035", 4), ("T035", 7)])
        for d in diags.items:
            self.assertEqual(text_of(d.span), "_")
            self.assertEqual(text_of(d.secondary[0].span), "|>")
            self.assertIn("`let v = x`", d.help or "")

    def test_topic_is_immutable(self):
        _prog, diags = front("""
            fn f(x: u32) u32 {
                x |> {
                    _ = 1
                    _ += 1
                    _
                }
            }
            """)
        self.assertEqual(diags.codes(), [("T005", 5)])
        self.assertIn("value of a pipeline", diags.items[0].message)

    def test_hir_validates(self):
        checked(self, TICKET + """
            fn add(a: u32, b: u32) u32 { a +% b }
            fn f(x: u32, t: Ticket) u32 {
                let a = x |> add(_, _) |> { _ +% 1 }
                let b = t |> add(_.id, _.redeem())
                let o: ?u32 = Some(a)
                o |> _ ?? b
            }
            """)


class LoweringTests(unittest.TestCase):
    def test_topic_is_a_user_local_ending_at_the_pipe(self):
        cprog = lower_src(self, """
            fn noisy(x: u32) u32 { x }
            fn g(x: u32) u32 { x }
            fn f(a: u32) u32 {
                noisy(a) |> g(_)
            }
            """)
        f = [fn for fn in cprog.functions if fn.name == "f"][0]
        topics = [loc for loc in f.locals if loc.topic]
        self.assertEqual(len(topics), 1)
        loc = topics[0]
        self.assertEqual((loc.kind, loc.name), ("user", "_"))
        self.assertEqual(text_of(loc.span), "noisy(a)")
        ins = insts(f)
        dead = [i for i in ins if isinstance(i, cir.StorageDead) and i.local == loc.id]
        self.assertEqual(len(dead), 1)
        self.assertEqual(text_of(dead[0].span), "|>")
        # the left operand's call comes before the stage's
        calls = [i for i in ins if isinstance(i, cir.Call) and i.func is not None]
        names = [c.func.name for c in calls]
        self.assertEqual(names, ["noisy", "g"])


class CheckerTests(unittest.TestCase):
    def test_linear_topic(self):
        diags = all_diags(TICKET + """
            fn add(a: u32, b: u32) u32 { a +% b }
            fn only_borrowed() u32 {
                Ticket.new(1) |> _.id
            }
            fn twice() u32 {
                Ticket.new(2) |> add(_.redeem(), _.redeem())
            }
            fn one_branch(c: bool) u32 {
                Ticket.new(3) |> if c { _.redeem() } else { 0 }
            }
            fn fine(t: Ticket) u32 {
                t |> if true { _.redeem() } else { _.redeem() }
            }
            """)
        self.assertEqual(sorted(diags.codes()), [("L001", 13), ("L002", 16), ("L003", 19)])
        by = {d.code: d for d in diags.items}
        self.assertEqual(text_of(by["L001"].span), "|>")
        self.assertIn("linear value `_`", by["L001"].message)
        self.assertIn("right-hand side of this `|>` must consume `_`", by["L001"].help or "")
        self.assertEqual(text_of(by["L001"].secondary[0].span), "Ticket.new(1)")
        self.assertEqual(text_of(by["L002"].span), "_")

    def test_early_exit_help_is_generic(self):
        diags = all_diags(TICKET + """
            fn check(t: &Ticket) ?u32 { Some(t.id) }
            fn add(a: u32, b: u32) u32 { a +% b }
            fn f(t: Ticket) ?u32 {
                Some(t |> add(check(&_)?, _.redeem()))
            }
            """)
        self.assertEqual(diags.codes(), [("L001", 14)])
        d = diags.items[0]
        self.assertEqual(text_of(d.span), "?")
        self.assertNotIn("this `|>`", d.help or "")

    def test_borrow_escaping_the_pipeline(self):
        diags = all_diags("""
            fn f(x: u32) u32 {
                let r = x |> &_
                *r
            }
            fn g(p: &u32) u32 {
                let r = p |> &*_
                *r
            }
            """)
        self.assertEqual(diags.codes(), [("B003", 3)])
        self.assertEqual(text_of(diags.items[0].span), "|>")

    def test_range_facts_flow_into_the_topic(self):
        diags = all_diags("""
            fn ok(x: u32) u32 {
                if x < 10 { x |> _ * 2 + 1 } else { 0 }
            }
            fn chained(x: u32) u32 {
                x |> _.min(100) |> _ * 3
            }
            fn bad(x: u32) u32 {
                x |> _ * 2
            }
            """)
        self.assertEqual(diags.codes(), [("P001", 9)])

    def test_defer_mentions_reported_once(self):
        self.assertEqual(codes(TICKET + """
            fn f() void {
                let t = Ticket.new(1)
                defer { t |> _.id }
                t.redeem()
            }
            """), [("L010", 13)])


class ReviewTests(unittest.TestCase):
    """The phase 2.3 review fixes (decisions D-134): items named `_` (N015),
    borrowed literal topics, pipelines are never places, `_` in a type in a
    right-hand side, L010 for a `defer` in a right-hand side, the moved-place
    helps and the constant-topic table for tools."""

    def test_items_named_underscore_are_n015(self):
        _prog, diags = front("""
            const _ = struct { pub fn make() u32 { 99 } }
            fn _() u32 { 3 }
            pub fn main() i32 { 0 }
            """)
        self.assertEqual(diags.codes(), [("N015", 2), ("N015", 3)])
        d = diags.items[0]
        self.assertEqual(d.message, "`_` cannot name an item")
        self.assertEqual(text_of(d.span), "_")
        self.assertIn("give it a name", d.help)
        self.assertEqual(codes("""
            const P = struct {
                pub fn _() u32 { 1 }
                const _: u32 = 2
            }
            const E = enum { _, A }
            fn f() u32 {
                const _ = 4
                5
            }
            """), [("N015", 3), ("N015", 4), ("N015", 6), ("N015", 8)])

    def test_member_of_topic_is_never_an_item(self):
        # Even next to a (rejected) type named `_`, `_.make()` in a stage is
        # the topic's method and counts as a use of `_` (no T033).
        prog, diags = front("""
            const _ = struct { pub fn make() u32 { 99 } }
            const P = struct {
                v: u32,
                pub fn make(self: &P) u32 { self.v }
            }
            fn f(p: P) u32 { p |> _.make() }
            """)
        self.assertEqual(diags.codes(), [("N015", 2)])
        f = fn_named(prog, "f")
        calls = [h for h in iter_exprs(f.body) if isinstance(h, hir.HCall)]
        self.assertEqual([c.func.name for c in calls], ["P.make"])
        self.assertEqual(len(topic_refs(calls[0])), 1)

    def test_borrowed_literal_topic_gets_its_local(self):
        prog = checked(self, """
            fn read8(r: &u8) u32 { *r as u32 }
            fn small(x: u8) u32 { x as u32 }
            fn f() u32 { 200 |> read8(&_) +% small(_) }
            """)
        f = fn_named(prog, "f")
        [blk] = pipelines(f)
        let = blk.stmts[0]
        self.assertIsInstance(let, hir.HLet)
        local = let.pattern.local
        self.assertTrue(local.topic)
        self.assertEqual(local.ty, T.U8)  # typed by the borrow's expected pointee
        self.assertIsInstance(let.init, hir.HIntLit)
        self.assertEqual((let.init.ty, let.init.value), (T.U8, 200))
        # the borrow is of the local; the read `_` is still the literal
        refs = topic_refs(blk.tail)
        self.assertEqual(len(refs), 1)
        lits = [h for h in iter_exprs(blk.tail) if isinstance(h, hir.HIntLit) and text_of(h.span) == "_"]
        self.assertEqual(len(lits), 1)

    def test_literal_topic_is_immutable(self):
        _prog, diags = front("""
            fn bump(r: &mut u32) void { *r = *r +% 1 }
            fn f() u32 { 5u32 |> { bump(&mut _) _ } }
            """)
        self.assertEqual(diags.codes(), [("T006", 3)])
        self.assertEqual(diags.items[0].message, "cannot borrow `_` as mutable")
        self.assertEqual(diags.items[0].label, "`_` is the value of a pipeline, which is immutable")
        self.assertEqual(all_diags("""
            fn f() u32 {
                let r = 5u32 |> &_
                *r
            }
            """).codes(), [("B003", 3)])

    def test_literal_pipeline_is_never_a_place(self):
        self.assertEqual(codes("""
            fn f() u32 {
                var xs = [1u32, 2]
                (1 |> xs[_]) = 9
                xs[0]
            }
            """), [("T005", 4)])
        prog = checked(self, """
            fn f() u32 {
                var xs = [1u32, 2]
                let r = &mut (0 |> xs[_])
                *r = 7
                xs[0]
            }
            """)
        f = fn_named(prog, "f")
        borrows = [h for h in iter_exprs(f.body) if isinstance(h, hir.HAddrOf)]
        self.assertEqual(len(borrows), 1)
        self.assertIsInstance(borrows[0].place, hir.HBlock)  # a temporary, not `xs[0]`
        self.assertFalse(hir.is_place(borrows[0].place))

    def test_topic_in_a_type(self):
        prog = checked(self, """
            fn f(a: [4]u8) [4]u8 {
                4 |> {
                    let c: [_]u8 = a
                    c
                }
            }
            """)
        f = fn_named(prog, "f")
        lets = [st for h in iter_exprs(f.body) if isinstance(h, hir.HBlock) for st in h.stmts
                if isinstance(st, hir.HLet) and isinstance(st.pattern, hir.HPatBind) and st.pattern.local.name == "c"]
        self.assertEqual([str(st.pattern.local.ty) for st in lets], ["[4]u8"])  # the literal topic folded
        _prog, diags = front("""
            fn apply(f: fn() usize) usize { f() }
            fn g(a: usize) usize {
                a |> {
                    let t: [_]u8 = [1]
                    t.len +% _
                }
            }
            fn h(a: usize) usize {
                a |> _ +% apply(fn || () usize {
                    let t: [_]u8 = [1]
                    t.len
                })
            }
            """)
        self.assertEqual(diags.codes(), [("C008", 5), ("T035", 11)])
        self.assertEqual(diags.items[0].message, "`_` is a run-time value here; it is not known at compile time")

    def test_defer_in_rhs_mentions_the_topic(self):
        self.assertEqual(codes(TICKET + """
            fn f() u32 {
                Ticket.new(1) |> {
                    defer { _ = _.redeem() }
                    5u32
                }
            }
            fn g(t: Ticket) u32 {
                defer { t |> _.redeem() }
                3
            }
            fn h(x: u32) u32 {
                x |> {
                    defer { _ = _ +% 1 }
                    _
                }
            }
            """), [("L010", 13), ("L010", 18)])

    def test_moved_place_helps(self):
        diags = all_diags(TICKET + """
            fn peek(t: &Ticket) u32 { t.id }
            fn f() u32 {
                let t = Ticket.new(1)
                let a = t |> peek(&_)
                t.redeem() +% a
            }
            """)
        self.assertEqual(diags.codes(), [("L001", 14), ("L002", 15)])
        self.assertIn("`t` was moved into `_`, so to only borrow it pipe a borrow, `&t |> ...`",
                      diags.items[0].help)
        self.assertIn("`t` was moved into the `_` of a pipeline", diags.items[1].help)
        diags = all_diags(TICKET + """
            fn peek(t: &Ticket) u32 { t.id }
            fn f() u32 { Ticket.new(1) |> peek(&_) }
            """)
        self.assertEqual(diags.codes(), [("L001", 12)])
        self.assertNotIn("pipe a borrow", diags.items[0].help)

    def test_constant_topics_are_recorded(self):
        prog = checked(self, """
            const C: u32 = 4
            const N = 2 |> _ * _
            fn f() u32 { C |> _ *% 2 }
            fn g() i32 { (1 + 2) |> _ * _ }
            fn h(x: u32) u32 { x |> _ +% 1 }
            """)
        got = [(text_of(op), op.start, str(lit.ty), lit.value) for (op, lit) in prog.literal_topics]
        self.assertEqual(sorted((t, str(ty), v) for (t, _s, ty, v) in got),
                         [("|>", "comptime_int", 2), ("|>", "comptime_int", 3), ("|>", "u32", 4)])


if __name__ == "__main__":
    unittest.main()
