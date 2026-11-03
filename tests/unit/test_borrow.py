"""Unit tests for charmi0/borrow.py (spec 4.4 simplified NLL), on hand-built CIR."""

from __future__ import annotations

import unittest

from charmi0 import borrow
from charmi0 import cir
from charmi0 import types as T
from charmi0.diagnostics import Diagnostics, SourceFile, Span

SRC = SourceFile("test.charmi", "".join("line %d of the test source\n" % i for i in range(1, 201)))


def sp(line: int) -> Span:
    start = SRC.line_starts[line - 1]
    return Span(SRC, start, start + 4)


def struct(name: str, linear: bool, fields: list[tuple[str, T.Type]]) -> T.StructType:
    st = T.StructType(name, declared_linear=linear)
    for fname, fty in fields:
        st.fields.append(T.StructField(fname, fty))
    return st


TICKET = struct("Ticket", True, [("id", T.U32)])
POINT = struct("Point", False, [("x", T.I32), ("y", T.I32)])
VEC = struct("Vec", False, [("len", T.USIZE), ("cap", T.USIZE)])

REF_I32 = T.RefType(T.I32, False)
MUT_I32 = T.RefType(T.I32, True)
REF_TICKET = T.RefType(TICKET, False)
REF_VEC = T.RefType(VEC, False)
MUT_VEC = T.RefType(VEC, True)

USE_REF = cir.ExternFn("use_ref", [REF_I32], T.VOID)
USE_MUT = cir.ExternFn("use_mut", [MUT_I32], T.VOID)
USE_TICKET_REF = cir.ExternFn("peek", [REF_TICKET], T.VOID)
CONSUME = cir.ExternFn("consume", [TICKET], T.VOID)
MAKE = cir.ExternFn("make", [], TICKET)
ID_MUT = cir.ExternFn("id_mut", [MUT_I32], MUT_I32)
LEN = cir.ExternFn("len", [REF_VEC], T.USIZE)
PUSH = cir.ExternFn("push", [MUT_VEC, T.USIZE], T.VOID)
COND = cir.ExternFn("cond", [], T.BOOL)


class FB:
    def __init__(self, ret: T.Type = T.VOID, name: str = "f"):
        self.b = cir.FunctionBuilder(name, "charmi." + name, ret, span=sp(1))
        self.fn = self.b.fn
        self.fn.end_span = sp(199)

    def param(self, name: str, ty: T.Type, line: int = 1) -> int:
        return self.b.new_local(ty, "param", name, sp(line)).id

    def user(self, name: str, ty: T.Type, line: int, mutable: bool = False) -> int:
        return self.b.new_local(ty, "user", name, sp(line), mutable).id

    def temp(self, ty: T.Type) -> int:
        return self.b.new_local(ty, "temp").id

    def block(self, merge: int = 0, loop: int = 0) -> cir.BasicBlock:
        blk = self.b.new_block()
        if merge:
            blk.merge_span = sp(merge)
        if loop:
            blk.loop_span = sp(loop)
        return blk

    def at(self, blk: cir.BasicBlock) -> None:
        self.b.switch_to(blk)

    def emit(self, inst: cir.Inst) -> None:
        self.b.emit(inst)

    def var(self, name: str, ty: T.Type, line: int, init: cir.Rvalue) -> int:
        l = self.user(name, ty, line, mutable=True)
        self.emit(cir.StorageLive(l, sp(line)))
        self.emit(cir.Assign(cir.Place(l), init, sp(line)))
        return l

    def dead(self, l: int, line: int) -> None:
        self.emit(cir.StorageDead(l, sp(line)))

    def assign(self, dest: cir.Place | int, rv: cir.Rvalue, line: int) -> None:
        if isinstance(dest, int):
            dest = cir.Place(dest)
        self.emit(cir.Assign(dest, rv, sp(line)))

    def call(self, dest: int | None, fn: cir.ExternFn, args: list[cir.Operand], line: int) -> None:
        d = cir.Place(dest) if dest is not None else None
        self.emit(cir.Call(d, fn, args, sp(line)))

    def goto(self, blk: cir.BasicBlock) -> None:
        self.b.terminate(cir.Goto(blk))

    def branch(self, cond: int, then: cir.BasicBlock, else_: cir.BasicBlock, line: int) -> None:
        self.b.terminate(cir.Branch(cir.Copy(cir.Place(cond)), then, else_, sp(line)))

    def ret(self, line: int, value: cir.Operand | None = None) -> None:
        self.b.terminate(cir.Return(value, sp(line)))


def P(l: int, *fields: int) -> cir.Place:
    p = cir.Place(l)
    for f in fields:
        p = p.field(f)
    return p


def i32(v: int) -> cir.Rvalue:
    return cir.Use(cir.Const(v, T.I32))


def run(fb: FB) -> Diagnostics:
    diags = Diagnostics()
    borrow.check_program(cir.Program([fb.fn], [], []), diags)
    return diags


def codes(fb: FB) -> list[tuple[str, int]]:
    return sorted(run(fb).codes())


