"""Unit tests for phase 5.1: linear-aware `errdefer` (spec 4.6; decisions
D-290).

Parse and AST printing, the macro fragment parse and its round trip, sema's
``HErrDefer`` (named places) and the error exits it marks
(``HReturn.error_exit``), lowering's ``ErrDeferBegin`` / ``ErrDeferEnd``
copies, the linearity checker's run / disarm decision and the removal of
every marker, the L001 help at an error exit, comptime evaluation, and the
scaling of copies (errdefers x exits) at small N.  Also a grep that no
marker comment of the old owner/worker splits remains.
"""

from __future__ import annotations

import os
import textwrap
import time
import unittest

from charmi0 import cir, hir, linearity, lower, macros, parser, resolve, sema
from charmi0 import types as T
from charmi0.diagnostics import Diagnostics, SourceFile, Span
from charmi0.parser import sexp

from tests.procs import performance
from tests.unit.test_lower import Verifier
from tests.unit.test_quote import tokens_of_text
from tests.unit.test_sema import HirValidator

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

PRELUDE = """
const E = enum { Bad }
const Res = linear struct {
    id: u32,
    pub fn make(id: u32) Res { Res { id: id } }
    pub fn drop(self: Self) void { let Res { id: _ } = self }
    pub fn close(self: Self) E!void {
        let Res { id: _ } = self
        Ok({})
    }
}
fn step(fail: bool) E!u32 { if fail { Err(E.Bad) } else { Ok(1) } }
fn opt(some: bool) ?u32 { if some { Some(1) } else { None } }
"""


def front(text: str):
    src = SourceFile("p51.charmi", textwrap.dedent(PRELUDE + text))
    diags = Diagnostics()
    module = parser.parse(src, diags)
    scope = resolve.resolve(module, diags)
    prog = sema.check(module, scope, diags)
    return prog, diags


def checked(tc: unittest.TestCase, text: str) -> hir.HProgram:
    prog, diags = front(text)
    tc.assertFalse(diags.has_errors, diags.render("short"))
    tc.assertEqual(HirValidator().program(prog), [])
    return prog


def lowered(tc: unittest.TestCase, text: str) -> cir.Program:
    prog = checked(tc, text)
    diags = Diagnostics()
    cprog = lower.lower_program(prog, diags)
    tc.assertFalse(diags.has_errors, diags.render("short"))
    for f in cprog.functions:
        Verifier(tc, f).run()
    return cprog


def all_diags(text: str) -> Diagnostics:
    prog, diags = front(text)
    if diags.has_errors:
        return diags
    cprog = lower.lower_program(prog, diags)
    linearity.check_program(cprog, diags)
    return diags


def codes(diags: Diagnostics) -> list[str]:
    out = []
    for d in diags.items:
        if d.severity == "error":
            out.append(d.code)
    return out


def fn_named(prog, name: str):
    for f in prog.functions:
        if f.name == name:
            return f
    raise AssertionError(f"no function {name}")


def markers(fn: cir.Function) -> tuple[int, int]:
    begins = 0
    ends = 0
    for b in fn.blocks:
        for inst in b.insts:
            if isinstance(inst, cir.ErrDeferBegin):
                begins += 1
            elif isinstance(inst, cir.ErrDeferEnd):
                ends += 1
    return begins, ends


def calls_to(fn: cir.Function, name: str) -> int:
    n = 0
    for b in fn.reachable_blocks:
        for inst in b.insts:
            if isinstance(inst, cir.Call) and isinstance(inst.func, cir.Function) and inst.func.name == name:
                n += 1
    return n


def returns_err_exits(fn: hir.HFunction) -> list[bool]:
    out: list[bool] = []
    stack: list = [fn.body]
    seen: set = set()
    while stack:
        e = stack.pop()
        if e in seen:
            continue
        seen.add(e)
        if isinstance(e, hir.HReturn):
            out.append(e.error_exit)
        for c in hir.expr_children(e):
            stack.append(c)
    return out


class ParseTests(unittest.TestCase):
    def body(self, text: str) -> str:
        diags = Diagnostics()
        mod = parser.parse(SourceFile("p.charmi", "fn f() {\n" + text + "\n}"), diags)
        self.assertEqual(diags.items, [], diags.render("short"))
        return sexp(mod.items[0].body)

    def test_errdefer_statement(self):
        self.assertEqual(self.body("errdefer f.close()\nx"), "(block (errdefer (call (. f close))) (tail x))")
        self.assertEqual(self.body("errdefer g(a, &mut b)"), "(block (errdefer (call g a (&mut b))))")

    def test_a_block_parses_for_sema_to_reject(self):
        # T038 is sema's: the parser takes any expression.
        self.assertEqual(self.body("errdefer { x }"), "(block (errdefer (block (tail x))))")

    def test_errdefer_is_a_keyword(self):
        diags = Diagnostics()
        parser.parse(SourceFile("p.charmi", "fn f() { let errdefer = 1 }"), diags)
        self.assertTrue(diags.has_errors)


