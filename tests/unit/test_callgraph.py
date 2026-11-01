"""Unit tests for phase 3d: the call graph, recursion and stack bounds
(spec 5.5, 7.1, 8.1 steps 6 and 8, 8.3; decisions D-127..D-131).

Covers ``callgraph.build`` (direct, extern and indirect edges, address-taken
functions, closures, calls in ``unsafe`` blocks), ``sccs``, P006 (rejected
and accepted cycles, one error per group, the closing call, the notes),
sema of ``@recursive(max_depth = N)`` and ``@stack_hint(N)`` (the set gets
``StackExhausted``, T032 / T001 / T015), the lowered prologue, codegen
(thread-local counts, the restore at every ``ret``, ``main`` setting the
stack limit, ``"warn-stack-size"``), the frame sizes LLVM reports and the
cross-check of that method against ``llc -stack-size-section`` and the
emitted assembly, the bounds (``compute_bounds`` on given frames, P007 and
its notes), the stack-pointer test at run time, ``--main-stack`` /
``[package] main-stack``.
"""

from __future__ import annotations

import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest

from charmi0 import callgraph, cir, codegen, driver, lower, project
from charmi0 import types as T
from charmi0 import __main__ as cli
from charmi0.diagnostics import Diagnostics, SourceFile

from tests.unit.test_phase2b import checked, fn_named, front, insts, lower_src

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def graph_of(tc: unittest.TestCase, text: str) -> callgraph.CallGraph:
    return callgraph.build(lower_src(tc, text))


def edge_names(g: callgraph.CallGraph, fn: str) -> list[str]:
    for i in range(len(g.functions)):
        if g.functions[i].name == fn:
            return [e.callee.name for e in g.edges[i]]
    raise AssertionError(f"no function {fn}")


def edge(g: callgraph.CallGraph, caller: str, callee: str) -> callgraph.Edge:
    for i in range(len(g.functions)):
        if g.functions[i].name == caller:
            for e in g.edges[i]:
                if e.callee.name == callee:
                    return e
    raise AssertionError(f"no edge {caller} -> {callee}")


def p006(text: str) -> Diagnostics:
    """The front end, lowering and the call graph check."""
    prog, diags = front(text)
    assert not diags.has_errors, diags.render("short")
    cprog = lower.lower_program(prog, diags)
    callgraph.check_program(cprog, diags)
    return diags


def codes(diags: Diagnostics) -> list[tuple[str, int]]:
    return sorted(diags.codes())


def write_program(directory: str, name: str, text: str) -> str:
    path = os.path.join(directory, name)
    with open(path, "w", encoding="utf-8") as f:
        f.write(textwrap.dedent(text))
    return path


# ---------------------------------------------------------------------------
# The graph


class GraphTests(unittest.TestCase):
    def test_direct_extern_and_indirect_edges(self):
        g = graph_of(self, """
            extern "c" { fn puts(s: *u8) i32 }
            fn inc(x: u32) u32 { x +% 1 }
            fn dec(x: u32) u32 { x -% 1 }
            fn wide(x: u64) u64 { x }
            fn unused(x: u32) u32 { x }
            fn apply(f: fn(u32) u32, x: u32) u32 { f(x) }
            pub fn main() i32 {
                unsafe { puts("hi".ptr) }
                let a = apply(inc, 1) +% apply(dec, 2)
                let w: fn(u64) u64 = wide
                let b = w(3)
                0
            }
            """)
        self.assertEqual(edge_names(g, "main"), ["puts", "apply", "wide"])
        # `unused` is never taken as a value: not a candidate of `f(x)`; nor
        # is `wide`, taken with another type.
        self.assertEqual(edge_names(g, "apply"), ["inc", "dec"])
        e = edge(g, "apply", "inc")
        self.assertTrue(e.first.indirect)
        self.assertEqual(str(e.first.via), "fn(u32) u32")
        self.assertIsNotNone(e.first.taken_at)
        # `w(3)` calls through a local: indirect, and only `wide` matches.
        taken = sorted(a.fn.name for a in g.taken)
        self.assertEqual(taken, ["dec", "inc", "wide"])
        self.assertTrue(edge(g, "main", "puts").has_unsafe)
        self.assertFalse(edge(g, "main", "apply").has_unsafe)

    def test_closures(self):
        g = graph_of(self, """
            fn run(f: fn(u32) u32) u32 { f(1) }
            pub fn main() i32 {
                let k: u32 = 5
                let add = fn |k| (x: u32) u32 { x +% k }
                let double = fn || (x: u32) u32 { x *% 2 }
                let a = add(1) +% run(double)
                0
            }
            """)
        main_callees = edge_names(g, "main")
        self.assertEqual(len(main_callees), 2)
        self.assertTrue(main_callees[0].startswith("{closure"))  # the closure's call function, direct
        self.assertEqual(main_callees[1], "run")
        run_callees = edge_names(g, "run")
        self.assertEqual(len(run_callees), 1)  # the non-capturing closure converted to `fn`
        self.assertTrue(run_callees[0].startswith("{closure"))
        self.assertNotEqual(run_callees[0], main_callees[0])

    def test_calls_in_unsafe_blocks_are_marked(self):
        cprog = lower_src(self, """
            fn f(n: u32) u32 { n }
            fn g(n: u32) u32 {
                defer { f(1) }
                unsafe {
                    if n == 0 { return f(2) }
                    f(3)
                }
            }
            pub fn main() i32 { 0 }
            """)
        calls = [i for i in insts(fn_named(cprog, "g")) if isinstance(i, cir.Call)]
        # f(2), the defer's f(1) at that `return` (written outside the
        # block), f(3), the defer's f(1) at the end.
        flags = [(c.args[0].value, c.in_unsafe) for c in calls]
        self.assertEqual(flags, [(2, True), (1, False), (3, True), (1, False)])
        self.assertIn("(unsafe block)", cir.format_program(cprog))

    def test_closures_in_unsafe_code(self):
        # The `unsafe` context is lexical (sema): a closure written inside
        # an `unsafe` block or fn makes its calls in `unsafe` code.
        cprog = lower_src(self, """
            fn f(n: u32) u32 { n }
            fn g() u32 {
                let a = unsafe { (fn || () u32 { f(1) })() }
                let b = (fn || () u32 { f(2) })()
                a +% b
            }
            unsafe fn h() u32 { (fn || () u32 { f(3) })() }
            pub fn main() i32 { 0 }
            """)
        flags = []
        for fn in cprog.functions:
            for i in insts(fn):
                if isinstance(i, cir.Call) and i.func is not None and i.func.name == "f":
                    flags.append((i.args[0].value, i.in_unsafe))
        self.assertEqual(sorted(flags), [(1, True), (2, False), (3, True)])

    def test_sccs_reverse_topological(self):
        succ = [[1], [2, 0], [3], [], [4], [4, 0]]
        comps = callgraph.sccs(6, succ)
        self.assertEqual(comps, [[3], [2], [0, 1], [4], [5]])
        self.assertTrue(callgraph.is_cyclic([0, 1], succ))
        self.assertTrue(callgraph.is_cyclic([4], succ))
        self.assertFalse(callgraph.is_cyclic([3], succ))

    def test_deep_chain_is_iterative(self):
        n = 20000
        succ = [[i + 1] for i in range(n - 1)] + [[0]]
        comps = callgraph.sccs(n, succ)
        self.assertEqual(len(comps), 1)
        self.assertEqual(len(comps[0]), n)


# ---------------------------------------------------------------------------
# P006


