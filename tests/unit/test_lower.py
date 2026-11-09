"""Unit tests for charmi0.lower (typed HIR -> CIR).

HIR is built by hand with the small constructors below (sema is written
separately); if the parser and sema are importable, a few source-level tests
run as well.  Every lowered function is checked by ``verify_function``, an
internal assertion pass for the guarantees of the ``cir.py`` protocol:

* every reachable block has a terminator;
* operands are ``Copy`` iff ``types.is_copyable`` of the place type;
* StorageLive only for user locals, StorageDead only for live user locals
  and params, no use of a user local/param outside its storage range, all
  storage dead at every ``Return``, and identical storage sets at joins;
* every temporary of linear type is consumed exactly once on each path
  (moved, discarded or destructured), never assigned while live, and dead
  at every ``Return``.
"""

from __future__ import annotations

import unittest

from charmi0 import cir, hir, lower
from charmi0 import types as T
from charmi0.diagnostics import Diagnostics, SourceFile, Span
from tests.procs import charmc_only, corpus_wide, each_result

# ---------------------------------------------------------------------------
# Fake source and spans: line N, column C.

FILE = SourceFile("test.charmi", "\n".join([" " * 80 for _ in range(400)]))


def sp(line: int, col: int = 1) -> Span:
    start = FILE.line_starts[line - 1] + col - 1
    return Span(FILE, start, start + 1)


STR_TY = T.RawPtrType(T.U8, False)
CMP_OPS = {"eq", "ne", "lt", "le", "gt", "ge"}

# ---------------------------------------------------------------------------
# HIR constructors


def lit(v: int, ty: T.Type = T.I32, line: int = 1) -> hir.HIntLit:
    return hir.HIntLit(ty, sp(line), v)


def blit(v: bool, line: int = 1) -> hir.HBoolLit:
    return hir.HBoolLit(T.BOOL, sp(line), v)


def strlit(v: bytes, line: int = 1) -> hir.HStrLit:
    return hir.HStrLit(STR_TY, sp(line), v)


def vlit(line: int = 1) -> hir.HVoidLit:
    return hir.HVoidLit(T.VOID, sp(line))


def ref(local: hir.HLocal, line: int = 1, col: int = 1) -> hir.HLocalRef:
    return hir.HLocalRef(local.ty, sp(line, col), local)


def fld(base: hir.HExpr, name: str, line: int = 1) -> hir.HField:
    st = base.ty
    assert isinstance(st, T.StructType)
    idx = st.field_index(name)
    assert idx is not None
    return hir.HField(st.fields[idx].ty, sp(line), base, idx, name)


def deref(base: hir.HExpr, line: int = 1) -> hir.HDeref:
    assert isinstance(base.ty, T.RefType) or isinstance(base.ty, T.RawPtrType)
    return hir.HDeref(base.ty.pointee, sp(line), base)


def addr(place: hir.HExpr, mut: bool = False, line: int = 1, col: int = 1) -> hir.HAddrOf:
    return hir.HAddrOf(T.RefType(place.ty, mut), sp(line, col), place, mut)


def call(f, args: list, line: int = 1) -> hir.HCall:
    return hir.HCall(f.ret, sp(line), f, list(args))


def binop(op: str, lhs: hir.HExpr, rhs: hir.HExpr, line: int = 1, op_col: int | None = 7) -> hir.HBinary:
    ty = T.BOOL if (op in CMP_OPS or op == "land" or op == "lor") else lhs.ty
    op_span = sp(line, op_col) if op_col is not None else None
    return hir.HBinary(ty, sp(line), op, lhs, rhs, op_span)


def unop(op: str, e: hir.HExpr, line: int = 1) -> hir.HUnary:
    return hir.HUnary(e.ty, sp(line), op, e)


def cast(e: hir.HExpr, ty: T.Type, line: int = 1) -> hir.HCast:
    return hir.HCast(ty, sp(line), e)


def coerce(e: hir.HExpr, ty: T.Type, kind: str, line: int = 1) -> hir.HCoerce:
    return hir.HCoerce(ty, sp(line), e, kind)


def mk(st: T.StructType, fields: list, line: int = 1) -> hir.HStructLit:
    return hir.HStructLit(st, sp(line), st, list(fields))


def blk(stmts: list, tail: hir.HExpr | None = None, end: int = 1, ty: T.Type | None = None,
        line: int = 1) -> hir.HBlock:
    if ty is None:
        ty = tail.ty if tail is not None else T.VOID
    return hir.HBlock(ty, sp(line), list(stmts), tail, sp(end, 1))


def let(local: hir.HLocal, init: hir.HExpr, line: int = 1) -> hir.HLet:
    return hir.HLet(sp(line), hir.HPatBind(sp(line, 5), local.ty, local), init)


def let_wild(init: hir.HExpr, line: int = 1) -> hir.HLet:
    return hir.HLet(sp(line), hir.HPatWild(sp(line, 5), init.ty), init)


def pbind(local: hir.HLocal, line: int = 1) -> hir.HPatBind:
    return hir.HPatBind(sp(line, 9), local.ty, local)


def pwild(ty: T.Type, line: int = 1) -> hir.HPatWild:
    return hir.HPatWild(sp(line, 9), ty)


def pstruct(st: T.StructType, fields: list, line: int = 1) -> hir.HPatStruct:
    return hir.HPatStruct(sp(line, 5), st, st, list(fields))


def let_pat(pat: hir.HPattern, init: hir.HExpr, line: int = 1) -> hir.HLet:
    return hir.HLet(sp(line), pat, init)


def assign(place: hir.HExpr, value: hir.HExpr, line: int = 1) -> hir.HAssign:
    return hir.HAssign(sp(line), place, value)


def stmt(e: hir.HExpr, line: int = 1) -> hir.HExprStmt:
    return hir.HExprStmt(sp(line), e)


def if_(cond, then, else_=None, ty: T.Type = T.VOID, line: int = 1) -> hir.HIf:
    return hir.HIf(ty, sp(line), cond, then, else_, sp(line, 3))


def loop_(ty: T.Type = T.VOID, line: int = 1) -> hir.HLoop:
    """The body is set by the caller (break/continue need the target first)."""
    return hir.HLoop(ty, sp(line), blk([]), sp(line, 4))


def while_(cond: hir.HExpr, line: int = 1) -> hir.HWhile:
    return hir.HWhile(T.VOID, sp(line), cond, blk([]), sp(line, 4))


def brk(target, value=None, line: int = 1) -> hir.HBreak:
    return hir.HBreak(T.NEVER, sp(line, 11), value, target)


def cont(target, line: int = 1) -> hir.HContinue:
    return hir.HContinue(T.NEVER, sp(line, 11), target)


def ret(value=None, line: int = 1) -> hir.HReturn:
    return hir.HReturn(T.NEVER, sp(line, 13), value)


class FB:
    """Builds one HFunction."""

    def __init__(self, name: str, ret_ty: T.Type = T.VOID, symbol: str | None = None,
                 owner: T.StructType | None = None):
        self.hf = hir.HFunction(name=name, symbol=symbol if symbol is not None else "charmi." + name,
                                params=[], ret=ret_ty, body=None, span=sp(1), owner=owner)

    def param(self, name: str, ty: T.Type, line: int = 1) -> hir.HLocal:
        hl = hir.HLocal(name, ty, False, sp(line, 20), True, len(self.hf.locals))
        self.hf.params.append(hl)
        self.hf.locals.append(hl)
        return hl

    def local(self, name: str, ty: T.Type, mutable: bool = False, line: int = 1) -> hir.HLocal:
        hl = hir.HLocal(name, ty, mutable, sp(line, 5), False, len(self.hf.locals))
        self.hf.locals.append(hl)
        return hl

    def done(self, body: hir.HBlock) -> hir.HFunction:
        self.hf.body = body
        return self.hf


def extern(name: str, params: list, ret_ty: T.Type, variadic: bool = False) -> hir.HExtern:
    return hir.HExtern(name, list(params), ret_ty, variadic, sp(1))


# ---------------------------------------------------------------------------
# Shared types and functions


def make_types():
    ticket = T.StructType("Ticket", declared_linear=True)
    ticket.fields = [T.StructField("id", T.U32)]
    point = T.StructType("Point")
    point.fields = [T.StructField("x", T.I32), T.StructField("y", T.I32)]
    pair = T.StructType("Pair")  # linear because of `t`
    pair.fields = [T.StructField("t", ticket), T.StructField("n", T.U32)]
    counter = T.StructType("Counter")
    counter.fields = [T.StructField("n", T.I32)]
    return ticket, point, pair, counter


TICKET, POINT, PAIR, COUNTER = make_types()


def ticket_new() -> hir.HFunction:
    f = FB("Ticket.new", TICKET, owner=TICKET)
    i = f.param("id", T.U32)
    return f.done(blk([], mk(TICKET, [ref(i)]), end=3))


def ticket_redeem() -> hir.HFunction:
    f = FB("Ticket.redeem", T.U32, owner=TICKET)
    s = f.param("self", TICKET)
    i = f.local("id", T.U32, line=5)
    return f.done(blk([let_pat(pstruct(TICKET, [pbind(i, 5)], 5), ref(s, 5), 5)], ref(i, 6), end=7))


def ticket_peek() -> hir.HFunction:
    f = FB("Ticket.peek", T.U32, owner=TICKET)
    s = f.param("self", T.RefType(TICKET, False))
    return f.done(blk([], fld(deref(ref(s)), "id"), end=2))


def consume_fn() -> hir.HFunction:
    """fn consume(t: Ticket, n: i32) u32 { t.redeem() } -- uses a fresh redeem."""
    f = FB("consume", T.U32)
    f.param("t", TICKET)
    f.param("n", T.I32)
    return f


# ---------------------------------------------------------------------------
# Internal assertion pass


