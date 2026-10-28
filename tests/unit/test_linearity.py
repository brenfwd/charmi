"""Unit tests for charmi0/linearity.py (spec 4.1-4.3), on hand-built CIR."""

from __future__ import annotations

import unittest

from charmi0 import cir
from charmi0 import linearity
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
PAIR = struct("Pair", False, [("a", TICKET), ("b", TICKET), ("n", T.U32)])  # linear via fields
CONN = struct("Conn", True, [("s", TICKET), ("id", T.U32)])  # declared linear + linear field
POINT = struct("Point", False, [("x", T.I32), ("y", T.I32)])  # free

MAKE = cir.ExternFn("make", [], TICKET)
CONSUME = cir.ExternFn("consume", [TICKET], T.VOID)
CONSUME2 = cir.ExternFn("consume2", [TICKET, TICKET], T.VOID)
CONSUME_PAIR = cir.ExternFn("consume_pair", [PAIR], T.VOID)
COND = cir.ExternFn("cond", [], T.BOOL)
EXIT = cir.ExternFn("exit", [T.I32], T.NEVER)
MUTREF_I32 = T.RefType(T.I32, True)
TAKE_MUT = cir.ExternFn("take_mut", [MUTREF_I32], T.VOID)


class FB:
    """Thin convenience layer over cir.FunctionBuilder."""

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

    def live(self, l: int, line: int) -> None:
        self.emit(cir.StorageLive(l, sp(line)))

    def dead(self, l: int, line: int) -> None:
        self.emit(cir.StorageDead(l, sp(line)))

    def make(self, place: cir.Place | int, line: int) -> None:
        if isinstance(place, int):
            place = cir.Place(place)
        self.emit(cir.Call(place, MAKE, [], sp(line)))

    def consume(self, place: cir.Place | int, line: int) -> None:
        if isinstance(place, int):
            place = cir.Place(place)
        self.emit(cir.Call(None, CONSUME, [cir.Move(place)], sp(line)))

    def assign(self, dest: cir.Place | int, rv: cir.Rvalue, line: int) -> None:
        if isinstance(dest, int):
            dest = cir.Place(dest)
        self.emit(cir.Assign(dest, rv, sp(line)))

    def goto(self, blk: cir.BasicBlock, line: int = 0) -> None:
        self.b.terminate(cir.Goto(blk, sp(line) if line else None))

    def branch(self, cond: int, then: cir.BasicBlock, else_: cir.BasicBlock, line: int) -> None:
        self.b.terminate(cir.Branch(cir.Copy(cir.Place(cond)), then, else_, sp(line)))

    def ret(self, line: int, value: cir.Operand | None = None) -> None:
        self.b.terminate(cir.Return(value, sp(line)))


def run(fb: FB) -> Diagnostics:
    diags = Diagnostics()
    linearity.check_program(cir.Program([fb.fn], [], []), diags)
    return diags


def codes(fb: FB) -> list[tuple[str, int]]:
    return sorted(run(fb).codes())


def P(l: int, *fields: int) -> cir.Place:
    p = cir.Place(l)
    for f in fields:
        p = p.field(f)
    return p