class B001(unittest.TestCase):
    def test_read_while_mutably_borrowed(self):
        f = FB()
        x = f.var("x", T.I32, 2, i32(1))
        r = f.var("r", MUT_I32, 3, cir.Ref(P(x), True))
        y = f.var("y", T.I32, 4, cir.Use(cir.Copy(P(x))))  # <- B001
        f.call(None, USE_MUT, [cir.Move(P(r))], 5)
        f.dead(y, 6)
        f.dead(r, 6)
        f.dead(x, 6)
        f.ret(6)
        diags = run(f)
        self.assertEqual(diags.codes(), [("B001", 4)])
        d = diags.items[0]
        self.assertIn("`x`", d.message)
        self.assertEqual(d.secondary[0].span.line, 3)
        self.assertIn("mutable borrow of `x`", d.secondary[0].message)

    def test_shared_borrow_while_mutably_borrowed(self):
        f = FB()
        x = f.var("x", T.I32, 2, i32(1))
        r = f.var("r", MUT_I32, 3, cir.Ref(P(x), True))
        s = f.var("s", REF_I32, 4, cir.Ref(P(x), False))  # <- B001
        f.call(None, USE_REF, [cir.Copy(P(s))], 5)
        f.call(None, USE_MUT, [cir.Move(P(r))], 6)
        f.ret(7)
        self.assertEqual(codes(f), [("B001", 4)])

    def test_second_mut_borrow(self):
        f = FB()
        x = f.var("x", T.I32, 2, i32(1))
        r = f.var("r", MUT_I32, 3, cir.Ref(P(x), True))
        r2 = f.var("r2", MUT_I32, 4, cir.Ref(P(x), True))  # <- B001
        f.call(None, USE_MUT, [cir.Move(P(r2))], 5)
        f.call(None, USE_MUT, [cir.Move(P(r))], 6)
        f.ret(7)
        self.assertEqual(codes(f), [("B001", 4)])

    def test_assign_while_mutably_borrowed(self):
        f = FB()
        x = f.var("x", T.I32, 2, i32(1))
        r = f.var("r", MUT_I32, 3, cir.Ref(P(x), True))
        f.assign(x, i32(2), 4)  # <- B001
        f.call(None, USE_MUT, [cir.Move(P(r))], 5)
        f.ret(6)
        self.assertEqual(codes(f), [("B001", 4)])

    def test_operand_conflicts_with_reference_in_same_call(self):
        # f(&mut x, x): the borrow is used by the call that also reads x
        f = FB()
        x = f.var("x", T.I32, 2, i32(1))
        t = f.temp(MUT_I32)
        f.assign(t, cir.Ref(P(x), True), 3)
        f.call(None, cir.ExternFn("g", [MUT_I32, T.I32], T.VOID), [cir.Move(P(t)), cir.Copy(P(x))], 3)
        f.ret(4)
        self.assertEqual(codes(f), [("B001", 3)])

    def test_overlap_whole_vs_field(self):
        f = FB()
        s = f.var("s", POINT, 2, cir.MakeStruct(POINT, (cir.Const(1, T.I32), cir.Const(2, T.I32))))
        a = f.var("a", MUT_I32, 3, cir.Ref(P(s, 0), True))
        b = f.var("b", T.RefType(POINT, False), 4, cir.Ref(P(s), False))  # <- B001
        f.call(None, USE_MUT, [cir.Move(P(a))], 5)
        f.dead(b, 6)
        f.ret(6)
        self.assertEqual(codes(f), [("B001", 4)])

    def test_conflict_inside_loop_with_borrow_live_across_iterations(self):
        # let r = &mut x; while c { use_mut(r); x = 1 }   -- r used next iteration
        f = FB()
        x = f.var("x", T.I32, 2, i32(0))
        r = f.var("r", MUT_I32, 3, cir.Ref(P(x), True))
        c = f.temp(T.BOOL)
        header, body, exit_ = f.block(loop=4), f.block(), f.block()
        f.goto(header)
        f.at(header)
        f.call(c, COND, [], 4)
        f.branch(c, body, exit_, 4)
        f.at(body)
        t = f.temp(MUT_I32)
        f.assign(t, cir.Ref(P(r).deref(), True), 5)
        f.call(None, USE_MUT, [cir.Move(P(t))], 5)
        f.assign(x, i32(1), 6)  # <- B001
        f.goto(header)
        f.at(exit_)
        f.assign(x, i32(2), 8)  # r dead after the loop: fine
        f.dead(r, 9)
        f.dead(x, 9)
        f.ret(9)
        self.assertEqual(codes(f), [("B001", 6)])

    def test_reborrow_keeps_original_loan_alive(self):
        # let r = &mut x; let r2 = &mut *r; x = 1; use_mut(r2)
        f = FB()
        x = f.var("x", T.I32, 2, i32(0))
        r = f.var("r", MUT_I32, 3, cir.Ref(P(x), True))
        r2 = f.var("r2", MUT_I32, 4, cir.Ref(P(r).deref(), True))
        f.assign(x, i32(1), 5)  # <- B001
        f.call(None, USE_MUT, [cir.Move(P(r2))], 6)
        f.ret(7)
        self.assertEqual(codes(f), [("B001", 5)])

    def test_two_live_reborrows_of_same_reference(self):
        f = FB()
        r = f.param("r", MUT_I32)
        a = f.var("a", MUT_I32, 2, cir.Ref(P(r).deref(), True))
        b = f.var("b", MUT_I32, 3, cir.Ref(P(r).deref(), True))  # <- B001
        f.call(None, USE_MUT, [cir.Move(P(b))], 4)
        f.call(None, USE_MUT, [cir.Move(P(a))], 5)
        f.ret(6)
        self.assertEqual(codes(f), [("B001", 3)])

    def test_reborrow_survives_reassignment_of_reference(self):
        # let z = &mut *y; y = &mut w; x = 1; use_mut(z)  -- z still borrows x
        f = FB()
        x = f.var("x", T.I32, 2, i32(0))
        w = f.var("w", T.I32, 3, i32(0))
        y = f.var("y", MUT_I32, 4, cir.Ref(P(x), True))
        z = f.var("z", MUT_I32, 5, cir.Ref(P(y).deref(), True))
        f.assign(y, cir.Ref(P(w), True), 6)
        f.assign(x, i32(1), 7)  # <- B001
        f.call(None, USE_MUT, [cir.Move(P(z))], 8)
        f.call(None, USE_MUT, [cir.Move(P(y))], 8)
        f.ret(9)
        self.assertEqual(codes(f), [("B001", 7)])

    def test_reborrow_then_reborrow_original_again(self):
        # let z = &mut *y; y = &mut x  -- x is still borrowed through z
        f = FB()
        x = f.var("x", T.I32, 2, i32(0))
        y = f.var("y", MUT_I32, 3, cir.Ref(P(x), True))
        z = f.var("z", MUT_I32, 4, cir.Ref(P(y).deref(), True))
        f.assign(y, cir.Ref(P(x), True), 5)  # <- B001
        f.call(None, USE_MUT, [cir.Move(P(z))], 6)
        f.call(None, USE_MUT, [cir.Move(P(y))], 6)
        f.ret(7)
        self.assertEqual(codes(f), [("B001", 5)])

    def test_store_through_reference_while_reborrowed(self):
        # let a = &*r; *r = 5; use_ref(a)
        f = FB()
        r = f.param("r", MUT_I32)
        a = f.var("a", REF_I32, 2, cir.Ref(P(r).deref(), False))
        f.assign(P(r).deref(), i32(5), 3)  # <- B002
        f.call(None, USE_REF, [cir.Copy(P(a))], 4)
        f.ret(5)
        self.assertEqual(codes(f), [("B002", 3)])

    def test_call_result_holds_argument_loans(self):
        # let a = id_mut(&mut x); x = 1; use_mut(a)
        f = FB()
        x = f.var("x", T.I32, 2, i32(0))
        t = f.temp(MUT_I32)
        f.assign(t, cir.Ref(P(x), True), 3)
        a = f.user("a", MUT_I32, 3)
        f.emit(cir.StorageLive(a, sp(3)))
        f.call(a, ID_MUT, [cir.Move(P(t))], 3)
        f.assign(x, i32(1), 4)  # <- B001
        f.call(None, USE_MUT, [cir.Move(P(a))], 5)
        f.ret(6)
        self.assertEqual(codes(f), [("B001", 4)])

    def test_copy_of_reference_propagates(self):
        # let r = &x; let r2 = r; x = 1 (B002: shared) ; use_ref(r2)
        f = FB()
        x = f.var("x", T.I32, 2, i32(0))
        r = f.var("r", REF_I32, 3, cir.Ref(P(x), False))
        r2 = f.var("r2", REF_I32, 4, cir.Use(cir.Copy(P(r))))
        f.assign(x, i32(1), 5)  # <- B002
        f.call(None, USE_REF, [cir.Copy(P(r2))], 6)
        f.ret(7)
        self.assertEqual(codes(f), [("B002", 5)])

    def test_borrow_of_reference_local(self):
        # let r = &mut x; let rr = &r; read *r is fine; x = 1 while rr live -> B001
        f = FB()
        x = f.var("x", T.I32, 2, i32(0))
        r = f.var("r", MUT_I32, 3, cir.Ref(P(x), True))
        rr = f.var("rr", T.RefType(MUT_I32, False), 4, cir.Ref(P(r), False))
        f.assign(x, i32(1), 5)  # <- B001 (rr -> r -> x)
        f.call(None, cir.ExternFn("use_rr", [T.RefType(MUT_I32, False)], T.VOID), [cir.Copy(P(rr))], 6)
        f.ret(7)
        self.assertEqual(codes(f), [("B001", 5)])

    def test_maybe_borrowed_after_join(self):
        # var r = &mut y; if c { r = &mut x }; x = 1; use_mut(r)
        f = FB()
        c = f.param("c", T.BOOL)
        x = f.var("x", T.I32, 2, i32(0))
        y = f.var("y", T.I32, 3, i32(0))
        r = f.var("r", MUT_I32, 4, cir.Ref(P(y), True))
        then, join = f.block(), f.block(merge=5)
        f.branch(c, then, join, 5)
        f.at(then)
        f.assign(r, cir.Ref(P(x), True), 5)
        f.goto(join)
        f.at(join)
        f.assign(x, i32(1), 6)  # <- B001
        f.call(None, USE_MUT, [cir.Move(P(r))], 7)
        f.ret(8)
        self.assertEqual(codes(f), [("B001", 6)])