def _operands_of_rvalue(rv) -> list:
    if isinstance(rv, cir.Use):
        return [rv.operand]
    if isinstance(rv, cir.BinOp):
        return [rv.lhs, rv.rhs]
    if isinstance(rv, cir.UnOp):
        return [rv.operand]
    if isinstance(rv, cir.Cast):
        return [rv.operand]
    if isinstance(rv, cir.MakeStruct) or isinstance(rv, cir.MakeAggregate):
        return list(rv.fields)
    if isinstance(rv, cir.RepeatArray) or isinstance(rv, cir.BitCast):
        return [rv.operand]
    if isinstance(rv, cir.MakeSlice):
        if rv.end is not None:
            return [rv.ptr, rv.start, rv.len, rv.end]
        return [rv.ptr, rv.start, rv.len]
    if isinstance(rv, cir.MakeEnum):
        if rv.payload is None:
            return []
        return [rv.payload]
    if isinstance(rv, cir.IndexRef):
        return [rv.ptr, rv.index]
    if isinstance(rv, cir.OverflowOp):
        return [rv.lhs, rv.rhs]
    if isinstance(rv, cir.TakeElem):
        return [rv.index]
    if isinstance(rv, cir.MakeView):
        return [rv.ref]
    if isinstance(rv, cir.Upcast):
        return [rv.operand]
    if isinstance(rv, cir.Intrinsic):
        return list(rv.args)  # phase 5b
    if isinstance(rv, cir.VectorOp):
        return list(rv.args)  # phase 5.3
    if isinstance(rv, (cir.Ref, cir.RawAddr, cir.Discriminant, cir.EnterRecursion, cir.ViewConst)):
        return []
    raise AssertionError(f"Verifier: unknown rvalue {rv!r}")


class _State:
    def __init__(self, storage: set, temps: dict):
        self.storage = storage  # storage-live user locals and params
        self.temps = temps  # linear temp id -> "live" | "partial" (absent = dead)

    def copy(self) -> "_State":
        return _State(set(self.storage), dict(self.temps))

    def same(self, other: "_State") -> bool:
        return self.storage == other.storage and self.temps == other.temps


class Verifier:
    def __init__(self, tc: unittest.TestCase, fn: cir.Function):
        self.tc = tc
        self.fn = fn

    def fail(self, msg: str) -> None:
        self.tc.fail(f"{self.fn.name}: {msg}\n{cir.format_function(self.fn)}")

    def linear_temp(self, lid: int) -> bool:
        loc = self.fn.locals[lid]
        return loc.kind == "temp" and T.is_linear(loc.ty)

    def check_base(self, st: _State, p: cir.Place, what: str) -> None:
        loc = self.fn.locals[p.local]
        if loc.kind != "temp" and p.local not in st.storage:
            self.fail(f"{what} of {loc.display()} outside its storage range")

    def use_operand(self, st: _State, op) -> None:
        if isinstance(op, cir.Const):
            return
        p = op.place
        ty = self.fn.place_type(p)
        if isinstance(op, cir.Copy) and not T.is_copyable(ty):
            self.fail(f"Copy of non-copyable {cir.fmt_place(self.fn, p)}: {ty}")
        if isinstance(op, cir.Move) and T.is_copyable(ty):
            self.fail(f"Move of copyable {cir.fmt_place(self.fn, p)}: {ty}")
        self.check_base(st, p, "use")
        if self.linear_temp(p.local) and not p.has_deref:
            s = st.temps.get(p.local)
            if s is None:
                self.fail(f"use of dead linear temp {cir.fmt_place(self.fn, p)}")
            if isinstance(op, cir.Move):
                if len(p.proj) == 0 or isinstance(p.proj[0], cir.ProjVariant):
                    # Moving an enum's payload out (whole) consumes the enum (D-070).
                    if s != "live":
                        self.fail(f"move of partially moved temp {cir.fmt_place(self.fn, p)}")
                    del st.temps[p.local]
                else:
                    st.temps[p.local] = "partial"

    def assign_dest(self, st: _State, p: cir.Place) -> None:
        self.check_base(st, p, "assignment")
        if self.linear_temp(p.local) and len(p.proj) == 0:
            if p.local in st.temps:
                self.fail(f"linear temp {cir.fmt_place(self.fn, p)} assigned while live")
            st.temps[p.local] = "live"

    def transfer(self, st: _State, inst) -> None:
        if isinstance(inst, cir.Assign):
            rv = inst.value
            if (isinstance(rv, cir.Ref) or isinstance(rv, cir.RawAddr) or isinstance(rv, cir.Discriminant)
                    or isinstance(rv, cir.TakeElem) or isinstance(rv, cir.ViewConst)):
                self.check_base(st, rv.place, "borrow")
            for op in _operands_of_rvalue(rv):
                self.use_operand(st, op)
            self.assign_dest(st, inst.dest)
        elif isinstance(inst, cir.Call):
            for op in inst.args:
                self.use_operand(st, op)
            if inst.func is None and inst.slot is not None:
                # A call through a view (phase 4h, D-202): its view is `args[0]`.
                # A consuming call's is the moved `linear dyn` (phase 5c).
                want: type = T.DynType
                if inst.slot.consumes:
                    want = T.LinearDynType
                if inst.callee is not None or len(inst.args) == 0 or not isinstance(
                        self.fn.operand_type(inst.args[0]), want):
                    self.fail("view call without a view")
            elif inst.func is None:
                # An indirect call (D-090) through a `fn` value.
                if inst.callee is None or not isinstance(self.fn.operand_type(inst.callee), T.FnType):
                    self.fail("indirect call without a `fn`-typed callee")
                else:
                    self.use_operand(st, inst.callee)
            elif inst.callee is not None:
                self.fail("direct call with a callee operand")
            if inst.dest is not None:
                self.assign_dest(st, inst.dest)
        elif isinstance(inst, cir.StorageLive):
            loc = self.fn.locals[inst.local]
            if loc.kind != "user":
                self.fail(f"StorageLive of {loc.kind} local {loc.display()}")
            if inst.local in st.storage:
                self.fail(f"StorageLive of already live {loc.display()}")
            st.storage.add(inst.local)
        elif isinstance(inst, cir.StorageDead):
            loc = self.fn.locals[inst.local]
            if loc.kind == "temp":
                self.fail(f"StorageDead of temp {loc.display()}")
            if inst.local not in st.storage:
                self.fail(f"StorageDead of dead local {loc.display()}")
            st.storage.discard(inst.local)
        elif isinstance(inst, cir.Discard):
            self.use_operand(st, inst.operand)
        elif isinstance(inst, cir.Destructure):
            p = inst.place
            self.check_base(st, p, "destructure")
            if self.linear_temp(p.local) and len(p.proj) == 0:
                if p.local not in st.temps:
                    self.fail(f"destructure of dead temp {cir.fmt_place(self.fn, p)}")
                del st.temps[p.local]
        elif isinstance(inst, cir.IterEnd):
            # Only the scoped holder of a by-value `for` loop (D-080).
            p = inst.place
            loc = self.fn.locals[p.local]
            if loc.kind != "user" or len(p.proj) != 0:
                self.fail(f"iter_end of {cir.fmt_place(self.fn, p)} ({loc.kind})")
            self.check_base(st, p, "iter_end")
        elif isinstance(inst, cir.ErrDeferBegin):
            # Phase 5.1 (D-290): ends its block, which jumps to the copy.
            for p in inst.places:
                self.check_base(st, p, "errdefer name")
            if inst.region is None or inst.after is None or inst.region.id >= inst.after.id:
                self.fail(f"errdefer_begin #{inst.id} without its blocks")
        elif isinstance(inst, cir.ErrDeferEnd):
            pass
        else:
            self.fail(f"unknown instruction {inst!r}")

    def run(self) -> None:
        fn = self.fn
        for b in fn.reachable_blocks:
            if b.term is None:
                self.fail(f"reachable bb{b.id} has no terminator")
        entry = _State(set(fn.params), {})
        ins: dict[int, _State] = {fn.entry.id: entry}
        work = [fn.entry]
        done: set[int] = set()
        while work:
            b = work.pop()
            if b.id in done:
                continue
            done.add(b.id)
            st = ins[b.id].copy()
            for inst in b.insts:
                self.transfer(st, inst)
            t = b.term
            if isinstance(t, cir.Return):
                if t.value is not None:
                    self.use_operand(st, t.value)
                if (t.value is None) != _no_value_ret(fn.ret):
                    self.fail(f"bb{b.id}: return value presence does not match {fn.ret}")
                if st.storage:
                    names = sorted(fn.locals[i].display() for i in st.storage)
                    self.fail(f"bb{b.id}: storage still live at return: {names}")
                if st.temps:
                    names = sorted(fn.locals[i].display() for i in st.temps)
                    self.fail(f"bb{b.id}: linear temps not consumed at return: {names}")
                continue
            if isinstance(t, cir.Branch):
                self.use_operand(st, t.cond)
            for s in b.successors:
                if s.id in ins:
                    if not ins[s.id].same(st):
                        self.fail(f"states disagree at bb{s.id} (from bb{b.id}): "
                                  f"{sorted(ins[s.id].storage)}/{ins[s.id].temps} vs {sorted(st.storage)}/{st.temps}")
                else:
                    ins[s.id] = st.copy()
                    work.append(s)


def _no_value_ret(ty: T.Type) -> bool:
    return isinstance(ty, T.VoidType) or isinstance(ty, T.NeverType)


def program(fns: list, externs: list | None = None, structs: list | None = None) -> hir.HProgram:
    return hir.HProgram(functions=list(fns), externs=list(externs or []),
                        structs=list(structs or [TICKET, POINT, PAIR, COUNTER]), main=None)


class LowerTestCase(unittest.TestCase):
    def lower(self, fns: list, externs: list | None = None) -> cir.Program:
        diags = Diagnostics()
        prog = lower.lower_program(program(fns, externs), diags)
        self.assertEqual(diags.items, [])
        for f in prog.functions:
            Verifier(self, f).run()
        return prog

    def lower_one(self, hf: hir.HFunction, extra: list | None = None, externs: list | None = None) -> cir.Function:
        fns = [hf] + list(extra or [])
        prog = self.lower(fns, externs)
        return prog.functions[0]

    # -- inspection helpers ----------------------------------------------------

    def insts(self, fn: cir.Function) -> list:
        out = []
        for b in fn.reachable_blocks:
            for i in b.insts:
                out.append(i)
        return out

    def of_type(self, fn: cir.Function, cls) -> list:
        return [i for i in self.insts(fn) if isinstance(i, cls)]

    def storage_dead(self, fn: cir.Function) -> list[tuple[str, int]]:
        """(display name, line) of every StorageDead in reachable order."""
        out = []
        for i in self.insts(fn):
            if isinstance(i, cir.StorageDead):
                out.append((fn.locals[i.local].name, i.span.line))
        return out

    def block_with_term(self, fn: cir.Function, cls) -> list[cir.BasicBlock]:
        return [b for b in fn.reachable_blocks if isinstance(b.term, cls)]


# ---------------------------------------------------------------------------
# Tests


