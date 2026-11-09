"""The comptime interpreter (charmi0/comptime.py; phase 4a, decisions
D-135..D-143): one test per HIR node class it evaluates, the guard that
every `hir` class is evaluated or rejected with a diagnostic, the comptime
allocator, memoization counts, determinism, performance bounds and a seeded
random differential test against the compiled code."""

from __future__ import annotations

import os
import random
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

from tests import compiler

from charmi0 import comptime as CT
from charmi0 import driver, hir, parser, resolve, sema
from charmi0 import types as T
from charmi0.diagnostics import Diagnostics, SourceFile, Span
from tests.procs import performance  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def front(text: str) -> tuple[sema.Checker, hir.HProgram, Diagnostics]:
    diags = Diagnostics()
    module = parser.parse(SourceFile("test.charmi", text), diags)
    scope = resolve.resolve(module, diags)
    c = sema.Checker(module, scope, diags)
    prog = c.run()
    return c, prog, diags


class ComptimeTestCase(unittest.TestCase):
    def const(self, text: str, name: str):
        """The evaluated constant ``name`` of a program that checks cleanly."""
        c, _, diags = front(text)
        self.assertEqual(diags.items, [], diags.render("short"))
        sym = c.entry.lookup(name)
        assert isinstance(sym, resolve.ConstSymbol) and sym.value is not None
        return sym.value

    def value(self, text: str, name: str = "X") -> object:
        cv = self.const(text, name)
        if cv.kind == "int":
            return cv.int_value
        if cv.kind == "float":
            return cv.float_value
        if cv.kind == "bool":
            return cv.bool_value
        return cv

    def text_of(self, text: str, name: str = "X") -> str:
        cv = self.const(text, name)
        assert cv.ty is not None
        if cv.kind == "value":
            return CT.display_text(cv.value, cv.ty)
        return str(self.value(text, name))

    def codes(self, text: str) -> list[tuple[str, int]]:
        _, _, diags = front(text)
        return sorted(diags.codes())