class AcceptedPrograms(unittest.TestCase):
    def test_spec_ok(self):
        # let t = Ticket.new(7); t.redeem()
        f = FB(T.U32)
        t = f.user("t", TICKET, 2)
        r = f.temp(T.U32)
        f.live(t, 2)
        f.make(t, 2)
        f.emit(cir.Call(cir.Place(r), cir.ExternFn("redeem", [TICKET], T.U32), [cir.Move(P(t))], sp(3)))
        f.dead(t, 4)
        f.ret(4, cir.Copy(P(r)))
        self.assertEqual(codes(f), [])

    def test_consume_in_both_branches(self):
        f = FB()
        c = f.param("c", T.BOOL)
        t = f.user("t", TICKET, 2)
        f.live(t, 2)
        f.make(t, 2)
        then, els, join = f.block(), f.block(), f.block(merge=3)
        f.branch(c, then, els, 3)
        f.at(then)
        f.consume(t, 3)
        f.goto(join)
        f.at(els)
        f.consume(t, 4)
        f.goto(join)
        f.at(join)
        f.dead(t, 5)
        f.dead(c, 5)
        f.ret(5)
        self.assertEqual(codes(f), [])

    def _loop(self, f: FB, header_line: int):
        """header (loop_span) -> branch cond -> body / exit."""
        c = f.temp(T.BOOL)
        header, body, exit_ = f.block(loop=header_line), f.block(), f.block()
        f.goto(header)
        f.at(header)
        f.emit(cir.Call(cir.Place(c), COND, [], sp(header_line)))
        f.branch(c, body, exit_, header_line)
        return header, body, exit_

    def test_consume_after_loop(self):
        f = FB()
        t = f.user("t", TICKET, 2)
        f.live(t, 2)
        f.make(t, 2)
        header, body, exit_ = self._loop(f, 3)
        f.at(body)
        f.goto(header)
        f.at(exit_)
        f.consume(t, 5)
        f.dead(t, 6)
        f.ret(6)
        self.assertEqual(codes(f), [])

    def test_reinit_in_loop(self):
        # var t = new(); while c { consume(t); t = new() }; consume(t)
        f = FB()
        t = f.user("t", TICKET, 2, mutable=True)
        f.live(t, 2)
        f.make(t, 2)
        header, body, exit_ = self._loop(f, 3)
        f.at(body)
        f.consume(t, 4)
        f.make(t, 5)
        f.goto(header)
        f.at(exit_)
        f.consume(t, 7)
        f.dead(t, 8)
        f.ret(8)
        self.assertEqual(codes(f), [])

    def test_break_consume(self):
        # loop { if c { consume(t); break } }  -- exit reached only via break
        f = FB()
        t = f.user("t", TICKET, 2)
        c = f.temp(T.BOOL)
        f.live(t, 2)
        f.make(t, 2)
        header, then, els, exit_ = f.block(loop=3), f.block(), f.block(), f.block(merge=3)
        f.goto(header)
        f.at(header)
        f.emit(cir.Call(cir.Place(c), COND, [], sp(4)))
        f.branch(c, then, els, 4)
        f.at(then)
        f.consume(t, 4)
        f.goto(exit_)
        f.at(els)
        f.goto(header)
        f.at(exit_)
        f.dead(t, 6)
        f.ret(6)
        self.assertEqual(codes(f), [])

    def test_local_declared_in_loop_body(self):
        # while c { let t = new(); consume(t) }
        f = FB()
        t = f.user("t", TICKET, 4)
        header, body, exit_ = self._loop(f, 3)
        f.at(body)
        f.live(t, 4)
        f.make(t, 4)
        f.consume(t, 5)
        f.dead(t, 6)
        f.goto(header)
        f.at(exit_)
        f.ret(7)
        self.assertEqual(codes(f), [])

    def test_temps_in_loop(self):
        # temporaries without StorageLive/Dead, assigned and moved each iteration
        f = FB()
        tmp = f.temp(TICKET)
        header, body, exit_ = self._loop(f, 3)
        f.at(body)
        f.make(tmp, 4)
        f.consume(tmp, 4)
        f.goto(header)
        f.at(exit_)
        f.ret(7)
        self.assertEqual(codes(f), [])

    def test_moved_and_uninit_join_silently(self):
        # D-018: one predecessor has t Moved, the other Uninit.
        f = FB()
        c = f.param("c", T.BOOL)
        t = f.user("t", TICKET, 2)
        f.live(t, 2)
        then, els, join = f.block(), f.block(), f.block(merge=3)
        f.branch(c, then, els, 3)
        f.at(then)
        f.make(t, 3)
        f.consume(t, 3)
        f.goto(join)
        f.at(els)
        f.goto(join)
        f.at(join)
        f.dead(t, 5)
        f.dead(c, 5)
        f.ret(5)
        self.assertEqual(codes(f), [])

    def test_unreachable_predecessor_ignored(self):
        f = FB()
        t = f.user("t", TICKET, 2)
        f.live(t, 2)
        f.make(t, 2)
        f.consume(t, 3)
        join = f.block(merge=4)
        f.goto(join)
        orphan = f.block()  # no predecessors: never reached
        f.at(orphan)
        f.goto(join)
        f.at(join)
        f.dead(t, 5)
        f.ret(5)
        self.assertEqual(codes(f), [])

    def test_return_consumes(self):
        # fn f() Ticket { let t = new(); return t }
        f = FB(TICKET)
        t = f.user("t", TICKET, 2)
        tmp = f.temp(TICKET)
        f.live(t, 2)
        f.make(t, 2)
        f.assign(tmp, cir.Use(cir.Move(P(t))), 3)
        f.dead(t, 3)
        f.ret(3, cir.Move(P(tmp)))
        self.assertEqual(codes(f), [])

    def test_never_call_ends_path(self):
        # A path ending in a call to a never-returning function has no obligations.
        f = FB()
        t = f.user("t", TICKET, 2)
        f.live(t, 2)
        f.make(t, 2)
        f.emit(cir.Call(None, EXIT, [cir.Const(1, T.I32)], sp(3)))
        f.b.terminate(cir.Unreachable(sp(3)))
        self.assertEqual(codes(f), [])

    def test_destructure_all_bound(self):
        # let Ticket { id } = t
        f = FB()
        t = f.param("t", TICKET)
        i = f.user("id", T.U32, 2)
        f.live(i, 2)
        f.assign(i, cir.Use(cir.Copy(P(t, 0))), 2)
        f.emit(cir.Destructure(P(t), sp(2)))
        f.dead(i, 3)
        f.dead(t, 3)
        f.ret(3)
        self.assertEqual(codes(f), [])

    def test_partial_moves_then_destructure(self):
        # let Pair { a, b, n: _ } = p ; consume(a); consume(b)
        f = FB()
        p = f.param("p", PAIR)
        a = f.user("a", TICKET, 2)
        b = f.user("b", TICKET, 2)
        f.live(a, 2)
        f.assign(a, cir.Use(cir.Move(P(p, 0))), 2)
        f.live(b, 2)
        f.assign(b, cir.Use(cir.Move(P(p, 1))), 2)
        f.emit(cir.Destructure(P(p), sp(2)))
        f.consume(a, 3)
        f.consume(b, 4)
        f.dead(b, 5)
        f.dead(a, 5)
        f.dead(p, 5)
        f.ret(5)
        self.assertEqual(codes(f), [])

    def test_non_declared_struct_all_linear_fields_moved(self):
        # moving every linear field out of a non-declared struct consumes it
        f = FB()
        p = f.param("p", PAIR)
        f.consume(P(p, 0), 2)
        f.consume(P(p, 1), 3)
        n = f.temp(T.U32)
        f.assign(n, cir.Use(cir.Copy(P(p, 2))), 4)  # free field still readable
        f.dead(p, 5)
        f.ret(5)
        self.assertEqual(codes(f), [])

    def test_field_reassigned_after_partial_move(self):
        f = FB()
        p = f.user("p", PAIR, 2, mutable=True)
        f.live(p, 2)
        f.emit(cir.Call(cir.Place(p), cir.ExternFn("mkpair", [], PAIR), [], sp(2)))
        f.consume(P(p, 0), 3)
        f.make(P(p, 0), 4)
        f.emit(cir.Call(None, CONSUME_PAIR, [cir.Move(P(p))], sp(5)))
        f.dead(p, 6)
        f.ret(6)
        self.assertEqual(codes(f), [])

    def test_free_locals_untracked(self):
        f = FB()
        x = f.user("x", POINT, 2, mutable=True)
        f.live(x, 2)
        f.assign(x, cir.MakeStruct(POINT, (cir.Const(1, T.I32), cir.Const(2, T.I32))), 2)
        f.assign(x, cir.MakeStruct(POINT, (cir.Const(3, T.I32), cir.Const(4, T.I32))), 3)
        f.emit(cir.Discard(cir.Copy(P(x)), sp(4)))
        f.dead(x, 5)
        f.ret(5)
        self.assertEqual(codes(f), [])

    def test_affine_reborrow_reuse_ok(self):
        # D-006: `take_mut(r); take_mut(r)` lowers to two reborrows: no L002
        f = FB()
        r = f.param("r", MUTREF_I32)
        for line in (2, 3):
            tmp = f.temp(MUTREF_I32)
            f.assign(tmp, cir.Ref(P(r).deref(), True), line)
            f.emit(cir.Call(None, TAKE_MUT, [cir.Move(P(tmp))], sp(line)))
        f.dead(r, 4)
        f.ret(4)
        self.assertEqual(codes(f), [])

    def test_affine_not_consumed_is_fine(self):
        # &mut has no consumption obligation (no L001/L003)
        f = FB()
        c = f.param("c", T.BOOL)
        r = f.param("r", MUTREF_I32)
        then, els, join = f.block(), f.block(), f.block(merge=3)
        f.branch(c, then, els, 3)
        f.at(then)
        f.emit(cir.Call(None, TAKE_MUT, [cir.Move(P(r))], sp(3)))
        f.goto(join)
        f.at(els)
        f.goto(join)
        f.at(join)
        f.dead(r, 5)
        f.dead(c, 5)
        f.ret(5)
        self.assertEqual(codes(f), [])

    def test_nested_loops_converge(self):
        f = FB()
        t = f.user("t", TICKET, 2, mutable=True)
        f.live(t, 2)
        f.make(t, 2)
        c1, c2 = f.temp(T.BOOL), f.temp(T.BOOL)
        h1, b1, x1 = f.block(loop=3), f.block(), f.block()
        h2, b2, x2 = f.block(loop=4), f.block(), f.block()
        f.goto(h1)
        f.at(h1)
        f.emit(cir.Call(cir.Place(c1), COND, [], sp(3)))
        f.branch(c1, b1, x1, 3)
        f.at(b1)
        f.goto(h2)
        f.at(h2)
        f.emit(cir.Call(cir.Place(c2), COND, [], sp(4)))
        f.branch(c2, b2, x2, 4)
        f.at(b2)
        f.consume(t, 5)
        f.make(t, 6)
        f.goto(h2)
        f.at(x2)
        f.goto(h1)
        f.at(x1)
        f.consume(t, 8)
        f.dead(t, 9)
        f.ret(9)
        self.assertEqual(codes(f), [])