class ProgramStructureTests(LowerTestCase):
    def test_functions_externs_and_call_targets(self):
        puts = extern("puts", [STR_TY], T.I32)
        printf = extern("printf", [STR_TY], T.I32, variadic=True)
        helper = FB("helper", T.I32)
        helper_fn = helper.done(blk([], lit(1), end=2))
        m = FB("main", T.I32, symbol="main")
        m.hf.is_export = True
        main_fn = m.done(blk([
            stmt(call(puts, [strlit(b"hi")])),
            stmt(call(printf, [strlit(b"%d\n"), lit(5)])),
        ], call(helper_fn, []), end=5))
        prog = self.lower([main_fn, helper_fn], [puts, printf])
        self.assertEqual([f.symbol for f in prog.functions], ["main", "charmi.helper"])
        self.assertEqual([f.name for f in prog.functions], ["main", "helper"])
        self.assertTrue(prog.functions[0].is_export)
        self.assertFalse(prog.functions[1].is_export)
        self.assertEqual([e.name for e in prog.externs], ["puts", "printf"])
        self.assertTrue(prog.externs[1].variadic)
        self.assertEqual(prog.externs[0].params, [STR_TY])
        calls = self.of_type(prog.functions[0], cir.Call)
        self.assertIs(calls[0].func, prog.externs[0])
        self.assertIs(calls[1].func, prog.externs[1])
        self.assertIs(calls[2].func, prog.functions[1])
        self.assertEqual(prog.functions[0].end_span, sp(5))
        self.assertEqual(prog.structs, [TICKET, POINT, PAIR, COUNTER])

    def test_locals_kinds_names_spans(self):
        f = FB("f", T.I32)
        a = f.param("a", T.I32, line=1)
        b = f.param("b", T.BOOL, line=1)
        x = f.local("x", T.I32, mutable=True, line=2)
        y = f.local("y", T.I32, line=3)
        hf = f.done(blk([
            let(x, binop("add_wrap", ref(a), lit(1)), 2),
            let(y, ref(x), 3),
        ], if_(ref(b), blk([], ref(x, 5), end=5), blk([], ref(y, 6), end=6), ty=T.I32, line=5), end=7))
        fn = self.lower_one(hf)
        self.assertEqual(fn.params, [0, 1])
        self.assertEqual([(l.kind, l.name) for l in fn.locals[:2]], [("param", "a"), ("param", "b")])
        self.assertEqual(fn.locals[0].span, a.span)
        users = [l for l in fn.locals if l.kind == "user"]
        self.assertEqual([(l.name, l.mutable, l.span) for l in users], [("x", True, x.span), ("y", False, y.span)])
        for l in fn.locals[2:]:
            self.assertIn(l.kind, ("user", "temp"))
        self.assertTrue(any(l.kind == "temp" for l in fn.locals))


class OperandTests(LowerTestCase):
    def test_copy_iff_copyable(self):
        f = FB("f", T.U32)
        p = f.param("p", POINT)
        t = f.param("t", TICKET)
        r = f.param("r", T.RefType(T.I32, True))
        s = f.param("s", T.RefType(T.I32, False))
        a = f.local("a", POINT)
        b = f.local("b", TICKET)
        r2 = f.local("r2", T.RefType(T.I32, True))
        s2 = f.local("s2", T.RefType(T.I32, False))
        redeem = ticket_redeem()
        hf = f.done(blk([
            let(a, ref(p)), let(b, ref(t)), let(r2, ref(r)), let(s2, ref(s)),
        ], call(redeem, [ref(b)]), end=9))
        fn = self.lower_one(hf, [redeem])
        assigns = {fn.locals[i.dest.local].name: i.value.operand for i in self.of_type(fn, cir.Assign)
                   if fn.locals[i.dest.local].kind == "user"}
        self.assertIsInstance(assigns["a"], cir.Copy)  # free struct
        self.assertIsInstance(assigns["b"], cir.Move)  # linear
        self.assertIsInstance(assigns["r2"], cir.Move)  # &mut: affine (D-006)
        self.assertIsInstance(assigns["s2"], cir.Copy)  # &T

    def test_literals(self):
        f = FB("f", T.VOID)
        a = f.local("a", T.U8)
        b = f.local("b", T.BOOL)
        c = f.local("c", T.BOOL)
        d = f.local("d", STR_TY)
        e = f.local("e", T.VOID)
        hf = f.done(blk([let(a, lit(255, T.U8)), let(b, blit(True)), let(c, blit(False)),
                         let(d, strlit(b"hi\n")), let(e, vlit())], end=6))
        fn = self.lower_one(hf)
        consts = [i.value.operand for i in self.of_type(fn, cir.Assign)]
        self.assertEqual([(k.value, k.ty) for k in consts],
                         [(255, T.U8), (1, T.BOOL), (0, T.BOOL), (b"hi\n", STR_TY), (None, T.VOID)])

    def test_binary_ops(self):
        f = FB("f", T.BOOL)
        a = f.param("a", T.U8)
        b = f.param("b", T.U8)
        x = f.local("x", T.U8)
        hf = f.done(blk([let(x, binop("mul_wrap", ref(a), ref(b)))],
                        binop("lt", ref(x), binop("xor", ref(a), lit(3, T.U8))), end=3))
        fn = self.lower_one(hf)
        bins = [i.value for i in self.of_type(fn, cir.Assign) if isinstance(i.value, cir.BinOp)]
        self.assertEqual([(bo.op, bo.ty) for bo in bins], [("mul_wrap", T.U8), ("xor", T.U8), ("lt", T.U8)])
        # the comparison result is a bool temp
        lt = [i for i in self.of_type(fn, cir.Assign) if isinstance(i.value, cir.BinOp) and i.value.op == "lt"][0]
        self.assertEqual(fn.place_type(lt.dest), T.BOOL)
        # the rhs is pure, so the lhs `x` stays a direct copy (no temporary)
        self.assertIsInstance(lt.value.lhs, cir.Copy)
        self.assertEqual(fn.locals[lt.value.lhs.place.local].name, "x")

    def test_binary_lhs_materialized_before_impure_rhs(self):
        g = FB("g", T.I32)
        g_fn = g.done(blk([], lit(1), end=2))
        f = FB("f", T.I32)
        a = f.param("a", T.I32)
        hf = f.done(blk([], binop("add_wrap", ref(a), call(g_fn, [])), end=3))
        fn = self.lower_one(hf, [g_fn])
        insts = fn.entry.insts
        # copy of `a` happens before the call
        self.assertIsInstance(insts[0], cir.Assign)
        self.assertEqual(insts[0].value, cir.Use(cir.Copy(cir.Place(0))))
        self.assertIsInstance(insts[1], cir.Call)

    def test_short_circuit(self):
        for op in ("land", "lor"):
            f = FB("f", T.BOOL)
            a = f.param("a", T.BOOL)
            b = f.param("b", T.BOOL)
            e = binop(op, ref(a, 2), ref(b, 2), line=2, op_col=9)
            hf = f.done(blk([], e, end=3))
            fn = self.lower_one(hf)
            branch = fn.entry.term
            self.assertIsInstance(branch, cir.Branch)
            self.assertEqual(branch.cond, cir.Copy(cir.Place(0)))
            joins = [bb for bb in fn.reachable_blocks if bb.merge_span is not None]
            self.assertEqual(len(joins), 1)
            self.assertEqual(joins[0].merge_span, sp(2, 9))
            preds = fn.predecessors()[joins[0].id]
            self.assertEqual(len(preds), 2)
            # the short-circuit edge stores the constant
            short = branch.else_ if op == "land" else branch.then
            self.assertEqual(short.insts[0].value, cir.Use(cir.Const(0 if op == "land" else 1, T.BOOL)))
            self.assertNotIn("land", cir.format_function(fn))
            self.assertNotIn("lor", cir.format_function(fn))

    def test_short_circuit_without_op_span_uses_expression_span(self):
        f = FB("f", T.BOOL)
        a = f.param("a", T.BOOL)
        hf = f.done(blk([], binop("land", ref(a, 4), blit(True, 4), line=4, op_col=None), end=5))
        fn = self.lower_one(hf)
        joins = [bb for bb in fn.reachable_blocks if bb.merge_span is not None]
        self.assertEqual(joins[0].merge_span, sp(4))

    def test_unary_and_cast(self):
        f = FB("f", T.I64)
        a = f.param("a", T.I32)
        b = f.param("b", T.BOOL)
        x = f.local("x", T.BOOL)
        hf = f.done(blk([let(x, unop("not", ref(b)))], cast(unop("bitnot", ref(a)), T.I64), end=3))
        fn = self.lower_one(hf)
        rvs = [i.value for i in self.of_type(fn, cir.Assign)]
        self.assertEqual(rvs[0], cir.UnOp("not", cir.Copy(cir.Place(1)), T.BOOL))
        self.assertEqual(rvs[1].op, "bitnot")
        self.assertEqual(rvs[1].ty, T.I32)
        self.assertIsInstance(rvs[2], cir.Cast)
        self.assertEqual((rvs[2].from_ty, rvs[2].to_ty), (T.I32, T.I64))

    def test_coerce_mut_to_shared_and_never(self):
        peek = FB("peek", T.I32)
        pr = peek.param("r", T.RefType(T.I32, False))
        peek_fn = peek.done(blk([], deref(ref(pr)), end=2))
        get = FB("get", T.RefType(T.I32, True))
        gr = get.param("r", T.RefType(T.I32, True))
        get_fn = get.done(blk([], ref(gr), end=2))
        f = FB("f", T.I32)
        r = f.param("r", T.RefType(T.I32, True))
        x = f.local("x", T.I32)
        y = f.local("y", T.I32)
        shared = T.RefType(T.I32, False)
        hf = f.done(blk([
            let(x, call(peek_fn, [coerce(ref(r), shared, "mut_to_shared")])),
            let(y, call(peek_fn, [coerce(call(get_fn, [ref(r)]), shared, "mut_to_shared")])),
        ], binop("xor", ref(x), ref(y)), end=4))
        fn = self.lower_one(hf, [peek_fn, get_fn])
        refs = [i.value for i in self.of_type(fn, cir.Assign) if isinstance(i.value, cir.Ref)]
        # place: shared reborrow of *r; then D-006 reborrow for get(r); then shared reborrow of *tmp
        self.assertEqual(refs[0], cir.Ref(cir.Place(0).deref(), False))
        self.assertEqual(refs[1], cir.Ref(cir.Place(0).deref(), True))
        self.assertFalse(refs[2].mut)
        self.assertEqual(fn.locals[refs[2].place.local].kind, "temp")
        self.assertTrue(refs[2].place.has_deref)

    def test_coerce_never_value_position(self):
        f = FB("f", T.I32)
        x = f.local("x", T.I32)
        hf = f.done(blk([let(x, coerce(ret(lit(3), 2), T.I32, "never", 2), 2)], ref(x, 3), end=4))
        fn = self.lower_one(hf)
        rets = self.block_with_term(fn, cir.Return)
        self.assertEqual(len(rets), 1)
        self.assertEqual(rets[0].term.value, cir.Const(3, T.I32))
        self.assertEqual(rets[0].term.span, sp(2, 13))
        self.assertEqual(len(fn.reachable_blocks), 1)

    def test_diverging_operands_in_place_positions(self):
        # `*(return 1)`, `mut_to_shared(return 2)`, `(return 3).x`, `let S {..} = return 4`:
        # malformed-but-typed HIR whose dead code must still lower.
        f = FB("f", T.I32)
        x = f.local("x", T.I32)
        y = f.local("y", T.RefType(T.I32, False))
        z = f.local("z", T.I32)
        w = f.local("w", T.I32)
        div_ref = hir.HDeref(T.I32, sp(2), ret(lit(1), 2))
        div_coerce = coerce(ret(lit(2), 3), T.RefType(T.I32, False), "mut_to_shared", 3)
        div_field = hir.HField(T.I32, sp(4), ret(lit(3), 4), 0, "x")
        pat = pstruct(POINT, [pbind(w, 5), pwild(T.I32, 5)], 5)
        hf = f.done(blk([let(x, div_ref, 2), let(y, div_coerce, 3), let(z, div_field, 4),
                         let_pat(pat, ret(lit(4), 5), 5)], ref(w, 6), end=7))
        fn = self.lower_one(hf)
        self.assertEqual(len(fn.reachable_blocks), 1)
        self.assertEqual(fn.entry.term.value, cir.Const(1, T.I32))

    def test_struct_literal_field_and_deref(self):
        f = FB("f", T.I32)
        r = f.param("r", T.RefType(POINT, False))
        p = f.local("p", POINT)
        q = f.local("q", POINT)
        hf = f.done(blk([
            let(p, mk(POINT, [lit(1), fld(deref(ref(r)), "y")])),
            let(q, deref(ref(r))),
        ], binop("add_wrap", fld(ref(p), "x"), fld(ref(q), "y")), end=4))
        fn = self.lower_one(hf)
        assigns = self.of_type(fn, cir.Assign)
        # field of a deref is materialized into a temp (uniform for struct fields)
        self.assertEqual(assigns[0].value, cir.Use(cir.Copy(cir.Place(0).deref().field(1, "y"))))
        mk_inst = assigns[1]
        self.assertIsInstance(mk_inst.value, cir.MakeStruct)
        self.assertIs(mk_inst.value.struct, POINT)
        self.assertEqual(mk_inst.value.fields[0], cir.Const(1, T.I32))
        self.assertEqual(fn.locals[mk_inst.dest.local].name, "p")
        self.assertEqual(assigns[2].value, cir.Use(cir.Copy(cir.Place(0).deref())))
        add = [a for a in assigns if isinstance(a.value, cir.BinOp)][0].value
        self.assertEqual(add.lhs, cir.Copy(cir.Place(t_id(fn, "p")).field(0, "x")))
        self.assertEqual(add.rhs, cir.Copy(cir.Place(t_id(fn, "q")).field(1, "y")))

    def test_field_of_value(self):
        mkp = FB("mkp", POINT)
        mkp_fn = mkp.done(blk([], mk(POINT, [lit(1), lit(2)]), end=2))
        f = FB("f", T.I32)
        hf = f.done(blk([], fld(call(mkp_fn, []), "y"), end=2))
        fn = self.lower_one(hf, [mkp_fn])
        call_inst = self.of_type(fn, cir.Call)[0]
        ret_term = fn.entry.term
        self.assertEqual(ret_term.value, cir.Copy(call_inst.dest.field(1, "y")))

    def test_field_of_linear_temporary_is_discarded(self):
        # `Ticket.new(1).id`: the temporary Ticket is lost -> Discard (L006 in the checker)
        new = ticket_new()
        f = FB("f", T.U32)
        hf = f.done(blk([], fld(call(new, [lit(1, T.U32)], 2), "id", 2), end=3))
        fn = self.lower_one(hf, [new])
        discards = self.of_type(fn, cir.Discard)
        self.assertEqual(len(discards), 1)
        self.assertIsInstance(discards[0].operand, cir.Move)
        self.assertEqual(fn.place_type(discards[0].operand.place), TICKET)

    def test_field_move_of_linear_temporary_destructures_rest(self):
        mkpair = FB("mkpair", PAIR)
        t = mkpair.param("t", TICKET)
        mkpair_fn = mkpair.done(blk([], mk(PAIR, [ref(t), lit(0, T.U32)]), end=2))
        f = FB("f", TICKET)
        a = f.param("a", TICKET)
        hf = f.done(blk([], fld(call(mkpair_fn, [ref(a)]), "t"), end=2))
        fn = self.lower_one(hf, [mkpair_fn])
        ds = self.of_type(fn, cir.Destructure)
        self.assertEqual(len(ds), 1)
        self.assertEqual(fn.place_type(ds[0].place), PAIR)

    def test_addr_of_place_and_value(self):
        take = FB("take", T.I32)
        tr = take.param("r", T.RefType(T.I32, False))
        take_fn = take.done(blk([], deref(ref(tr)), end=2))
        f = FB("f", T.I32)
        x = f.local("x", T.I32, mutable=True)
        r = f.local("r", T.RefType(T.I32, True))
        hf = f.done(blk([
            let(x, lit(1)),
            let(r, addr(ref(x), True)),
        ], call(take_fn, [addr(lit(5))]), end=4))
        fn = self.lower_one(hf, [take_fn])
        assigns = self.of_type(fn, cir.Assign)
        r_assign = [a for a in assigns if fn.locals[a.dest.local].name == "r"][0]
        self.assertEqual(r_assign.value, cir.Ref(cir.Place(fn.locals[r_assign.dest.local].id - 1), True))
        # &5: the constant goes into a temp, then is borrowed
        refs = [a for a in assigns if isinstance(a.value, cir.Ref) and fn.locals[a.dest.local].kind == "temp"]
        self.assertEqual(len(refs), 1)
        src = refs[0].value.place
        self.assertEqual(fn.locals[src.local].kind, "temp")
        prior = [a for a in assigns if a.dest == src][0]
        self.assertEqual(prior.value, cir.Use(cir.Const(5, T.I32)))


