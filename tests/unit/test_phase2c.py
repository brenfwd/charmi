"""Unit tests for slice 2c (`for` loops and `defer`).

Covers sema's HIR for `for` (``HFor`` kinds, element types, binding modes,
the reborrow of a `&mut` iterable, `enumerate()`, diverging heads) and
`defer` (``HDefer``, L010, T024); lowering's CIR (the header / latch / exit
shape, the proven counter increment, the by-value holder with ``TakeElem``
and ``IterEnd`` only on the normal exit, defer copies at every exit in
reverse order interleaved with StorageDead); the checkers' rules for the new
CIR forms (hand-built CIR and whole programs, including a linear array of
more than 256 elements, D-064); codegen of ``TakeElem`` for large elements;
and -O2 results of the new run tests.  Decisions D-079..D-081.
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
extern "c" {
    fn mark(n: i32) i32
}
"""


def front(text: str):
    src = SourceFile("p2c.charmi", textwrap.dedent(TICKET + text))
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


def all_diags(text: str) -> Diagnostics:
    prog, diags = front(text)
    if diags.has_errors:
        return diags
    cprog = lower.lower_program(prog, diags)
    linearity.check_program(cprog, diags)
    borrow.check_program(cprog, diags)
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


def first_for(f: hir.HFunction) -> hir.HFor:
    for e in iter_exprs(f.body):
        if isinstance(e, hir.HFor):
            return e
    raise AssertionError("no HFor")


def mark_calls(fn: cir.Function) -> list[tuple[int, int]]:
    """(block id, marker constant) of every `mark(N)` call, in block order."""
    out = []
    for b in fn.reachable_blocks:
        for inst in b.insts:
            if isinstance(inst, cir.Call) and isinstance(inst.func, cir.ExternFn) and inst.func.name == "mark":
                a = inst.args[0]
                if isinstance(a, cir.Const):
                    out.append((b.id, a.value))
                else:
                    # the argument was copied into a temporary first
                    out.append((b.id, _const_of(fn, b, a)))
    return out


def _const_of(fn: cir.Function, b: cir.BasicBlock, op) -> int:
    for inst in b.insts:
        if isinstance(inst, cir.Assign) and inst.dest == op.place and isinstance(inst.value, cir.Use):
            v = inst.value.operand
            if isinstance(v, cir.Const):
                return v.value
    return -1


# ---------------------------------------------------------------------------
# Sema