class NodeTests(ComptimeTestCase):
    """Each HIR expression class, evaluated in a constant."""

    def test_literals_and_locals(self):
        self.assertEqual(self.value("const X = { let a = 5 a }"), 5)
        self.assertEqual(self.value("const X: f32 = 0.1"), CT.round_f32(0.1))
        self.assertEqual(self.value("const X = true"), True)
        self.assertEqual(self.text_of("const X = {}"), "{}")
        self.assertEqual(self.text_of("const X: ?*u8 = null"), "null")
        self.assertEqual(self.text_of('const X = "hi"'), '"hi"')

    def test_fields_tuples_structs(self):
        self.assertEqual(self.value("const X = { let t = (1u8, 2u8) t.1 }"), 2)
        self.assertEqual(self.text_of("const P = struct { a: u8, b: bool }\nconst X = P { a: 1, b: true }"),
                         "P { a: 1, b: true }")

    def test_arrays_index_repeat(self):
        self.assertEqual(self.text_of("const X = [0u8] ** 3"), "[0, 0, 0]")
        self.assertEqual(self.value("const X = { let a = [1u8, 2, 3] let i: usize = 2 a[i] }"), 3)
        self.assertEqual(self.text_of("const X = [[1u8, 2], [3u8, 4]]"), "[[1, 2], [3, 4]]")

    def test_deref_addr_of_and_assignment_through_refs(self):
        self.assertEqual(self.value("""
            fn bump(r: &mut u32) void { *r = *r +% 1 }
            const X = { var n: u32 = 1 bump(&mut n) bump(&mut n) n }
            """), 3)

    def test_slices_and_subslices(self):
        self.assertEqual(self.value('const X = { let s: []u8 = "hello" let a: usize = 1 s[a..4].len }'), 3)
        self.assertEqual(self.text_of('const X: []u8 = "hello"[1..3]'), '"el"')
        self.assertEqual(self.value("const X = { let a = [5u8, 6, 7] let s: []u8 = &a s[2] }"), 7)

    def test_raw_addr_and_pointer_arithmetic(self):
        self.assertEqual(self.value("""
            const X = {
                var a: [3]u8 = [1, 2, 3]
                let p = a.ptr
                unsafe { *p.add(2) }
            }
            """), 3)

    def test_bit_cast_numbers(self):
        self.assertEqual(self.value("const X = unsafe { @bit_cast(u32, 1.0f32) }"), 0x3F800000)
        self.assertEqual(self.value("const X = unsafe { @bit_cast(i8, 255u8) }"), -1)

    def test_enums_match_and_ref_modes(self):
        src = """
            const E = enum { A(u32), B }
            fn f(e: E) u32 { match e { E.A(x) => x, E.B => 0 } }
            fn g() u32 {
                var e = E.A(5)
                match &mut e { E.A(x) => { *x = 9 }, E.B => {} }
                f(e)
            }
            const X = g()
            """
        self.assertEqual(self.value(src), 9)

    def test_err_widen_and_error_name(self):
        src = """
            const Bad = enum { Odd }
            fn half(n: u32) Bad!u32 { if n % 2 == 1 { Err(Bad.Odd) } else { Ok(n / 2) } }
            fn twice(n: u32) !u32 {
                let h = half(n)?
                if h == 0 { return Err(error.Zero) }
                Ok(h)
            }
            fn name(n: u32) u32 {
                match twice(n) {
                    Ok(v) => v,
                    Err(twice.Error.Odd) => 100,
                    Err(twice.Error.Zero) => 200,
                }
            }
            const X = name(8) +% name(3) +% name(0)
            """
        self.assertEqual(self.value(src), 4 + 100 + 200)

    def test_get_slice_convert_checked_int_ops(self):
        self.assertEqual(self.value("""
            fn f() u32 {
                let a = [1u32, 2, 3]
                let g = match a.get(1) { Some(r) => *r, None => 0 }
                let s = match a.slice(1, 3) { Some(v) => v.len, None => 0 }
                let c = 300u32.checked_add(5) ?? 0
                let t = match u8.try_from(300u32) { Some(_) => 1u32, None => 7 }
                let w = 0x1234u32.truncate(u8) as u32
                let sat = 250u8.saturating_add(10) as u32
                let m = 9u32.min(4).max(2).clamp(0, 3)
                let sh = 1u32.shl_wrapping(33)
                g +% s.truncate(u32) +% c +% t +% w +% sat +% m +% sh
            }
            const X = f()
            """), 2 + 2 + 305 + 7 + 0x34 + 255 + 3 + 2)

    def test_calls_indirect_calls_and_closures(self):
        self.assertEqual(self.value("""
            fn add(a: u32, b: u32) u32 { a +% b }
            fn apply(f: fn(u32, u32) u32, x: u32) u32 { f(x, x) }
            fn f() u32 {
                let k: u32 = 10
                let c = fn |k| (x: u32) u32 { x +% k }
                apply(add, 3) +% c(1)
            }
            const X = f()
            """), 6 + 11)

    def test_binary_unary_cast_coerce(self):
        self.assertEqual(self.value("const X = {\n let a: i32 = 5\n let b = -a\n (b as i64) * 3\n }"), -15)
        self.assertEqual(self.value("const X = { let a: u8 = 7 ~a }"), 248)
        self.assertEqual(self.value("const X = { let a = 1.5f32 let b = a as f64 b * 2.0 }"), 3.0)
        self.assertEqual(self.value("""
            const D = Range(u8, 0, 10)
            fn f(x: u8) D { if x < 10 { x } else { 0 } }
            const X = f(4) as u32
            """), 4)

    def test_blocks_if_loop_while_for_break_continue_return(self):
        self.assertEqual(self.value("""
            fn f() u32 {
                var s: u32 = 0
                for i in 0u32..10 {
                    if i == 2 { continue }
                    if i == 8 { break }
                    s = s +% i
                }
                var j: u32 = 0
                while j < 3 { j = j +% 1 }
                let v = loop { break 4u32 }
                for x in [1u32, 2] { s = s +% x }
                for (i, x) in [5u32, 6].enumerate() { s = s +% x *% i.truncate(u32) }
                if s > 1000 { return 0 }
                s +% j +% v
            }
            const X = f()
            """), (0 + 1 + 3 + 4 + 5 + 6 + 7) + 3 + 6 + 3 + 4)

    def test_for_over_views_and_mut_references(self):
        self.assertEqual(self.value("""
            fn f() u32 {
                let s: []u8 = "abc"
                var n: u32 = 0
                for c in s { n = n +% (c as u32) }
                var a: [3]u32 = [1, 2, 3]
                for x in &mut a { *x = *x *% 10 }
                for (i, x) in (&a).enumerate() { n = n +% x +% i.truncate(u32) }
                n
            }
            const X = f()
            """), 97 + 98 + 99 + 60 + 3)

    def test_set_eval_quota_checks_its_argument(self):
        self.assertEqual(self.codes("""
            const A: u32 = {
                @set_eval_quota(true)
                0
            }
            const B: u32 = {
                @set_eval_quota(-1)
                0
            }
            fn f(x: u64) void { @set_eval_quota(x) }
            fn g() void { @set_eval_quota(18446744073709551616) }
            """), [("C008", 10), ("T001", 3), ("T004", 7), ("T004", 11)])

    def test_closures_cannot_hold_comptime_only_types(self):
        # A closure's call function is always lowered (D-137).
        self.assertEqual(self.codes("""
            const F = {
                let c = fn || () comptime_int { 5 }
                0
            }
            fn k(n: u64) comptime_int {
                let v = n as comptime_int
                let c = fn |v| () u64 { 1 }
                v
            }
            const G = k(2)
            """), [("C008", 3), ("C008", 8)])

    def test_defer_runs_at_every_exit(self):
        self.assertEqual(self.value("""
            fn f(stop: bool) u32 {
                var n: u32 = 0
                var i: u32 = 0
                while i < 3 {
                    defer { n = n +% 10 }
                    i = i +% 1
                    if stop { break }
                }
                n +% i
            }
            const X = f(true) *% 1000 +% f(false)
            """), 11 * 1000 + 33)

    def test_comptime_only_recursion_and_statics(self):
        self.assertEqual(self.value("fn f(n: u64) comptime_int { if n == 0 { 1 } else { f(n - 1) * 3 } }\n"
                                    "const X = f(40)"), 3 ** 40)
        cv = self.const("const T: [3]u8 = [1, 2, 3]\nconst X: u8 = T[1]", "X")
        self.assertEqual(cv.int_value, 2)

    def test_comptime_builtins(self):
        self.assertEqual(self.value("""
            const X: usize = {
                @set_eval_quota(2_000_000)
                let p = @comptime_alloc(u16, 3)
                unsafe {
                    *p = 1
                    *p.add(1) = 2
                    *p.add(2) = 3
                }
                let s = @comptime_slice(p, 3)
                s.len *% 10 +% (s[2] as usize)
            }
            """), 33)