class RecursionTests(unittest.TestCase):
    def test_rejected_cycles(self):
        diags = p006("""
            fn f(n: u32) u32 {
                if n == 0 { return 0 }
                f(n - 1)
            }
            fn a(n: u32) u32 { b(n) }
            fn b(n: u32) u32 {
                if n == 0 { return 0 }
                let x = a(n - 1)
                let y = b(n - 1)
                x +% y
            }
            pub fn main() i32 { (f(3) +% a(2)).truncate(i32) }
            """)
        # One error per group of functions that recurse together, at the
        # call closing the cycle through its first function: `b` calls `a`.
        self.assertEqual(codes(diags), [("P006", 4), ("P006", 9)])
        msgs = [d for d in diags.items if d.code == "P006"]
        self.assertEqual(msgs[0].message, "recursion in safe code: `f` calls itself")
        self.assertEqual(msgs[1].message, "recursion in safe code: `a` -> `b` -> `a`")
        self.assertEqual(msgs[1].notes[0], "the cycle: `a` -> `b` -> `a`")
        self.assertIn("`a` calls `b` at p2b.charmi:6:20", msgs[1].notes[1])
        self.assertIn("`b` calls `a` at p2b.charmi:9:13", msgs[1].notes[2])
        self.assertEqual(msgs[1].secondary[0].message, "`a` calls `b`")
        self.assertIn("@recursive(max_depth = N)", msgs[1].help or "")

    def test_through_fn_values(self):
        diags = p006("""
            fn apply(f: fn(u32) u32, x: u32) u32 { f(x) }
            fn step(x: u32) u32 {
                if x == 0 { return 0 }
                apply(step, x - 1)
            }
            pub fn main() i32 { step(3).truncate(i32) }
            """)
        self.assertEqual(codes(diags), [("P006", 5)])
        d = diags.items[0]
        self.assertIn("calls a `fn(u32) u32` value", d.notes[1])
        self.assertIn("which may be `step`", d.notes[1])

    def test_address_taken_label_is_the_name(self):
        # The label "the address of `f` is taken here" underlines the name
        # (in a tail expression too), not the block or the closing brace.
        diags = p006("""
            fn get() fn(u32) u32 {
                f
            }
            fn f(x: u32) u32 {
                if x == 0 { return 0 }
                get()(x -% 1)
            }
            fn pick(b: bool) fn(u64) u64 {
                if b { walk } else { leaf }
            }
            fn leaf(n: u64) u64 { n }
            fn walk(n: u64) u64 {
                if n == 0 { return 0 }
                pick(true)(n - 1) +% 1
            }
            pub fn main() i32 { (f(1) as u64 +% walk(2)).truncate(i32) }
            """)
        self.assertEqual(codes(diags), [("P006", 7), ("P006", 15)])
        spots = []
        for d in diags.items:
            lab = d.secondary[-1]
            self.assertIn("is taken here", lab.message)
            spots.append((lab.span.line, lab.span.col, lab.span.end - lab.span.start))
        self.assertEqual(spots, [(3, 5, 1), (10, 12, 4)])

    def test_long_cycle_notes_are_capped(self):
        n = 40
        lines = []
        for i in range(n):
            nxt = (i + 1) % n
            lines.append(f"fn g{i}(x: u32) u32 {{ if x == 0 {{ return 0 }} g{nxt}(x - 1) }}")
        lines.append("pub fn main() i32 { g0(1).truncate(i32) }")
        diags = p006("\n".join(lines) + "\n")
        self.assertEqual([c for c, _ in diags.codes()], ["P006"])
        d = diags.items[0]
        omitted = n - callgraph.MAX_PATH_STEPS + 1
        self.assertEqual(len(d.notes), 1 + callgraph.MAX_PATH_STEPS)
        self.assertIn(f"... {omitted} more calls in the cycle ...", d.notes)
        self.assertIn(f"... ({omitted} more)", d.notes[0])
        self.assertTrue(d.notes[0].endswith("`g37` -> `g38` -> `g39` -> `g0`"), d.notes[0])
        self.assertLessEqual(len(d.secondary), callgraph.MAX_PATH_STEPS)

    def test_accepted_cycles(self):
        diags = p006("""
            unsafe fn u(n: u32) u32 {
                if n == 0 { return 0 }
                v(n - 1)
            }
            fn v(n: u32) u32 { unsafe { u(n) } }
            @recursive(max_depth = 4)
            fn r(n: u32) !u32 {
                if n == 0 { return Ok(0) }
                s(n - 1)
            }
            fn s(n: u32) !u32 { r(n) }
            fn blk(n: u32) u32 {
                if n == 0 { return 0 }
                unsafe { blk(n - 1) }
            }
            fn apply(f: fn(u32) u32, x: u32) u32 { f(x) }
            fn leaf(x: u32) u32 { x }
            pub fn main() i32 {
                let a = apply(leaf, 1)
                0
            }
            """)
        self.assertEqual(codes(diags), [])

    def test_failed_sema_skips_the_check(self):
        # The driver lowers only programs sema accepted: a recursive body
        # with a type error reports only that error.
        d = Diagnostics()
        with tempfile.TemporaryDirectory() as tmp:
            path = write_program(tmp, "x.charmi", """
                fn f(n: u32) u32 { f(n) +% true }
                pub fn main() i32 { 0 }
                """)
            driver.compile_file(path, driver.Options(check_only=True), d)
        self.assertEqual([c for c, _ in d.codes()], ["T007"])


# ---------------------------------------------------------------------------
# Sema and lowering of `@recursive` / `@stack_hint`


RECURSIVE = """
extern "c" {
    @stack_hint(2048)
    fn puts(s: *u8) i32
}
const Limit = enum { StackExhausted, Other }
const DEPTH = 6
@recursive(max_depth = DEPTH)
fn down(n: u32) !u32 {
    if n == 0 { return Err(error.Bottom) }
    let v = down(n - 1)?
    Ok(v)
}
@recursive(max_depth = 3)
fn explicit(n: u32) Limit!u32 {
    if n == 0 { return Ok(0) }
    explicit(n - 1)
}
pub fn main() i32 {
    if down(2).is_ok() and explicit(1).is_ok() { unsafe { puts("x".ptr) } }
    0
}
"""


class SemaTests(unittest.TestCase):
    def test_inferred_set_gets_stack_exhausted(self):
        prog = checked(self, RECURSIVE)
        down = fn_named(prog, "down")
        self.assertEqual(down.max_depth, 6)
        self.assertIsNotNone(down.recursive_span)
        es = down.ret.args[1]
        self.assertEqual([v.name for v in es.variants], ["StackExhausted", "Bottom"])
        self.assertEqual(fn_named(prog, "explicit").max_depth, 3)
        self.assertEqual(fn_named(prog, "main").max_depth, 0)
        self.assertEqual([(e.name, e.stack_hint) for e in prog.externs], [("puts", 2048)])

    def test_rules(self):
        _prog, diags = front("""
            const E = enum { Other }
            @recursive(max_depth = 2)
            fn a(n: u32) E!u32 { Ok(n) }
            @recursive(max_depth = 2)
            fn b(n: u32) ?u32 { None }
            @recursive(max_depth = 99999999999)
            fn c(n: u32) !u32 { Ok(n) }
            @recursive(2)
            fn d(n: u32) !u32 { Ok(n) }
            pub fn main() i32 { 0 }
            """)
        self.assertEqual(codes(diags), [("T001", 9), ("T032", 4), ("T032", 6), ("T032", 7)])
        msgs = sorted(d.message for d in diags.items)
        self.assertIn("the error type `E` of a `@recursive` function has no variant `StackExhausted`", msgs)
        self.assertIn("a `@recursive` function must return an error union, not `?u32`", msgs)

    def test_set_conflict_with_a_payload_is_t030(self):
        # `StackExhausted` comes first, payload-less; a widened enum
        # bringing one with a payload conflicts (D-124's T030).
        _prog, diags = front("""
            const E = enum { StackExhausted(u32) }
            fn g() E!u32 { Ok(1) }
            @recursive(max_depth = 2)
            fn f() !u32 {
                let v = g()?
                Ok(v)
            }
            pub fn main() i32 { 0 }
            """)
        self.assertEqual(codes(diags), [("T030", 6)])

    def test_prologue(self):
        cprog = lower_src(self, RECURSIVE)
        down = fn_named(cprog, "down")
        self.assertEqual(down.max_depth, 6)
        entry = down.entry
        self.assertIsInstance(entry.insts[0], cir.Assign)
        self.assertEqual(entry.insts[0].value, cir.EnterRecursion(6))
        self.assertIsInstance(entry.term, cir.Branch)
        fail = entry.term.else_
        self.assertEqual([type(i).__name__ for i in fail.insts],
                         ["Assign", "Assign", "StorageDead"])
        made = fail.insts[0].value
        self.assertIsInstance(made, cir.MakeEnum)
        self.assertEqual(made.ty.variants[made.variant].name, "StackExhausted")
        self.assertIsInstance(fail.term, cir.Return)
        text = cir.format_function(down)
        self.assertTrue(text.startswith("@recursive(max_depth = 6) fn @charmi.down"))
        self.assertIn("enter_recursion (max_depth 6)", text)
        self.assertIn("@stack_hint(2048) extern", cir.format_program(cprog))
        self.assertEqual(cprog.externs[0].stack_hint, 2048)