class L001(unittest.TestCase):
    def test_early_return(self):
        # spec 9.2 `leaks`
        f = FB(T.U32)
        flag = f.param("flag", T.BOOL)
        t = f.user("t", TICKET, 2)
        f.live(t, 2)
        f.make(t, 2)
        then, els = f.block(), f.block()
        f.branch(flag, then, els, 3)
        f.at(then)
        tmp = f.temp(T.U32)
        f.assign(tmp, cir.Use(cir.Const(0, T.U32)), 3)
        f.dead(t, 3)
        f.dead(flag, 3)
        f.ret(3, cir.Copy(P(tmp)))
        f.at(els)
        r = f.temp(T.U32)
        f.emit(cir.Call(cir.Place(r), cir.ExternFn("redeem", [TICKET], T.U32), [cir.Move(P(t))], sp(4)))
        f.dead(t, 5)
        f.dead(flag, 5)
        f.ret(5, cir.Copy(P(r)))
        diags = run(f)
        self.assertEqual(diags.codes(), [("L001", 3)])
        d = diags.items[0]
        self.assertEqual(d.message, "linear value `t` is not consumed on this path")
        self.assertEqual(len(d.secondary), 1)
        self.assertEqual(d.secondary[0].message, "`t` created here")
        self.assertEqual(d.secondary[0].span.line, 2)

    def test_missing_else(self):
        # let t = new(); if c { consume(t); return }  -- falls through to `}`
        f = FB()
        c = f.param("c", T.BOOL)
        t = f.user("t", TICKET, 2)
        f.live(t, 2)
        f.make(t, 2)
        then, join = f.block(), f.block(merge=3)
        f.branch(c, then, join, 3)
        f.at(then)
        f.consume(t, 3)
        f.dead(t, 3)
        f.dead(c, 3)
        f.ret(3)
        f.at(join)
        f.dead(t, 5)
        f.dead(c, 5)
        f.ret(5)
        self.assertEqual(codes(f), [("L001", 5)])

    def test_end_of_inner_scope(self):
        f = FB()
        t = f.user("t", TICKET, 3)
        f.live(t, 3)
        f.make(t, 3)
        f.dead(t, 4)  # closing `}` of the inner block
        f.ret(5)
        self.assertEqual(codes(f), [("L001", 4)])

    def test_unconsumed_param(self):
        f = FB()
        t = f.param("t", TICKET, 1)
        f.dead(t, 2)
        f.ret(2)
        diags = run(f)
        self.assertEqual(diags.codes(), [("L001", 2)])
        self.assertIn("`t`", diags.items[0].message)

    def test_partially_consumed_struct(self):
        f = FB()
        p = f.param("p", PAIR)
        f.consume(P(p, 0), 2)
        f.dead(p, 3)
        f.ret(3)
        diags = run(f)
        self.assertEqual(diags.codes(), [("L001", 3)])
        self.assertIn("`p`", diags.items[0].message)
        self.assertIn("`p.b`", diags.items[0].notes[0])

    def test_declared_linear_struct_needs_destructure(self):
        # moving the only linear field out of a declared-linear struct does not consume it
        f = FB()
        c = f.param("c", CONN)
        f.consume(P(c, 0), 2)
        f.dead(c, 3)
        f.ret(3)
        self.assertEqual(codes(f), [("L001", 3)])

    def test_declared_linear_struct_destructured_ok(self):
        f = FB()
        c = f.param("c", CONN)
        f.consume(P(c, 0), 2)
        f.emit(cir.Destructure(P(c), sp(2)))
        f.dead(c, 3)
        f.ret(3)
        self.assertEqual(codes(f), [])

    def test_leaked_temporary_at_return(self):
        f = FB()
        tmp = f.temp(TICKET)
        f.make(tmp, 2)
        f.ret(3)
        diags = run(f)
        self.assertEqual(diags.codes(), [("L001", 3)])
        self.assertIn("temporary", diags.items[0].message)

    def test_local_without_storage_dead_at_return(self):
        # defensive: a linear user local still live at `return` is reported
        f = FB()
        t = f.user("t", TICKET, 2)
        f.live(t, 2)
        f.make(t, 2)
        f.ret(3)
        self.assertEqual(codes(f), [("L001", 3)])

    def test_break_leaks_loop_local(self):
        # loop { let t = new(); if c { break } consume(t) } : break exits t's scope
        f = FB()
        t = f.user("t", TICKET, 4)
        c = f.temp(T.BOOL)
        header, then, els, exit_ = f.block(loop=3), f.block(), f.block(), f.block(merge=3)
        f.goto(header)
        f.at(header)
        f.live(t, 4)
        f.make(t, 4)
        f.emit(cir.Call(cir.Place(c), COND, [], sp(5)))
        f.branch(c, then, els, 5)
        f.at(then)
        f.dead(t, 5)  # `break` exits the body scope
        f.goto(exit_)
        f.at(els)
        f.consume(t, 6)
        f.dead(t, 7)
        f.goto(header)
        f.at(exit_)
        f.ret(8)
        self.assertEqual(codes(f), [("L001", 5)])