class B002(unittest.TestCase):
    def test_assign_while_shared_borrowed(self):
        f = FB()
        x = f.var("x", T.I32, 2, i32(1))
        r = f.var("r", REF_I32, 3, cir.Ref(P(x), False))
        f.assign(x, i32(2), 4)  # <- B002
        f.call(None, USE_REF, [cir.Copy(P(r))], 5)
        f.ret(6)
        diags = run(f)
        self.assertEqual(diags.codes(), [("B002", 4)])
        self.assertIn("`x`", diags.items[0].message)
        self.assertEqual(diags.items[0].secondary[0].span.line, 3)

    def test_mut_borrow_while_shared_borrowed(self):
        f = FB()
        x = f.var("x", T.I32, 2, i32(1))
        r = f.var("r", REF_I32, 3, cir.Ref(P(x), False))
        m = f.var("m", MUT_I32, 4, cir.Ref(P(x), True))  # <- B002
        f.call(None, USE_MUT, [cir.Move(P(m))], 5)
        f.call(None, USE_REF, [cir.Copy(P(r))], 6)
        f.ret(7)
        self.assertEqual(codes(f), [("B002", 4)])

    def test_move_affine_while_borrowed(self):
        # let rr = &m; let m2 = m; use(rr)
        f = FB()
        m = f.param("m", MUT_I32)
        rr = f.var("rr", T.RefType(MUT_I32, False), 2, cir.Ref(P(m), False))
        m2 = f.var("m2", MUT_I32, 3, cir.Use(cir.Move(P(m))))  # <- B002
        f.call(None, cir.ExternFn("use_rr", [T.RefType(MUT_I32, False)], T.VOID), [cir.Copy(P(rr))], 4)
        f.dead(m2, 5)
        f.ret(5)
        self.assertEqual(codes(f), [("B002", 3)])

    def test_move_reference_while_reborrowed(self):
        # let z = &mut *y; let y2 = y; use_mut(z)  -- two live &mut aliases
        f = FB()
        y = f.param("y", MUT_I32)
        z = f.var("z", MUT_I32, 2, cir.Ref(P(y).deref(), True))
        y2 = f.var("y2", MUT_I32, 3, cir.Use(cir.Move(P(y))))  # <- B002
        f.call(None, USE_MUT, [cir.Move(P(z))], 4)
        f.call(None, USE_MUT, [cir.Move(P(y2))], 5)
        f.ret(6)
        self.assertEqual(codes(f), [("B002", 3)])

    def test_reads_while_shared_borrowed_ok(self):
        f = FB()
        x = f.var("x", T.I32, 2, i32(1))
        r = f.var("r", REF_I32, 3, cir.Ref(P(x), False))
        s = f.var("s", REF_I32, 4, cir.Ref(P(x), False))
        y = f.var("y", T.I32, 5, cir.Use(cir.Copy(P(x))))
        f.call(None, USE_REF, [cir.Copy(P(r))], 6)
        f.call(None, USE_REF, [cir.Copy(P(s))], 6)
        f.dead(y, 7)
        f.ret(7)
        self.assertEqual(codes(f), [])


class L008(unittest.TestCase):
    def test_consume_while_shared_borrowed(self):
        f = FB()
        t = f.var("t", TICKET, 2, cir.Use(cir.Const(None, TICKET)))
        r = f.var("r", REF_TICKET, 3, cir.Ref(P(t), False))
        f.call(None, CONSUME, [cir.Move(P(t))], 4)  # <- L008
        f.call(None, USE_TICKET_REF, [cir.Copy(P(r))], 5)
        f.ret(6)
        diags = run(f)
        self.assertEqual(diags.codes(), [("L008", 4)])
        self.assertIn("`t`", diags.items[0].message)

    def test_consume_while_field_borrowed(self):
        f = FB()
        t = f.var("t", TICKET, 2, cir.Use(cir.Const(None, TICKET)))
        r = f.var("r", T.RefType(T.U32, False), 3, cir.Ref(P(t, 0), False))
        f.call(None, CONSUME, [cir.Move(P(t))], 4)  # <- L008
        f.call(None, cir.ExternFn("use_u32", [T.RefType(T.U32, False)], T.VOID), [cir.Copy(P(r))], 5)
        f.ret(6)
        self.assertEqual(codes(f), [("L008", 4)])

    def test_destructure_while_borrowed(self):
        f = FB()
        t = f.param("t", TICKET)
        r = f.var("r", REF_TICKET, 2, cir.Ref(P(t), False))
        f.emit(cir.Destructure(P(t), sp(3)))  # <- L008
        f.call(None, USE_TICKET_REF, [cir.Copy(P(r))], 4)
        f.ret(5)
        self.assertEqual(codes(f), [("L008", 3)])

    def test_consume_after_last_use_ok(self):
        f = FB()
        t = f.param("t", TICKET)
        r = f.var("r", REF_TICKET, 2, cir.Ref(P(t), False))
        f.call(None, USE_TICKET_REF, [cir.Copy(P(r))], 3)
        f.call(None, CONSUME, [cir.Move(P(t))], 4)
        f.dead(r, 5)
        f.dead(t, 5)
        f.ret(5)
        self.assertEqual(codes(f), [])


class B003(unittest.TestCase):
    def test_borrow_outlives_inner_scope(self):
        # var r = &a; { let x = 5; r = &x }; use_ref(r)
        f = FB()
        a = f.var("a", T.I32, 2, i32(0))
        r = f.var("r", REF_I32, 3, cir.Ref(P(a), False))
        x = f.var("x", T.I32, 4, i32(5))
        f.assign(r, cir.Ref(P(x), False), 5)
        f.dead(x, 6)  # <- B003
        f.call(None, USE_REF, [cir.Copy(P(r))], 7)
        f.dead(r, 8)
        f.dead(a, 8)
        f.ret(8)
        diags = run(f)
        self.assertEqual(diags.codes(), [("B003", 6)])
        self.assertIn("`x`", diags.items[0].message)
        self.assertEqual(diags.items[0].secondary[0].span.line, 5)

    def test_returning_reference_to_param(self):
        f = FB(REF_I32)
        x = f.param("x", T.I32)
        t = f.temp(REF_I32)
        f.assign(t, cir.Ref(P(x), False), 2)
        f.dead(x, 3)
        f.ret(3, cir.Copy(P(t)))  # <- B004: the parameter's own slot (D-097)
        self.assertEqual(codes(f), [("B004", 3)])

    def test_reborrow_may_outlive_reference_variable(self):
        # the referent, not the reference variable, bounds a reborrow
        f = FB()
        x = f.var("x", T.I32, 2, i32(0))
        r2 = f.user("r2", MUT_I32, 3, mutable=True)
        f.emit(cir.StorageLive(r2, sp(3)))
        r = f.var("r", MUT_I32, 4, cir.Ref(P(x), True))
        f.assign(r2, cir.Ref(P(r).deref(), True), 5)
        f.dead(r, 6)
        f.call(None, USE_MUT, [cir.Move(P(r2))], 7)
        f.dead(r2, 8)
        f.dead(x, 8)
        f.ret(8)
        self.assertEqual(codes(f), [])