class CallTests(LowerTestCase):
    def test_reborrow_mut_ref_argument(self):
        bump = FB("bump", T.VOID)
        br = bump.param("r", T.RefType(T.I32, True))
        bump_fn = bump.done(blk([assign(deref(ref(br)), lit(1))], end=2))
        f = FB("f", T.VOID)
        r = f.param("r", T.RefType(T.I32, True))
        r2 = f.local("r2", T.RefType(T.I32, True))
        hf = f.done(blk([
            stmt(call(bump_fn, [ref(r)])),
            stmt(call(bump_fn, [ref(r)])),
            let(r2, ref(r)),
        ], end=5))
        fn = self.lower_one(hf, [bump_fn])
        calls = self.of_type(fn, cir.Call)
        self.assertEqual(len(calls), 2)
        for c in calls:
            self.assertIsNone(c.dest)
            self.assertIsInstance(c.args[0], cir.Move)
            tmp = c.args[0].place
            self.assertEqual(fn.locals[tmp.local].kind, "temp")
        reborrows = [a.value for a in self.of_type(fn, cir.Assign) if isinstance(a.value, cir.Ref)]
        self.assertEqual(reborrows, [cir.Ref(cir.Place(0).deref(), True), cir.Ref(cir.Place(0).deref(), True)])
        # a plain by-value use moves it (D-006)
        r2_assign = [a for a in self.of_type(fn, cir.Assign) if fn.locals[a.dest.local].name == "r2"][0]
        self.assertEqual(r2_assign.value, cir.Use(cir.Move(cir.Place(0))))

    def test_receiver_borrow_created_first_two_phase(self):
        # c.push(c.len())   (D-007, D-048): the receiver place is evaluated and
        # borrowed first, as a two-phase borrow the call activates.
        len_f = FB("Counter.len", T.I32, owner=COUNTER)
        ls = len_f.param("self", T.RefType(COUNTER, False))
        len_fn = len_f.done(blk([], fld(deref(ref(ls)), "n"), end=2))
        push_f = FB("Counter.push", T.VOID, owner=COUNTER)
        ps = push_f.param("self", T.RefType(COUNTER, True))
        pv = push_f.param("v", T.I32)
        push_fn = push_f.done(blk([assign(fld(deref(ref(ps)), "n"), ref(pv))], end=2))
        f = FB("f", T.VOID)
        c = f.local("c", COUNTER, mutable=True)
        hf = f.done(blk([
            let(c, mk(COUNTER, [lit(0)])),
            stmt(call(push_fn, [addr(ref(c), True), call(len_fn, [addr(ref(c))])])),
        ], end=4))
        prog = self.lower([hf, len_fn, push_fn])
        fn = prog.functions[0]
        seq = []
        for i in fn.entry.insts:
            if isinstance(i, cir.Assign) and isinstance(i.value, cir.Ref):
                if i.value.mut:
                    seq.append("ref_mut two_phase" if i.value.two_phase else "ref_mut")
                else:
                    self.assertFalse(i.value.two_phase)
                    seq.append("ref")
            elif isinstance(i, cir.Call):
                seq.append("call " + i.func.name)
        self.assertEqual(seq, ["ref_mut two_phase", "ref", "call Counter.len", "call Counter.push"])
        push_call = [i for i in fn.entry.insts if isinstance(i, cir.Call) and i.func.name == "Counter.push"][0]
        self.assertEqual(len(push_call.args), 2)
        self.assertEqual(fn.place_type(push_call.args[0].place), T.RefType(COUNTER, True))
        self.assertEqual(fn.place_type(push_call.args[1].place), T.I32)

    def test_explicit_borrow_argument_not_delayed_for_free_functions(self):
        set_f = FB("setv", T.VOID)
        sr = set_f.param("r", T.RefType(T.I32, True))
        sv = set_f.param("v", T.I32)
        set_fn = set_f.done(blk([assign(deref(ref(sr)), ref(sv))], end=2))
        g = FB("g", T.I32)
        g_fn = g.done(blk([], lit(1), end=2))
        f = FB("f", T.VOID)
        x = f.local("x", T.I32, mutable=True)
        hf = f.done(blk([let(x, lit(0)), stmt(call(set_fn, [addr(ref(x), True), call(g_fn, [])]))], end=3))
        prog = self.lower([hf, set_fn, g_fn])
        seq = []
        for i in prog.functions[0].entry.insts:
            if isinstance(i, cir.Assign) and isinstance(i.value, cir.Ref):
                seq.append("ref")
            elif isinstance(i, cir.Call):
                seq.append(i.func.name)
        self.assertEqual(seq, ["ref", "g", "setv"])

    def test_arguments_materialized_left_to_right(self):
        two = FB("two", T.U32)
        two.param("t", TICKET)
        two.param("n", T.I32)
        two_fn = two.done(blk([], lit(0, T.U32), end=2))  # (not linear-correct; only the caller is checked)
        f = FB("f", T.U32)
        t = f.param("t", TICKET, line=1)
        n = f.param("n", T.I32, line=1)
        hf = f.done(blk([], call(two_fn, [ref(t, 3), ref(n, 4)], line=2), end=5))
        diags = Diagnostics()
        prog = lower.lower_program(program([hf, two_fn]), diags)
        fn = prog.functions[0]
        Verifier(self, fn).run()
        a0, a1, c = fn.entry.insts[0], fn.entry.insts[1], fn.entry.insts[2]
        self.assertEqual((a0.value, a0.span), (cir.Use(cir.Move(cir.Place(0))), sp(3)))
        self.assertEqual((a1.value, a1.span), (cir.Use(cir.Copy(cir.Place(1))), sp(4)))
        self.assertIsInstance(c, cir.Call)
        self.assertEqual(c.span, sp(2))
        self.assertEqual(c.args, [cir.Move(a0.dest), cir.Copy(a1.dest)])

    def test_void_and_never_calls(self):
        exit_ = extern("exit", [T.I32], T.NEVER)
        log = extern("log", [T.I32], T.VOID)
        f = FB("f", T.I32)
        x = f.local("x", T.I32)
        hf = f.done(blk([
            stmt(call(log, [lit(1)]), 2),
            stmt(call(exit_, [lit(2)]), 3),
            let(x, lit(4), 4),
        ], ref(x, 5), end=6))
        fn = self.lower_one(hf, externs=[exit_, log])
        calls = self.of_type(fn, cir.Call)
        self.assertEqual([(c.func.name, c.dest) for c in calls], [("log", None), ("exit", None)])
        self.assertEqual(len(fn.reachable_blocks), 1)
        self.assertIsInstance(fn.entry.term, cir.Unreachable)
        self.assertEqual(self.of_type(fn, cir.Discard), [])
        # the code after `exit` exists but is unreachable
        self.assertTrue(len(fn.blocks) > 1)
        dead = [b for b in fn.blocks if b not in fn.reachable_blocks]
        self.assertTrue(any(isinstance(i, cir.StorageLive) for b in dead for i in b.insts))

    def test_call_result_discarded_in_expr_stmt(self):
        g = FB("g", T.I32)
        g_fn = g.done(blk([], lit(1), end=2))
        new = ticket_new()
        f = FB("f", T.VOID)
        hf = f.done(blk([stmt(call(g_fn, []), 2), stmt(call(new, [lit(3, T.U32)]), 3)], end=4))
        fn = self.lower_one(hf, [g_fn, new])
        ds = self.of_type(fn, cir.Discard)
        self.assertEqual([(fn.place_type(d.operand.place), d.span) for d in ds], [(T.I32, sp(2)), (TICKET, sp(3))])
        self.assertIsInstance(ds[1].operand, cir.Move)