class MacroTests(unittest.TestCase):
    def test_fragment_round_trip(self):
        text = "errdefer x.close(a, 1)"
        res = macros.parse_tokens(tokens_of_text(text), "Stmt", Span(SourceFile("f", "f"), 0, 1))
        assert isinstance(res, macros.MAst), getattr(res, "message", "")
        self.assertEqual(macros.node_kind_name(res.node), "ErrDefer")
        self.assertEqual(macros.to_text(res.to_tokens()), macros.to_text(tokens_of_text(text)))
        self.assertIn("ErrDefer", macros.NODE_KIND_NAMES)

    def test_quote_spliced_as_statements(self):
        prog = checked(self, """
            fn guard(comptime x: Ast(.Expr)) Tokens { quote { errdefer ($x).drop() } }
            fn f(b: bool) E!void {
                let r = Res.make(1)
                guard({ r })
                _ = step(b)?
                r.drop()
                Ok({})
            }
            """)
        f = fn_named(prog, "f")
        kinds = [type(s).__name__ for s in f.body.stmts]
        self.assertIn("HErrDefer", kinds)


class SemaTests(unittest.TestCase):
    def test_named_places(self):
        prog = checked(self, """
            const Pair = linear struct { a: Res, b: Res }
            fn both(a: Res, p: Pair, n: &mut u32) void {
                a.drop()
                let Pair { a: x, b: y } = p
                x.drop()
                y.drop()
            }
            fn f(b: bool) E!void {
                let r = Res.make(1)
                let q = Res.make(2)
                var n: u32 = 0
                errdefer both(r, Pair { a: q, b: Res.make(3) }, &mut n)
                _ = step(b)?
                r.drop()
                q.drop()
                Ok({})
            }
            """)
        f = fn_named(prog, "f")
        eds = [s for s in f.body.stmts if isinstance(s, hir.HErrDefer)]
        self.assertEqual(len(eds), 1)
        self.assertEqual([n.local.name for n in eds[0].named], ["r", "q"])

    def test_error_exits(self):
        prog = checked(self, """
            fn f(b: bool, r: E!u32) E!u32 {
                _ = step(b)?
                _ = try step(b)
                let v = opt(b) ?? return Err(E.Bad)
                if b { return Err(E.Bad) }
                if v > 3 { return r }
                if v > 4 { return Ok(1) }
                Ok(v)
            }
            fn g(b: bool) ?u32 {
                let v = opt(b)?
                if b { return None }
                return Some(v)
            }
            fn h(b: bool) !u32 {
                if b { return Err(E.Bad) }
                _ = step(b)?
                Ok(1)
            }
            """)
        self.assertEqual(sorted(returns_err_exits(fn_named(prog, "f"))), [False, False, True, True, True, True])
        self.assertEqual(sorted(returns_err_exits(fn_named(prog, "g"))), [False, True, True])
        self.assertEqual(sorted(returns_err_exits(fn_named(prog, "h"))), [True, True])

    def test_nullable_pointer_error_exits(self):
        # Review fix: `?*T` is `Option(*T)` (D-067); `return None` and
        # `return null` are error exits, a tail `null` / `return p` are not.
        prog = checked(self, """
            fn g(b: bool, p: ?*u8) ?*u8 {
                errdefer Res.make(1).drop()
                let x = p?
                if b { return None }
                if x == x { return null }
                return p
            }
            """)
        self.assertEqual(sorted(returns_err_exits(fn_named(prog, "g"))), [False, True, True, True])

    def test_t038_messages_name_no_internal_locals(self):
        _p, diags = front("""
            fn f(b: bool) E!u32 {
                errdefer step(b)?
                errdefer { step(b) }
                Ok(1)
            }
            """)
        self.assertEqual(codes(diags), ["T038", "T038"])
        for d in diags.items:
            self.assertNotIn("$", d.message + d.label + (d.help or ""))