# ---------------------------------------------------------------------------
# Run-time roots and reachability (phase 4i, decisions D-207)


def reachable_names(cprog: cir.Program) -> list[str]:
    return [f.name for f in cprog.functions if f.reachable]


class ReachabilityTests(unittest.TestCase):
    def test_roots(self):
        cprog = lower_src(self, """
            pub fn lib() i32 { 1 }
            fn helper() i32 { 2 }
            pub fn main() i32 { 0 }
            """)
        self.assertEqual([f.name for f in callgraph.run_time_roots(cprog)], ["main"])
        # Without `main`: every `pub` function (a library).
        cprog = lower_src(self, """
            pub fn lib() i32 { helper() }
            fn helper() i32 { 2 }
            fn unused() i32 { 3 }
            const Point = struct {
                x: i32,
                pub fn get(self: &Point) i32 { self.x }
                fn hidden(self: &Point) i32 { self.x }
            }
            """)
        self.assertEqual([f.name for f in callgraph.run_time_roots(cprog)], ["lib", "Point.get"])
        callgraph.build(cprog)
        self.assertEqual(reachable_names(cprog), ["lib", "helper", "Point.get"])
        # `@export` functions are roots (set by hand until phase 6 adds the
        # attribute; `main` sets the flag today).
        cprog = lower_src(self, """
            fn exported() i32 { helper() }
            fn helper() i32 { 2 }
            fn other() i32 { 3 }
            pub fn main() i32 { 0 }
            """)
        fn_named(cprog, "exported").is_export = True
        self.assertEqual([f.name for f in callgraph.run_time_roots(cprog)], ["exported", "main"])
        callgraph.build(cprog)
        self.assertEqual(reachable_names(cprog), ["exported", "helper", "main"])

    def test_generic_instances_are_reached_through_their_callers(self):
        cprog = lower_src(self, """
            pub fn id(comptime T: type, x: T) T { x }
            pub fn twice(x: u8) u8 { id(u8, x) +% id(u8, x) }
            """)
        self.assertEqual([f.name for f in callgraph.run_time_roots(cprog)], ["twice"])
        callgraph.build(cprog)
        self.assertEqual(sorted(reachable_names(cprog)), ["id(T = u8)", "twice"])

    def test_library_without_main(self):
        diags = p006("""
            pub fn walk(n: u32) u32 {
                if n == 0 { return 0 }
                walk(n - 1)
            }
            fn hidden(n: u32) u32 {
                if n == 0 { return 0 }
                hidden(n - 1)
            }
            """)
        self.assertEqual(codes(diags), [("P006", 4)])

    def test_library_roots_include_pub_constant_functions(self):
        # A `pub` constant holding a function lets any client call it: in a
        # library without `main` it is a root, also inside an aggregate and
        # as an associated constant; a private constant's is not (phase 4i
        # review, D-207).
        cprog = lower_src(self, """
            fn rec(n: u32) u32 { if n == 0 { 0 } else { rec(n - 1) +% 1 } }
            fn step(n: u32) u32 { n +% 1 }
            fn hidden(n: u32) u32 { n }
            pub const F: fn(u32) u32 = rec
            pub const Table = struct {
                pub const STEPS: [2]fn(u32) u32 = [step, step]
            }
            const PRIVATE: fn(u32) u32 = hidden
            """)
        self.assertEqual([f.name for f in callgraph.run_time_roots(cprog)], ["rec", "step"])
        diags = Diagnostics()
        callgraph.check_program(cprog, diags)
        self.assertEqual(codes(diags), [("P006", 2)])
        self.assertEqual(sorted(reachable_names(cprog)), ["rec", "step"])
        # With `main`, the constants count only where reachable code uses
        # them (through their `Const`s, as before).
        cprog = lower_src(self, """
            fn rec(n: u32) u32 { if n == 0 { 0 } else { rec(n - 1) +% 1 } }
            pub const F: fn(u32) u32 = rec
            pub fn main() i32 { 0 }
            """)
        self.assertEqual([f.name for f in callgraph.run_time_roots(cprog)], ["main"])

    def test_dump_cir_marks_unreachable_tables(self):
        # `--dump-cir` marks a function table codegen leaves out like an
        # unreachable function (phase 4i review, D-207).
        cprog = lower_src(self, """
            const Named = interface { fn id(self: &Self) u32 }
            const A = struct { pub fn id(self: &A) u32 { 1 } }
            const B = struct { pub fn id(self: &B) u32 { 2 } }
            fn show(n: dyn &Named) u32 { n.id() }
            fn dead_view() u32 {
                let b = B {}
                show(dyn Named(&b))
            }
            pub fn main() i32 {
                let a = A {}
                show(dyn Named(&a)).truncate(i32)
            }
            """)
        callgraph.check_program(cprog, Diagnostics())
        text = cir.format_program(cprog)
        self.assertIn("; not reachable at run time\nvtable @vtable.B.Named = B as Named {", text)
        self.assertIn("\n\nvtable @vtable.A.Named = A as Named {", text)
        self.assertNotIn("; not reachable at run time\nvtable @vtable.A.Named", text)

    def test_only_comptime_calls_are_not_reachable(self):
        cprog = lower_src(self, """
            fn fib(n: u32) u32 {
                if n < 2 { n } else { fib(n - 1) +% fib(n - 2) }
            }
            const F = fib(10)
            pub fn main() i32 { (F +% 1).truncate(i32) }
            """)
        diags = Diagnostics()
        callgraph.check_program(cprog, diags)
        self.assertEqual(diags.codes(), [])
        self.assertEqual(reachable_names(cprog), ["main"])
        self.assertIn("; not reachable at run time\nfn @charmi.fib(", cir.format_program(cprog))
        self.assertNotIn("; not reachable at run time\nfn @main(", cir.format_program(cprog))
        text = codegen.generate(cprog, codegen.Options())
        self.assertNotIn("charmi.fib", text)
        codegen.parse_and_verify(text)

    def test_emit_llvm_has_no_comptime_only_recursion(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = os.path.join(tmp, "out.ll")
            r = subprocess.run([sys.executable, "-m", "charmi0", "build",
                                os.path.join(ROOT, "tests", "run", "comptime_recursion.charmi"),
                                "-o", os.path.join(tmp, "a.out"), "--emit-llvm=" + out],
                               capture_output=True, text=True, cwd=ROOT)
            self.assertEqual(r.returncode, 0, r.stderr)
            with open(out) as f:
                text = f.read()
        self.assertNotIn("charmi.fib", text)  # no `fib` symbol (the format string names it)
        self.assertNotIn("@fib", text)
        self.assertIn('@"charmi:main"', text)

    def test_address_taken_only_at_comptime(self):
        diags = p006("""
            fn rec(n: u32) u32 {
                if n == 0 { return 0 }
                rec(n - 1)
            }
            pub fn main() i32 {
                let x = comptime {
                    let f: fn(u32) u32 = rec
                    f(3)
                }
                x.truncate(i32)
            }
            """)
        self.assertEqual(codes(diags), [])
        # A value comptime code computes that holds the address reaches it.
        diags = p006("""
            fn rec(n: u32) u32 {
                if n == 0 { return 0 }
                rec(n - 1)
            }
            pub fn main() i32 {
                let f: fn(u32) u32 = comptime { rec }
                f(3).truncate(i32)
            }
            """)
        self.assertEqual(codes(diags), [("P006", 4)])

    def test_fn_table_constant_called_from_main(self):
        # A `const` table of `fn` values (frozen, D-140) that `main` calls
        # through: its functions' addresses are taken in `main`, so the
        # recursion through the table is reachable -- P006.
        diags = p006("""
            fn f(n: u32) u32 {
                if n == 0 { return 0 }
                TABLE[1](n - 1)
            }
            fn g(n: u32) u32 { f(n) }
            const TABLE = [f, g]
            pub fn main() i32 { TABLE[0](3).truncate(i32) }
            """)
        self.assertEqual(codes(diags), [("P006", 4)])
        # The same table nothing at run time reads: nothing reachable.
        diags = p006("""
            fn f(n: u32) u32 {
                if n == 0 { return 0 }
                TABLE[1](n - 1)
            }
            fn g(n: u32) u32 { f(n) }
            const TABLE = [f, g]
            pub fn main() i32 { 0 }
            """)
        self.assertEqual(codes(diags), [])

    def test_indirect_candidates_are_reachable_only(self):
        # `huge`'s address is taken only in `unused`, which nothing reaches:
        # the call through `f` cannot reach it, so the bound of `main` no
        # longer includes its frame (it shrinks), and it is not emitted.
        g = synthetic(self, """
            fn small(x: u32) u32 { x }
            fn huge(x: u32) u32 { x +% 1 }
            fn unused() fn(u32) u32 { huge }
            fn call(f: fn(u32) u32) u32 { f(1) }
            pub fn main() i32 { call(small).truncate(i32) }
            """)
        names = [f.name for f in g.functions]
        self.assertEqual(names, ["small", "call", "main"])
        frames = {"charmi.small": 10, "charmi.huge": 100000, "charmi.unused": 5, "charmi.call": 20, "main": 30}
        self.assertEqual(bound_of(g, frames, "main"), 30 + OH + 20 + OH + 10 + OH)
        self.assertEqual(edge_names(g, "call"), ["small"])
        # Taken in reachable code, it is a candidate again.
        g = synthetic(self, """
            fn small(x: u32) u32 { x }
            fn huge(x: u32) u32 { x +% 1 }
            fn pick() fn(u32) u32 { huge }
            fn call(f: fn(u32) u32) u32 { f(1) }
            pub fn main() i32 { (call(small) +% pick()(2)).truncate(i32) }
            """)
        self.assertEqual(bound_of(g, frames, "main"), 30 + OH + 20 + OH + 100000 + OH)

    def test_view_tables_of_reachable_conversions(self):
        g = synthetic(self, """
            const Get = interface { fn get(self: &Self) u32 }
            const A = struct {
                n: u32,
                pub fn get(self: &A) u32 { self.n }
            }
            const B = struct {
                n: u32,
                pub fn get(self: &B) u32 { self.n +% 1 }
            }
            fn via(v: dyn &Get) u32 { v.get() }
            fn unused(b: &B) u32 { via(dyn Get(b)) }
            pub fn main() i32 {
                let a = A { n: 3 }
                via(dyn Get(&a)).truncate(i32)
            }
            """)
        self.assertEqual(edge_names(g, "via"), ["A.get"])
        self.assertNotIn("B.get", [f.name for f in g.functions])
        self.assertEqual(sorted((str(vt.concrete), vt.reachable) for vt in g.prog.vtables),
                         [("A", True), ("B", False)])
        text = codegen.generate(g.prog, codegen.Options())
        self.assertNotIn("charmi.B.get", text)
        codegen.parse_and_verify(text)

    def test_check_and_the_language_server_agree(self):
        # One function computes the roots (`run_time_roots`): `charmi0
        # check` of a library and the language server on it report the
        # same P006, for the recursive `pub` function only.
        from charmi0.lsp import analysis
        text = textwrap.dedent("""\
            pub fn walk(n: u32) u32 {
                if n == 0 { return 0 }
                walk(n - 1)
            }
            fn hidden(n: u32) u32 {
                if n == 0 { return 0 }
                hidden(n - 1)
            }
            """)
        with tempfile.TemporaryDirectory() as tmp:
            path = write_program(tmp, "lib.charmi", text)
            d = Diagnostics()
            driver.compile_file(path, driver.Options(check_only=True), d)
            a = analysis.analyze(path, text)
        want = [(x.code, x.span.start, x.span.end) for x in d.items]
        got = [(x.code, x.span.start, x.span.end) for x in a.diagnostics]
        self.assertEqual([c for c, _, _ in want], ["P006"])
        self.assertEqual(got, want)


# ---------------------------------------------------------------------------
# Codegen


class CodegenTests(unittest.TestCase):
    def test_counts_limit_and_frame_attribute(self):
        cprog = lower_src(self, RECURSIVE)
        text = codegen.generate(cprog, codegen.Options(main_stack=1 << 20))
        self.assertIn('@"charmi:depth:charmi.down" = internal thread_local global i64 0', text)
        self.assertIn('@"charmi:stack_limit" = internal thread_local global i64 0', text)
        # The start-up's thread entry (D-132): limit = its stack pointer - the
        # main thread's 1 MiB, after checking that 1 MiB + the reserve is free.
        start = text[text.index('define internal ptr @"charmi:start"'):]
        start = start[:start.index("\n}\n")]
        self.assertIn('@"llvm.stacksave.p0"()', start)
        self.assertIn(f"i64 {(1 << 20) + codegen.STACK_RESERVE}", start)
        self.assertRegex(start, r'sub i64 %"sp", 1048576\n\s+store i64 %"[^"]*", i64\* @"charmi:stack_limit"')
        main = text[text.index('define internal i32 @"charmi:main"'):]
        self.assertNotIn("stack_limit", main[:main.index("\n}\n")])
        down = text[text.index('@"charmi.down"('):]
        down = down[:down.index("\n}\n")]
        rets = down.count("\n  ret ")
        restores = len(re.findall(r'sub i64 %"[^"]*", 1\n\s+store i64 %"[^"]*", i64\* @"charmi:depth:charmi.down"', down))
        self.assertGreater(rets, 1)
        self.assertEqual(restores, rets)  # every exit restores the count
        for line in text.splitlines():
            if line.startswith("define "):
                self.assertIn('"warn-stack-size"="0"', line)
            if line.startswith("declare "):
                self.assertNotIn("warn-stack-size", line)
        codegen.parse_and_verify(text)

    def test_llvm_fatal_errors_are_reported(self):
        # bpfel has no thread-local storage: LLVM aborts while emitting the
        # object.  The emission runs in a child process, so the compiler
        # survives and reports D002 with LLVM's message (decisions D-130).
        with tempfile.TemporaryDirectory() as tmp:
            path = write_program(tmp, "r.charmi", RECURSIVE)
            r = subprocess.run([sys.executable, "-m", "charmi0", "build", path, "--target", "bpfel",
                                "-o", os.path.join(tmp, "r"), "--error-format=short"],
                               capture_output=True, text=True, cwd=ROOT)
        if "unknown target triple" in r.stderr:
            self.skipTest("llvmlite without the BPF target")
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn("error[D002]: LLVM failure: LLVM stopped with signal 6 while emitting the object: "
                      "LLVM ERROR: Cannot select", r.stderr)

    def test_emission_errors_leave_the_module_alone(self):
        opts = codegen.Options()
        tm = codegen.create_target_machine(opts)
        mod = codegen.parse_and_verify(codegen.generate(lower_src(self, "pub fn main() i32 { 0 }"), opts))
        before = str(mod)
        obj, text = codegen.emit_capturing_stderr(tm, mod)
        self.assertEqual(obj[:4], b"\x7fELF")
        self.assertIn("stack frame size", text)
        self.assertEqual(str(mod), before)  # emitted in the child

    def test_no_runtime_without_recursive_functions(self):
        cprog = lower_src(self, "pub fn main() i32 { 0 }")
        text = codegen.generate(cprog, codegen.Options())
        self.assertNotIn("thread_local", text)
        self.assertNotIn("stack_limit", text)
        # The start-up is there all the same (D-132).
        self.assertIn('define internal ptr @"charmi:start"(ptr', text)
        self.assertIn('define i32 @"main"(i32 %".1", ptr %".2", ptr %".3")', text)  # argc, argv, envp (D-255)
        self.assertIn('define internal i32 @"charmi:main"()', text)


# ---------------------------------------------------------------------------
# Frame sizes (decisions D-130)


SIZES = """
extern "c" { fn write(fd: i32, buf: *u8, n: usize) isize }
fn buffer(seed: u8) isize {
    var buf = [0u8] ** 1000
    buf[0] = seed
    unsafe { write(-1, buf.ptr, 1000) }
}
fn calls(seed: u8) isize { buffer(seed) +% buffer(seed +% 1) }
pub fn main() i32 {
    let r = calls(3)
    if r == 0 { 1 } else { 0 }
}
"""


STACK_ARGS = """
extern "c" { fn getpid() i32 }
fn many(a0: u64, a1: u64, a2: u64, a3: u64, a4: u64, a5: u64, a6: u64, a7: u64, a8: u64, a9: u64,
        a10: u64, a11: u64, a12: u64, a13: u64, a14: u64, a15: u64, a16: u64, a17: u64, a18: u64,
        a19: u64, a20: u64, a21: u64, a22: u64, a23: u64) u64 {
    a0 +% a1 +% a2 +% a3 +% a4 +% a5 +% a6 +% a7 +% a8 +% a9 +% a10 +% a11 +% a12 +% a13 +% a14
        +% a15 +% a16 +% a17 +% a18 +% a19 +% a20 +% a21 +% a22 +% a23
}
fn other(a0: u64, a1: u64, a2: u64, a3: u64, a4: u64, a5: u64, a6: u64, a7: u64, a8: u64, a9: u64,
        a10: u64, a11: u64, a12: u64, a13: u64, a14: u64, a15: u64, a16: u64, a17: u64, a18: u64,
        a19: u64, a20: u64, a21: u64, a22: u64, a23: u64) u64 {
    a0 *% a23
}
pub fn main() i32 {
    let x = unsafe { getpid() }.truncate(u16) as u64
    let f = if x % 2 == 0 { many } else { other }
    let a = f(x, x +% 1, x +% 2, x +% 3, x +% 4, x +% 5, x +% 6, x +% 7, x +% 8, x +% 9, x +% 10,
              x +% 11, x +% 12, x +% 13, x +% 14, x +% 15, x +% 16, x +% 17, x +% 18, x +% 19,
              x +% 20, x +% 21, x +% 22, x +% 23)
    let b = f(a, a, a, a, a, a, a, a, a, a, a, a, a, a, a, a, a, a, a, a, a, a, a, x)
    (a +% b).truncate(i32)
}
"""


def asm_frames(asm: str) -> dict[str, int]:
    """x86-64 assembly: each function's pushes and `subq $N, %rsp` before
    its first call or return (what its prologue allocates)."""
    out: dict[str, int] = {}
    name = ""
    size = 0
    done = True
    for line in asm.splitlines():
        m = re.match(r'^(?:"([^"]+)"|([A-Za-z_.][^":]*)):\s*(#.*)?$', line)
        if m is not None and not line.startswith(".L") and not line.startswith("\t"):
            name = m.group(1) if m.group(1) is not None else m.group(2)
            size = 0
            done = False
            continue
        if done or name == "":
            continue
        ins = line.strip()
        if ins.startswith("pushq"):
            size += 8
        else:
            m2 = re.match(r"subq\s+\$(\d+), %rsp", ins)
            if m2 is not None:
                size += int(m2.group(1))
            elif ins.startswith("call") or ins.startswith("ret") or ins.startswith("jmp"):
                if size > 0:
                    out[name] = size
                done = True
    return out


def capture_assembly(tm, mod) -> str:
    """``tm.emit_assembly(mod)`` without LLVM's frame reports on stderr."""
    sys.stderr.flush()
    saved = os.dup(2)
    with tempfile.TemporaryFile() as out:
        os.dup2(out.fileno(), 2)
        try:
            return tm.emit_assembly(mod)
        finally:
            os.dup2(saved, 2)
            os.close(saved)


class FrameSizeTests(unittest.TestCase):
    def test_parse_reports(self):
        frames: dict[str, int] = {}
        rest = codegen.parse_frame_sizes(
            "warning: <unknown>:0:0: stack frame size (104) exceeds limit (0) in function 'charmi.f'\n"
            "warning: x.charmi:3:0: stack frame size (8) exceeds limit (0) in function 'main'\n"
            "warning: something else\n", frames)
        self.assertEqual(frames, {"charmi.f": 104, "main": 8})
        self.assertEqual(rest, "warning: something else\n")

    def test_frame_table_maps_clones(self):
        prog = cir.Program([], [], [])
        for sym in ("charmi.f", "charmi.f.g", "main"):
            b = cir.FunctionBuilder(sym, sym, T.VOID)
            b.terminate(cir.Return(None))
            b.fn.is_export = True  # roots, as `@export` will make them (D-207)
            prog.functions.append(b.fn)
        g = callgraph.build(prog)
        table = callgraph.frame_table(g, {"charmi.f": 40, "charmi.f.specialized.1": 64,
                                          "charmi.f.g": 8, "charmi.nothing": 999, "main": 16})
        self.assertEqual(table, [64, 8, 16])

    def compile_unoptimized(self, text: str) -> tuple[str, dict[str, int]]:
        """Codegen's IR and the frames LLVM reports without any pass (the
        driver's -O0 -g pipeline)."""
        cprog = lower_src(self, text)
        from charmi0 import ranges
        ranges.check_program(cprog, Diagnostics())
        opts = codegen.Options()
        ir_text = codegen.generate(cprog, opts)
        tm = codegen.create_target_machine(opts)
        mod = codegen.parse_and_verify(ir_text)
        _obj, report = codegen.emit_capturing_stderr(tm, mod)
        frames: dict[str, int] = {}
        codegen.parse_frame_sizes(report, frames)
        return ir_text, frames

    def test_reported_frames_match_llc_stack_sizes(self):
        # The method of spec 5.5 is LLVM's `.stack_sizes` section, which
        # llvmlite's target machine cannot emit; the system `llc` can (on
        # codegen's own IR text: LLVM 22's printed IR uses attributes LLVM
        # 21 does not know).  Without passes both give the same frames.
        llc = shutil.which("llc")
        readobj = shutil.which("llvm-readobj")
        if llc is None or readobj is None or platform.machine() not in ("x86_64", "AMD64"):
            self.skipTest("needs llc and llvm-readobj on x86-64")
        ir_text, frames = self.compile_unoptimized(SIZES)
        with tempfile.TemporaryDirectory() as tmp:
            ll = os.path.join(tmp, "m.ll")
            obj = os.path.join(tmp, "m.o")
            with open(ll, "w", encoding="utf-8") as f:
                f.write(ir_text)
            r = subprocess.run([llc, "-O0", "-stack-size-section", "-filetype=obj", ll, "-o", obj],
                               capture_output=True, text=True)
            if r.returncode != 0:
                self.skipTest("the system llc cannot read codegen's IR: " + r.stderr[:200])
            r = subprocess.run([readobj, "--stack-sizes", obj], capture_output=True, text=True)
        names = re.findall(r"Functions: \[([^\]]*)\]", r.stdout)
        sizes = re.findall(r"Size: 0x([0-9A-Fa-f]+)", r.stdout)
        llc_frames: dict[str, int] = {}
        for i in range(len(names)):
            if int(sizes[i], 16) > 0:
                llc_frames[names[i]] = int(sizes[i], 16)
        self.assertEqual(set(frames), {"charmi.buffer", "charmi.calls", "charmi:main", "charmi:start", "main"})
        self.assertEqual(frames, llc_frames)

    def test_reported_frames_match_the_assembly(self):
        if platform.machine() not in ("x86_64", "AMD64"):
            self.skipTest("reads x86-64 assembly")
        cprog = lower_src(self, SIZES)
        from charmi0 import ranges
        ranges.check_program(cprog, Diagnostics())
        for level in (0, 2):
            opts = codegen.Options(opt_level=level)
            tm = codegen.create_target_machine(opts)
            ir_text = codegen.generate(cprog, opts)
            # Emitting changes the module (codegen's IR passes): one module
            # per emission.
            mod = codegen.parse_and_verify(ir_text)
            codegen.optimize(mod, tm, level)
            _obj, report = codegen.emit_capturing_stderr(tm, mod)
            mod = codegen.parse_and_verify(ir_text)
            codegen.optimize(mod, tm, level)
            asm = capture_assembly(tm, mod)
            frames: dict[str, int] = {}
            codegen.parse_frame_sizes(report, frames)
            self.assertGreaterEqual(max(frames.values()), 1000)  # `buffer`, or where it is inlined
            if level == 0:
                # With the start-up's functions (D-132).
                self.assertEqual(set(frames), {"charmi.buffer", "charmi.calls", "charmi:main", "charmi:start",
                                               "main"})
            self.assertEqual(asm_frames(asm), frames, f"-O{level}")

    def test_outgoing_stack_arguments_are_in_the_frame(self):
        # x86's call-frame optimization would set up these stack arguments
        # with `push`es outside the reported frame; it is off (D-130), so at
        # every level each call's arguments are stored into the caller's
        # reserved frame and the prologue allocates all of it.
        if platform.machine() not in ("x86_64", "AMD64"):
            self.skipTest("reads x86-64 assembly")
        cprog = lower_src(self, STACK_ARGS)
        from charmi0 import ranges
        ranges.check_program(cprog, Diagnostics())
        for level in (0, 2, "s"):
            opts = codegen.Options(opt_level=level)
            tm = codegen.create_target_machine(opts)
            ir_text = codegen.generate(cprog, opts)
            mod = codegen.parse_and_verify(ir_text)
            codegen.optimize(mod, tm, level)
            _obj, report = codegen.emit_capturing_stderr(tm, mod)
            asm = capture_assembly(tm, mod)
            frames: dict[str, int] = {}
            codegen.parse_frame_sizes(report, frames)
            self.assertEqual(asm_frames(asm), frames, f"-O{level}")
            body = asm[asm.index('"charmi:main":'):]
            body = body[body.index("\n"):]
            prologue_done = False
            for line in body.splitlines():
                ins = line.strip()
                if ins.startswith(".Lfunc_end"):
                    break
                if ins.startswith("subq") or ins.startswith("call"):
                    prologue_done = True
                elif prologue_done:
                    self.assertFalse(ins.startswith("push"), f"-O{level}: {ins}")
            # 18 arguments of 8 bytes on the stack, in `main`'s frame.
            self.assertGreaterEqual(frames[codegen.MAIN_SYMBOL], 18 * 8, f"-O{level}")

    def test_build_prints_no_frame_reports(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = write_program(tmp, "s.charmi", SIZES)
            r = subprocess.run([sys.executable, "-m", "charmi0", "build", path, "-o", os.path.join(tmp, "s")],
                               capture_output=True, text=True, cwd=ROOT)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stderr, "")

    def test_driver_collects_frames(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = write_program(tmp, "s.charmi", SIZES)
            for level in (0, 2, "s"):
                for debug in (False, True):
                    d = Diagnostics()
                    res = driver.compile_file(path, driver.Options(opt_level=level, debug=debug), d)
                    self.assertTrue(res.ok, d.render("short"))
                    self.assertIn("main", res.frame_sizes)
                    self.assertGreaterEqual(max(res.frame_sizes.values()), 1000)
                    # main + calls + buffer + write's 64 KiB + the reserve.
                    self.assertGreater(res.stack_bound, 1000 + callgraph.DEFAULT_EXTERN_STACK)
                    self.assertLess(res.stack_bound, 80 * 1024)


# ---------------------------------------------------------------------------
# Bounds on given frames


def synthetic(tc: unittest.TestCase, text: str) -> callgraph.CallGraph:
    return callgraph.build(lower_src(tc, text))


def bound_of(g: callgraph.CallGraph, frames: dict[str, int], fn: str) -> int:
    sb = callgraph.compute_bounds(g, callgraph.frame_table(g, frames))
    for i in range(len(g.functions)):
        if g.functions[i].name == fn:
            return sb.bounds[i].total
    raise AssertionError(fn)


OH = callgraph.FRAME_OVERHEAD


class BoundTests(unittest.TestCase):
    def test_chain_and_externs(self):
        g = synthetic(self, """
            extern "c" {
                @stack_hint(100)
                fn small() i32
                fn big() i32
            }
            fn leaf() i32 { unsafe { small() } }
            fn other() i32 { unsafe { big() } }
            fn mid() i32 { leaf() +% other() }
            pub fn main() i32 { mid() }
            """)
        frames = {"charmi.leaf": 10, "charmi.other": 20, "charmi.mid": 30, "main": 40}
        self.assertEqual(bound_of(g, frames, "leaf"), 10 + OH + 100)
        self.assertEqual(bound_of(g, frames, "other"), 20 + OH + callgraph.DEFAULT_EXTERN_STACK)
        self.assertEqual(bound_of(g, frames, "main"),
                         40 + OH + 30 + OH + 20 + OH + callgraph.DEFAULT_EXTERN_STACK)

    def test_recursive_function(self):
        g = synthetic(self, """
            fn leaf() i32 { 1 }
            @recursive(max_depth = 10)
            fn r(n: u32) !u32 {
                if n == 0 { return Ok(0) }
                let x = leaf()
                r(n - 1)
            }
            pub fn main() i32 {
                match r(3) { Ok(_) => 0, Err(_) => 1 }
            }
            """)
        frames = {"charmi.leaf": 8, "charmi.r": 100, "main": 50}
        # 10 activations of r, one rejected call of r, then the deepest
        # exit: leaf.
        fr = 100 + OH
        expect_r = 10 * fr + max(fr, 8 + OH)
        self.assertEqual(bound_of(g, frames, "r"), expect_r)
        self.assertEqual(bound_of(g, frames, "main"), 50 + OH + expect_r)
        frames["charmi.leaf"] = 500  # a deeper exit than the rejected frame
        self.assertEqual(bound_of(g, frames, "r"), 10 * fr + 500 + OH)

    def test_mutual_recursion_through_one_recursive_function(self):
        g = synthetic(self, """
            @recursive(max_depth = 5)
            fn a(n: u32) !u32 {
                if n == 0 { return Ok(0) }
                b(n - 1)
            }
            fn b(n: u32) !u32 { a(n) }
            pub fn main() i32 {
                match b(3) { Ok(_) => 0, Err(_) => 1 }
            }
            """)
        frames = {"charmi.a": 30, "charmi.b": 70, "main": 10}
        piece = 30 + OH + 70 + OH  # each activation of a comes with one of b
        # Entered at b (not a breaker): b's piece first.
        self.assertEqual(bound_of(g, frames, "a"), 5 * piece + 30 + OH)
        self.assertEqual(bound_of(g, frames, "b"), (70 + OH) + 5 * piece + 30 + OH)

    def test_unsafe_recursion_counts_once(self):
        g = synthetic(self, """
            unsafe fn u(n: u32) u32 {
                if n == 0 { return 0 }
                u(n - 1)
            }
            pub fn main() i32 {
                let x = unsafe { u(3) }
                0
            }
            """)
        self.assertEqual(bound_of(g, {"charmi.u": 64, "main": 8}, "u"), 64 + OH)

    def test_unsafe_call_into_a_counted_cycle(self):
        # `g` -> `j` -> `g` is bounded by `g`'s count; that `g` also calls `j`
        # in an `unsafe` block does not make `j` a piece counted once: each
        # of the 12 activations of `g` may come with one of `j`.
        g = synthetic(self, """
            @recursive(max_depth = 12)
            fn g(n: u32) !u32 {
                if n == 0 { return Ok(0) }
                if n == 999 {
                    unsafe { return j(n) }
                }
                j(n)
            }
            fn j(n: u32) !u32 { g(n -% 1) }
            pub fn main() i32 { match g(3) { Ok(_) => 0, Err(_) => 1 } }
            """)
        frames = {"charmi.g": 100, "charmi.j": 1000, "main": 8}
        piece = 100 + OH + 1000 + OH
        self.assertEqual(bound_of(g, frames, "g"), 12 * piece + 100 + OH)
        self.assertEqual(bound_of(g, frames, "j"), (1000 + OH) + 12 * piece + 100 + OH)

    def test_unsafe_fn_in_a_counted_cycle(self):
        # `walk` -> `big` (an `unsafe fn`) -> `walk`: the count of `walk`
        # bounds `big` too, one activation of it per activation of `walk`.
        g = synthetic(self, """
            unsafe fn big(n: u32) u32 {
                match walk(n) { Ok(v) => v, Err(_) => 0 }
            }
            @recursive(max_depth = 3)
            fn walk(n: u32) !u32 {
                if n == 0 { return Ok(0) }
                Ok(unsafe { big(n - 1) })
            }
            pub fn main() i32 { match walk(10) { Ok(_) => 0, Err(_) => 1 } }
            """)
        frames = {"charmi.big": 3000, "charmi.walk": 50, "main": 8}
        piece = 50 + OH + 3000 + OH
        self.assertEqual(bound_of(g, frames, "walk"), 3 * piece + 50 + OH)

    def test_unchecked_recursion_inside_a_counted_cycle(self):
        # `r` (counted) -> `u` -> `u` ... (unsafe, counted once per piece) -> `r`.
        g = synthetic(self, """
            unsafe fn u(n: u32) u32 {
                if n == 0 { return 0 }
                if n == 7 { return u(n - 1) }
                match r(n - 1) { Ok(v) => v, Err(_) => 0 }
            }
            @recursive(max_depth = 4)
            fn r(n: u32) !u32 {
                if n == 0 { return Ok(0) }
                Ok(unsafe { u(n) })
            }
            pub fn main() i32 { match r(10) { Ok(_) => 0, Err(_) => 1 } }
            """)
        frames = {"charmi.u": 200, "charmi.r": 10, "main": 8}
        piece = 10 + OH + 200 + OH
        self.assertEqual(bound_of(g, frames, "r"), 4 * piece + 10 + OH)
        main = None
        for f in g.functions:
            if f.name == "main":
                main = f
        assert main is not None
        d = Diagnostics()
        callgraph.check_stack_bounds(g, frames, main, 100, "of the test", d)
        joined = "\n".join(d.items[0].notes)
        self.assertIn("`r` is `@recursive(max_depth = 4)`: up to 4 activations of at most 242 bytes each "
                      "(`r` -> `u`)", joined)
        self.assertIn("`u` recurses as an `unsafe fn`, counted once", joined)

    def test_stack_hint_zero_is_a_hint(self):
        g = synthetic(self, """
            extern "c" {
                @stack_hint(0)
                fn getpid() i32
            }
            pub fn main() i32 { unsafe { getpid() } }
            """)
        self.assertEqual(g.prog.externs[0].stack_hint, 0)
        self.assertEqual(bound_of(g, {"main": 8}, "main"), 8 + OH)
        d = Diagnostics()
        callgraph.check_stack_bounds(g, {"main": 8}, g.functions[0], 10, "of the test", d)
        self.assertIn("extern `getpid`: 0 bytes (its `@stack_hint`)", d.items[0].notes)

    def test_long_path_notes_are_capped(self):
        n = 40
        lines = []
        for i in range(n - 1):
            lines.append(f"fn g{i}(x: u32) u32 {{ g{i + 1}(x +% 1) }}")
        lines.append(f"fn g{n - 1}(x: u32) u32 {{ x }}")
        lines.append("pub fn main() i32 { g0(0).truncate(i32) }")
        g = synthetic(self, "\n".join(lines) + "\n")
        frames = {"main": 8}
        for i in range(n):
            frames[f"charmi.g{i}"] = 8
        main = g.functions[-1]
        d = Diagnostics()
        callgraph.check_stack_bounds(g, frames, main, 100, "of the test", d)
        e = d.items[0]
        # 41 steps (main and 40 functions): the first 12, a summary, the last 3.
        omitted = n + 1 - callgraph.MAX_PATH_STEPS + 1
        self.assertIn(f"... {omitted} more functions on this path ...", e.notes)
        self.assertLessEqual(len(e.notes), 2 * callgraph.MAX_PATH_STEPS + 2)
        self.assertLessEqual(len(e.secondary), callgraph.MAX_PATH_STEPS)
        self.assertIn(f"`g{n - 1}`", e.notes[-2])
        self.assertIn("in all, more than the 100 bytes of the test", e.notes[-1])

    def test_p007_and_its_notes(self):
        g = synthetic(self, """
            @recursive(max_depth = 1000)
            fn r(n: u32) !u32 {
                if n == 0 { return Ok(0) }
                r(n - 1)
            }
            pub fn main() i32 {
                match r(3) { Ok(_) => 0, Err(_) => 1 }
            }
            """)
        frames = {"charmi.r": 984, "main": 24}
        main = None
        for f in g.functions:
            if f.name == "main":
                main = f
        assert main is not None
        need = (24 + OH) + 1001 * (984 + OH) + callgraph.LEAF_RESERVE
        d = Diagnostics()
        self.assertEqual(callgraph.check_stack_bounds(g, frames, main, need, "here", d), need)
        self.assertFalse(d.has_errors)
        callgraph.check_stack_bounds(g, frames, main, need - 1, "of the test's limit", d)
        self.assertEqual(codes(d), [("P007", 7)])
        e = d.items[0]
        self.assertIn(f"may need {callgraph.fmt_bytes(need)}", e.message)
        joined = "\n".join(e.notes)
        self.assertIn("`main` (p2b.charmi:7:1): a frame of 40 bytes", joined)
        self.assertIn("`r` is `@recursive(max_depth = 1000)`: up to 1000 activations of at most 1000 bytes", joined)
        self.assertIn("of the test's limit", e.notes[-1])
        self.assertEqual(e.secondary[0].message, "calls `r`")

    def test_fmt_bytes(self):
        self.assertEqual(callgraph.fmt_bytes(100), "100 bytes")
        self.assertEqual(callgraph.fmt_bytes(65536), "65536 bytes (64 KiB)")
        self.assertEqual(callgraph.fmt_bytes(8 << 20), "8388608 bytes (8 MiB)")
        self.assertEqual(callgraph.fmt_bytes(1500), "1500 bytes (about 1 KiB)")


# ---------------------------------------------------------------------------
# At run time, and the main thread's stack


NEAR_LIMIT = """
pub fn main() i32 {
    var buf = [0u8] ** 8383000
    for i in 0usize..8383000 {
        buf[i] = i.truncate(u8)
    }
    var s: u32 = 0
    for i in 0usize..8383000 {
        s = s +% buf[i] as u32
    }
    (s & 0x7f).truncate(i32)
}
"""

BIG_LOCAL = """
extern "c" {
    @stack_hint(8192)
    fn printf(fmt: *u8, ...) i32
}
pub fn main() i32 {
    var buf = [0u8] ** 30000000
    for i in 0usize..30000000 {
        buf[i] = 1
    }
    var s: u64 = 0
    for i in 0usize..30000000 {
        s = s +% buf[i] as u64
    }
    unsafe { printf("%lu bytes\\n".ptr, s) }
    0
}
"""

SMALL_RECURSIVE = """
extern "c" {
    @stack_hint(2048)
    fn printf(fmt: *u8, ...) i32
}
@recursive(max_depth = 3)
fn down(n: u32) !u32 {
    if n == 0 { return Ok(0) }
    let v = down(n - 1)?
    Ok(v +% 1)
}
pub fn main() i32 {
    match down(1) {
        Ok(v) => unsafe { printf("down(1) = %u\\n".ptr, v) },
        Err(.StackExhausted) => unsafe { printf("down(1): stack exhausted\\n".ptr) },
    }
    0
}
"""

FULL_DEPTH = """
extern "c" {
    @stack_hint(2048)
    fn printf(fmt: *u8, ...) i32
}
@recursive(max_depth = 30)
fn depth(n: u32, salt: u64) !u64 {
    var buf = [0u64] ** 2496
    for i in 0usize..2496 {
        buf[i] = salt +% i as u64
    }
    if n == 0 { return Ok(buf[2495]) }
    let r = depth(n - 1, buf[7])?
    Ok(r +% buf[3])
}
fn show(n: u32) void {
    match depth(n, 1) {
        Ok(v) => unsafe { printf("depth(%u) = %lu\\n".ptr, n, v) },
        Err(.StackExhausted) => unsafe { printf("depth(%u): stack exhausted\\n".ptr, n) },
    }
}
pub fn main() i32 {
    show(29)
    show(30)
    0
}
"""

STACK_PROBE = """
extern "c" { fn printf(fmt: *u8, ...) i32 }
@recursive(max_depth = 1000000)
fn down(n: u32) !u32 {
    if n == 0 { return Ok(0) }
    let v = down(n - 1)?
    Ok(v +% 1)
}
fn show(n: u32) void {
    match down(n) {
        Ok(v) => unsafe { printf("%u ok\\n".ptr, v) },
        Err(.StackExhausted) => unsafe { printf("%u exhausted\\n".ptr, n) },
    }
}
pub fn main() i32 {
    show(100)
    show(500000)
    show(1000)
    0
}
"""


class RuntimeTests(unittest.TestCase):
    def test_stack_pointer_limit(self):
        # The stack bound of this program is far over 8 MiB (a million
        # activations), so the driver rejects it (P007); built anyway with
        # a 1 MiB main thread, the prologue's stack-pointer test refuses the
        # deep call long before the depth limit -- and before the real
        # 8 MiB stack overflows -- and the program goes on.
        with tempfile.TemporaryDirectory() as tmp:
            path = write_program(tmp, "probe.charmi", STACK_PROBE)
            d = Diagnostics()
            res = driver.compile_file(path, driver.Options(), d)
            self.assertEqual([c for c, _ in d.codes()], ["P007"])
            d = Diagnostics()
            res = driver.compile_file(path, driver.Options(check_only=True), d)
            self.assertTrue(res.ok)
            for level in (0, 2):
                opts = codegen.Options(opt_level=level, main_stack=1 << 20)
                obj = codegen.emit_object(codegen.generate(res.program, opts), opts)
                exe = os.path.join(tmp, f"probe{level}")
                self.assertTrue(driver.link(obj, exe, [], None, d), d.render("short"))
                r = subprocess.run([exe], capture_output=True, text=True, timeout=30)
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertEqual(r.stdout, "100 ok\n500000 exhausted\n1000 ok\n")

    def build(self, tmp: str, name: str, text: str, level: object = 0, main_stack: int | None = None) -> driver.Result:
        path = write_program(tmp, name + ".charmi", text)
        d = Diagnostics()
        res = driver.compile_file(path, driver.Options(opt_level=level, output=os.path.join(tmp, name),
                                                       main_stack=main_stack), d)
        self.assertTrue(res.ok, d.render("short"))
        assert res.exe_path is not None
        return res

    def test_the_main_thread_gets_the_checked_stack(self):
        # A frame just under the 8 MiB bound runs whatever the environment
        # and `ulimit -s` are: the start-up runs `main` on a thread with
        # that stack (decisions D-132), not on the process stack, which also
        # holds argv, the environment and the C start-up's frames.
        import resource
        with tempfile.TemporaryDirectory() as tmp:
            res = self.build(tmp, "near", NEAR_LIMIT)
            self.assertGreater(res.stack_bound, 8 * 1024 * 1024 - 8192)
            env = dict(os.environ)
            env["CHARMI_TEST_PADDING"] = "x" * 100000
            env["CHARMI_TEST_PADDING_2"] = "y" * 100000

            def small_stack() -> None:
                resource.setrlimit(resource.RLIMIT_STACK, (1 << 20, resource.getrlimit(resource.RLIMIT_STACK)[1]))

            for kwargs in ({}, {"env": env}, {"preexec_fn": small_stack}, {"env": env, "preexec_fn": small_stack}):
                r = subprocess.run([res.exe_path], capture_output=True, text=True, timeout=60, **kwargs)
                self.assertEqual(r.returncode, 20, (sorted(kwargs), r.stderr))

    def test_main_stack_option_sizes_the_thread(self):
        # `--main-stack 64M` is not only the bound P007 checks: the program
        # gets that stack, on an 8 MiB `ulimit -s` too.
        import resource
        with tempfile.TemporaryDirectory() as tmp:
            res = self.build(tmp, "big", BIG_LOCAL, main_stack=64 << 20)

            def default_stack() -> None:
                resource.setrlimit(resource.RLIMIT_STACK, (8 << 20, resource.getrlimit(resource.RLIMIT_STACK)[1]))

            r = subprocess.run([res.exe_path], capture_output=True, text=True, timeout=60, preexec_fn=default_stack)
            self.assertEqual((r.returncode, r.stdout), (0, "30000000 bytes\n"), r.stderr)

    def test_no_thread_no_program(self):
        # When no thread with the stack can be made (here: a 1 GiB stack in
        # a 512 MiB address space), the program says so and exits 71 before
        # any Charmi code runs.
        import resource
        with tempfile.TemporaryDirectory() as tmp:
            res = self.build(tmp, "huge", BIG_LOCAL, main_stack=1 << 30)

            def small_space() -> None:
                resource.setrlimit(resource.RLIMIT_AS, (512 << 20, resource.getrlimit(resource.RLIMIT_AS)[1]))

            r = subprocess.run([res.exe_path], capture_output=True, text=True, timeout=60, preexec_fn=small_space)
            self.assertEqual(r.returncode, codegen.START_FAILED, r.stderr)
            self.assertEqual(r.stdout, "")
            self.assertEqual(r.stderr, "charmi: cannot start the main thread: no thread with a stack of "
                                       f"{codegen.thread_stack_size(1 << 30)} bytes\n")

    def test_small_main_stack_and_recursion(self):
        # The stack-pointer limit is the main thread's stack itself, with
        # the reserve below it: a `--main-stack` at or below 64 KiB still
        # lets a call P007 proved to fit through (D-129).
        with tempfile.TemporaryDirectory() as tmp:
            for size in (16 << 10, 40 << 10, 64 << 10, 72 << 10):
                res = self.build(tmp, f"small{size}", SMALL_RECURSIVE, main_stack=size)
                r = subprocess.run([res.exe_path], capture_output=True, text=True, timeout=30)
                self.assertEqual((r.returncode, r.stdout), (0, "down(1) = 1\n"), size)

    def test_the_full_depth_fits_at_every_level(self):
        # With the bound as the main thread's stack (exactly), the deepest
        # call `max_depth` allows succeeds at every level (and the next one
        # returns `StackExhausted`): the stack-pointer test refuses nothing
        # P007 proved to fit.
        with tempfile.TemporaryDirectory() as tmp:
            outs = []
            for level in (0, 2, "s"):
                res = self.build(tmp, f"deep{level}", FULL_DEPTH, level)
                res = self.build(tmp, f"deep{level}", FULL_DEPTH, level, main_stack=res.stack_bound)
                r = subprocess.run([res.exe_path], capture_output=True, text=True, timeout=30)
                self.assertEqual(r.returncode, 0, r.stderr)
                outs.append(r.stdout)
            self.assertEqual(outs[0], "depth(29) = 5657\ndepth(30): stack exhausted\n")
            self.assertEqual(outs, [outs[0]] * 3)

    def test_main_stack_option_and_manifest(self):
        text = """
            extern "c" { fn puts(s: *u8) i32 }
            pub fn main() i32 {
                unsafe { puts("x".ptr) }
                0
            }
            """
        with tempfile.TemporaryDirectory() as tmp:
            path = write_program(tmp, "m.charmi", text)
            d = Diagnostics()
            res = driver.compile_file(path, driver.Options(main_stack=32 * 1024), d)
            self.assertEqual([c for c, _ in d.codes()], ["P007"])
            self.assertIn("given by `--main-stack`", d.items[0].notes[-1])
            with open(os.path.join(tmp, "charmi.toml"), "w", encoding="utf-8") as f:
                f.write('[package]\nname = "m"\nmain-stack = "32K"\n')
            d = Diagnostics()
            res = driver.compile_file(path, driver.Options(), d)
            self.assertEqual([c for c, _ in d.codes()], ["P007"])
            self.assertIn("[package] main-stack", d.items[0].notes[-1])
            self.assertEqual(res.main_stack, 32 * 1024)
            d = Diagnostics()
            res = driver.compile_file(path, driver.Options(main_stack=1 << 20), d)  # the flag wins
            self.assertTrue(res.ok, d.render("short"))
            self.assertEqual(res.main_stack, 1 << 20)

    def test_parse_size(self):
        self.assertEqual(project.parse_size("8M"), 8 << 20)
        self.assertEqual(project.parse_size("8MiB"), 8 << 20)
        self.assertEqual(project.parse_size("512k"), 512 << 10)
        self.assertEqual(project.parse_size("1G"), 1 << 30)
        self.assertEqual(project.parse_size("65_536"), 65536)
        self.assertEqual(project.parse_size("100B"), 100)
        for bad in ("", "M", "8MB", "-1", "1.5M", "_1", "1_", "x", "16 M", " 8M", "8M ", "1__0", "8_M", "8 MiB"):
            self.assertEqual(project.parse_size(bad), -1, bad)

    def test_manifest_key_errors(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "charmi.toml")
            for value in ('"lots"', "0", "true", '"2048G"', '"16 M"', '"1__0"', '" 8M"'):
                with open(path, "w", encoding="utf-8") as f:
                    f.write(f'[package]\nmain-stack = {value}\n')
                d = Diagnostics()
                m = project.read_manifest(path, d)
                self.assertEqual([c for c, _ in d.codes()], ["D004"], value)
                self.assertIsNone(m.main_stack)
            with open(path, "w", encoding="utf-8") as f:
                f.write('[package]\nmain-stack = 1048576\n')
            d = Diagnostics()
            self.assertEqual(project.read_manifest(path, d).main_stack, 1 << 20)

    def test_cli_flag(self):
        args = cli.parse_args(["build", "x.charmi", "--main-stack", "16M"])
        self.assertEqual(args.main_stack, 16 << 20)
        args = cli.parse_args(["run", "x.charmi", "--main-stack=4096"])
        self.assertEqual(args.main_stack, 4096)
        with self.assertRaises(cli.UsageError):
            cli.parse_args(["build", "x.charmi", "--main-stack", "huge"])
        with self.assertRaises(cli.UsageError):
            cli.parse_args(["build", "x.charmi", "--main-stack"])
        for bad in ("16 M", "1__0"):
            with self.assertRaises(cli.UsageError):
                cli.parse_args(["build", "x.charmi", "--main-stack", bad])


if __name__ == "__main__":
    unittest.main()