class ForSemaTests(unittest.TestCase):
    def test_range_types(self):
        prog = checked(self, """
            fn a() void { for i in 0..3 { let _x = i } }
            fn b(n: u8) void { for i in 0..n { let _x = i } }
            fn c(s: []u32) void { for i in 0..s.len { let _x = i } }
            fn d() void { for i in 250u8..255 { let _x = i } }
            """)
        want = {"a": T.I32, "b": T.U8, "c": T.USIZE, "d": T.U8}
        for name in want:
            h = first_for(fn_named(prog, name))
            self.assertEqual(h.kind, "range")
            self.assertEqual(h.elem, want[name])
            self.assertIsNone(h.iterable)
            self.assertEqual(h.lo.ty, want[name])
            self.assertEqual(h.hi.ty, want[name])
            self.assertEqual(h.kw_span.end - h.kw_span.start, 3)

    def test_element_kinds_and_modes(self):
        prog = checked(self, """
            fn by_value(xs: [3]u32) void { for x in xs { let _y = x } }
            fn view_copy(s: []u32) void { for x in s { let _y = x } }
            fn view_ref(s: []Ticket) void { for t in s { let _y = t.peek() } }
            fn arr_ref(ts: &[2]Ticket) void { for t in ts { let _y = t.peek() } }
            fn mutable(xs: &mut [2]i32) void { for x in xs { *x = 1 } }
            fn string() void { for c in "hi" { let _y = c } }
            """)
        cases = {
            "by_value": ("array", "value", T.U32),
            "view_copy": ("view", "value", T.U32),
            "view_ref": ("view", "ref", T.RefType(fn_named(prog, "view_ref").params[0].ty.elem, False)),
            "arr_ref": ("view", "ref", None),
            "mutable": ("mut", "mut", T.RefType(T.I32, True)),
            "string": ("view", "value", T.U8),
        }
        for name in cases:
            h = first_for(fn_named(prog, name))
            kind, mode, binding = cases[name]
            self.assertEqual((h.kind, h.mode), (kind, mode), name)
            if binding is not None:
                self.assertIsInstance(h.pattern, hir.HPatBind)
                self.assertEqual(h.pattern.local.ty, binding, name)

    def test_mut_place_is_reborrowed(self):
        prog = checked(self, "fn f(xs: &mut [2]i32) i32 { for x in xs { *x = 1 } xs[0] }\n")
        h = first_for(fn_named(prog, "f"))
        it = h.iterable
        self.assertIsInstance(it, hir.HAddrOf)
        self.assertTrue(it.mut)
        self.assertIsInstance(it.place, hir.HDeref)
        self.assertIsInstance(it.place.base, hir.HLocalRef)

    def test_enumerate_index_pattern(self):
        prog = checked(self, "fn f(s: []u8) void { for (i, c) in s.enumerate() { let _a = i let _b = c } }\n")
        h = first_for(fn_named(prog, "f"))
        self.assertIsNotNone(h.index_pat)
        self.assertEqual(h.index_pat.ty, T.USIZE)
        self.assertEqual(h.index_pat.local.ty, T.USIZE)
        self.assertEqual(h.pattern.local.ty, T.U8)

    def test_diverging_head_is_a_never_block(self):
        prog = checked(self, """
            fn a() i32 { for i in 0..(return 2) { let _x = i } }
            fn b() i32 { for x in (return 3) { let _y = x } }
            """)
        for name in ("a", "b"):
            body = fn_named(prog, name).body
            found = [e for e in iter_exprs(body) if isinstance(e, hir.HFor)]
            self.assertEqual(found, [], name)
        cprog = lower_src(self, """
            fn a() i32 { for i in 0..(return 2) { let _x = i } }
            fn b() i32 { for (x, y) in (return 3) { let _y = x } }
            """)
        for f in cprog.functions:
            # Only the head is lowered: no loop header.
            for blk in f.reachable_blocks:
                self.assertIsNone(blk.loop_span)

    def test_range_outside_for_is_t015(self):
        _prog, diags = front("fn f() void { let _r = 0..3 }\n")
        self.assertEqual(codes(diags), ["T015"])

    def test_enumerate_outside_for_has_help(self):
        _prog, diags = front("fn f(xs: [2]u8) void { let _e = xs.enumerate() }\n")
        self.assertEqual(codes(diags), ["N004"])
        self.assertIn("only available as the iterable of a `for` loop", diags.items[0].help)

    def test_refutable_for_pattern(self):
        _prog, diags = front("fn f(xs: [2]u8) void { for 3 in xs { } }\n")
        self.assertEqual(codes(diags), ["T016"])
        self.assertIn("refutable pattern in `for`", diags.items[0].message)


class DeferSemaTests(unittest.TestCase):
    def test_defer_statement(self):
        prog = checked(self, "fn f() void { defer { let _x = 1 } let _y = 2 }\n")
        body = fn_named(prog, "f").body
        self.assertIsInstance(body.stmts[0], hir.HDefer)
        self.assertIsInstance(body.stmts[0].body, hir.HBlock)

    def test_l010_names_and_values(self):
        _prog, diags = front("""
            fn f(p: Ticket) u32 {
                let t = Ticket.new(1)
                defer { let _a = t.id }
                defer { let _b = Ticket.new(2).redeem() }
                defer { let _c = &p }
                t.redeem() +% p.redeem()
            }
            """)
        self.assertEqual(codes(diags), ["L010", "L010", "L010"])
        msgs = [d.message for d in diags.items]
        self.assertIn("`defer` block mentions the linear value `t`", msgs)
        self.assertIn("`defer` block mentions a linear value of type `Ticket`", msgs)
        self.assertIn("`defer` block mentions the linear value `p`", msgs)
        for d in diags.items:
            self.assertEqual([l.message for l in d.secondary], ["in this `defer`"])

    def test_free_values_and_references_allowed(self):
        checked(self, """
            fn f(n: &mut u32) u32 {
                let t = Ticket.new(1)
                {
                    let r = &t
                    defer { let _a = r.peek() }
                }
                defer { *n = *n +% 1 }
                t.redeem()
            }
            """)

    def test_nested_defer_reports_once(self):
        _prog, diags = front("""
            fn f() u32 {
                let t = Ticket.new(1)
                defer { defer { let _a = t.id } }
                t.redeem()
            }
            """)
        self.assertEqual(codes(diags), ["L010"])

    def test_t024(self):
        _prog, diags = front("""
            fn f(o: ?u32) ?u32 {
                defer { return None }
                defer { let _x = o? }
                for i in 0..2 {
                    defer { if i == 0 { break } else { continue } }
                    defer { for j in 0..2 { if j == 0 { continue } break } }
                }
                Some(1)
            }
            """)
        self.assertEqual(codes(diags), ["T024", "T024", "T024", "T024"])