class LowerTests(unittest.TestCase):
    SRC = """
        fn f(b: bool) E!void {
            let r = Res.make(1)
            errdefer r.drop()
            let s = Res.make(2)
            errdefer s.drop()
            _ = step(b)?
            if b { return Err(E.Bad) }
            let v = opt(b) ?? return Err(E.Bad)
            _ = v
            s.drop()
            r.drop()
            Ok({})
        }
        """

    def test_one_copy_per_errdefer_and_error_exit(self):
        cprog = lowered(self, self.SRC)
        f = fn_named(cprog, "f")
        self.assertEqual(markers(f), (6, 6))  # 2 errdefers x 3 error exits
        text = cir.format_function(f)
        self.assertIn("errdefer_begin #0 (%s.", text)

    def test_linearity_runs_the_copies_and_drops_the_markers(self):
        cprog = lowered(self, self.SRC)
        diags = Diagnostics()
        linearity.check_program(cprog, diags)
        self.assertEqual(codes(diags), [])
        f = fn_named(cprog, "f")
        self.assertEqual(markers(f), (0, 0))
        self.assertEqual(calls_to(f, "Res.drop"), 6 + 2)

    def test_disarmed_copies_are_deleted(self):
        cprog = lowered(self, """
            fn f(b: bool) E!void {
                let r = Res.make(1)
                errdefer r.drop()
                _ = step(b)?
                r.close()?
                _ = step(b)?
                Ok({})
            }
            """)
        diags = Diagnostics()
        linearity.check_program(cprog, diags)
        self.assertEqual(codes(diags), [])
        f = fn_named(cprog, "f")
        self.assertEqual(markers(f), (0, 0))
        # Only the copy at the first `?` runs; the two after the close are gone.
        self.assertEqual(calls_to(f, "Res.drop"), 1)

    def test_copies_share_their_temporaries(self):
        # 10 errdefers x 10 exits: the copies reuse their temporaries, so
        # the locals grow with the errdefers, not with the copies.
        cprog = lowered(self, scaled(10, 10))
        f = fn_named(cprog, "f")
        linear = 0
        for loc in f.locals:
            if T.is_linear(loc.ty):
                linear += 1
        self.assertLessEqual(linear, 4 * 10)  # not 3 * 10 + 10 * 10


class LinearityTests(unittest.TestCase):
    def test_l001_help_at_an_error_exit_suggests_errdefer(self):
        diags = all_diags("""
            fn f(b: bool) E!void {
                let r = Res.make(1)
                _ = step(b)?
                r.drop()
                Ok({})
            }
            """)
        self.assertEqual(codes(diags), ["L001"])
        self.assertIn("errdefer <a call consuming r>", diags.items[0].help or "")

    def test_l001_help_at_a_normal_exit_does_not(self):
        diags = all_diags("""
            fn f(b: bool) E!void {
                let r = Res.make(1)
                if b { return Ok({}) }
                r.drop()
                Ok({})
            }
            """)
        self.assertEqual(codes(diags), ["L001"])
        self.assertNotIn("errdefer", diags.items[0].help or "")

    def test_l001_help_for_a_value_moved_into_a_pending_operand(self):
        # Review fix: `take(a, step(b)?)` leaves after `a` was moved into
        # the call's operand; the help explains why `errdefer a.drop()`
        # does not cover it.
        diags = all_diags("""
            fn take(a: Res, n: u32) void { a.drop() }
            fn f(b: bool) E!void {
                let a = Res.make(1)
                errdefer a.drop()
                take(a, step(b)?)
                Ok({})
            }
            """)
        self.assertEqual(codes(diags), ["L001"])
        help = diags.items[0].help or ""
        self.assertIn("already moved into an operand", help)
        self.assertNotIn("write `errdefer", help)

    def test_error_in_a_copy_labels_its_exit(self):
        diags = all_diags("""
            fn peek(r: &Res) void { _ = r.id }
            fn f(b: bool) E!void {
                var r = Res.make(1)
                errdefer peek(&r)
                r.drop()
                _ = step(b)?
                Ok({})
            }
            """)
        self.assertEqual(codes(diags), ["L002"])
        self.assertIn("the `errdefer` runs at this error exit", [lab.message for lab in diags.items[0].secondary])

    def test_l012_once_per_exit_without_follow_ups(self):
        diags = all_diags("""
            fn both(a: Res, b: Res) void {
                a.drop()
                b.drop()
            }
            fn f(b: bool) E!void {
                let x = Res.make(1)
                let y = Res.make(2)
                errdefer both(x, y)
                x.drop()
                _ = step(b)?
                _ = step(b)?
                y.drop()
                Ok({})
            }
            """)
        self.assertEqual(codes(diags), ["L012", "L012"])
        self.assertEqual(diags.items[0].message,
                         "`errdefer` names `x`, consumed before this error exit, and `y`, which is not")
        self.assertEqual([lab.message for lab in diags.items[0].secondary],
                         ["in this `errdefer`", "`x` consumed here"])