class GuardTests(unittest.TestCase):
    def test_every_hir_class_is_evaluated_or_rejected(self):
        ev = CT.Evaluator(None, Diagnostics(), None, "")  # type: ignore[arg-type]
        missing: list[str] = []
        for name in dir(hir):
            cls = getattr(hir, name)
            if not isinstance(cls, type) or cls.__module__ != hir.__name__:
                continue
            if issubclass(cls, hir.HExpr) and cls is not hir.HExpr and cls not in ev.expr_table:
                missing.append(name)
            if issubclass(cls, hir.HStmt) and cls is not hir.HStmt and cls not in CT.EVALUATED_STMTS:
                missing.append(name)
            if issubclass(cls, hir.HPattern) and cls is not hir.HPattern and cls not in CT.EVALUATED_PATTERNS:
                missing.append(name)
        self.assertEqual(missing, [])

    def test_an_unknown_node_is_c008_not_an_internal_error(self):
        diags = Diagnostics()
        src = SourceFile("x.charmi", "x")
        span = Span(src, 0, 1)
        ev = CT.Evaluator(None, diags, span, "here")  # type: ignore[arg-type]
        self.assertIsNone(ev.run(hir.HExpr(T.VOID, span)))
        self.assertEqual(diags.codes(), [("C008", 1)])

    def test_sema_shares_the_fold_helpers(self):
        self.assertIs(sema.fold_int_op, CT.fold_int_op)
        self.assertIs(sema.fold_float, CT.fold_float)
        self.assertIs(sema.wrap_int, CT.wrap_int)