# ---------------------------------------------------------------------------
# Lowering


class ForLowerTests(unittest.TestCase):
    def test_range_loop_shape(self):
        prog = lower_src(self, "fn f(n: u32) u32 { var s: u32 = 0 for i in 0..n { s = s +% i } s }\n")
        fn = fn_named(prog, "f")
        headers = [b for b in fn.reachable_blocks if b.loop_span is not None]
        self.assertEqual(len(headers), 1)
        h = headers[0]
        self.assertIsInstance(h.term, cir.Branch)
        # The increment is the proven `add` (D-079), never `add_wrap`.
        incs = []
        for b in fn.reachable_blocks:
            for inst in b.insts:
                if (isinstance(inst, cir.Assign) and isinstance(inst.value, cir.BinOp)
                        and inst.value.op == "add"):
                    incs.append((b, inst))
        self.assertEqual(len(incs), 1)
        latch, inc = incs[0]
        self.assertEqual(inc.value.rhs, cir.Const(1, T.U32))
        self.assertIs(latch.term.target, h)
        exits = [b for b in fn.reachable_blocks if b.merge_span == h.loop_span and b.loop_span is None]
        self.assertEqual(len(exits), 1)

    def test_continue_goes_to_latch(self):
        prog = lower_src(self, """
            fn f(n: u32) u32 {
                var s: u32 = 0
                for i in 0..n {
                    if i == 2 { continue }
                    s = s +% i
                }
                s
            }
            """)
        fn = fn_named(prog, "f")
        latch = None
        for b in fn.reachable_blocks:
            for inst in b.insts:
                if isinstance(inst, cir.Assign) and isinstance(inst.value, cir.BinOp) and inst.value.op == "add":
                    latch = b
        self.assertIsNotNone(latch)
        preds = fn.predecessors()[latch.id]
        self.assertEqual(len(preds), 2)  # the body's end and the `continue`

    def test_by_value_holder_and_iter_end(self):
        prog = lower_src(self, """
            fn f(ts: [2]Ticket, stop: bool) u32 {
                var s: u32 = 0
                for t in ts {
                    s = s +% t.redeem()
                    if stop { break }
                }
                s
            }
            """)
        fn = fn_named(prog, "f")
        holders = [l for l in fn.locals if l.kind == "user" and l.note is not None]
        self.assertEqual(len(holders), 1)
        holder = holders[0]
        self.assertEqual(holder.name, "ts")
        takes = []
        ends = []
        for b in fn.reachable_blocks:
            for inst in b.insts:
                if isinstance(inst, cir.Assign) and isinstance(inst.value, cir.TakeElem):
                    takes.append(inst)
                    self.assertEqual(inst.value.place, cir.Place(holder.id))
                if isinstance(inst, cir.IterEnd):
                    ends.append(b)
        self.assertEqual(len(takes), 1)
        self.assertEqual(len(ends), 1)
        # IterEnd is only on the header's exit edge, not on the `break` path.
        header = [b for b in fn.reachable_blocks if b.loop_span is not None][0]
        self.assertIs(header.term.else_, ends[0])

    def test_copyable_array_uses_a_temp_holder(self):
        prog = lower_src(self, "fn f(xs: [3]u32) u32 { var s: u32 = 0 for x in xs { s = s +% x } s }\n")
        fn = fn_named(prog, "f")
        for b in fn.reachable_blocks:
            for inst in b.insts:
                self.assertNotIsInstance(inst, cir.IterEnd)
                if isinstance(inst, cir.Assign) and isinstance(inst.value, cir.TakeElem):
                    self.assertEqual(fn.locals[inst.value.place.local].kind, "temp")

    def test_mut_loop_reborrows_each_iteration(self):
        prog = lower_src(self, "fn f(xs: &mut [2]i32) void { for x in xs { *x = 1 } }\n")
        fn = fn_named(prog, "f")
        refs = []
        for b in fn.reachable_blocks:
            for inst in b.insts:
                if isinstance(inst, cir.Assign) and isinstance(inst.value, cir.IndexRef):
                    refs.append((b, inst))
                    self.assertEqual(inst.value.ty, T.RefType(T.I32, True))
                    self.assertIsInstance(inst.value.ptr, cir.Move)
        self.assertEqual(len(refs), 1)