class L002(unittest.TestCase):
    def test_spec_twice(self):
        f = FB(T.U32)
        t = f.user("t", TICKET, 2)
        a = f.user("a", T.U32, 3)
        f.live(t, 2)
        f.make(t, 2)
        redeem = cir.ExternFn("redeem", [TICKET], T.U32)
        f.live(a, 3)
        f.emit(cir.Call(cir.Place(a), redeem, [cir.Move(P(t))], sp(3)))
        r = f.temp(T.U32)
        f.emit(cir.Call(cir.Place(r), redeem, [cir.Move(P(t))], sp(4)))
        f.dead(a, 5)
        f.dead(t, 5)
        f.ret(5, cir.Copy(P(r)))
        diags = run(f)
        self.assertEqual(diags.codes(), [("L002", 4)])
        self.assertEqual(diags.items[0].message, "linear value `t` is used after being consumed")
        self.assertEqual(diags.items[0].secondary[0].message, "`t` created here")

    def test_use_after_move_into_function(self):
        f = FB()
        t = f.param("t", TICKET)
        f.consume(t, 2)
        f.consume(t, 3)
        f.dead(t, 4)
        f.ret(4)
        self.assertEqual(codes(f), [("L002", 3)])

    def test_twice_in_one_instruction_reported_once(self):
        f = FB()
        t = f.param("t", TICKET)
        f.emit(cir.Call(None, CONSUME2, [cir.Move(P(t)), cir.Move(P(t))], sp(2)))
        f.consume(t, 3)
        f.dead(t, 4)
        f.ret(4)
        self.assertEqual(codes(f), [("L002", 2), ("L002", 3)])

    def test_copy_free_field_after_move(self):
        f = FB()
        t = f.param("t", TICKET)
        n = f.temp(T.U32)
        f.consume(t, 2)
        f.assign(n, cir.Use(cir.Copy(P(t, 0))), 3)
        f.dead(t, 4)
        f.ret(4)
        self.assertEqual(codes(f), [("L002", 3)])

    def test_borrow_after_move(self):
        f = FB()
        t = f.param("t", TICKET)
        r = f.temp(T.RefType(TICKET, False))
        f.consume(t, 2)
        f.assign(r, cir.Ref(P(t), False), 3)
        f.dead(t, 4)
        f.ret(4)
        self.assertEqual(codes(f), [("L002", 3)])

    def test_whole_use_of_partially_moved(self):
        f = FB()
        p = f.param("p", PAIR)
        f.consume(P(p, 0), 2)
        f.emit(cir.Call(None, CONSUME_PAIR, [cir.Move(P(p))], sp(3)))
        f.dead(p, 4)
        f.ret(4)
        self.assertEqual(codes(f), [("L002", 3)])

    def test_destructure_after_move(self):
        f = FB()
        t = f.param("t", TICKET)
        f.consume(t, 2)
        f.emit(cir.Destructure(P(t), sp(3)))
        f.dead(t, 4)
        f.ret(4)
        self.assertEqual(codes(f), [("L002", 3)])

    def test_use_after_move_in_one_branch(self):
        # if c { consume(t) } else { consume(t) }; consume(t)
        f = FB()
        c = f.param("c", T.BOOL)
        t = f.param("t", TICKET)
        then, els, join = f.block(), f.block(), f.block(merge=2)
        f.branch(c, then, els, 2)
        f.at(then)
        f.consume(t, 2)
        f.goto(join)
        f.at(els)
        f.consume(t, 3)
        f.goto(join)
        f.at(join)
        f.consume(t, 4)
        f.dead(t, 5)
        f.dead(c, 5)
        f.ret(5)
        self.assertEqual(codes(f), [("L002", 4)])

    def test_affine_use_after_move(self):
        # D-006: let r2 = r; take_mut(r) -> L002; no L001 for affine values
        f = FB()
        r = f.param("r", MUTREF_I32)
        r2 = f.user("r2", MUTREF_I32, 2)
        f.live(r2, 2)
        f.assign(r2, cir.Use(cir.Move(P(r))), 2)
        tmp = f.temp(MUTREF_I32)
        f.assign(tmp, cir.Ref(P(r).deref(), True), 3)  # reborrow reads r
        f.emit(cir.Call(None, TAKE_MUT, [cir.Move(P(tmp))], sp(3)))
        f.dead(r2, 4)
        f.dead(r, 4)
        f.ret(4)
        diags = run(f)
        self.assertEqual(diags.codes(), [("L002", 3)])
        self.assertIn("`r`", diags.items[0].message)
        self.assertNotIn("linear", diags.items[0].message)

    def test_affine_maybe_moved_after_join(self):
        f = FB()
        c = f.param("c", T.BOOL)
        r = f.param("r", MUTREF_I32)
        then, els, join = f.block(), f.block(), f.block(merge=2)
        f.branch(c, then, els, 2)
        f.at(then)
        f.emit(cir.Call(None, TAKE_MUT, [cir.Move(P(r))], sp(2)))
        f.goto(join)
        f.at(els)
        f.goto(join)
        f.at(join)
        f.emit(cir.Call(None, TAKE_MUT, [cir.Move(P(r))], sp(4)))
        f.dead(r, 5)
        f.dead(c, 5)
        f.ret(5)
        self.assertEqual(codes(f), [("L002", 4)])

    def test_affine_moved_in_loop(self):
        f = FB()
        r = f.param("r", MUTREF_I32)
        c = f.temp(T.BOOL)
        header, body, exit_ = f.block(loop=3), f.block(), f.block()
        f.goto(header)
        f.at(header)
        f.emit(cir.Call(cir.Place(c), COND, [], sp(3)))
        f.branch(c, body, exit_, 3)
        f.at(body)
        f.emit(cir.Call(None, TAKE_MUT, [cir.Move(P(r))], sp(4)))
        f.goto(header)
        f.at(exit_)
        f.dead(r, 6)
        f.ret(6)
        self.assertEqual(codes(f), [("L002", 4)])

    def test_assign_into_consumed_struct(self):
        f = FB()
        t = f.user("t", TICKET, 2, mutable=True)
        f.live(t, 2)
        f.make(t, 2)
        f.consume(t, 3)
        f.assign(P(t, 0), cir.Use(cir.Const(5, T.U32)), 4)
        f.dead(t, 5)
        f.ret(5)
        self.assertEqual(codes(f), [("L002", 4)])