class AcceptedNLL(unittest.TestCase):
    def test_borrow_dead_after_last_use(self):
        f = FB()
        x = f.var("x", T.I32, 2, i32(1))
        r = f.var("r", MUT_I32, 3, cir.Ref(P(x), True))
        f.call(None, USE_MUT, [cir.Move(P(r))], 4)
        y = f.var("y", T.I32, 5, cir.Use(cir.Copy(P(x))))
        f.assign(x, i32(3), 6)
        m = f.var("m", MUT_I32, 7, cir.Ref(P(x), True))
        f.call(None, USE_MUT, [cir.Move(P(m))], 8)
        f.dead(m, 9)
        f.dead(y, 9)
        f.dead(r, 9)
        f.dead(x, 9)
        f.ret(9)
        self.assertEqual(codes(f), [])

    def test_vec_push_len_two_phase_shape(self):
        # v.push(v.len()) per D-007: shared receiver borrow for len() first,
        # the &mut receiver borrow last, directly before the call.
        f = FB()
        v = f.var("v", VEC, 2, cir.MakeStruct(VEC, (cir.Const(0, T.USIZE), cir.Const(0, T.USIZE))))
        t1 = f.temp(REF_VEC)
        n = f.temp(T.USIZE)
        t2 = f.temp(MUT_VEC)
        f.assign(t1, cir.Ref(P(v), False), 3)
        f.call(n, LEN, [cir.Copy(P(t1))], 3)
        f.assign(t2, cir.Ref(P(v), True), 3)
        f.call(None, PUSH, [cir.Move(P(t2)), cir.Copy(P(n))], 3)
        f.dead(v, 4)
        f.ret(4)
        self.assertEqual(codes(f), [])

    def test_vec_push_len_wrong_order_rejected(self):
        # the &mut receiver borrow taken first would conflict with len()'s borrow
        f = FB()
        v = f.var("v", VEC, 2, cir.MakeStruct(VEC, (cir.Const(0, T.USIZE), cir.Const(0, T.USIZE))))
        t1 = f.temp(REF_VEC)
        n = f.temp(T.USIZE)
        t2 = f.temp(MUT_VEC)
        f.assign(t2, cir.Ref(P(v), True), 3)
        f.assign(t1, cir.Ref(P(v), False), 4)  # <- B001
        f.call(n, LEN, [cir.Copy(P(t1))], 4)
        f.call(None, PUSH, [cir.Move(P(t2)), cir.Copy(P(n))], 5)
        f.ret(6)
        self.assertEqual(codes(f), [("B001", 4)])

    def test_access_through_reference_is_not_a_conflict(self):
        # let r = &mut x; *r = 5; let y = *r; use_mut(r)
        f = FB()
        x = f.var("x", T.I32, 2, i32(0))
        r = f.var("r", MUT_I32, 3, cir.Ref(P(x), True))
        f.assign(P(r).deref(), i32(5), 4)
        y = f.var("y", T.I32, 5, cir.Use(cir.Copy(P(r).deref())))
        t = f.temp(MUT_I32)
        f.assign(t, cir.Ref(P(r).deref(), True), 6)
        f.call(None, USE_MUT, [cir.Move(P(t))], 6)
        f.dead(y, 7)
        f.dead(r, 7)
        f.dead(x, 7)
        f.ret(7)
        self.assertEqual(codes(f), [])

    def test_disjoint_fields(self):
        f = FB()
        s = f.var("s", POINT, 2, cir.MakeStruct(POINT, (cir.Const(1, T.I32), cir.Const(2, T.I32))))
        a = f.var("a", MUT_I32, 3, cir.Ref(P(s, 0), True))
        b = f.var("b", MUT_I32, 4, cir.Ref(P(s, 1), True))
        f.assign(P(s, 1), i32(7), 5)  # <- B001 (b still live)
        f.call(None, USE_MUT, [cir.Move(P(a))], 6)
        f.call(None, USE_MUT, [cir.Move(P(b))], 7)
        f.ret(8)
        self.assertEqual(codes(f), [("B001", 5)])

    def test_disjoint_fields_no_conflict(self):
        # a = &mut s.0; b = &mut s.1; s.1 read/write only while a is live
        f = FB()
        s = f.var("s", POINT, 2, cir.MakeStruct(POINT, (cir.Const(1, T.I32), cir.Const(2, T.I32))))
        a = f.var("a", MUT_I32, 3, cir.Ref(P(s, 0), True))
        b = f.var("b", MUT_I32, 4, cir.Ref(P(s, 1), True))
        f.call(None, USE_MUT, [cir.Move(P(b))], 5)
        y = f.var("y", T.I32, 6, cir.Use(cir.Copy(P(s, 1))))
        f.assign(P(s, 1), i32(7), 7)
        f.call(None, USE_MUT, [cir.Move(P(a))], 8)
        f.dead(y, 9)
        f.dead(b, 9)
        f.dead(a, 9)
        f.dead(s, 9)
        f.ret(9)
        self.assertEqual(codes(f), [])

    def test_borrow_used_in_one_branch_only(self):
        # let r = &mut x; if c { use_mut(r) } else { x = 1 }; x = 2
        f = FB()
        c = f.param("c", T.BOOL)
        x = f.var("x", T.I32, 2, i32(0))
        r = f.var("r", MUT_I32, 3, cir.Ref(P(x), True))
        then, els, join = f.block(), f.block(), f.block(merge=4)
        f.branch(c, then, els, 4)
        f.at(then)
        f.call(None, USE_MUT, [cir.Move(P(r))], 4)
        f.goto(join)
        f.at(els)
        f.assign(x, i32(1), 5)
        f.goto(join)
        f.at(join)
        f.assign(x, i32(2), 6)
        f.dead(r, 7)
        f.dead(x, 7)
        f.ret(7)
        self.assertEqual(codes(f), [])

    def test_assign_from_own_borrow(self):
        # x = *r where r = &x is dead afterwards; y = f(&mut y)
        f = FB()
        x = f.var("x", T.I32, 2, i32(0))
        r = f.var("r", REF_I32, 3, cir.Ref(P(x), False))
        f.assign(x, cir.Use(cir.Copy(P(r).deref())), 4)
        y = f.var("y", MUT_I32, 5, cir.Ref(P(x), True))
        t = f.temp(MUT_I32)
        f.assign(t, cir.Ref(P(y).deref(), True), 6)
        f.call(y, ID_MUT, [cir.Move(P(t))], 6)
        f.call(None, USE_MUT, [cir.Move(P(y))], 7)
        f.dead(y, 8)
        f.dead(r, 8)
        f.dead(x, 8)
        f.ret(8)
        self.assertEqual(codes(f), [])

    def test_reborrow_per_call(self):
        # D-006: use_mut(r); use_mut(r) -> two short reborrows
        f = FB()
        r = f.param("r", MUT_I32)
        for line in (2, 3):
            t = f.temp(MUT_I32)
            f.assign(t, cir.Ref(P(r).deref(), True), line)
            f.call(None, USE_MUT, [cir.Move(P(t))], line)
        f.dead(r, 4)
        f.ret(4)
        self.assertEqual(codes(f), [])

    def test_loop_new_borrow_each_iteration(self):
        f = FB()
        x = f.var("x", T.I32, 2, i32(0))
        c = f.temp(T.BOOL)
        header, body, exit_ = f.block(loop=3), f.block(), f.block()
        f.goto(header)
        f.at(header)
        f.call(c, COND, [], 3)
        f.branch(c, body, exit_, 3)
        f.at(body)
        r = f.var("r", MUT_I32, 4, cir.Ref(P(x), True))
        f.call(None, USE_MUT, [cir.Move(P(r))], 5)
        f.dead(r, 6)
        f.assign(x, i32(1), 6)
        f.goto(header)
        f.at(exit_)
        f.dead(x, 8)
        f.ret(8)
        self.assertEqual(codes(f), [])

    def test_errors_reported_once_per_span(self):
        f = FB()
        x = f.var("x", T.I32, 2, i32(1))
        r1 = f.var("r1", MUT_I32, 3, cir.Ref(P(x), True))
        r2 = f.var("r2", MUT_I32, 4, cir.Ref(P(x), True))  # B001 against r1
        f.assign(x, cir.BinOp("add_wrap", cir.Copy(P(x)), cir.Copy(P(x)), T.I32), 5)  # B001 (once)
        f.call(None, USE_MUT, [cir.Move(P(r1))], 6)
        f.call(None, USE_MUT, [cir.Move(P(r2))], 6)
        f.ret(7)
        self.assertEqual(codes(f), [("B001", 4), ("B001", 5)])