class DeferLowerTests(unittest.TestCase):
    def test_copies_at_every_exit_in_reverse_order(self):
        prog = lower_src(self, """
            fn f(a: bool, b: bool) i32 {
                defer { let _ = unsafe { mark(1) } }
                defer { let _ = unsafe { mark(2) } }
                if a { return 0 }
                for i in 0..3 {
                    defer { let _ = unsafe { mark(3) } }
                    if b { continue }
                    if i == 1 { break }
                }
                5
            }
            """)
        fn = fn_named(prog, "f")
        seq = [v for _b, v in mark_calls(fn)]
        # return: 2 1; loop body end: 3; continue: 3; break: 3; normal end: 2 1
        self.assertEqual(sorted(seq), [1, 1, 2, 2, 3, 3, 3])
        # In each exit block the later defer runs first.
        by_block: dict[int, list[int]] = {}
        for bid, v in mark_calls(fn):
            by_block.setdefault(bid, []).append(v)
        pairs = [vs for vs in by_block.values() if 1 in vs or 2 in vs]
        for vs in pairs:
            self.assertEqual(vs, [2, 1])

    def test_interleaved_with_storage_dead(self):
        prog = lower_src(self, """
            fn f() void {
                let a = 1
                defer { let _ = unsafe { mark(a) } }
                let b = 2
                let _c = b
            }
            """)
        fn = fn_named(prog, "f")
        events = []
        for blk in fn.reachable_blocks:
            for inst in blk.insts:
                if isinstance(inst, cir.StorageDead):
                    events.append("dead " + str(fn.locals[inst.local].name))
                elif isinstance(inst, cir.Call):
                    events.append("defer")
        # `_c` and `b` (declared after the defer) end first, then the defer
        # runs while `a` is live, then `a` ends.
        self.assertEqual(events[-4:], ["dead _c", "dead b", "defer", "dead a"])

    def test_try_runs_defers(self):
        prog = lower_src(self, """
            fn f(o: ?u32) ?u32 {
                defer { let _ = unsafe { mark(7) } }
                let v = o?
                Some(v)
            }
            """)
        fn = fn_named(prog, "f")
        self.assertEqual([v for _b, v in mark_calls(fn)], [7, 7])


# ---------------------------------------------------------------------------
# Checkers on hand-built CIR


def _span() -> Span:
    return Span(SourceFile("hand.charmi", "x\n"), 0, 1)


TK = T.StructType("Tk", declared_linear=True)
TK.fields = [T.StructField("id", T.U32)]


def _holder_fn(with_end: bool) -> cir.Function:
    """holder = move param; x = take_elem holder[0]; consume x; [iter_end];
    storage_dead holder."""
    arr = T.ArrayType(TK, 1)
    b = cir.FunctionBuilder("h", "h", T.VOID)
    p = b.new_local(arr, "param", name="ts")
    h = b.new_local(arr, "user", name="ts")
    h.note = "holder"
    x = b.new_local(TK, "user", name="t")
    b.emit(cir.StorageLive(h.id, _span()))
    b.emit(cir.Assign(cir.Place(h.id), cir.Use(cir.Move(cir.Place(p.id))), _span()))
    b.emit(cir.StorageLive(x.id, _span()))
    b.emit(cir.Assign(cir.Place(x.id), cir.TakeElem(cir.Place(h.id), cir.Const(0, T.USIZE)), _span()))
    b.emit(cir.Destructure(cir.Place(x.id), _span()))
    b.emit(cir.StorageDead(x.id, _span()))
    if with_end:
        b.emit(cir.IterEnd(cir.Place(h.id), _span()))
    b.emit(cir.StorageDead(h.id, _span()))
    b.emit(cir.StorageDead(p.id, _span()))
    b.terminate(cir.Return(None, _span()))
    return b.fn