class ControlFlowTests(LowerTestCase):
    def test_if_expression_result_and_merge_span(self):
        f = FB("f", T.I32)
        c = f.param("c", T.BOOL)
        e = if_(ref(c, 2), blk([], lit(1, line=2), end=2), blk([], lit(2, line=3), end=3), ty=T.I32, line=2)
        hf = f.done(blk([], e, end=4))
        fn = self.lower_one(hf)
        br = fn.entry.term
        self.assertIsInstance(br, cir.Branch)
        self.assertEqual(br.span, sp(2, 3))
        join = br.then.term.target
        self.assertIs(join, br.else_.term.target)
        self.assertEqual(join.merge_span, sp(2, 3))
        res_then = br.then.insts[-1]
        res_else = br.else_.insts[-1]
        self.assertEqual(res_then.dest, res_else.dest)
        self.assertEqual(fn.locals[res_then.dest.local].kind, "temp")
        self.assertEqual(join.term.value, cir.Copy(res_then.dest))

    def test_if_without_else(self):
        new = ticket_new()
        redeem = ticket_redeem()
        f = FB("f", T.VOID)
        c = f.param("c", T.BOOL)
        t = f.local("t", TICKET, line=2)
        hf = f.done(blk([
            let(t, call(new, [lit(1, T.U32)]), 2),
            stmt(if_(ref(c, 3), blk([stmt(call(redeem, [ref(t, 3)]), 3)], end=3), None, line=3), 3),
        ], end=4))
        fn = self.lower_one(hf, [new, redeem])
        br = fn.entry.term
        join = br.else_
        self.assertEqual(join.merge_span, sp(3, 3))
        self.assertIs(br.then.term.target, join)
        self.assertEqual(len(fn.predecessors()[join.id]), 2)
        # t dies at the end of the outer block in the join
        self.assertEqual(self.storage_dead(fn), [("t", 4), ("c", 4)])

    def test_if_with_diverging_branch(self):
        f = FB("f", T.I32)
        c = f.param("c", T.BOOL)
        e = if_(ref(c), blk([], ret(lit(0), 2), end=2, ty=T.NEVER), blk([], lit(5), end=3), ty=T.I32, line=2)
        hf = f.done(blk([], e, end=4))
        fn = self.lower_one(hf)
        rets = self.block_with_term(fn, cir.Return)
        self.assertEqual(len(rets), 2)
        join = [b for b in fn.reachable_blocks if b.merge_span is not None][0]
        self.assertEqual(len(fn.predecessors()[join.id]), 1)

    def test_else_if_chain(self):
        f = FB("f", T.I32)
        a = f.param("a", T.BOOL)
        b = f.param("b", T.BOOL)
        inner = if_(ref(b, 3), blk([], lit(2), end=3), blk([], lit(3), end=4), ty=T.I32, line=3)
        e = if_(ref(a, 2), blk([], lit(1), end=2), inner, ty=T.I32, line=2)
        hf = f.done(blk([], e, end=5))
        fn = self.lower_one(hf)
        merges = sorted(b.merge_span.line for b in fn.reachable_blocks if b.merge_span is not None)
        self.assertEqual(merges, [2, 3])

    def test_while_loop(self):
        f = FB("f", T.I32)
        n = f.param("n", T.I32)
        i = f.local("i", T.I32, mutable=True, line=2)
        k = f.local("k", T.I32, line=4)
        w = while_(binop("lt", ref(i, 3), ref(n, 3), line=3), line=3)
        w.body = blk([
            let(k, binop("add_wrap", ref(i), lit(1)), 4),
            assign(ref(i), ref(k), 5),
        ], end=6)
        hf = f.done(blk([let(i, lit(0), 2), stmt(w, 3)], ref(i, 7), end=8))
        fn = self.lower_one(hf)
        header = fn.entry.term.target
        self.assertEqual(header.loop_span, sp(3, 4))
        self.assertIsInstance(header.term, cir.Branch)
        body, exit_block = header.term.then, header.term.else_
        self.assertEqual(exit_block.merge_span, sp(3, 4))
        # back edge after k's StorageDead at the body's closing brace
        self.assertIs(body.term.target, header)
        self.assertIsInstance(body.insts[-1], cir.StorageDead)
        self.assertEqual(body.insts[-1].span, sp(6))
        self.assertEqual(self.storage_dead(fn), [("k", 6), ("i", 8), ("n", 8)])
        self.assertEqual(len(fn.predecessors()[header.id]), 2)

    def test_loop_break_value_and_continue(self):
        f = FB("f", T.I32)
        c = f.param("c", T.BOOL)
        x = f.local("x", T.I32, line=3)
        lp = loop_(T.I32, line=2)
        lp.body = blk([
            let(x, lit(1), 3),
            stmt(if_(ref(c, 4), blk([stmt(cont(lp, 4), 4)], end=4, ty=T.NEVER), None, line=4), 4),
            stmt(brk(lp, binop("add_wrap", ref(x), lit(1)), 5), 5),
        ], end=6, ty=T.NEVER)
        hf = f.done(blk([], lp, end=7))
        fn = self.lower_one(hf)
        header = fn.entry.term.target
        self.assertEqual(header.loop_span, sp(2, 4))
        exits = [b for b in fn.reachable_blocks if b.merge_span == sp(2, 4)]
        self.assertEqual(len(exits), 1)
        exit_block = exits[0]
        gotos = [b for b in fn.reachable_blocks if isinstance(b.term, cir.Goto)]
        to_header = [b for b in gotos if b.term.target is header and b is not fn.entry]
        to_exit = [b for b in gotos if b.term.target is exit_block]
        self.assertEqual(len(to_header), 1)  # continue (the body end is unreachable after break)
        self.assertEqual(len(to_exit), 1)
        self.assertEqual(to_header[0].term.span, sp(4, 11))
        self.assertEqual(to_exit[0].term.span, sp(5, 11))
        # break: value stored into the result temp, then StorageDead(x) with the break span
        brk_block = to_exit[0]
        self.assertIsInstance(brk_block.insts[-2], cir.Assign)
        result = brk_block.insts[-2].dest
        self.assertEqual(fn.locals[result.local].kind, "temp")
        self.assertEqual(brk_block.insts[-1].span, sp(5, 11))
        self.assertEqual(exit_block.term.value, cir.Copy(result))
        self.assertEqual(self.storage_dead(fn), [("x", 4), ("x", 5), ("c", 7)])

    def test_loop_without_break_is_never(self):
        f = FB("f", T.NEVER)
        lp = loop_(T.NEVER, line=2)
        lp.body = blk([], end=3)
        hf = f.done(blk([], lp, end=4, ty=T.NEVER))
        fn = self.lower_one(hf)
        self.assertEqual(len(fn.reachable_blocks), 2)
        header = fn.reachable_blocks[1]
        self.assertIs(header.term.target, header)

    def test_nested_loops_break_outer(self):
        f = FB("f", T.VOID)
        a = f.local("a", T.I32, line=3)
        b = f.local("b", T.I32, line=5)
        outer = loop_(T.VOID, line=2)
        inner = loop_(T.VOID, line=4)
        inner.body = blk([let(b, lit(2), 5), stmt(brk(outer, None, 6), 6)], end=7, ty=T.NEVER)
        outer.body = blk([let(a, lit(1), 3), stmt(inner, 4)], end=8)
        hf = f.done(blk([stmt(outer, 2)], end=9))
        fn = self.lower_one(hf)
        # break leaves both bodies: b then a, both at the break's span
        self.assertEqual(self.storage_dead(fn)[:2], [("b", 6), ("a", 6)])

    def test_return_storage_dead_order(self):
        new = ticket_new()
        redeem = ticket_redeem()
        f = FB("f", T.U32)
        p = f.param("p", T.I32)
        t = f.local("t", TICKET, line=2)
        u = f.local("u", T.U32, line=4)
        hf = f.done(blk([
            let(t, call(new, [lit(7, T.U32)]), 2),
            stmt(if_(blit(True), blk([let(u, lit(1, T.U32), 4), stmt(ret(ref(u), 5), 5)], end=6, ty=T.NEVER),
                     None, line=3), 3),
        ], call(redeem, [ref(t, 7)]), end=8))
        fn = self.lower_one(hf, [new, redeem])
        rets = self.block_with_term(fn, cir.Return)
        early = [b for b in rets if b.term.span == sp(5, 13)][0]
        # value first (u copied into a temp), then StorageDead innermost first, all with the return span
        tail = early.insts[-4:]
        self.assertIsInstance(tail[0], cir.Assign)
        self.assertEqual(tail[0].value, cir.Use(cir.Copy(cir.Place(fn.locals[tail[1].local].id))))
        self.assertEqual([(fn.locals[i.local].name, i.span) for i in tail[1:]],
                         [("u", sp(5, 13)), ("t", sp(5, 13)), ("p", sp(5, 13))])
        self.assertEqual(early.term.value, cir.Copy(tail[0].dest))

    def test_return_linear_local(self):
        new = ticket_new()
        f = FB("f", TICKET)
        t = f.local("t", TICKET, line=2)
        hf = f.done(blk([let(t, call(new, [lit(1, T.U32)]), 2), stmt(ret(ref(t, 3), 3), 3)], end=4, ty=T.NEVER))
        fn = self.lower_one(hf, [new])
        r = self.block_with_term(fn, cir.Return)
        self.assertEqual(len(r), 1)
        insts = r[0].insts
        move = [i for i in insts if isinstance(i, cir.Assign) and i.value == cir.Use(cir.Move(cir.Place(1)))]
        self.assertEqual(len(move), 1)
        self.assertLess(insts.index(move[0]), insts.index([i for i in insts if isinstance(i, cir.StorageDead)][0]))
        self.assertEqual(r[0].term.value, cir.Move(move[0].dest))

    def test_unreachable_code_after_return(self):
        g = FB("g", T.I32)
        g_fn = g.done(blk([], lit(1), end=2))
        f = FB("f", T.I32)
        x = f.local("x", T.I32, line=3)
        hf = f.done(blk([stmt(ret(lit(1), 2), 2), let(x, call(g_fn, []), 3)], ref(x, 4), end=5))
        fn = self.lower_one(hf, [g_fn])
        self.assertEqual(len(fn.reachable_blocks), 1)
        self.assertEqual(self.of_type(fn, cir.Call), [])
        dead = [b for b in fn.blocks if b not in fn.reachable_blocks]
        self.assertTrue(any(isinstance(i, cir.Call) for b in dead for i in b.insts))
        self.assertEqual(fn.predecessors()[dead[0].id], [])
        self.assertNotIn("call @charmi.g", cir.format_function(fn))