MUT_REF_I32 = T.RefType(REF_I32, True)  # &mut &i32
MUT_MUT_I32 = T.RefType(MUT_I32, True)  # &mut &mut i32
STORE = cir.ExternFn("store", [MUT_REF_I32, REF_I32], T.VOID)
STORE_MUT = cir.ExternFn("store_mut", [MUT_MUT_I32, MUT_I32], T.VOID)
SWAP = cir.ExternFn("swap", [MUT_REF_I32, MUT_REF_I32], T.VOID)
FIVE = cir.ExternFn("five", [], T.I32)


class EscapingReferences(unittest.TestCase):
    """Decisions D-047: memory outside the function (SINK), temporaries at
    `return`, and stores a callee may make through `&mut &T` arguments."""

    def test_store_of_local_through_param_is_b003(self):
        # fn leak(slot: &mut &i32) { let x = 5; *slot = &x }
        f = FB()
        slot = f.param("slot", MUT_REF_I32)
        x = f.var("x", T.I32, 2, i32(5))
        t = f.temp(REF_I32)
        f.assign(t, cir.Ref(P(x), False), 3)
        f.assign(P(slot).deref(), cir.Use(cir.Copy(P(t))), 3)
        f.dead(x, 4)  # <- B003: the loan escaped although `slot` is dead
        f.dead(slot, 4)
        f.ret(4)
        self.assertEqual(codes(f), [("B003", 4)])

    def test_store_of_param_through_param_ok(self):
        # fn store(slot: &mut &i32, v: &i32) { *slot = v }
        f = FB()
        slot = f.param("slot", MUT_REF_I32)
        v = f.param("v", REF_I32)
        f.assign(P(slot).deref(), cir.Use(cir.Copy(P(v))), 2)
        f.dead(v, 3)
        f.dead(slot, 3)
        f.ret(3)
        self.assertEqual(codes(f), [])

    def test_store_through_local_reference_dead_after_ok(self):
        # var p = &a; { let x = 5; let pp = &mut p; *pp = &x; use(*p) }  (p dead after)
        f = FB()
        a = f.var("a", T.I32, 2, i32(0))
        p = f.var("p", REF_I32, 3, cir.Ref(P(a), False))
        x = f.var("x", T.I32, 4, i32(5))
        pp = f.var("pp", MUT_REF_I32, 5, cir.Ref(P(p), True))
        t = f.temp(REF_I32)
        f.assign(t, cir.Ref(P(x), False), 6)
        f.assign(P(pp).deref(), cir.Use(cir.Move(P(t))), 6)
        f.call(None, USE_REF, [cir.Copy(P(p))], 7)
        f.dead(pp, 8)
        f.dead(x, 8)
        f.dead(p, 9)
        f.dead(a, 9)
        f.ret(9)
        self.assertEqual(codes(f), [])

    def test_returning_reference_to_temporary_is_b004(self):
        # fn dangling() &i32 { &five() }  -- B004 since D-097 (was B003)
        f = FB(REF_I32)
        t = f.temp(T.I32)
        f.call(t, FIVE, [], 2)
        r = f.temp(REF_I32)
        f.assign(r, cir.Ref(P(t), False), 2)
        f.ret(3, cir.Copy(P(r)))  # <- B004 (not derived from a parameter)
        diags = run(f)
        self.assertEqual(diags.codes(), [("B004", 3)])
        self.assertIn("temporary", diags.items[0].label)
        self.assertEqual(diags.items[0].secondary[0].span.line, 2)

    def test_returning_reference_to_param_referent_ok(self):
        f = FB(REF_I32)
        x = f.param("x", REF_I32)
        r = f.temp(REF_I32)
        f.assign(r, cir.Ref(P(x).deref(), False), 2)
        f.dead(x, 3)
        f.ret(3, cir.Copy(P(r)))
        self.assertEqual(codes(f), [])

    def test_call_may_store_argument_into_out_param(self):
        # var p = &k; { let x = 5; store(&mut p, &x) }; use(*p)
        f = FB()
        k = f.var("k", T.I32, 2, i32(1))
        p = f.var("p", REF_I32, 3, cir.Ref(P(k), False))
        x = f.var("x", T.I32, 4, i32(5))
        t1 = f.temp(MUT_REF_I32)
        t2 = f.temp(REF_I32)
        f.assign(t1, cir.Ref(P(p), True), 5)
        f.assign(t2, cir.Ref(P(x), False), 5)
        f.call(None, STORE, [cir.Move(P(t1)), cir.Copy(P(t2))], 5)
        f.dead(x, 6)  # <- B003: `p` may now point to `x`
        f.call(None, USE_REF, [cir.Copy(P(p))], 7)
        f.dead(p, 8)
        f.dead(k, 8)
        f.ret(8)
        self.assertEqual(codes(f), [("B003", 6)])

    def test_call_may_alias_mut_argument(self):
        # var p = &mut d; store_mut(&mut p, &mut a); let q = &mut a; use(q); use(p)
        f = FB()
        a = f.var("a", T.I32, 2, i32(1))
        d = f.var("d", T.I32, 3, i32(0))
        p = f.var("p", MUT_I32, 4, cir.Ref(P(d), True))
        t1 = f.temp(MUT_MUT_I32)
        t2 = f.temp(MUT_I32)
        f.assign(t1, cir.Ref(P(p), True), 5)
        f.assign(t2, cir.Ref(P(a), True), 5)
        f.call(None, STORE_MUT, [cir.Move(P(t1)), cir.Move(P(t2))], 5)
        q = f.var("q", MUT_I32, 6, cir.Ref(P(a), True))  # <- B001
        f.call(None, USE_MUT, [cir.Move(P(q))], 7)
        t3 = f.temp(MUT_I32)
        f.assign(t3, cir.Ref(P(p).deref(), True), 8)
        f.call(None, USE_MUT, [cir.Move(P(t3))], 8)
        f.dead(q, 9)
        f.dead(p, 9)
        f.dead(d, 9)
        f.dead(a, 9)
        f.ret(9)
        self.assertEqual(codes(f), [("B001", 6)])

    def test_swap_does_not_borrow_the_reference_variables(self):
        # swap(&mut p, &mut q) cannot store a reference *to* `p` into `q`
        # (a `&i32` cannot point into a `&i32` place), so `p` stays usable.
        f = FB()
        x = f.var("x", T.I32, 2, i32(1))
        y = f.var("y", T.I32, 3, i32(2))
        p = f.var("p", REF_I32, 4, cir.Ref(P(x), False))
        q = f.var("q", REF_I32, 5, cir.Ref(P(y), False))
        t1 = f.temp(MUT_REF_I32)
        t2 = f.temp(MUT_REF_I32)
        f.assign(t1, cir.Ref(P(p), True), 6)
        f.assign(t2, cir.Ref(P(q), True), 6)
        f.call(None, SWAP, [cir.Move(P(t1)), cir.Move(P(t2))], 6)
        f.call(None, USE_REF, [cir.Copy(P(p))], 7)
        f.call(None, USE_REF, [cir.Copy(P(q))], 8)
        f.assign(p, cir.Ref(P(x), False), 9)
        f.call(None, USE_REF, [cir.Copy(P(q))], 10)
        f.dead(q, 11)
        f.dead(p, 11)
        f.dead(y, 11)
        f.dead(x, 11)
        f.ret(11)
        self.assertEqual(codes(f), [])