class L003(unittest.TestCase):
    def _if_consume_then_only(self, after_join_consume: bool) -> FB:
        f = FB()
        c = f.param("c", T.BOOL)
        t = f.user("t", TICKET, 2)
        f.live(t, 2)
        f.make(t, 2)
        then, els, join = f.block(), f.block(), f.block(merge=3)
        f.branch(c, then, els, 3)
        f.at(then)
        f.consume(t, 4)
        f.goto(join)
        f.at(els)
        f.goto(join)
        f.at(join)
        if after_join_consume:
            f.consume(t, 6)
        f.dead(t, 7)
        f.dead(c, 7)
        f.ret(7)
        return f

    def test_consumed_in_one_arm(self):
        diags = run(self._if_consume_then_only(False))
        self.assertEqual(diags.codes(), [("L003", 3)])
        self.assertIn("`t`", diags.items[0].message)
        self.assertEqual(diags.items[0].secondary[0].message, "`t` created here")

    def test_conflict_suppresses_followups(self):
        self.assertEqual(codes(self._if_consume_then_only(True)), [("L003", 3)])

    def test_short_circuit_and(self):
        # if c and take(t) { } : rhs consumes t only when c is true
        f = FB()
        c = f.param("c", T.BOOL)
        t = f.user("t", TICKET, 2)
        v = f.temp(T.BOOL)
        f.live(t, 2)
        f.make(t, 2)
        rhs, short, join = f.block(), f.block(), f.block(merge=3)
        f.branch(c, rhs, short, 3)
        f.at(rhs)
        f.emit(cir.Call(cir.Place(v), cir.ExternFn("take", [TICKET], T.BOOL), [cir.Move(P(t))], sp(3)))
        f.goto(join)
        f.at(short)
        f.assign(v, cir.Use(cir.Const(0, T.BOOL)), 3)
        f.goto(join)
        f.at(join)
        f.dead(t, 4)
        f.dead(c, 4)
        f.ret(4)
        self.assertEqual(codes(f), [("L003", 3)])

    def test_breaks_disagree_at_loop_exit(self):
        # while c { if d { consume(t); break } } : exit joins header (live) and break (moved)
        f = FB()
        t = f.param("t", TICKET)
        c, d = f.temp(T.BOOL), f.temp(T.BOOL)
        header, body, then, els, exit_ = f.block(loop=3), f.block(), f.block(), f.block(), f.block(merge=3)
        f.goto(header)
        f.at(header)
        f.emit(cir.Call(cir.Place(c), COND, [], sp(3)))
        f.branch(c, body, exit_, 3)
        f.at(body)
        f.emit(cir.Call(cir.Place(d), COND, [], sp(4)))
        f.branch(d, then, els, 4)
        f.at(then)
        f.consume(t, 4)
        f.goto(exit_)
        f.at(els)
        f.goto(header)
        f.at(exit_)
        f.dead(t, 6)
        f.ret(6)
        self.assertEqual(codes(f), [("L003", 3)])

    def test_partial_disagreement(self):
        f = FB()
        c = f.param("c", T.BOOL)
        p = f.param("p", PAIR)
        then, els, join = f.block(), f.block(), f.block(merge=2)
        f.branch(c, then, els, 2)
        f.at(then)
        f.consume(P(p, 0), 2)
        f.goto(join)
        f.at(els)
        f.emit(cir.Call(None, CONSUME_PAIR, [cir.Move(P(p))], sp(3)))
        f.goto(join)
        f.at(join)
        f.dead(p, 4)
        f.dead(c, 4)
        f.ret(4)
        self.assertEqual(codes(f), [("L003", 2)])

    def test_join_without_merge_span_still_reported(self):
        f = FB()
        c = f.param("c", T.BOOL)
        t = f.param("t", TICKET)
        then, els, join = f.block(), f.block(), f.block()
        f.branch(c, then, els, 2)
        f.at(then)
        f.consume(t, 3)
        f.goto(join)
        f.at(els)
        f.goto(join)
        f.at(join)
        f.dead(t, 5)
        f.dead(c, 5)
        f.ret(5)
        self.assertEqual([c for c, _ in codes(f)], ["L003"])