class ScopeTests(LowerTestCase):
    def test_block_end_storage_dead(self):
        f = FB("f", T.I32)
        a = f.param("a", T.I32)
        x = f.local("x", T.I32, line=2)
        y = f.local("y", T.I32, line=3)
        z = f.local("z", T.I32, line=5)
        inner = blk([let(z, ref(y), 5)], ref(z, 6), end=7, line=4)
        hf = f.done(blk([let(x, ref(a), 2), let(y, ref(x), 3)], inner, end=8))
        fn = self.lower_one(hf)
        self.assertEqual(self.storage_dead(fn), [("z", 7), ("y", 8), ("x", 8), ("a", 8)])
        sds = self.of_type(fn, cir.StorageDead)
        self.assertEqual([s.span for s in sds], [sp(7), sp(8), sp(8), sp(8)])
        lives = self.of_type(fn, cir.StorageLive)
        self.assertEqual([fn.locals[s.local].name for s in lives], ["x", "y", "z"])
        # every StorageLive directly precedes the initializing Assign of the local
        insts = fn.entry.insts
        for s in lives:
            k = insts.index(s)
            self.assertIsInstance(insts[k + 1], cir.Assign)
            self.assertEqual(insts[k + 1].dest, cir.Place(s.local))

    def test_tail_value_moved_out_before_storage_dead(self):
        new = ticket_new()
        f = FB("f", TICKET)
        t = f.local("t", TICKET, line=2)
        hf = f.done(blk([let(t, call(new, [lit(1, T.U32)]), 2)], ref(t, 3), end=4))
        fn = self.lower_one(hf, [new])
        insts = fn.entry.insts
        sd = [i for i in insts if isinstance(i, cir.StorageDead)][0]
        mv = insts[insts.index(sd) - 1]
        self.assertEqual(mv.value, cir.Use(cir.Move(cir.Place(t_id(fn, "t")))))
        self.assertEqual(fn.entry.term.value, cir.Move(mv.dest))
        self.assertEqual(fn.entry.term.span, sp(4))

    def test_function_end_params_dead_at_body_end(self):
        f = FB("f", T.I32)
        p = f.param("p", POINT)
        hf = f.done(blk([], fld(ref(p, 2), "x", 2), end=3))
        fn = self.lower_one(hf)
        insts = fn.entry.insts
        self.assertEqual(insts[0].value, cir.Use(cir.Copy(cir.Place(0).field(0, "x"))))
        self.assertIsInstance(insts[1], cir.StorageDead)
        self.assertEqual((insts[1].local, insts[1].span), (0, sp(3)))
        self.assertEqual(len(insts), 2)
        self.assertEqual(fn.entry.term.value, cir.Copy(insts[0].dest))
        self.assertEqual(fn.entry.term.span, sp(3))

    def test_void_function_returns_none(self):
        f = FB("main", T.VOID, symbol="main")
        hf = f.done(blk([], end=2))
        fn = self.lower_one(hf)
        self.assertEqual(fn.entry.term.value, None)
        self.assertEqual(fn.entry.term.span, sp(2))


class StatementTests(LowerTestCase):
    def test_compound_assignment_evaluates_value_first(self):
        # r.n |= { r = &mut b; 4 }  (D-050): value first, then read+write of
        # the same place with nothing in between.
        acc = T.StructType("Acc")
        acc.fields.append(T.StructField("n", T.I32))
        f = FB("f", T.VOID)
        a = f.local("a", acc, mutable=True)
        b = f.local("b", acc, mutable=True)
        r = f.local("r", T.RefType(acc, True), mutable=True)
        target = fld(deref(ref(r)), "n")
        value = blk([assign(ref(r), addr(ref(b), True), 4)], lit(4), end=5)
        compound = hir.HAssign(sp(3), target, binop("or", fld(deref(ref(r)), "n"), value, 3), compound=True)
        hf = f.done(blk([
            let(a, mk(acc, [lit(1)])),
            let(b, mk(acc, [lit(2)])),
            let(r, addr(ref(a), True)),
            compound,
        ], end=6))
        fn = self.lower_one(hf)
        insts = fn.entry.insts
        repoint = [k for k, i in enumerate(insts) if isinstance(i, cir.Assign) and i.dest == cir.Place(2)][-1]
        last = insts[len(insts) - 4]  # before the three StorageDeads
        self.assertIsInstance(last, cir.Assign)
        np = cir.Place(2).deref().field(0, "n")
        self.assertEqual(last.dest, np)
        self.assertIsInstance(last.value, cir.BinOp)
        self.assertEqual(last.value.lhs, cir.Copy(np))  # read right here, after the value
        self.assertLess(repoint, len(insts) - 4)

    def test_reading_a_never_place_diverges_into_a_self_loop(self):
        # fn g(x: never) never { x }  (D-051)
        f = FB("g", T.NEVER)
        x = f.param("x", T.NEVER)
        hf = f.done(blk([], ref(x), end=2, ty=T.NEVER))
        fn = self.lower_one(hf)
        blocks = fn.reachable_blocks
        self.assertEqual(len(blocks), 2)
        spin = blocks[1]
        self.assertEqual(spin.insts, [])
        self.assertIsInstance(spin.term, cir.Goto)
        self.assertIs(spin.term.target, spin)
        for blkk in blocks:
            self.assertNotIsInstance(blkk.term, cir.Unreachable)

    def test_expr_stmt_and_let_wild_discard(self):
        new = ticket_new()
        f = FB("f", T.VOID)
        x = f.local("x", T.I32, line=2)
        hf = f.done(blk([
            let(x, lit(1), 2),
            stmt(ref(x, 3), 3),
            let_wild(call(new, [lit(1, T.U32)], 4), 4),
            stmt(vlit(5), 5),
        ], end=6))
        fn = self.lower_one(hf, [new])
        ds = self.of_type(fn, cir.Discard)
        self.assertEqual(len(ds), 2)
        self.assertEqual((ds[0].operand, ds[0].span), (cir.Copy(cir.Place(0)), sp(3)))
        self.assertIsInstance(ds[1].operand, cir.Move)
        self.assertEqual(ds[1].span, sp(4, 5))  # the `_` pattern

    def test_struct_pattern(self):
        new = ticket_new()
        f = FB("f", T.U32)
        pr = f.param("pr", PAIR)
        a = f.local("a", TICKET, line=2)
        n = f.local("n", T.U32, line=2)
        hf = f.done(blk([let_pat(pstruct(PAIR, [pbind(a, 2), pbind(n, 2)], 2), ref(pr, 2), 2)],
                        call(ticket_redeem(), [ref(a, 3)]), end=4))
        redeem = hf.body.tail.func
        fn = self.lower_one(hf, [new, redeem])
        insts = fn.entry.insts
        kinds = [type(i).__name__ for i in insts[:5]]
        self.assertEqual(kinds, ["StorageLive", "Assign", "StorageLive", "Assign", "Destructure"])
        self.assertEqual(insts[1].value, cir.Use(cir.Move(cir.Place(0).field(0, "t"))))
        self.assertEqual(insts[3].value, cir.Use(cir.Copy(cir.Place(0).field(1, "n"))))
        self.assertEqual((insts[4].place, insts[4].span), (cir.Place(0), sp(2, 5)))

    def test_nested_struct_pattern_and_wild(self):
        outer = T.StructType("Outer")
        outer.fields = [T.StructField("p", PAIR), T.StructField("k", T.I32)]
        mkp = FB("mk", outer)
        t = mkp.param("t", TICKET)
        mkp_fn = mkp.done(blk([], mk(outer, [mk(PAIR, [ref(t), lit(1, T.U32)]), lit(2)]), end=2))
        redeem = ticket_redeem()
        f = FB("f", T.U32)
        tt = f.param("tt", TICKET)
        a = f.local("a", TICKET, line=3)
        pat = pstruct(outer, [pstruct(PAIR, [pbind(a, 3), pwild(T.U32, 3)], 3), pwild(T.I32, 3)], 3)
        hf = f.done(blk([let_pat(pat, call(mkp_fn, [ref(tt)]), 3)], call(redeem, [ref(a, 4)]), end=5))
        fn = self.lower_one(hf, [mkp_fn, redeem])
        ds = self.of_type(fn, cir.Destructure)
        self.assertEqual(len(ds), 2)
        base = ds[1].place
        self.assertEqual(fn.locals[base.local].kind, "temp")
        self.assertEqual(ds[0].place, base.field(0, "p"))
        self.assertEqual(fn.place_type(base), outer)
        a_assign = [i for i in self.of_type(fn, cir.Assign) if i.dest == cir.Place(t_id(fn, "a"))][0]
        self.assertEqual(a_assign.value, cir.Use(cir.Move(base.field(0, "p").field(0, "t"))))

    def test_assignment(self):
        f = FB("f", T.VOID)
        p = f.local("p", POINT, mutable=True, line=2)
        r = f.param("r", T.RefType(T.I32, True))
        hf = f.done(blk([
            let(p, mk(POINT, [lit(1), lit(2)]), 2),
            assign(fld(ref(p), "x"), binop("add_wrap", fld(ref(p), "x"), lit(1)), 3),
            assign(deref(ref(r)), lit(9), 4),
        ], end=5))
        fn = self.lower_one(hf)
        assigns = self.of_type(fn, cir.Assign)
        self.assertEqual(assigns[1].dest, cir.Place(1).field(0, "x"))
        self.assertIsInstance(assigns[1].value, cir.BinOp)
        self.assertEqual(assigns[1].span, sp(3))
        self.assertEqual((assigns[2].dest, assigns[2].span), (cir.Place(0).deref(), sp(4)))