class MemoryTests(unittest.TestCase):
    def test_alloc_and_free(self):
        m = CT.Memory(100)
        obj = m.alloc(T.U32, 10, 1)
        assert obj is not None
        self.assertEqual(obj.kind, "heap")
        self.assertEqual(obj.ty, T.ArrayType(T.U32, 10))
        self.assertEqual(m.cells, 10)
        self.assertIsNone(CT.peek_quiet(obj, (3,)))  # uninitialized
        self.assertEqual(m.free(obj), "")
        self.assertTrue(obj.freed)
        self.assertEqual(m.cells, 0)
        self.assertEqual(m.free(obj), "freed twice")

    def test_the_bound(self):
        m = CT.Memory(100)
        self.assertIsNone(m.alloc(T.U8, 101, 1))
        self.assertIsNotNone(m.alloc(T.U8, 60, 1))
        self.assertIsNone(m.alloc(T.U8, 41, 1))
        self.assertEqual(m.free(CT.string_object(b"x")), "not an allocation")


class MemoizationTests(unittest.TestCase):
    def test_each_constant_is_evaluated_once(self):
        c, _, diags = front("""
            fn sq(n: u32) u32 { n *% n }
            const A = sq(3)
            const B = A +% sq(A)
            fn f() u32 { A +% B +% A }
            fn g() u32 { B }
            """)
        self.assertEqual(diags.items, [])
        lines = [s.line for s in c.evaluations]
        self.assertEqual(lines.count(3), 1)
        self.assertEqual(lines.count(4), 1)

    def test_one_instance_per_key(self):
        c, prog, diags = front("""
            fn zeros(comptime n: usize) [n]u8 { [0] ** n }
            fn f() usize { zeros(4).len +% zeros(2 + 2).len +% zeros(5).len +% zeros(4).len }
            """)
        self.assertEqual(diags.items, [], diags.render("short"))
        names = [s.instance_text for s in c.instance_order]
        self.assertEqual(names, ["zeros(n = 4)", "zeros(n = 5)"])
        fns = [f.symbol for f in prog.functions]
        self.assertIn("charmi.zeros(4)", fns)
        self.assertIn("charmi.zeros(5)", fns)
        self.assertNotIn("charmi.zeros", fns)  # the template itself is never lowered

    def test_a_comptime_block_in_an_instance_runs_once_per_instance(self):
        c, _, diags = front("""
            fn tag(comptime n: u32) u32 { comptime { n *% 3 } }
            fn f() u32 { tag(1) +% tag(1) +% tag(2) +% tag(1) }
            """)
        self.assertEqual(diags.items, [], diags.render("short"))
        blocks = [s for s in c.evaluations if s.line == 2 and s.col > 30]
        self.assertEqual(len(blocks), 2)

    def test_comptime_call_results_are_not_memoized(self):
        c, _, diags = front("""
            fn tri(n: u64) comptime_int { if n == 0 { 0 } else { tri(n - 1) + n as comptime_int } }
            fn f() u64 { tri(3) +% tri(3) }
            """)
        self.assertEqual(diags.items, [], diags.render("short"))
        calls = [s for s in c.evaluations if s.line == 3]
        self.assertEqual(len(calls), 2)


CRC = """
extern "c" { fn printf(fmt: *u8, ...) i32 }
fn crc_table() [256]u32 {
    var table: [256]u32 = [0] ** 256
    for (i, slot) in (&mut table).enumerate() {
        var c = i.truncate(u32)
        for _ in 0..8 {
            if c & 1 == 1 { c = 0xEDB88320 ^ (c >> 1) } else { c = c >> 1 }
        }
        *slot = c
    }
    table
}
const CRC_TABLE: [256]u32 = crc_table()
fn a(i: u8) u32 { CRC_TABLE[i as usize] }
fn b(i: u8) u32 { CRC_TABLE[i as usize] ^ 1 }
fn c(i: u8) u32 { CRC_TABLE[(i ^ 3) as usize] }
pub fn main() i32 {
    unsafe { let _ = printf("%u\\n".ptr, a(1) ^ b(2) ^ c(3)) }
    0
}
"""