class L004(unittest.TestCase):
    def test_while_consumes_outer(self):
        f = FB()
        t = f.user("t", TICKET, 2)
        c = f.temp(T.BOOL)
        f.live(t, 2)
        f.make(t, 2)
        header, body, exit_ = f.block(loop=3), f.block(), f.block()
        f.goto(header)
        f.at(header)
        f.emit(cir.Call(cir.Place(c), COND, [], sp(3)))
        f.branch(c, body, exit_, 3)
        f.at(body)
        f.consume(t, 4)
        f.goto(header)
        f.at(exit_)
        f.dead(t, 6)
        f.ret(6)
        diags = run(f)
        self.assertEqual(diags.codes(), [("L004", 3)])
        self.assertIn("`t`", diags.items[0].message)
        self.assertIn("outside the loop", diags.items[0].message)

    def test_infinite_loop_consumes(self):
        f = FB()
        t = f.param("t", TICKET)
        header = f.block(loop=3)
        f.goto(header)
        f.at(header)
        f.consume(t, 4)
        f.goto(header)
        self.assertEqual(codes(f), [("L004", 3)])

    def test_one_arm_inside_loop_reports_only_l003(self):
        f = FB()
        t = f.param("t", TICKET)
        c, d = f.temp(T.BOOL), f.temp(T.BOOL)
        header, body, then, els, join, exit_ = (f.block(loop=3), f.block(), f.block(), f.block(),
                                                f.block(merge=4), f.block())
        f.goto(header)
        f.at(header)
        f.emit(cir.Call(cir.Place(c), COND, [], sp(3)))
        f.branch(c, body, exit_, 3)
        f.at(body)
        f.emit(cir.Call(cir.Place(d), COND, [], sp(4)))
        f.branch(d, then, els, 4)
        f.at(then)
        f.consume(t, 4)
        f.goto(join)
        f.at(els)
        f.goto(join)
        f.at(join)
        f.goto(header)
        f.at(exit_)
        f.dead(t, 6)
        f.ret(6)
        self.assertEqual(codes(f), [("L003", 4)])