class TwoPhase(unittest.TestCase):
    """Decisions D-048: a receiver borrow created first, activated at the call."""

    def test_shared_borrow_during_reservation_ok(self):
        # v.push(v.len()) with the receiver borrow created first (two-phase)
        f = FB()
        v = f.var("v", VEC, 2, cir.MakeStruct(VEC, (cir.Const(0, T.USIZE), cir.Const(0, T.USIZE))))
        t2 = f.temp(MUT_VEC)
        t1 = f.temp(REF_VEC)
        n = f.temp(T.USIZE)
        f.assign(t2, cir.Ref(P(v), True, True), 3)
        f.assign(t1, cir.Ref(P(v), False), 3)
        f.call(n, LEN, [cir.Copy(P(t1))], 3)
        f.assign(v, cir.MakeStruct(VEC, (cir.Const(1, T.USIZE), cir.Const(1, T.USIZE))), 3)
        f.call(None, PUSH, [cir.Move(P(t2)), cir.Copy(P(n))], 3)
        f.dead(v, 4)
        f.ret(4)
        self.assertEqual(codes(f), [])

    def test_loan_live_at_activation_conflicts(self):
        # x.f(&x): the shared argument borrow is still live at the call
        f = FB()
        x = f.var("x", T.I32, 2, i32(0))
        t1 = f.temp(MUT_I32)
        t2 = f.temp(REF_I32)
        f.assign(t1, cir.Ref(P(x), True, True), 3)  # <- B002 (activated at the call)
        f.assign(t2, cir.Ref(P(x), False), 4)
        two = cir.ExternFn("two", [MUT_I32, REF_I32], T.VOID)
        f.call(None, two, [cir.Move(P(t1)), cir.Copy(P(t2))], 4)
        f.dead(x, 5)
        f.ret(5)
        self.assertEqual(codes(f), [("B002", 3)])

    def test_move_during_reservation_is_l008(self):
        f = FB()
        t = f.var("t", TICKET, 2, cir.Use(cir.Const(0, TICKET)))
        r = f.temp(T.RefType(TICKET, True))
        f.assign(r, cir.Ref(P(t), True, True), 3)
        f.call(None, CONSUME, [cir.Move(P(t))], 4)  # <- L008
        use = cir.ExternFn("use_t", [T.RefType(TICKET, True)], T.VOID)
        f.call(None, use, [cir.Move(P(r))], 3)
        f.dead(t, 5)
        f.ret(5)
        self.assertEqual(codes(f), [("L008", 4)])

    def test_activated_loan_is_mutable_after_the_call(self):
        # let m = x.get_mut(); read x while m is live -> B001
        f = FB()
        x = f.var("x", T.I32, 2, i32(0))
        t = f.temp(MUT_I32)
        f.assign(t, cir.Ref(P(x), True, True), 3)
        m = f.user("m", MUT_I32, 3)
        f.emit(cir.StorageLive(m, sp(3)))
        f.call(m, ID_MUT, [cir.Move(P(t))], 3)
        y = f.var("y", T.I32, 4, cir.Use(cir.Copy(P(x))))  # <- B001
        f.call(None, USE_MUT, [cir.Move(P(m))], 5)
        f.dead(y, 6)
        f.dead(m, 6)
        f.dead(x, 6)
        f.ret(6)
        self.assertEqual(codes(f), [("B001", 4)])


# Phase 2f (decisions D-097): view types, B004, call results.
PAIR = struct("Pair", False, [("a", REF_I32), ("b", REF_I32)])
ITER = struct("Iter", False, [("s", T.SliceType(T.I32)), ("i", T.USIZE)])
CURSOR = struct("Cursor", False, [("t", MUT_I32), ("n", T.U32)])
OPT_REF_I32 = T.make_option(REF_I32)
NEXT = cir.ExternFn("next", [T.RefType(ITER, True)], OPT_REF_I32)
TARGET = cir.ExternFn("target", [T.RefType(CURSOR, True)], MUT_I32)
LOOKUP = cir.ExternFn("lookup", [REF_I32, T.RefType(T.U8, False)], REF_I32)


class ReturnedReferences(unittest.TestCase):
    def test_reference_to_local_is_b004_not_b003(self):
        # fn f() &i32 { let x = 5; &x }
        f = FB(REF_I32)
        x = f.var("x", T.I32, 2, i32(5))
        t = f.temp(REF_I32)
        f.assign(t, cir.Ref(P(x), False), 3)
        f.dead(x, 4)
        f.ret(4, cir.Copy(P(t)))
        diags = run(f)
        self.assertEqual(diags.codes(), [("B004", 4)])
        self.assertIn("`x`", diags.items[0].label)

    def test_reborrow_of_parameter_ok(self):
        # fn f(p: &Pair) &i32 { &*p.b }
        f = FB(REF_I32)
        p = f.param("p", T.RefType(PAIR, False))
        t = f.temp(REF_I32)
        f.assign(t, cir.Ref(P(p).deref().field(1).deref(), False), 2)
        f.dead(p, 3)
        f.ret(3, cir.Copy(P(t)))
        self.assertEqual(codes(f), [])

    def test_plain_reference_from_two_parameters_ok(self):
        f = FB(REF_I32)
        a = f.param("a", REF_I32)
        b = f.param("b", REF_I32)
        c = f.temp(T.BOOL)
        f.call(c, COND, [], 2)
        then = f.block()
        else_ = f.block()
        join = f.block(merge=5)
        t = f.temp(REF_I32)
        f.branch(c, then, else_, 2)
        f.at(then)
        f.assign(t, cir.Use(cir.Copy(P(a))), 3)
        f.goto(join)
        f.at(else_)
        f.assign(t, cir.Use(cir.Copy(P(b))), 4)
        f.goto(join)
        f.at(join)
        f.dead(b, 5)
        f.dead(a, 5)
        f.ret(5, cir.Copy(P(t)))
        self.assertEqual(codes(f), [])

    def test_view_from_two_parameters_is_b004(self):
        # fn f(a: &i32, b: &i32) Pair { Pair { a, b } }
        f = FB(PAIR)
        a = f.param("a", REF_I32)
        b = f.param("b", REF_I32)
        t = f.temp(PAIR)
        f.assign(t, cir.MakeStruct(PAIR, (cir.Copy(P(a)), cir.Copy(P(b)))), 2)
        f.dead(b, 3)
        f.dead(a, 3)
        f.ret(3, cir.Move(P(t)))
        diags = run(f)
        self.assertEqual(diags.codes(), [("B004", 3)])
        self.assertIn("`a` and `b`", diags.items[0].label)

    def test_view_from_one_parameter_ok(self):
        f = FB(PAIR)
        a = f.param("a", REF_I32)
        t = f.temp(PAIR)
        f.assign(t, cir.MakeStruct(PAIR, (cir.Copy(P(a)), cir.Copy(P(a)))), 2)
        f.dead(a, 3)
        f.ret(3, cir.Move(P(t)))
        self.assertEqual(codes(f), [])