def build(test: unittest.TestCase, text: str, extra_env: dict | None = None,
          args: list[str] | None = None) -> tuple[str, str]:
    """Compile ``text`` with --emit-llvm in a child process; (IR, binary path)."""
    tmp = tempfile.mkdtemp(prefix="charmi0-ct-")
    test.addCleanup(shutil.rmtree, tmp, True)
    src = os.path.join(tmp, "t.charmi")
    with open(src, "w", encoding="utf-8") as f:
        f.write(text)
    ll = os.path.join(tmp, "t.ll")
    exe = os.path.join(tmp, "t.out")
    env = dict(os.environ)
    if extra_env is not None:
        env.update(extra_env)
    cmd = [*compiler.command(), "build", src, "-o", exe, "--emit-llvm=" + ll]
    if args is not None:
        cmd.extend(args)
    r = subprocess.run(cmd, cwd=ROOT, env=env, capture_output=True, text=True)
    test.assertEqual(r.returncode, 0, r.stderr)
    with open(ll, encoding="utf-8") as f:
        return f.read(), exe


class StaticDataTests(unittest.TestCase):
    @unittest.expectedFailure  # charmc gap (docs/backlog.md, M4 port): an aggregate constant is emitted as 3 globals, charmi0 emitted 1
    def test_an_aggregate_constant_is_one_global(self):
        ir, exe = build(self, CRC)
        defs = [line for line in ir.splitlines() if line.startswith("@.static.") or line.startswith("@\".static.")]
        self.assertEqual(len(defs), 1, defs)
        # Private and constant, but with an address of its own (no
        # `unnamed_addr`, so LLVM never merges it with equal data: D-144).
        self.assertIn("private constant", defs[0])
        self.assertNotIn("unnamed_addr", defs[0])
        out = subprocess.run([exe], capture_output=True, text=True).stdout
        table = []
        for i in range(256):
            cc = i
            for _ in range(8):
                cc = (0xEDB88320 ^ (cc >> 1)) if cc & 1 else cc >> 1
            table.append(cc)
        self.assertEqual(out, f"{table[1] ^ table[2] ^ 1 ^ table[0]}\n")

    def test_static_image_layout(self):
        st = T.StructType(name="S")
        st.fields = [T.StructField("a", T.U8), T.StructField("b", T.U32)]
        obj = CT.static_object(st, CT.VAgg(st, [1, 0x01020304]))
        data, relocs = CT.static_image(obj)
        self.assertEqual(relocs, [])
        self.assertEqual(data, bytes([4, 3, 2, 1, 1, 0, 0, 0]))  # `b` first (alignment order)
        s = CT.string_object(b"hey")
        sl = CT.static_object(T.ArrayType(T.SliceType(T.U8), 1), CT.VAgg(T.ArrayType(T.SliceType(T.U8), 1),
                                                                           [CT.VSlice(s, (), 0, 3)]))
        data, relocs = CT.static_image(sl)
        self.assertEqual(relocs, [(0, b"hey")])
        self.assertEqual(data[8:16], (3).to_bytes(8, "little"))


class DeterminismTests(unittest.TestCase):
    def test_hash_seed_does_not_change_the_ir(self):
        text = CRC + """
fn zeros(comptime n: usize) [n]u8 { [0] ** n }
const NAMES: [3][]u8 = ["a", "bb", "ccc"]
const P = struct { x: u32, y: ?u32 }
const PS: [2]P = [P { x: 1, y: None }, P { x: 2, y: Some(3) }]
fn use() usize { zeros(3).len +% zeros(7).len +% NAMES[1].len +% (PS[1].x as usize) }
"""
        ir0, _ = build(self, text, {"PYTHONHASHSEED": "0"})
        ir1, _ = build(self, text, {"PYTHONHASHSEED": "1"})
        self.assertEqual(ir0, ir1)


@performance
class PerformanceTests(unittest.TestCase):
    """Bounds recorded in decisions D-141 (CPU time of this process, the
    fastest of up to three runs, robust on a loaded machine)."""

    def best_time(self, text: str, limit: float, codes: list[str]) -> float:
        best = float("inf")
        for _ in range(3):
            t0 = time.process_time()
            _, _, diags = front(text)
            best = min(best, time.process_time() - t0)
            self.assertEqual([d.code for d in diags.items], codes, diags.render("short"))
            if best < limit:
                break
        return best

    def test_crc_table_under_one_second(self):
        self.assertLess(self.best_time(CRC, 1.0, []), 1.0)

    def test_infinite_loop_stops_at_the_quota(self):
        text = "const X: u32 = { while true { } 0 }\n"
        self.assertLess(self.best_time(text, 10.0, ["C002"]), 10.0)

    def test_a_65536_element_table(self):
        text = """
            fn table() [65536]u32 {
                var t: [65536]u32 = [0] ** 65536
                for (i, slot) in (&mut t).enumerate() { *slot = i.truncate(u32) *% 2654435761 }
                t
            }
            const T: [65536]u32 = table()
            fn get(i: u16) u32 { T[i as usize] }
            """
        self.assertLess(self.best_time(text, 5.0, []), 5.0)