class LinearTempTests(LowerTestCase):
    def test_pending_linear_temp_with_later_return_is_scoped(self):
        # two(Ticket.new(1), if c { return 0 } else { 2 })
        new = ticket_new()
        two = FB("two", T.U32)
        two.param("t", TICKET)
        two.param("n", T.I32)
        two_fn = two.done(blk([], lit(0, T.U32), end=2))
        f = FB("f", T.U32)
        c = f.param("c", T.BOOL)
        arg2 = if_(ref(c), blk([], ret(lit(0, T.U32), 3), end=3, ty=T.NEVER), blk([], lit(2), end=3), ty=T.I32, line=3)
        hf = f.done(blk([], call(two_fn, [call(new, [lit(1, T.U32)], 2), arg2], 2), end=4))
        prog = lower.lower_program(program([hf, new, two_fn]), Diagnostics())
        fn = prog.functions[0]
        Verifier(self, fn).run()
        hidden = [l for l in fn.locals if l.kind == "user"]
        self.assertEqual(len(hidden), 1)
        self.assertIsNone(hidden[0].name)
        self.assertEqual(hidden[0].ty, TICKET)
        # the early return kills it (L001 there in the checker); the normal path moves it into the call
        early = [b for b in self.block_with_term(fn, cir.Return) if b.term.span == sp(3, 13)][0]
        self.assertIn(hidden[0].id, [i.local for i in early.insts if isinstance(i, cir.StorageDead)])
        call_inst = [i for i in self.of_type(fn, cir.Call) if i.func.name == "two"][0]
        self.assertEqual(call_inst.args[0], cir.Move(cir.Place(hidden[0].id)))

    def test_pending_linear_local_with_later_return_is_moved_first(self):
        # D-049: left to right, `t` is moved into a holder named `t` before
        # the second argument runs; the early return's StorageDead of the
        # holder reports the pending argument.
        two = FB("two", T.U32)
        two.param("t", TICKET)
        two.param("n", T.I32)
        two_fn = two.done(blk([], lit(0, T.U32), end=2))
        f = FB("f", T.U32)
        c = f.param("c", T.BOOL)
        t = f.param("t", TICKET)
        arg2 = if_(ref(c), blk([], ret(lit(0, T.U32), 3), end=3, ty=T.NEVER), blk([], lit(2), end=3), ty=T.I32, line=3)
        hf = f.done(blk([], call(two_fn, [ref(t, 2), arg2], 2), end=4))
        prog = lower.lower_program(program([hf, two_fn]), Diagnostics())
        fn = prog.functions[0]
        Verifier(self, fn).run()
        holders = [l for l in fn.locals if l.kind == "user"]
        self.assertEqual(len(holders), 1)
        self.assertEqual(holders[0].name, "t")
        self.assertEqual(holders[0].span, fn.locals[1].span)
        first = fn.entry.insts[1]
        self.assertIsInstance(first, cir.Assign)
        self.assertEqual((first.dest, first.value), (cir.Place(holders[0].id), cir.Use(cir.Move(cir.Place(1)))))
        early = [b for b in self.block_with_term(fn, cir.Return) if b.term.span == sp(3, 13)][0]
        self.assertIn(holders[0].id, [i.local for i in early.insts if isinstance(i, cir.StorageDead)])
        call_inst = [i for i in self.of_type(fn, cir.Call) if i.func.name == "two"][0]
        self.assertEqual(call_inst.args[0], cir.Move(cir.Place(holders[0].id)))

    def test_borrowed_linear_temporary_is_discarded_after_call(self):
        # Ticket.new(1).peek(): receiver borrow of a linear temporary (sema reports L006 first, D-026)
        new = ticket_new()
        peek = ticket_peek()
        f = FB("f", T.U32)
        hf = f.done(blk([], call(peek, [addr(call(new, [lit(1, T.U32)], 2), line=2)], 2), end=3))
        fn = self.lower_one(hf, [new, peek])
        insts = fn.entry.insts
        peek_call = [i for i in insts if isinstance(i, cir.Call) and i.func.name == "Ticket.peek"][0]
        d = insts[insts.index(peek_call) + 1]
        self.assertIsInstance(d, cir.Discard)
        self.assertEqual(fn.place_type(d.operand.place), TICKET)

    def test_linear_values_through_if_and_loop_results(self):
        new = ticket_new()
        redeem = ticket_redeem()
        f = FB("f", T.U32)
        c = f.param("c", T.BOOL)
        t = f.local("t", TICKET, line=2)
        lp = loop_(TICKET, line=3)
        lp.body = blk([stmt(brk(lp, call(new, [lit(2, T.U32)]), 3), 3)], end=3, ty=T.NEVER)
        e = if_(ref(c), blk([], call(new, [lit(1, T.U32)]), end=2), blk([], lp, end=4), ty=TICKET, line=2)
        hf = f.done(blk([let(t, e, 2)], call(redeem, [ref(t, 5)]), end=6))
        self.lower_one(hf, [new, redeem])


class VerifierSelfTests(unittest.TestCase):
    """The assertion pass must reject CIR that breaks the protocol."""

    def expect_failure(self, fn: cir.Function) -> None:
        with self.assertRaises(AssertionError):
            Verifier(self, fn).run()

    def test_leaked_linear_temp(self):
        b = cir.FunctionBuilder("bad", "bad", T.VOID)
        t = b.new_local(TICKET, "temp")
        b.emit(cir.Assign(cir.Place(t.id), cir.MakeStruct(TICKET, (cir.Const(1, T.U32),))))
        b.terminate(cir.Return(None))
        self.expect_failure(b.fn)

    def test_missing_storage_dead(self):
        b = cir.FunctionBuilder("bad", "bad", T.VOID)
        x = b.new_local(T.I32, "user", name="x")
        b.emit(cir.StorageLive(x.id))
        b.emit(cir.Assign(cir.Place(x.id), cir.Use(cir.Const(1, T.I32))))
        b.terminate(cir.Return(None))
        self.expect_failure(b.fn)

    def test_wrong_copy_tag(self):
        b = cir.FunctionBuilder("bad", "bad", T.VOID)
        p = b.new_local(TICKET, "param", name="p")
        b.emit(cir.Discard(cir.Copy(cir.Place(p.id))))
        b.emit(cir.StorageDead(p.id))
        b.terminate(cir.Return(None))
        self.expect_failure(b.fn)

    def test_join_disagreement(self):
        b = cir.FunctionBuilder("bad", "bad", T.VOID)
        c = b.new_local(T.BOOL, "param", name="c")
        x = b.new_local(T.I32, "user", name="x")
        then_bb = b.new_block()
        join = b.new_block()
        b.terminate(cir.Branch(cir.Copy(cir.Place(c.id)), then_bb, join))
        b.switch_to(then_bb)
        b.emit(cir.StorageLive(x.id))
        b.emit(cir.Assign(cir.Place(x.id), cir.Use(cir.Const(1, T.I32))))
        b.terminate(cir.Goto(join))
        b.switch_to(join)
        b.emit(cir.StorageDead(c.id))
        b.terminate(cir.Return(None))
        self.expect_failure(b.fn)

    def test_missing_terminator(self):
        b = cir.FunctionBuilder("bad", "bad", T.VOID)
        self.expect_failure(b.fn)


def t_id(fn: cir.Function, name: str) -> int:
    for l in fn.locals:
        if l.name == name:
            return l.id
    raise KeyError(name)


# ---------------------------------------------------------------------------
# Printer (charmi0 check --dump-cir)