class CallResults(unittest.TestCase):
    def test_element_reference_does_not_borrow_the_iterator(self):
        # var it = Iter {..}; let a = next(&mut it); let b = next(&mut it); use(a, b)
        f = FB()
        xs = f.var("xs", T.ArrayType(T.I32, 3), 2, cir.Use(cir.Const(0, T.ArrayType(T.I32, 3))))
        s = f.temp(T.RefType(T.ArrayType(T.I32, 3), False))
        f.assign(s, cir.Ref(P(xs), False), 3)
        it = f.var("it", ITER, 3, cir.MakeStruct(ITER, (cir.Copy(P(s)), cir.Const(0, T.USIZE))))
        t1 = f.temp(T.RefType(ITER, True))
        f.assign(t1, cir.Ref(P(it), True, True), 4)
        a = f.user("a", OPT_REF_I32, 4)
        f.emit(cir.StorageLive(a, sp(4)))
        f.call(a, NEXT, [cir.Move(P(t1))], 4)
        t2 = f.temp(T.RefType(ITER, True))
        f.assign(t2, cir.Ref(P(it), True, True), 5)
        b = f.user("b", OPT_REF_I32, 5)
        f.emit(cir.StorageLive(b, sp(5)))
        f.call(b, NEXT, [cir.Move(P(t2))], 5)
        f.emit(cir.Discard(cir.Copy(P(a)), sp(6)))
        f.emit(cir.Discard(cir.Copy(P(b)), sp(6)))
        x2 = f.temp(T.I32)
        f.assign(x2, cir.Use(cir.Const(1, T.I32)), 7)
        f.assign(P(xs).index(0), cir.Use(cir.Copy(P(x2))), 7)  # xs no longer viewed
        for l in (b, a, it, xs):
            f.dead(l, 8)
        f.ret(8)
        self.assertEqual(codes(f), [])

    def test_element_reference_keeps_the_viewed_array_borrowed(self):
        f = FB()
        xs = f.var("xs", T.ArrayType(T.I32, 3), 2, cir.Use(cir.Const(0, T.ArrayType(T.I32, 3))))
        s = f.temp(T.RefType(T.ArrayType(T.I32, 3), False))
        f.assign(s, cir.Ref(P(xs), False), 3)
        it = f.var("it", ITER, 3, cir.MakeStruct(ITER, (cir.Copy(P(s)), cir.Const(0, T.USIZE))))
        t1 = f.temp(T.RefType(ITER, True))
        f.assign(t1, cir.Ref(P(it), True, True), 4)
        a = f.user("a", OPT_REF_I32, 4)
        f.emit(cir.StorageLive(a, sp(4)))
        f.call(a, NEXT, [cir.Move(P(t1))], 4)
        f.assign(P(xs).index(0), i32(1), 5)  # <- B002: `a` may point into xs
        f.emit(cir.Discard(cir.Copy(P(a)), sp(6)))
        for l in (a, it, xs):
            f.dead(l, 8)
        f.ret(8)
        self.assertEqual(codes(f), [("B002", 5)])

    def test_reborrow_through_mut_field_keeps_holder_borrowed(self):
        # let r = target(&mut cur); *cur.t = 5 (B001); use(r)
        f = FB()
        x = f.var("x", T.I32, 2, i32(1))
        tx = f.temp(MUT_I32)
        f.assign(tx, cir.Ref(P(x), True), 3)
        cur = f.var("cur", CURSOR, 3, cir.MakeStruct(CURSOR, (cir.Move(P(tx)), cir.Const(0, T.U32))))
        t1 = f.temp(T.RefType(CURSOR, True))
        f.assign(t1, cir.Ref(P(cur), True), 4)
        r = f.user("r", MUT_I32, 4)
        f.emit(cir.StorageLive(r, sp(4)))
        f.call(r, TARGET, [cir.Move(P(t1))], 4)
        f.assign(P(cur).field(0).deref(), i32(5), 5)  # <- B001
        f.call(None, USE_MUT, [cir.Move(P(r))], 6)
        for l in (r, cur, x):
            f.dead(l, 8)
        f.ret(8)
        self.assertEqual(codes(f), [("B001", 5)])

    def test_unrelated_argument_type_is_not_borrowed(self):
        # let r = lookup(&a, &k); k = 2; use(r)  -- a `&u8` cannot yield a `&i32`
        f = FB()
        a = f.var("a", T.I32, 2, i32(1))
        k = f.var("k", T.U8, 2, cir.Use(cir.Const(1, T.U8)))
        ta = f.temp(REF_I32)
        tk = f.temp(T.RefType(T.U8, False))
        f.assign(ta, cir.Ref(P(a), False), 3)
        f.assign(tk, cir.Ref(P(k), False), 3)
        r = f.user("r", REF_I32, 3)
        f.emit(cir.StorageLive(r, sp(3)))
        f.call(r, LOOKUP, [cir.Copy(P(ta)), cir.Copy(P(tk))], 3)
        f.assign(P(k), cir.Use(cir.Const(2, T.U8)), 4)
        f.assign(P(a), i32(3), 5)  # <- B002: `r` may point to `a`
        f.call(None, USE_REF, [cir.Copy(P(r))], 6)
        for l in (r, k, a):
            f.dead(l, 8)
        f.ret(8)
        self.assertEqual(codes(f), [("B002", 5)])

    def test_helpers(self):
        self.assertTrue(borrow.reaches_mut_ref(CURSOR))
        self.assertTrue(borrow.reaches_mut_ref(T.RefType(CURSOR, False)))
        self.assertFalse(borrow.reaches_mut_ref(ITER))
        self.assertTrue(borrow.types_overlap([T.I32], [POINT]))
        self.assertFalse(borrow.types_overlap([T.I32], [ITER]))
        self.assertTrue(T.contains_view(T.RefType(PAIR, False)))
        self.assertFalse(T.contains_view(T.TupleType((REF_I32, REF_I32))))


# Phase 2f review (decisions D-099): raw-pointer owners, copies through
# references, linear type walks, one view rule per function.
CELL = struct("Cell", True, [("p", T.RawPtrType(T.I32, True))])
REF_CELL = T.RefType(CELL, False)
CELL_GET = cir.ExternFn("get", [REF_CELL], REF_I32)
CELL_RELEASE = cir.ExternFn("release", [CELL], T.VOID)
SLOT = struct("Slot", False, [("p", T.RawPtrType(REF_I32, True))])
SLOT_PUT = cir.ExternFn("put", [T.RefType(SLOT, True), REF_I32], T.VOID)
SLOT_USE = cir.ExternFn("use_slot", [T.RefType(SLOT, False)], T.VOID)
BUF = struct("Buf", False, [("data", T.RawPtrType(T.U8, True))])
BUF_WRITE = cir.ExternFn("write", [T.RefType(BUF, True), REF_I32], T.VOID)
BUF_USE = cir.ExternFn("use_buf", [T.RefType(BUF, False)], T.VOID)
HOLDER = struct("Holder", False, [("r", REF_I32)])


class RawPointerOwners(unittest.TestCase):
    def test_result_keeps_the_owner_borrowed(self):
        # let r = get(&cell); release(cell) (L008: r points into its heap cell); use(r)
        f = FB()
        cell = f.var("cell", CELL, 2, cir.MakeStruct(CELL, (cir.Const(0, T.RawPtrType(T.I32, True)),)))
        t = f.temp(REF_CELL)
        f.assign(t, cir.Ref(P(cell), False), 3)
        r = f.user("r", REF_I32, 3)
        f.emit(cir.StorageLive(r, sp(3)))
        f.call(r, CELL_GET, [cir.Copy(P(t))], 3)
        f.call(None, CELL_RELEASE, [cir.Move(P(cell))], 4)  # <- L008
        f.call(None, USE_REF, [cir.Copy(P(r))], 5)
        f.dead(r, 6)
        f.dead(cell, 6)
        f.ret(6)
        self.assertEqual(codes(f), [("L008", 4)])

    def test_store_into_owned_reference_memory(self):
        # var slot; { let x = 1; put(&mut slot, &x) } (B003); use_slot(&slot)
        f = FB()
        slot = f.var("slot", SLOT, 2, cir.MakeStruct(SLOT, (cir.Const(0, T.RawPtrType(REF_I32, True)),)))
        x = f.var("x", T.I32, 3, i32(1))
        ts = f.temp(T.RefType(SLOT, True))
        f.assign(ts, cir.Ref(P(slot), True), 4)
        tx = f.temp(REF_I32)
        f.assign(tx, cir.Ref(P(x), False), 4)
        f.call(None, SLOT_PUT, [cir.Move(P(ts)), cir.Copy(P(tx))], 4)
        f.dead(x, 5)  # <- B003
        moved = f.var("moved", SLOT, 6, cir.Use(cir.Move(P(slot))))  # the loan moves along
        tu = f.temp(T.RefType(SLOT, False))
        f.assign(tu, cir.Ref(P(moved), False), 7)
        f.call(None, SLOT_USE, [cir.Copy(P(tu))], 7)
        f.dead(moved, 8)
        f.dead(slot, 8)
        f.ret(8)
        self.assertEqual(codes(f), [("B003", 5)])

    def test_byte_buffer_cannot_hold_a_reference(self):
        # `*mut u8` memory holds no reference: writing from a temporary is fine.
        f = FB()
        buf = f.var("buf", BUF, 2, cir.MakeStruct(BUF, (cir.Const(0, T.RawPtrType(T.U8, True)),)))
        x = f.var("x", T.I32, 3, i32(1))
        tb = f.temp(T.RefType(BUF, True))
        f.assign(tb, cir.Ref(P(buf), True), 4)
        tx = f.temp(REF_I32)
        f.assign(tx, cir.Ref(P(x), False), 4)
        f.call(None, BUF_WRITE, [cir.Move(P(tb)), cir.Copy(P(tx))], 4)
        f.dead(x, 5)
        tu = f.temp(T.RefType(BUF, False))
        f.assign(tu, cir.Ref(P(buf), False), 6)
        f.call(None, BUF_USE, [cir.Copy(P(tu))], 6)
        f.dead(buf, 8)
        f.ret(8)
        self.assertEqual(codes(f), [])

    def test_helpers(self):
        self.assertTrue(borrow.reaches_raw_ptr(CELL))
        self.assertTrue(borrow.reaches_raw_ptr(T.RefType(T.TupleType((T.U8, CELL)), False)))
        self.assertTrue(borrow.reaches_raw_ptr(T.RawPtrType(T.U8, False, True)))
        self.assertFalse(borrow.reaches_raw_ptr(ITER))
        self.assertFalse(borrow.reaches_mut_ref(CELL))