class ReviewFixTests(ComptimeTestCase):
    """The phase 4a review fixes (decisions D-144)."""

    def test_f32_bits_survive_signalling_nans(self):
        for bits in (0x7F800001, 0x7FA00001, 0xFF800123, 0x7FC00000, 0x80000000, 0x3F800000, 0x7F800000):
            self.assertEqual(CT.f32_bits(CT.f32_from_bits(bits)), bits, hex(bits))
            data = CT.value_bytes(CT.f32_from_bits(bits), T.F32)
            self.assertEqual(int.from_bytes(data, "little"), bits)
            self.assertEqual(CT.f32_bits(CT.bytes_value(data, 0, T.F32)), bits)
        # `as f64` quiets a NaN, like `fpext`.
        self.assertEqual(CT.f64_bits(CT.quiet_nan(CT.f32_from_bits(0x7F800001))) >> 51 & 1, 1)

    def test_slices_key_instances_by_contents(self):
        lit = CT.VSlice(CT.string_object(b"ab"), (), 0, 2)
        arr_ty = T.ArrayType(T.U8, 2)
        arr = CT.VSlice(CT.static_object(arr_ty, CT.VAgg(arr_ty, [97, 98])), (), 0, 2)
        part = CT.VSlice(CT.string_object(b"xaby"), (), 1, 2)
        st = T.SliceType(T.U8, False)
        self.assertEqual(CT.canonical_text(lit, st), CT.canonical_text(arr, st))
        self.assertEqual(CT.canonical_text(lit, st), CT.canonical_text(part, st))
        self.assertEqual(CT.canonical_text(lit, st), 'b"ab"')

    def test_shared_and_cyclic_values_are_walked_once(self):
        # 30 levels, each node pointing twice at the one below: 2^30 paths.
        lines = ["const N = struct { v: u32, l: ?&N, r: ?&N }", "const TOP: N = {",
                 "    let n0 = N { v: 0, l: None, r: None }"]
        k = 1
        while k <= 30:
            lines.append(f"    let n{k} = N {{ v: {k}, l: Some(&n{k - 1}), r: Some(&n{k - 1}) }}")
            k += 1
        lines.append("    n30")
        lines.append("}")
        lines.append("fn first(comptime n: N) u32 { n.v }")
        lines.append("fn f() u32 { first(TOP) }")
        t0 = time.process_time()
        cv = self.const("\n".join(lines) + "\n", "TOP")
        self.assertLess(time.process_time() - t0, 5.0)
        assert cv.ty is not None
        self.assertFalse(CT.has_fn_value(cv.value))
        self.assertLess(len(CT.display_text(cv.value, cv.ty)), 4000)
        self.assertLess(len(CT.canonical_text(cv.value, cv.ty)), 4000)
        # A cycle (accepted by the borrow checker at run time too).
        cyc = self.const("const Node = struct { v: u32, next: ?&Node }\n"
                         "const CYC: Node = {\n    var a = Node { v: 1, next: None }\n"
                         "    let b = Node { v: 2, next: Some(&a) }\n    a.next = Some(&b)\n    a\n}\n", "CYC")
        assert cyc.ty is not None
        self.assertIn("@", CT.canonical_text(cyc.value, cyc.ty))
        self.assertIn("&...", CT.display_text(cyc.value, cyc.ty))

    def test_nesting_and_memory_bounds_are_c002(self):
        body = "{ " * 150 + "if n == 0 { 0 } else { f(n - 1) + 1 }" + " }" * 150
        self.assertEqual(self.codes("fn f(n: u64) comptime_int {\n" + body + "\n}\nconst X: u64 = f(990)\n"),
                         [("C002", 2)])
        body = "{ " * 50 + "if n == 0 { 0 } else { f(n - 1) + 1 }" + " }" * 50
        self.assertEqual(self.value("fn f(n: u64) comptime_int {\n" + body + "\n}\nconst X: u64 = f(990)\n"), 990)
        self.assertEqual(self.codes("const V = [{}] ** (1 << 40)\n"), [("C002", 1)])
        self.assertEqual(self.codes("const T: u8 = ([0u8] ** 9000000, [0u8] ** 9000000).0[0]\n"), [("C002", 1)])

    def test_copies_cost_quota(self):
        loop = ("const X: u32 = {\n    let a = [1u8] ** 65536\n    var s: u32 = 0\n    var i: u32 = 0\n"
                "    while i < 1100 {\n        let b = a\n        s = s +% (b[7] as u32)\n        i += 1\n"
                "    }\n    s\n}\n")
        self.assertEqual(self.codes(loop), [("C002", 6)])
        self.assertEqual(self.value(loop.replace("    let a", "    @set_eval_quota(2_000_000)\n    let a")), 1100)

    def test_recursive_max_depth_at_compile_time(self):
        src = ("@recursive(max_depth = 3)\nfn depth(n: u32) !u32 {\n    if n == 0 { return Ok(0) }\n"
               "    let d = depth(n - 1)?\n    Ok(d +% 1)\n}\nconst A = depth(2)\nconst B = depth(3)\n")
        self.assertEqual(self.text_of(src, "A"), "Ok(2)")
        self.assertEqual(self.text_of(src, "B"), "Err(StackExhausted)")

    def test_comptime_code_is_borrow_and_linearity_checked(self):
        self.assertEqual(self.codes("const X: u32 = {\n    var a: u32 = 1\n    let r = &mut a\n    let s = &a\n"
                                    "    *r = 2\n    *s\n}\n"), [("B001", 4)])
        self.assertEqual(self.codes("const Tok = linear struct { v: u32 }\nfn f(t: Tok) comptime_int { 0 }\n"),
                         [("L001", 2)])
        # The result may borrow the outermost block's locals: they are frozen with it.
        self.assertEqual(self.text_of("const X: &u32 = {\n    let x: u32 = 7\n    &x\n}\n"), "&7")
        self.assertEqual(self.codes("const X: &u32 = {\n    let r: &u32 = {\n        let x: u32 = 7\n"
                                    "        &x\n    }\n    r\n}\n"), [("B003", 5)])

    def test_borrow_free_comptime_code_skips_the_checkers_only_when_safe(self):
        # Decisions D-253: code the checkers cannot fault is not lowered for
        # them; a `&mut`, a linear value or an address taken keeps the checks.
        self.assertTrue(sema.borrow_free_comptime(hir.HIntLit(T.I32, None, 1)))
        self.assertEqual(self.codes("fn twice(r: &mut u32) comptime_int {\n    let a = r\n    let b = r\n"
                                    "    0\n}\n"), [("L002", 3)])
        self.assertEqual(self.codes("const Tok = linear struct { v: u32 }\nfn mk() Tok { Tok { v: 1 } }\n"
                                    "fn g() comptime_int {\n    let t = mk()\n    0\n}\n"), [("L001", 6)])
        self.assertEqual(self.text_of("fn sq(x: u32) (u32, comptime_int) {\n    let y = x * x\n    (y, 0)\n}\n"
                                      "const A: u32 = sq(7).0\n", "A"), "49")

    @unittest.expectedFailure  # charmc gap (docs/backlog.md, M4 port): s390x is an unknown LLVM target in charmc's static LLVM, so D002 comes before the big-endian error
    def test_big_endian_targets_are_rejected(self):
        tmp = tempfile.mkdtemp(prefix="charmi0-ct-")
        self.addCleanup(shutil.rmtree, tmp, True)
        src = os.path.join(tmp, "t.charmi")
        with open(src, "w", encoding="utf-8") as f:
            f.write("const A: [2]u32 = [1, 2]\npub fn main() i32 { A[0].truncate(i32) }\n")
        ll = os.path.join(tmp, "t.ll")
        r = subprocess.run([*compiler.command(), "build", src, "--target", "s390x-unknown-linux-gnu",
                            "--emit-llvm=" + ll, "-o", os.path.join(tmp, "t.out")],
                           cwd=ROOT, capture_output=True, text=True)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("D002", r.stderr)
        self.assertIn("big endian", r.stderr)