class CheckerTests(unittest.TestCase):
    def test_take_elem_keeps_holder_live_until_iter_end(self):
        diags = Diagnostics()
        linearity.check_function(_holder_fn(True), diags)
        self.assertEqual(codes(diags), [])
        diags = Diagnostics()
        linearity.check_function(_holder_fn(False), diags)
        self.assertEqual(codes(diags), ["L001"])
        self.assertIn("holder", diags.items[0].notes)
        self.assertIsNone(diags.items[0].help)

    def test_iter_end_of_a_part_is_a_contract_violation(self):
        fn = _holder_fn(True)
        for inst in fn.blocks[0].insts:
            if isinstance(inst, cir.IterEnd):
                inst.place = inst.place.index(0)
        with self.assertRaises(ValueError):
            linearity.check_function(fn, Diagnostics())

    def test_borrow_checker_accepts_new_forms(self):
        diags = Diagnostics()
        borrow.check_function(_holder_fn(True), diags)
        self.assertEqual(codes(diags), [])

    def test_take_elem_carries_the_holders_loans(self):
        diags = all_diags("""
            fn f() i32 {
                var x = 1
                let a = [&x, &x]
                for r in a {
                    x = 2
                    let _ = *r
                }
                0
            }
            """)
        self.assertEqual(codes(diags), ["B002"])

    def test_big_linear_array_is_consumed_by_a_loop(self):
        elems = ", ".join("Ticket.new(" + str(i) + ")" for i in range(300))
        good = """
            fn all(ts: [300]Ticket) u32 {
                var s: u32 = 0
                for t in ts { s = s +% t.redeem() }
                s
            }
            fn main_like() u32 { all([""" + elems + """]) }
            """
        self.assertEqual(codes(all_diags(good)), [])
        bad = good.replace("for t in ts { s = s +% t.redeem() }",
                           "for t in ts { s = s +% t.redeem() if s > 3 { break } }")
        self.assertEqual(codes(all_diags(bad)), ["L001"])
        early = good.replace("for t in ts { s = s +% t.redeem() }",
                             "for t in ts { if t.id == 1 { return t.redeem() } s = s +% t.redeem() }")
        self.assertEqual(codes(all_diags(early)), ["L001"])


# ---------------------------------------------------------------------------
# Codegen


class CodegenTests(unittest.TestCase):
    def test_take_elem_of_large_elements_stays_in_memory(self):
        prog = lower_src(self, """
            fn f(xs: [3][100]u8) u32 {
                var s: u32 = 0
                for row in xs { s = s +% (row[0] as u32) }
                s
            }
            """)
        ir_text = codegen.generate(prog, codegen.Options())
        mod = codegen.parse_and_verify(ir_text)
        self.assertIsNotNone(mod)
        self.assertIn("llvm.memmove", ir_text)


class OptimizedRunTests(unittest.TestCase):
    """The phase-2c run tests print the same at -O2 as their expect-output
    (the harness builds at -O0), and their HIR is valid."""

    FILES = ["for_ranges", "for_arrays", "defer_order", "defer_with_linear", "defer_through_refs",
             "defer_nested_loops", "for_head_forms"]

    def test_hir_is_valid(self):
        for name in self.FILES:
            path = os.path.join(ROOT, "tests", "run", name + ".charmi")
            with open(path, encoding="utf-8") as fh:
                text = fh.read()
            src = SourceFile(path, text)
            diags = Diagnostics()
            module = parser.parse(src, diags)
            scope = resolve.resolve(module, diags)
            prog = sema.check(module, scope, diags)
            self.assertFalse(diags.has_errors, diags.render("short"))
            self.assertEqual(HirValidator().program(prog), [], name)

    def test_o2_matches_expectations(self):
        sys.path.insert(0, os.path.join(ROOT, "tests"))
        try:
            import run_tests
        finally:
            sys.path.pop(0)
        with tempfile.TemporaryDirectory() as tmp:
            for name in self.FILES:
                path = os.path.join(ROOT, "tests", "run", name + ".charmi")
                with open(path, encoding="utf-8") as fh:
                    exp = run_tests.parse_expectations(fh.read())
                exe = os.path.join(tmp, name)
                build = subprocess.run([sys.executable, "-m", "charmi0", "build", path, "-O2", "-o", exe],
                                       cwd=ROOT, capture_output=True, text=True)
                self.assertEqual(build.returncode, 0, build.stderr)
                proc = subprocess.run([exe], capture_output=True, text=True)
                self.assertEqual(proc.stdout, exp.output, name)
                self.assertEqual(proc.returncode, exp.exit_code, name)


if __name__ == "__main__":
    unittest.main()