class ComptimeTests(unittest.TestCase):
    def test_errdefer_runs_at_comptime_error_exits_only(self):
        diags = Diagnostics()
        module = parser.parse(SourceFile("ct.charmi", textwrap.dedent(PRELUDE + """
            fn set(c: &mut u32, v: u32) void { *c = v }
            fn g(c: &mut u32, fail: bool) ?u32 {
                errdefer set(c, 7)
                let v = opt(not fail)?
                Some(v)
            }
            const A: u32 = comptime {
                var c: u32 = 0
                let _ = g(&mut c, true)
                c
            }
            const B: u32 = comptime {
                var c: u32 = 0
                let _ = g(&mut c, false)
                c
            }
            """)), diags)
        scope = resolve.resolve(module, diags)
        c = sema.Checker(module, scope, diags)
        c.run()
        self.assertEqual(diags.items, [], diags.render("short"))
        values = []
        for name in ("A", "B"):
            sym = c.entry.lookup(name)
            assert isinstance(sym, resolve.ConstSymbol) and sym.value is not None
            values.append(sym.value.int_value)
        self.assertEqual(values, [7, 0])


def scaled(n: int, m: int) -> str:
    """``n`` linear locals each with an errdefer, then ``m`` `?` exits."""
    lines = ["fn f(x: bool) E!void {"]
    i = 0
    while i < n:
        lines.append(f"    let r{i} = Res.make({i})")
        lines.append(f"    errdefer r{i}.drop()")
        i += 1
    j = 0
    while j < m:
        lines.append("    _ = step(x)?")
        j += 1
    i = 0
    while i < n:
        lines.append(f"    r{i}.drop()")
        i += 1
    lines.append("    Ok({})")
    lines.append("}")
    return "\n".join(lines) + "\n"


def nested(depth: int) -> str:
    """``depth`` nested blocks, each with a linear local, its errdefer and a
    `?` (the innermost exit runs every errdefer)."""
    lines = ["fn f(x: bool) E!void {"]
    ind = "    "
    d = 0
    while d < depth:
        lines.append(ind + "{")
        ind = ind + "    "
        lines.append(ind + f"let r{d} = Res.make({d})")
        lines.append(ind + f"errdefer r{d}.drop()")
        lines.append(ind + "_ = step(x)?")
        d += 1
    d = depth - 1
    while d >= 0:
        lines.append(ind + f"r{d}.drop()")
        ind = ind[:len(ind) - 4]
        lines.append(ind + "}")
        d -= 1
    lines.append("    Ok({})")
    lines.append("}")
    return "\n".join(lines) + "\n"


def check_time(text: str) -> tuple[float, list[str]]:
    t0 = time.process_time()
    diags = all_diags(text)
    return time.process_time() - t0, codes(diags)


class ScalingTests(unittest.TestCase):
    def test_small_grids_are_clean(self):
        for n, m in ((1, 1), (3, 5), (10, 10)):
            with self.subTest(n=n, m=m):
                _dt, cs = check_time(scaled(n, m))
                self.assertEqual(cs, [])

    def test_nesting_depths(self):
        for depth in (1, 2, 8, 32):
            with self.subTest(depth=depth):
                _dt, cs = check_time(nested(depth))
                self.assertEqual(cs, [])

    @performance
    def test_hundred_by_hundred(self):
        # 10,000 copies.  Measured 2026-11-01 (front end, lowering and
        # linearity, CPU time): 10 x 10 in 0.01 s, 100 x 100 in 1.8 s; 50
        # nested blocks 0.16 s.  Before the copies shared their temporaries
        # (``lower.pooled_local``) 100 x 100 took 43 s and 6.7 GB.
        dt10, cs10 = check_time(scaled(10, 10))
        dt100, cs100 = check_time(scaled(100, 100))
        self.assertEqual(cs10, [])
        self.assertEqual(cs100, [])
        self.assertLess(dt100, 30.0)

    @performance
    def test_fifty_nested_blocks(self):
        dt, cs = check_time(nested(50))
        self.assertEqual(cs, [])
        self.assertLess(dt, 20.0)


class MarkerTests(unittest.TestCase):
    def test_no_owner_worker_marker_remains(self):
        # Phase 5.1 removed the owner/worker splits `?` forced; their
        # marker comments (the phase name, then `errdefer:`) must all be gone.
        marker = "Phase 5.1 " + "errdefer"
        found: list[str] = []
        for top in ("std", "examples", "tests", "charmi0"):
            for dirpath, _dirs, files in os.walk(os.path.join(ROOT, top)):
                for name in files:
                    if not (name.endswith(".charmi") or name.endswith(".py")):
                        continue
                    path = os.path.join(dirpath, name)
                    with open(path, encoding="utf-8") as fh:
                        if marker in fh.read():
                            found.append(os.path.relpath(path, ROOT))
        self.assertEqual(found, [])


if __name__ == "__main__":
    unittest.main()