# -- a seeded random differential test ---------------------------------------

INT_TYPES = ["u8", "u16", "u32", "u64", "i8", "i16", "i32", "i64", "u128", "i128"]


def rand_expr(rng: random.Random, ty: str, depth: int) -> str:
    """A random integer expression of type ``ty`` over the parameters `a`
    and `b`, using only operations no range proof is needed for."""
    if depth == 0 or rng.random() < 0.25:
        k = rng.randrange(3)
        if k == 0:
            return "a"
        if k == 1:
            return "b"
        return f"{rng.randrange(0, 100)}{ty}"
    x = rand_expr(rng, ty, depth - 1)
    y = rand_expr(rng, ty, depth - 1)
    op = rng.randrange(11)
    if op == 0:
        return f"({x} +% {y})"
    if op == 1:
        return f"({x} -% {y})"
    if op == 2:
        return f"({x} *% {y})"
    if op == 3:
        return f"({x} ^ {y})"
    if op == 4:
        return f"({x} & {y})"
    if op == 5:
        return f"({x} | {y})"
    if op == 6:
        return f"{x}.shl_wrapping({rng.randrange(0, 200)})"
    if op == 7:
        return f"{x}.shr_wrapping({rng.randrange(0, 200)})"
    if op == 8:
        return f"({x}.checked_div({y}) ?? {rng.randrange(1, 9)}{ty})"
    if op == 9:
        return f"{x}.saturating_add({y})"
    return f"{x}.min({y})"