class CopiesThroughReferences(unittest.TestCase):
    def test_copied_reference_does_not_borrow_its_container(self):
        # { let h = Holder { r: &x }; let hr = &h; keep = hr.r }  use(keep)
        f = FB()
        x = f.var("x", T.I32, 2, i32(5))
        keep = f.user("keep", REF_I32, 3, True)
        f.emit(cir.StorageLive(keep, sp(3)))
        tx = f.temp(REF_I32)
        f.assign(tx, cir.Ref(P(x), False), 3)
        f.assign(keep, cir.Use(cir.Copy(P(tx))), 3)
        tx2 = f.temp(REF_I32)
        f.assign(tx2, cir.Ref(P(x), False), 4)
        h = f.var("h", HOLDER, 4, cir.MakeStruct(HOLDER, (cir.Copy(P(tx2)),)))
        hr = f.var("hr", T.RefType(HOLDER, False), 5, cir.Ref(P(h), False))
        f.assign(keep, cir.Use(cir.Copy(P(hr).deref().field(0))), 6)
        f.dead(hr, 7)
        f.dead(h, 7)  # fine: `keep` points to `x`, not into `h`
        f.call(None, USE_REF, [cir.Copy(P(keep))], 8)
        f.assign(x, i32(6), 9)  # `keep` is no longer used
        f.dead(keep, 10)
        f.dead(x, 10)
        f.ret(10)
        self.assertEqual(codes(f), [])

    def test_copied_reference_keeps_its_referent_borrowed(self):
        f = FB()
        x = f.var("x", T.I32, 2, i32(5))
        tx = f.temp(REF_I32)
        f.assign(tx, cir.Ref(P(x), False), 3)
        h = f.var("h", HOLDER, 3, cir.MakeStruct(HOLDER, (cir.Copy(P(tx)),)))
        hr = f.var("hr", T.RefType(HOLDER, False), 4, cir.Ref(P(h), False))
        keep = f.var("keep", REF_I32, 5, cir.Use(cir.Copy(P(hr).deref().field(0))))
        f.assign(x, i32(6), 6)  # <- B002
        f.call(None, USE_REF, [cir.Copy(P(keep))], 7)
        for l in (keep, hr, h, x):
            f.dead(l, 8)
        f.ret(8)
        self.assertEqual(codes(f), [("B002", 6)])


class TypeWalks(unittest.TestCase):
    def test_dags_take_linear_time(self):
        # S{k} = struct { a: &S{k-1}, b: &S{k-1} } (and by value): 2^60 paths.
        refs = struct("R0", False, [("v", T.I32)])
        inline = struct("I0", False, [("v", T.U16)])
        k = 1
        while k <= 60:
            refs = struct("R" + str(k), False, [("a", T.RefType(refs, False)), ("b", T.RefType(refs, False))])
            inline = struct("I" + str(k), False, [("a", inline), ("b", inline)])
            k += 1
        out: list[T.Type] = []
        borrow.ref_pointees(T.RefType(refs, False), out, set())
        self.assertEqual(len(out), 121)  # each struct's two fields, once
        self.assertFalse(borrow.has_component(inline, T.U8, set()))
        self.assertTrue(borrow.has_component(inline, T.U16, set()))
        self.assertFalse(borrow.reaches_mut_ref(refs))
        self.assertFalse(borrow.reaches_raw_ptr(refs))
        self.assertTrue(borrow.can_point_into(T.RefType(refs, False), T.I32))


class ViewReturnRule(unittest.TestCase):
    def test_every_return_counts(self):
        # fn early(a: &i32, b: &i32) Pair { if c { return Pair {a, a} } Pair {b, b} }
        f = FB(PAIR)
        a = f.param("a", REF_I32)
        b = f.param("b", REF_I32)
        c = f.temp(T.BOOL)
        f.call(c, COND, [], 2)
        then = f.block()
        else_ = f.block()
        f.branch(c, then, else_, 2)
        f.at(then)
        v1 = f.temp(PAIR)
        f.assign(v1, cir.MakeStruct(PAIR, (cir.Copy(P(a)), cir.Copy(P(a)))), 3)
        f.ret(3, cir.Move(P(v1)))
        f.at(else_)
        v2 = f.temp(PAIR)
        f.assign(v2, cir.MakeStruct(PAIR, (cir.Copy(P(b)), cir.Copy(P(b)))), 4)
        f.ret(5, cir.Move(P(v2)))
        diags = run(f)
        self.assertEqual(diags.codes(), [("B004", 5)])
        d = diags.items[0]
        self.assertIn("`b`", d.label)
        self.assertEqual(len(d.secondary), 1)
        self.assertEqual(d.secondary[0].span.line, 3)
        self.assertIn("`a`", d.secondary[0].message)


if __name__ == "__main__":
    unittest.main()


class AllocatorObjectOverlap(unittest.TestCase):
    """D-419: the erased pointee of a sealed view (an allocator object) is
    never taken to enclose memory it holds a part of: a `[]u8` cannot become
    an `Allocator`, though an allocator struct holds a `u8`."""

    def iface(self, sealed: bool) -> T.InterfaceType:
        page = struct("Page", False, [("depth", T.U8)])
        it = T.InterfaceType("Raw")
        it.view_layout = T.ViewLayout()
        it.view_layout.accepts_refs = not sealed
        it.view_types.append(page)
        return it

    def test_sealed_erased_pointee_encloses_nothing(self):
        sealed = T.ErasedType(self.iface(True))
        self.assertFalse(borrow.encloses(sealed, T.U8))
        self.assertFalse(borrow.types_overlap([sealed], [T.U8]))
        # A reference to the object still points into memory that holds it.
        holder = struct("Holder", False, [("p", sealed.iface.view_types[0])])
        self.assertTrue(borrow.types_overlap([sealed], [holder]))

    def test_open_erased_pointee_still_encloses(self):
        opened = T.ErasedType(self.iface(False))
        self.assertTrue(borrow.encloses(opened, T.U8))
        self.assertTrue(borrow.types_overlap([opened], [T.U8]))