class L005(unittest.TestCase):
    def test_overwrite_live(self):
        f = FB()
        t = f.user("t", TICKET, 2, mutable=True)
        f.live(t, 2)
        f.make(t, 2)
        f.make(t, 3)
        f.consume(t, 4)
        f.dead(t, 5)
        f.ret(5)
        diags = run(f)
        self.assertEqual(diags.codes(), [("L005", 3)])
        self.assertIn("`t`", diags.items[0].message)

    def test_overwrite_in_loop(self):
        # var t = new(); loop { t = new(); ... }  -- live on entry
        f = FB()
        t = f.user("t", TICKET, 2, mutable=True)
        c = f.temp(T.BOOL)
        f.live(t, 2)
        f.make(t, 2)
        header, body, exit_ = f.block(loop=3), f.block(), f.block()
        f.goto(header)
        f.at(header)
        f.emit(cir.Call(cir.Place(c), COND, [], sp(3)))
        f.branch(c, body, exit_, 3)
        f.at(body)
        f.make(t, 4)
        f.goto(header)
        f.at(exit_)
        f.consume(t, 6)
        f.dead(t, 7)
        f.ret(7)
        self.assertEqual(codes(f), [("L005", 4)])

    def test_overwrite_live_linear_field(self):
        f = FB()
        p = f.user("p", PAIR, 2, mutable=True)
        f.live(p, 2)
        f.emit(cir.Call(cir.Place(p), cir.ExternFn("mkpair", [], PAIR), [], sp(2)))
        f.make(P(p, 1), 3)
        f.assign(P(p, 2), cir.Use(cir.Const(1, T.U32)), 4)  # free field: fine
        f.emit(cir.Call(None, CONSUME_PAIR, [cir.Move(P(p))], sp(5)))
        f.dead(p, 6)
        f.ret(6)
        self.assertEqual(codes(f), [("L005", 3)])

    def test_assign_after_move_is_reinit(self):
        f = FB()
        t = f.user("t", TICKET, 2, mutable=True)
        f.live(t, 2)
        f.make(t, 2)
        f.consume(t, 3)
        f.make(t, 4)
        f.consume(t, 5)
        f.dead(t, 6)
        f.ret(6)
        self.assertEqual(codes(f), [])

    def test_assign_through_reference(self):
        f = FB()
        r = f.param("r", T.RefType(TICKET, True))
        tmp = f.temp(TICKET)
        f.make(tmp, 2)
        f.assign(P(r).deref(), cir.Use(cir.Move(P(tmp))), 3)
        f.dead(r, 4)
        f.ret(4)
        self.assertEqual(codes(f), [("L005", 3)])

    def test_overwrite_affine_ok(self):
        f = FB()
        x = f.user("x", T.I32, 2, mutable=True)
        r = f.user("r", MUTREF_I32, 3, mutable=True)
        f.live(x, 2)
        f.assign(x, cir.Use(cir.Const(0, T.I32)), 2)
        f.live(r, 3)
        f.assign(r, cir.Ref(P(x), True), 3)
        f.assign(r, cir.Ref(P(x), True), 4)
        f.dead(r, 5)
        f.dead(x, 5)
        f.ret(5)
        self.assertEqual(codes(f), [])