class RandomDifferentialTests(unittest.TestCase):
    def test_random_expressions_agree_with_the_compiled_code(self):
        rng = random.Random(4242)
        fns: list[str] = []
        prints: list[str] = []
        for k in range(40):
            ty = INT_TYPES[k % len(INT_TYPES)]
            body = rand_expr(rng, ty, 4)
            a = rng.randrange(0, 1 << 7)
            b = rng.randrange(0, 1 << 7)
            fns.append(f"fn fun{k}(a: {ty}, b: {ty}) {ty} {{ {body} }}")
            fns.append(f"const C{k} = fun{k}({a}, {b})")
            prints.append(f"    show(C{k} as i128, fun{k}(id_{ty}({a}), id_{ty}({b})) as i128)")
        ids = [f"fn id_{t}(x: {t}) {t} {{ x }}" for t in INT_TYPES]
        text = ("extern \"c\" { fn printf(fmt: *u8, ...) i32 }\n" + "\n".join(ids) + "\n" + "\n".join(fns) + "\n"
                "fn show(c: i128, r: i128) void {\n"
                "    let cu = unsafe { @bit_cast(u128, c) }\n"
                "    let ru = unsafe { @bit_cast(u128, r) }\n"
                "    unsafe { let _ = printf(\"%lu %lu %lu %lu\\n\".ptr, (cu >> 64).truncate(u64), cu.truncate(u64),\n"
                "                            (ru >> 64).truncate(u64), ru.truncate(u64)) }\n"
                "}\n"
                "pub fn main() i32 {\n" + "\n".join(prints) + "\n    0\n}\n")
        _, exe = build(self, fix_casts(text))
        out = subprocess.run([exe], capture_output=True, text=True).stdout.splitlines()
        self.assertEqual(len(out), 40)
        for line in out:
            p = line.split()
            self.assertEqual(p[0:2], p[2:4], line)


def fix_casts(text: str) -> str:
    """`u128 as i128` is not lossless: show() takes the bits of a u128
    instead (``@bit_cast``)."""
    out: list[str] = []
    for line in text.split("\n"):
        if line.startswith("    show(C"):
            k = line[len("    show(C"):line.index(" as")]
            n = int(k)
            ty = INT_TYPES[n % len(INT_TYPES)]
            if ty == "u128":
                line = line.replace(" as i128", "").replace("show(", "show_u(")
        out.append(line)
    text = "\n".join(out)
    return text.replace("fn show(c: i128", "fn show_u(c: u128, r: u128) void { show(unsafe { @bit_cast(i128, c) }, "
                                           "unsafe { @bit_cast(i128, r) }) }\nfn show(c: i128")


if __name__ == "__main__":
    unittest.main()