class FormatTests(LowerTestCase):
    def test_format_spec_9_2_ok(self):
        new = ticket_new()
        redeem = ticket_redeem()
        f = FB("ok", T.U32)
        t = f.local("t", TICKET, line=2)
        hf = f.done(blk([let(t, call(new, [lit(7, T.U32)]), 2)], call(redeem, [ref(t, 3)]), end=4))
        prog = self.lower([hf, new, redeem])
        expected = """\
fn @charmi.ok() -> u32 {
    local %_0: Ticket    // temp
    local %t.1: Ticket    // user
    local %_2: Ticket    // temp
    local %_3: u32    // temp
bb0:
    %_0 = call @charmi.Ticket.new(const 7: u32)
    storage_live %t.1
    %t.1 = move %_0    : Ticket
    %_2 = move %t.1    : Ticket
    %_3 = call @charmi.Ticket.redeem(move %_2)
    storage_dead %t.1
    return copy %_3
}

fn @charmi.Ticket.new(%id.0: u32) -> Ticket {
    local %_1: u32    // temp
    local %_2: Ticket    // temp
bb0:
    %_1 = copy %id.0    : u32
    %_2 = make_struct Ticket (copy %_1)    : Ticket
    storage_dead %id.0
    return move %_2
}

fn @charmi.Ticket.redeem(%self.0: Ticket) -> u32 {
    local %id.1: u32    // user
    local %_2: u32    // temp
bb0:
    storage_live %id.1
    %id.1 = copy %self.0.id    : u32
    destructure %self.0
    %_2 = copy %id.1    : u32
    storage_dead %id.1
    storage_dead %self.0
    return copy %_2
}
"""
        self.assertEqual(cir.format_program(prog), expected)

    def test_format_loop_and_short_circuit(self):
        puts = extern("puts", [STR_TY], T.I32)
        f = FB("main", T.I32, symbol="main")
        i = f.local("i", T.I32, mutable=True, line=2)
        w = while_(binop("land", binop("lt", ref(i), lit(3)), binop("ne", ref(i), lit(1)), op_col=20), line=3)
        w.body = blk([stmt(call(puts, [strlit(b"hi")]), 4), assign(ref(i), binop("add_wrap", ref(i), lit(1)), 5)], end=6)
        hf = f.done(blk([let(i, lit(0), 2), stmt(w, 3)], ref(i, 7), end=8))
        prog = self.lower([hf], [puts])
        expected = """\
extern "c" fn @puts(*u8) -> i32

fn @main() -> i32 {
    local mut %i.0: i32    // user
    local %_1: bool    // temp
    local %_2: bool    // temp
    local %_3: bool    // temp
    local %_4: i32    // temp
    local %_5: i32    // temp
bb0:
    storage_live %i.0
    %i.0 = const 0: i32    : i32
    goto bb1
bb1:    // loop_header
    %_1 = lt copy %i.0, const 3: i32    : bool
    br copy %_1, bb2, bb3
bb2:
    %_3 = ne copy %i.0, const 1: i32    : bool
    %_2 = copy %_3    : bool
    goto bb4
bb4:    // merge
    br copy %_2, bb5, bb6
bb5:
    %_4 = call @puts(const b'hi': *u8)
    discard copy %_4
    %i.0 = add_wrap copy %i.0, const 1: i32    : i32
    goto bb1
bb6:    // merge
    %_5 = copy %i.0    : i32
    storage_dead %i.0
    return copy %_5
bb3:
    %_2 = const 0: bool    : bool
    goto bb4
}
"""
        self.assertEqual(cir.format_program(prog), expected)


# ---------------------------------------------------------------------------
# Lowering + linearity checker on spec 9.2 (integration of the span protocol)


class Spec92Tests(LowerTestCase):
    def build(self):
        new = ticket_new()
        redeem = ticket_redeem()
        ok = FB("ok", T.U32)
        t1 = ok.local("t", TICKET, line=12)
        ok_fn = ok.done(blk([let(t1, call(new, [lit(7, T.U32)], 12), 12)], call(redeem, [ref(t1, 13)], 13), end=14))
        leaks = FB("leaks", T.U32)
        flag = leaks.param("flag", T.BOOL, line=16)
        t2 = leaks.local("t", TICKET, line=17)
        leaks_fn = leaks.done(blk([
            let(t2, call(new, [lit(7, T.U32)], 17), 17),
            stmt(if_(ref(flag, 18), blk([], ret(lit(0, T.U32), 18), end=18, ty=T.NEVER), None, line=18), 18),
        ], call(redeem, [ref(t2, 19)], 19), end=20))
        twice = FB("twice", T.U32)
        t3 = twice.local("t", TICKET, line=23)
        a = twice.local("a", T.U32, line=24)
        twice_fn = twice.done(blk([
            let(t3, call(new, [lit(7, T.U32)], 23), 23),
            let(a, call(redeem, [ref(t3, 24)], 24), 24),
        ], binop("add_wrap", ref(a, 25), call(redeem, [ref(t3, 25)], 25), line=25), end=26))
        return [ok_fn, leaks_fn, twice_fn, new, redeem]

    def test_lowered_spec_9_2_passes_invariants(self):
        self.lower(self.build())

    def test_linearity_checker_errors_on_spec_9_2(self):
        try:
            from charmi0 import linearity
        except ImportError:
            self.skipTest("linearity checker not available")
        prog = self.lower(self.build())
        diags = Diagnostics()
        linearity.check_program(prog, diags)
        self.assertEqual(sorted(set(diags.codes())), [("L001", 18), ("L002", 25)])


# ---------------------------------------------------------------------------
# Source-level tests (only when the parser and sema exist)


def _front_end():
    try:
        from charmi0 import parser, resolve, sema
    except ImportError:
        return None
    return parser, resolve, sema


class SourceTests(LowerTestCase):
    def compile(self, text: str) -> cir.Program:
        fe = _front_end()
        if fe is None:
            self.skipTest("parser/sema not available")
        parser, resolve, sema = fe
        diags = Diagnostics()
        src = SourceFile("src.charmi", text)
        module = parser.parse(src, diags)
        scope = resolve.resolve(module, diags)
        hprog = sema.check(module, scope, diags)
        self.assertFalse(diags.has_errors, diags.render("short"))
        prog = lower.lower_program(hprog, diags)
        for f in prog.functions:
            Verifier(self, f).run()
        return prog

    def test_spec_9_2_source(self):
        src = """const Ticket = linear struct {
    id: u32,

    pub fn new(id: u32) Ticket { Ticket { id: id } }
    pub fn redeem(self: Ticket) u32 {
        let Ticket { id } = self
        id
    }
}

fn ok() u32 {
    let t = Ticket.new(7)
    t.redeem()
}

fn leaks(flag: bool) u32 {
    let t = Ticket.new(7)
    if flag { return 0 }
    t.redeem()
}

fn twice() u32 {
    let t = Ticket.new(7)
    let a = t.redeem()
    a +% t.redeem()
}

pub fn main() i32 { 0 }
"""
        prog = self.compile(src)
        try:
            from charmi0 import linearity
        except ImportError:
            return
        diags = Diagnostics()
        linearity.check_program(prog, diags)
        self.assertEqual(sorted(set(diags.codes())), [("L001", 18), ("L002", 25)])

    def test_control_flow_source(self):
        src = """extern "c" { fn printf(fmt: *u8, ...) i32 }

const Counter = struct {
    n: i32,
    fn len(self: &Self) i32 { self.n }
    fn push(self: &mut Self, v: i32) void { self.n = v }
}

fn pick(c: bool) i32 {
    var i = 0
    let x = loop {
        if i == 10 { break i }
        i = i +% 1
        if c and i == 3 { continue }
    }
    while i > 0 { i = i -% 1 }
    var k = Counter { n: 1 }
    k.push(k.len())
    if c { x } else { k.n }
}

pub fn main() i32 {
    unsafe { printf("%d\\n".ptr, pick(true)) }
    0
}
"""
        prog = self.compile(src)
        names = [f.name for f in prog.functions]
        self.assertIn("pick", names)

    @corpus_wide
    def test_corpus_lowers_with_invariants(self):
        """Every run/reject corpus program that passes sema lowers to CIR that
        satisfies the protocol invariants (``Verifier``).  The programs are
        lowered and verified in worker processes (tests/procs.py,
        ``lower_corpus_file``); a failure is raised here, in the program's
        subTest."""
        import os
        fe = _front_end()
        if fe is None:
            self.skipTest("parser/sema not available")
        root = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        paths = []
        for sub in ("run", "reject"):
            d = os.path.join(root, sub)
            if not os.path.isdir(d):
                continue
            for dirpath, _dirs, files in os.walk(d):
                for name in sorted(files):
                    if name.endswith(".charmi") and not charmc_only(os.path.join(dirpath, name)):
                        paths.append(os.path.join(dirpath, name))
        lowered = 0
        for path, get in each_result(lower_corpus_file, sorted(paths)):
            stage, exc = get()
            if stage == "front":
                assert exc is not None
                raise exc  # parse/resolve/sema raised: outside any subTest, as in a plain loop
            if stage == "skip":
                continue
            with self.subTest(path=os.path.relpath(path, root)):
                if exc is not None:
                    raise exc
                lowered += 1
        if len(paths) > 0:
            self.assertGreater(lowered, 0)


def lower_corpus_file(path: str) -> tuple[str, BaseException | None]:
    """One program of ``test_corpus_lowers_with_invariants`` (in a worker
    process): ("skip", None) if it does not pass parse/sema, ("front", exc)
    if they raised, else ("lowered", exc): lowered, checked by the
    ``Verifier`` and formatted, exc what that raised (None: it passed).
    The assertions are those of a ``unittest.TestCase``, so their messages
    are the test's own."""
    fe = _front_end()
    assert fe is not None
    parser, resolve, sema = fe
    try:
        with open(path, encoding="utf-8") as fh:
            text = fh.read()
        diags = Diagnostics()
        src = SourceFile(path, text)
        module = parser.parse(src, diags)
        if diags.has_errors:
            return "skip", None
        scope = resolve.resolve(module, diags)
        hprog = sema.check(module, scope, diags)
        if diags.has_errors:
            return "skip", None
    except Exception as exc:
        return "front", exc
    tc = unittest.TestCase()
    try:
        prog = lower.lower_program(hprog, diags)
        tc.assertFalse(diags.has_errors)
        for f in prog.functions:
            Verifier(tc, f).run()
        cir.format_program(prog)
    except Exception as exc:
        return "lowered", exc
    return "lowered", None

if __name__ == "__main__":
    unittest.main()