class L006(unittest.TestCase):
    def test_expression_statement(self):
        f = FB()
        tmp = f.temp(TICKET)
        f.make(tmp, 2)
        f.emit(cir.Discard(cir.Move(P(tmp)), sp(2)))
        f.ret(3)
        diags = run(f)
        self.assertEqual(diags.codes(), [("L006", 2)])

    def test_discard_named_local(self):
        f = FB()
        t = f.param("t", TICKET)
        f.emit(cir.Discard(cir.Move(P(t)), sp(2)))
        f.dead(t, 3)
        f.ret(3)
        diags = run(f)
        self.assertEqual(diags.codes(), [("L006", 2)])
        self.assertIn("`t`", diags.items[0].message)

    def test_discard_free_value_ok(self):
        f = FB()
        n = f.temp(T.I32)
        f.assign(n, cir.Use(cir.Const(1, T.I32)), 2)
        f.emit(cir.Discard(cir.Copy(P(n)), sp(2)))
        f.emit(cir.Discard(cir.Const(None, T.VOID), sp(3)))
        f.ret(3)
        self.assertEqual(codes(f), [])

    def test_destructure_with_wild_linear_field(self):
        # let Pair { a, b: _, n: _ } = p
        f = FB()
        p = f.param("p", PAIR)
        a = f.user("a", TICKET, 2)
        f.live(a, 2)
        f.assign(a, cir.Use(cir.Move(P(p, 0))), 2)
        f.emit(cir.Destructure(P(p), sp(2)))
        f.consume(a, 3)
        f.dead(a, 4)
        f.dead(p, 4)
        f.ret(4)
        diags = run(f)
        self.assertEqual(diags.codes(), [("L006", 2)])
        self.assertIn("`p.b`", diags.items[0].message)


class Robustness(unittest.TestCase):
    def test_move_out_through_reference(self):
        f = FB()
        r = f.param("r", T.RefType(TICKET, False))
        f.emit(cir.Call(None, CONSUME, [cir.Move(P(r).deref())], sp(2)))
        f.dead(r, 3)
        f.ret(3)
        self.assertEqual(codes(f), [("L011", 2)])

    def test_copy_of_linear_is_contract_violation(self):
        f = FB()
        t = f.param("t", TICKET)
        f.emit(cir.Call(None, CONSUME, [cir.Copy(P(t))], sp(2)))
        f.ret(3)
        with self.assertRaises(ValueError):
            run(f)

    def test_misplaced_unreachable_is_contract_violation(self):
        f = FB()
        t = f.param("t", TICKET)
        f.b.terminate(cir.Unreachable(sp(2)))  # would hide the unconsumed `t`
        with self.assertRaises(ValueError):
            run(f)

    def test_missing_terminator_is_contract_violation(self):
        f = FB()
        f.param("t", TICKET)
        with self.assertRaises(ValueError):
            run(f)

    def test_each_function_checked(self):
        f1 = FB(name="a")
        t1 = f1.param("t", TICKET)
        f1.dead(t1, 2)
        f1.ret(2)
        f2 = FB(name="b")
        t2 = f2.param("t", TICKET)
        f2.dead(t2, 3)
        f2.ret(3)
        diags = Diagnostics()
        linearity.check_program(cir.Program([f1.fn, f2.fn], [], []), diags)
        self.assertEqual(sorted(diags.codes()), [("L001", 2), ("L001", 3)])


if __name__ == "__main__":
    unittest.main()
