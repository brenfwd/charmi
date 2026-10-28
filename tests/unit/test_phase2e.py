"""Unit tests for slice 2e (closures and function values).

Covers sema's HIR (``HFnRef`` signatures, ``HCallIndirect``, closure
conversion: the closure struct, ``ClosureInfo.self_kind`` for each capture
mix, the call function's receiver and the linear prologue, calls of closures
and callable structs, ``map`` / ``map_err``); lowering (function constants,
indirect calls, ``Function.callable_once`` and the receiver moved by the
``Call`` itself); the CIR checkers on hand-built CIR (L009 for a second call
of a ``callable_once`` function, indirect calls in both checkers, the refined
call-store model of D-093 including ``local_ref``); the CIR printer; and
codegen (function constants as opaque ``ptr``, typed indirect calls, -O2).
Decisions D-090..D-095.
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import textwrap
import unittest

from charmi0 import borrow, cir, codegen, hir, linearity, lower, parser, resolve, sema
from charmi0 import types as T
from charmi0.diagnostics import Diagnostics, SourceFile, Span

from tests.unit.test_lower import Verifier
from tests.unit.test_sema import HirValidator, iter_exprs

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

TICKET = """
const Ticket = linear struct {
    id: u32,
    pub fn new(id: u32) Ticket { Ticket { id: id } }
    pub fn peek(self: &Self) u32 { self.id }
    pub fn redeem(self: Ticket) u32 {
        let Ticket { id } = self
        id
    }
}
"""


def front(text: str):
    src = SourceFile("p2e.charmi", textwrap.dedent(TICKET + text))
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


def lower_src(tc: unittest.TestCase, text: str) -> cir.Program:
    prog = checked(tc, text)
    diags = Diagnostics()
    cprog = lower.lower_program(prog, diags)
    tc.assertFalse(diags.has_errors, diags.render("short"))
    for f in cprog.functions:
        Verifier(tc, f).run()
    return cprog


def all_codes(text: str) -> list[tuple[str, int]]:
    prog, diags = front(text)
    if not diags.has_errors:
        cprog = lower.lower_program(prog, diags)
        linearity.check_program(cprog, diags)
        borrow.check_program(cprog, diags)
    out = []
    for d in diags.items:
        if d.severity == "error":
            out.append((d.code, d.span.line - TICKET.count("\n")))
    return out


def all_diags(text: str) -> Diagnostics:
    """Front end, lowering and both CIR checkers (when sema succeeds)."""
    prog, diags = front(text)
    if not diags.has_errors:
        cprog = lower.lower_program(prog, diags)
        linearity.check_program(cprog, diags)
        borrow.check_program(cprog, diags)
    return diags


def fn_named(prog, name: str):
    for f in prog.functions:
        if f.name == name:
            return f
    raise AssertionError(f"no function {name}")


def closure_fns(prog: hir.HProgram) -> list[hir.HFunction]:
    out = []
    for f in prog.functions:
        if f.closure_of is not None:
            out.append(f)
    return out


def insts_of(fn: cir.Function, cls) -> list:
    out = []
    for b in fn.reachable_blocks:
        for i in b.insts:
            if isinstance(i, cls):
                out.append(i)
    return out


class FnValueSema(unittest.TestCase):
    def test_fn_ref_and_indirect_call(self):
        prog = checked(self, """
            fn add(a: i32, b: i32) i32 { a +% b }
            fn f(g: fn(i32, i32) i32) i32 {
                let h = add
                g(1, 2) +% h(3, 4)
            }
            """)
        f = fn_named(prog, "f")
        refs = [e for e in iter_exprs(f.body) if isinstance(e, hir.HFnRef)]
        self.assertEqual(len(refs), 1)
        self.assertIs(refs[0].func, fn_named(prog, "add"))
        self.assertEqual(refs[0].ty, T.FnType((T.I32, T.I32), T.I32))
        calls = [e for e in iter_exprs(f.body) if isinstance(e, hir.HCallIndirect)]
        self.assertEqual(len(calls), 2)
        self.assertEqual(f.params[0].ty, T.FnType((T.I32, T.I32), T.I32))

    def test_fn_types_are_structural_and_free(self):
        a = T.FnType((T.I32,), T.VOID)
        b = T.FnType((T.I32,), T.VOID)
        self.assertEqual(a, b)
        self.assertTrue(T.is_copyable(a))
        self.assertFalse(T.is_linear(a))
        self.assertEqual(T.size_of(a), 8)
        self.assertEqual(str(T.FnType((T.I32, T.BOOL), T.U8)), "fn(i32, bool) u8")

    def test_assoc_fn_value_and_field_call(self):
        prog = checked(self, """
            const P = struct {
                f: fn(i32) i32,
                pub fn get(self: &Self) i32 { self.f(1) }
                pub fn one() i32 { 1 }
            }
            fn g() i32 {
                let o = P.one
                let t = (o, 2)
                t.0()
            }
            """)
        get = fn_named(prog, "P.get")
        calls = [e for e in iter_exprs(get.body) if isinstance(e, hir.HCallIndirect)]
        self.assertEqual(len(calls), 1)
        self.assertIsInstance(calls[0].callee, hir.HField)
        g = fn_named(prog, "g")
        self.assertEqual(len([e for e in iter_exprs(g.body) if isinstance(e, hir.HCallIndirect)]), 1)


class ClosureSema(unittest.TestCase):
    def kinds(self, text: str) -> list[str]:
        prog = checked(self, text)
        out = []
        for cf in closure_fns(prog):
            info = T.closure_info(cf.closure_of)
            self.assertIsNotNone(info)
            self.assertIs(info.call, cf)
            out.append(info.self_kind)
        return out

    def test_self_kinds(self):
        kinds = self.kinds("""
            fn f(r: &mut i32) u32 {
                var n = 0
                let a = fn || () void { }
                let b = fn |n| () i32 { n }
                var c = fn |&mut n| () void { n = n +% 1 }
                var d = fn |r| () void { *r = 1 }
                let t = Ticket.new(1)
                let e = fn |t| () u32 { t.redeem() }
                c()
                d()
                let _ = a
                let _ = b
                e()
            }
            """)
        self.assertEqual(kinds, ["none", "ref", "mut", "mut", "value"])

    def test_closure_struct_and_call_function(self):
        prog = checked(self, """
            fn f() i32 {
                let k = 2
                var acc = 0
                var c = fn |k, &mut acc| (x: i32) i32 {
                    acc = acc +% x
                    acc +% k
                }
                c(1)
            }
            """)
        cf = closure_fns(prog)[0]
        st = cf.closure_of
        self.assertIsInstance(st, T.StructType)
        self.assertEqual([(fl.name, fl.ty) for fl in st.fields], [("k", T.I32), ("acc", T.RefType(T.I32, True))])
        self.assertEqual(st.closure.modes, ["move", "mut"])
        self.assertEqual(st.closure.params, (T.I32,))
        self.assertTrue(st.name.startswith("{closure@p2e.charmi:"))
        self.assertIn(st, prog.structs)
        self.assertEqual([p.name for p in cf.params], ["self", "x"])
        self.assertEqual(cf.params[0].ty, T.RefType(st, True))
        self.assertTrue(cf.symbol.startswith("charmi.f.{closure#"))
        f = fn_named(prog, "f")
        lit = [e for e in iter_exprs(f.body) if isinstance(e, hir.HStructLit)][0]
        self.assertIs(lit.struct, st)
        self.assertIsInstance(lit.fields[1], hir.HAddrOf)
        call = [e for e in iter_exprs(f.body) if isinstance(e, hir.HCall) and e.func is cf][0]
        self.assertIsInstance(call.args[0], hir.HAddrOf)
        self.assertTrue(call.args[0].mut)
        # Inside the body the captures are places through `self`.
        fields = [e for e in iter_exprs(cf.body) if isinstance(e, hir.HField)]
        self.assertTrue(len(fields) > 0)
        for fe in fields:
            self.assertIsInstance(fe.base, hir.HDeref)

    def test_linear_closure_destructures_self(self):
        prog = checked(self, """
            fn f() u32 {
                let t = Ticket.new(1)
                let c = fn |t| () u32 { t.redeem() }
                c()
            }
            """)
        cf = closure_fns(prog)[0]
        st = cf.closure_of
        self.assertTrue(T.is_linear(st))
        self.assertEqual(cf.params[0].ty, st)
        first = cf.body.stmts[0]
        self.assertIsInstance(first, hir.HLet)
        self.assertIsInstance(first.pattern, hir.HPatStruct)
        self.assertIsInstance(first.init, hir.HLocalRef)
        self.assertIs(first.init.local, cf.params[0])
        f = fn_named(prog, "f")
        call = [e for e in iter_exprs(f.body) if isinstance(e, hir.HCall) and e.func is cf][0]
        self.assertIsInstance(call.args[0], hir.HLocalRef)  # moved, not borrowed

    def test_non_capturing_closure_coerces_to_fn(self):
        prog = checked(self, """
            fn apply(g: fn(i32) i32) i32 { g(1) }
            fn f() i32 {
                let sq = fn || (x: i32) i32 { x *% x }
                apply(sq) +% sq(2)
            }
            """)
        cf = closure_fns(prog)[0]
        self.assertEqual(cf.params[0].name, "x")  # no receiver
        f = fn_named(prog, "f")
        refs = [e for e in iter_exprs(f.body) if isinstance(e, hir.HFnRef)]
        self.assertEqual(len(refs), 1)
        self.assertIs(refs[0].func, cf)
        direct = [e for e in iter_exprs(f.body) if isinstance(e, hir.HCall) and e.func is cf]
        self.assertEqual(len(direct), 1)
        self.assertEqual(len(direct[0].args), 1)

    def test_callable_struct(self):
        prog = checked(self, """
            const Add = struct {
                n: i32,
                pub fn call(self: &Self, x: i32) i32 { x +% self.n }
            }
            fn f(a: &Add) i32 { a(1) }
            """)
        f = fn_named(prog, "f")
        call = f.body.tail
        self.assertIsInstance(call, hir.HCall)
        self.assertIs(call.func, fn_named(prog, "Add.call"))

    def test_map_desugars_into_match(self):
        prog = checked(self, """
            fn inc(x: i32) i32 { x +% 1 }
            fn f(o: ?i32, r: u8!i32) void {
                let a = o.map(inc)
                let b = r.map_err(fn || (e: u8) u16 { e as u16 })
            }
            """)
        f = fn_named(prog, "f")
        lets = f.body.stmts
        a = lets[0].init
        self.assertIsInstance(a, hir.HBlock)
        self.assertIsInstance(a.tail, hir.HMatch)
        self.assertEqual(str(a.ty), "?i32")
        b = lets[1].init
        self.assertEqual(str(b.ty), "u16!i32")
        self.assertEqual(len(b.tail.arms), 2)

    def test_errors(self):
        codes = all_codes("""
            fn f(x: i32) void {
                let a = fn || () i32 { x }
                let t = Ticket.new(1)
                let b: fn() u32 = fn |t| () u32 { t.redeem() }
            }
            """)
        self.assertEqual(sorted(codes), [("L009", 5), ("T027", 3)])


class Lowering(unittest.TestCase):
    def test_fn_constant_and_indirect_call(self):
        cprog = lower_src(self, """
            fn add1(x: i32) i32 { x +% 1 }
            fn f() i32 {
                let g = add1
                g(2)
            }
            """)
        f = [fn for fn in cprog.functions if fn.name == "f"][0]
        add1 = [fn for fn in cprog.functions if fn.name == "add1"][0]
        consts = []
        for a in insts_of(f, cir.Assign):
            if isinstance(a.value, cir.Use) and isinstance(a.value.operand, cir.Const):
                consts.append(a.value.operand)
        self.assertTrue(any(c.value is add1 for c in consts))
        calls = insts_of(f, cir.Call)
        self.assertEqual(len(calls), 1)
        self.assertIsNone(calls[0].func)
        self.assertIsNotNone(calls[0].callee)
        self.assertEqual(cir.call_ret(f, calls[0]), T.I32)
        self.assertEqual(cir.call_param_types(f, calls[0]), [T.I32])
        text = cir.format_function(f)
        self.assertIn("const @charmi.add1: fn(i32) i32", text)
        self.assertIn("call indirect copy", text)

    def test_linear_closure_call_moves_receiver_in_call(self):
        cprog = lower_src(self, """
            fn f() u32 {
                let t = Ticket.new(1)
                let c = fn |t| (k: u32) u32 { t.redeem() +% k }
                c(2)
            }
            """)
        f = [fn for fn in cprog.functions if fn.name == "f"][0]
        once = [fn for fn in cprog.functions if fn.callable_once]
        self.assertEqual(len(once), 1)
        calls = [c for c in insts_of(f, cir.Call) if c.func is once[0]]
        self.assertEqual(len(calls), 1)
        recv = calls[0].args[0]
        self.assertIsInstance(recv, cir.Move)
        self.assertEqual(f.locals[recv.place.local].name, "c")
        others = [fn for fn in cprog.functions if not fn.callable_once]
        self.assertTrue(all(not fn.callable_once for fn in others))


class Checkers(unittest.TestCase):
    """Hand-built CIR: L009 is about ``callable_once`` calls, whatever made them."""

    def span(self, line: int) -> Span:
        src = SourceFile("h.charmi", "\n" * 20)
        return Span(src, src.line_starts[line - 1], src.line_starts[line - 1])

    def test_l009_second_call(self):
        tk = T.StructType("Tok", declared_linear=True)
        tk.fields = [T.StructField("id", T.U32)]
        once = cir.Function(name="c.call", symbol="c.call", params=[], ret=T.U32)
        once.callable_once = True
        once.locals.append(cir.Local(0, tk, "param", "self"))
        once.params.append(0)
        b = cir.FunctionBuilder("f", "f", T.U32)
        c = b.new_local(tk, "user", "c", self.span(1))
        r1 = b.new_local(T.U32, "temp")
        r2 = b.new_local(T.U32, "temp")
        b.emit(cir.StorageLive(c.id, self.span(1)))
        b.emit(cir.Assign(cir.Place(c.id), cir.MakeStruct(tk, (cir.Const(1, T.U32),)), self.span(1)))
        b.emit(cir.Call(cir.Place(r1.id), once, [cir.Move(cir.Place(c.id))], self.span(2)))
        b.emit(cir.Call(cir.Place(r2.id), once, [cir.Move(cir.Place(c.id))], self.span(3)))
        b.emit(cir.StorageDead(c.id, self.span(4)))
        b.terminate(cir.Return(cir.Copy(cir.Place(r2.id)), self.span(4)))
        diags = Diagnostics()
        linearity.check_function(b.fn, diags)
        self.assertEqual(diags.codes(), [("L009", 3)])
        # Without the flag the same CIR is an ordinary use after move.
        once.callable_once = False
        diags = Diagnostics()
        linearity.check_function(b.fn, diags)
        self.assertEqual(diags.codes(), [("L002", 3)])

    def test_indirect_never_call_ends_block(self):
        ft = T.FnType((), T.NEVER)
        b = cir.FunctionBuilder("f", "f", T.VOID)
        g = b.new_local(ft, "param", "g")
        b.emit(cir.Call(None, None, [], self.span(1), cir.Copy(cir.Place(g.id))))
        b.terminate(cir.Unreachable(self.span(1)))
        diags = Diagnostics()
        linearity.check_function(b.fn, diags)
        borrow.check_function(b.fn, diags)
        self.assertEqual(diags.codes(), [])

    def test_local_ref_only_for_single_ref_temps(self):
        prog = lower_src(self, """
            fn f() i32 {
                var n = 0
                var inc = fn |&mut n| () void { n = n +% 1 }
                inc()
                n
            }
            """)
        f = [fn for fn in prog.functions if fn.name == "f"][0]
        chk = borrow._FnChecker(f, Diagnostics())
        chk.collect_local_refs(f.reachable_blocks)
        targets = set(chk.local_ref.values())
        names = set()
        for t in targets:
            names.add(f.locals[t].name)
        self.assertIn("inc", names)
        for t in chk.local_ref:
            self.assertEqual(f.locals[t].kind, "temp")

    def test_local_ref_frame_references(self):
        # D-093: a user reference local (and a reborrow or copy of one) that
        # always points into the frame counts; one also assigned a
        # parameter, or whose own `&mut` is taken, does not.
        prog = lower_src(self, """
            fn store(dst: &mut &i32, v: &i32) void { *dst = v }
            fn f(param: &mut i32) i32 {
                var a = 1
                var b = 2
                let r = &mut a
                let rr = &mut *r
                *rr = 3
                var s = &mut b
                s = param
                *s = 4
                var y = 5
                var q: &i32 = &y
                var t = &mut q
                let tt = &mut t
                *t = &a
                a +% b
            }
            """)
        f = [fn for fn in prog.functions if fn.name == "f"][0]
        chk = borrow._FnChecker(f, Diagnostics())
        chk.collect_local_refs(f.reachable_blocks)
        names = set()
        for loc in chk.local_ref:
            if f.locals[loc].name is not None:
                names.add(f.locals[loc].name)
        self.assertIn("r", names)
        self.assertIn("rr", names)
        self.assertNotIn("s", names)
        self.assertNotIn("t", names)
        self.assertNotIn("param", names)

    def test_call_stores_through_reachable_mut(self):
        codes = all_codes("""
            fn set(t: &mut (&mut &i32, u8), v: &i32) void { *t.0 = v }
            fn f() i32 {
                let a = 1
                var p: &i32 = &a
                {
                    let x = 2
                    var t = (&mut p, 0u8)
                    set(&mut t, &x)
                }
                *p
            }
            """)
        self.assertEqual(codes, [("B003", 10)])

    def test_param_derived_capture_not_kept_borrowed(self):
        codes = all_codes("""
            const C = struct {
                n: i32,
                pub fn twice(self: &mut Self) i32 {
                    let me = &mut *self
                    var add = fn |me| () void { me.n = me.n +% 1 }
                    add()
                    add()
                    self.n
                }
            }
            """)
        self.assertEqual(codes, [])


class ReviewFixes(unittest.TestCase):
    """Slice 2e review: callee evaluation, `map` with a diverging function
    and its diagnostics, D-006 reborrowed arguments, `(s.f)(x)`, and the
    linearity diagnostics of linear closures (decisions D-091..D-096)."""

    def test_capture_less_callee_place_is_evaluated(self):
        prog = checked(self, """
            fn f(r: &fn() i32) i32 { 0 }
            fn g() i32 {
                let c = fn || () i32 { 7 }
                let rc = &c
                let a = (*{ rc })()
                let k: fn() i32 = *{ rc }
                let b = c()
                a +% k() +% b +% (fn || () i32 { 1 })()
            }
            """)
        g = fn_named(prog, "g")
        cf = closure_fns(prog)[0]
        # Each call of `cf` through a place is a block that evaluates the
        # callee first; the literal called directly needs no evaluation.
        blocks = [e for e in iter_exprs(g.body) if isinstance(e, hir.HBlock)
                  and isinstance(e.tail, hir.HCall) and e.tail.func is cf]
        self.assertEqual(len(blocks), 2)
        for b in blocks:
            self.assertIsInstance(b.stmts[0], hir.HExprStmt)
            self.assertTrue(hir.is_place(b.stmts[0].expr))
        coerced = [e for e in iter_exprs(g.body) if isinstance(e, hir.HBlock)
                   and isinstance(e.tail, hir.HFnRef)]
        self.assertEqual(len(coerced), 1)
        self.assertIsInstance(coerced[0].stmts[0].expr, hir.HDeref)
        self.assertIsInstance(coerced[0].stmts[0].expr.base, hir.HBlock)

    def test_map_with_diverging_fn_evaluates_receiver(self):
        prog = checked(self, """
            fn mk() ?i32 { Some(1) }
            fn f(o: ?i32) i32 {
                let a = mk().map(return 5)
                let b = o.map(return 6)
                0
            }
            """)
        f = fn_named(prog, "f")
        a = f.body.stmts[0].init
        if isinstance(a, hir.HCoerce):
            a = a.expr  # a `let` of a `never` value (D-027)
        self.assertIsInstance(a, hir.HBlock)
        self.assertIsInstance(a.stmts[0], hir.HLet)
        self.assertIsInstance(a.stmts[0].init, hir.HCall)
        self.assertIsInstance(a.tail, hir.HReturn)
        b = f.body.stmts[1].init
        if isinstance(b, hir.HCoerce):
            b = b.expr
        self.assertIsInstance(b, hir.HReturn)  # a local receiver has no effects

    def test_map_diagnostics_name_the_argument(self):
        diags = all_diags("""
            const Counter = struct {
                n: i32,
                pub fn call(self: &mut Self, by: i32) i32 { self.n }
            }
            fn f(o: ?i32) i32 {
                let t = Ticket.new(1)
                let c = fn |t| (x: i32) u32 { t.redeem() }
                let a = o.map(&c)
                var cn = Counter { n: 0 }
                let b = o.map(&cn)
                0
            }
            """)
        text = diags.render()
        self.assertEqual([c for c, _ in diags.codes()], ["L011", "T006"])
        self.assertNotIn("$", text)
        self.assertIn("behind `&c`", text)
        self.assertIn("behind `&cn`", text)
        diags = all_diags("""
            fn red(t: Ticket) u32 { t.redeem() }
            fn mk() ?Ticket { Some(Ticket.new(1)) }
            fn f(flag: bool) u32 {
                let o = mk()
                let m = o.map(if flag { return 5 } else { red })
                let n = mk().map(return 6)
                match m { Some(x) => x, None => 0 }
            }
            """)
        text = diags.render()
        self.assertNotIn("$", text)
        self.assertIn("linear value `o` is not consumed", text)
        self.assertIn("linear temporary of type `?Ticket` is not consumed", text)

    def test_mut_place_argument_is_reborrowed(self):
        cprog = lower_src(self, """
            fn bump(r: &mut i32) void { *r = *r +% 1 }
            fn f(pp: &mut &mut i32, t: &mut (&mut i32, u8)) void {
                bump(*pp)
                bump(*pp)
                bump(t.0)
            }
            """)
        f = [fn for fn in cprog.functions if fn.name == "f"][0]
        refs = [a for a in insts_of(f, cir.Assign) if isinstance(a.value, cir.Ref) and a.value.mut]
        self.assertEqual(len(refs), 3)
        for a in refs:
            self.assertEqual(sum(1 for p in a.value.place.proj if isinstance(p, cir.ProjDeref)), 2)
        codes = all_codes("""
            fn bump(r: &mut i32) void { *r = *r +% 1 }
            fn show(r: &i32) i32 { *r }
            fn f(pp: & &mut i32, qq: &mut &mut i32) i32 {
                bump(*pp)
                let a: &i32 = *qq
                show(*qq) +% *a
            }
            """)
        self.assertEqual(codes, [("T006", 5)])

    def test_parenthesized_field_callee_reads_the_field(self):
        prog = checked(self, """
            fn dbl(x: i32) i32 { x *% 2 }
            const S = struct {
                f: fn(i32) i32,
                pub fn f(self: &Self, x: i32) i32 { x +% 1000 }
            }
            fn g(s: S) i32 { (s.f)(1) +% s.f(1) }
            """)
        g = fn_named(prog, "g")
        tail = g.body.tail
        self.assertIsInstance(tail.lhs, hir.HCallIndirect)
        self.assertIsInstance(tail.lhs.callee, hir.HField)
        self.assertIsInstance(tail.rhs, hir.HCall)
        self.assertIs(tail.rhs.func, fn_named(prog, "S.f"))

    def test_linear_closure_diagnostics_name_the_closure(self):
        diags = all_diags("""
            fn never_called() u32 {
                let t = Ticket.new(1)
                let c = fn |t| () u32 { t.redeem() }
                0
            }
            fn in_loop() u32 {
                let t = Ticket.new(1)
                let c = fn |t| () u32 { t.redeem() }
                var s = 0u32
                for _ in 0..2 { s = s +% c() }
                s
            }
            fn one_branch(flag: bool) u32 {
                let t = Ticket.new(1)
                let c = fn |t| () u32 { t.redeem() }
                if flag { let _x = c() }
                0
            }
            """)
        self.assertEqual(sorted(c for c, _ in diags.codes()), ["L001", "L003", "L004"])
        text = diags.render()
        self.assertNotIn("c.t", text)
        self.assertNotIn("still holding", text)
        self.assertNotIn("destructure it", text)
        self.assertIn("call `c` before this point", text)
        self.assertIn("call `c` after the loop", text)
        self.assertIn("call `c` on every path", text)

    def test_l011_help_for_closure_field_names_no_type(self):
        diags = all_diags("""
            fn f() u32 {
                let t = Ticket.new(1)
                let pair = (fn |t| () u32 { t.redeem() }, 0u8)
                pair.0()
            }
            """)
        self.assertEqual([c for c, _ in diags.codes()], ["L011"])
        text = diags.render()
        self.assertNotIn("{closure@", text.split("help:")[1])
        self.assertIn("`let c = pair.0`", text)

    def test_failed_closure_signature_does_not_cascade(self):
        prog, diags = front("""
            fn f() i32 {
                let a = fn || (x: Nope) i32 { x }
                let c = fn |missing| (x: i32) i32 { x }
                let o = Some(1).map(a)
                let g: fn(i32) i32 = a
                let h: fn(i32) i32 = c
                a(1) +% c(1)
            }
            """)
        self.assertEqual([c for c, _ in diags.codes()], ["N001", "N001"])
        infos = [st.closure for st in prog.structs if isinstance(st, T.StructType) and st.closure is not None]
        self.assertEqual(len(infos), 2)
        self.assertTrue(all(i.has_error for i in infos))


class Codegen(unittest.TestCase):
    def ir(self, text: str) -> str:
        cprog = lower_src(self, text)
        diags = Diagnostics()
        linearity.check_program(cprog, diags)
        borrow.check_program(cprog, diags)
        self.assertFalse(diags.has_errors, diags.render("short"))
        return codegen.generate(cprog, codegen.Options())

    def test_fn_constant_is_opaque_ptr_and_call_is_typed(self):
        text = self.ir("""
            fn add1(x: i32) i32 { x +% 1 }
            fn f(o: ?fn(i32) i32) i32 {
                match o { Some(g) => g(1), None => 0 }
            }
            fn h() i32 { f(Some(add1)) }
            """)
        self.assertIn('ptr @"charmi.add1"', text)
        self.assertIn("load i32 (i32)*", text)

    def test_fn_value_local_is_called_indirectly(self):
        text = self.ir("""
            fn f() i32 {
                let sq: fn(i32) i32 = fn || (x: i32) i32 { x *% x }
                sq(3)
            }
            """)
        self.assertIn('store ptr @"charmi.f.{closure#1}"', text)
        self.assertIn("load i32 (i32)*", text)

    def test_map_with_a_function_name_calls_it_directly(self):
        text = self.ir("""
            fn add1(x: i32) i32 { x +% 1 }
            fn f(o: ?i32) ?i32 { o.map(add1) }
            """)
        self.assertIn('call i32 @"charmi.add1"', text)


class RunO2(unittest.TestCase):
    def test_closure_run_tests_at_o2(self):
        for name in ("closures.charmi", "fn_values.charmi", "closures_linear.charmi", "map_helpers.charmi",
                     "closures_callee_effects.charmi", "map_diverging_fn.charmi"):
            path = os.path.join(ROOT, "tests", "run", name)
            with tempfile.TemporaryDirectory() as d:
                out = os.path.join(d, "prog")
                b = subprocess.run([sys.executable, "-m", "charmi0", "build", path, "-O2", "-o", out],
                                   cwd=ROOT, capture_output=True, text=True, timeout=300)
                self.assertEqual(b.returncode, 0, b.stderr)
                r = subprocess.run([out], capture_output=True, text=True, timeout=60)
                self.assertEqual(r.returncode, 0, name)
                want = []
                with open(path) as fh:
                    lines = fh.read().split("\n")
                i = lines.index("// expect-output:") + 1
                while i < len(lines) and lines[i].startswith("//") and not lines[i].startswith("// expect-"):
                    want.append(lines[i][3:] if lines[i].startswith("// ") else lines[i][2:])
                    i += 1
                self.assertEqual(r.stdout, "\n".join(want) + "\n", name)


if __name__ == "__main__":
    unittest.main()
