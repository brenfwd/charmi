"""Phase 4b: types as values, generics and monomorphization (spec 6.1-6.3,
9.4; decisions D-145..D-152): instance keys (identity for nominal types,
structure for structural ones), link names and their `#k` suffixes, the
mapping of the pre-check's L-codes to C003, memoized type constructors, the
performance bounds and same-process determinism."""

from __future__ import annotations

import os
import shutil
import tempfile
import time
import unittest

from charmi0 import comptime as CT
from charmi0 import diagnostics as D
from charmi0 import driver, hir, parser, resolve, sema
from charmi0 import types as T
from charmi0.diagnostics import Diagnostics, Label, SourceFile, Span
from tests.procs import performance  # noqa: E402


def front(text: str) -> tuple[sema.Checker, hir.HProgram, Diagnostics]:
    diags = Diagnostics()
    module = parser.parse(SourceFile("test.charmi", text), diags)
    scope = resolve.resolve(module, diags)
    c = sema.Checker(module, scope, diags)
    prog = c.run()
    return c, prog, diags


def symbols(prog: hir.HProgram) -> list[str]:
    out: list[str] = []
    for f in prog.functions:
        out.append(f.symbol)
    return out


class TypeKeyTests(unittest.TestCase):
    """Instance keys compare types like ``types.py`` (spec 3.4, 6.1)."""

    def test_structural_types_by_structure(self):
        keys = CT.TypeKeys()
        a = T.SliceType(T.U8)
        b = T.SliceType(T.U8)
        self.assertEqual(CT.type_key(a, keys), CT.type_key(b, keys))
        self.assertEqual(CT.type_key(T.RangeType(T.USIZE, 0, 4), keys),
                         CT.type_key(T.RangeType(T.USIZE, 0, 4), keys))
        self.assertNotEqual(CT.type_key(T.RangeType(T.USIZE, 0, 4), keys),
                            CT.type_key(T.RangeType(T.USIZE, 0, 5), keys))
        self.assertNotEqual(CT.type_key(T.TupleType((T.I32, T.U8)), keys),
                            CT.type_key(T.TupleType((T.U8, T.I32)), keys))
        self.assertNotEqual(CT.type_key(T.RefType(T.U8, True), keys), CT.type_key(T.RefType(T.U8, False), keys))

    def test_nominal_types_by_identity(self):
        keys = CT.TypeKeys()
        p = T.StructType(name="P")
        q = T.StructType(name="P")  # same name, another type
        self.assertEqual(CT.type_key(p, keys), CT.type_key(p, keys))
        self.assertNotEqual(CT.type_key(p, keys), CT.type_key(q, keys))
        self.assertNotEqual(CT.type_key(T.SliceType(p), keys), CT.type_key(T.SliceType(q), keys))

    def test_serials_do_not_depend_on_uids(self):
        # The identity numbers count from 0 in each program (a uid is process-wide).
        k1 = CT.TypeKeys()
        k2 = CT.TypeKeys()
        a = T.StructType(name="A")
        b = T.StructType(name="B")
        self.assertEqual(CT.type_key(a, k1), "%0")
        self.assertEqual(CT.type_key(b, k2), "%0")

    def test_one_instance_per_type(self):
        c, prog, diags = front("""
            fn first(comptime T: type, x: T) usize { 1 }
            fn Pair(comptime A: type, comptime B: type) type { return struct { a: A, b: B } }
            fn f() usize {
                let a = [1u8, 2]
                let b = [3u8]
                first([]u8, &a) +% first([]u8, &b) +% first(u8, 7)
            }
            fn g(p: Pair(i32, u8), q: Pair(u8, i32), r: Pair(i32, u8)) void {}
            """)
        self.assertEqual(diags.items, [], diags.render("short"))
        syms = symbols(prog)
        self.assertEqual(syms.count("charmi.first([]u8)"), 1)
        self.assertEqual(syms.count("charmi.first(u8)"), 1)
        g = None
        for f in prog.functions:
            if f.name == "g":
                g = f
        assert g is not None
        self.assertIs(g.params[0].ty, g.params[2].ty)  # `Pair(i32, u8)` twice: one type
        self.assertIsNot(g.params[0].ty, g.params[1].ty)  # `Pair(u8, i32)` is another
        self.assertEqual(str(g.params[0].ty), "Pair(i32, u8)")
        self.assertEqual(str(g.params[1].ty), "Pair(u8, i32)")

    def test_range_with_equal_bounds_is_one_type(self):
        c, prog, diags = front("""
            const N: usize = 4
            fn tag(comptime T: type) u32 { 1 }
            fn f() u32 { tag(Range(usize, 0, N)) +% tag(Range(usize, 0, 2 + 2)) +% tag(Range(usize, 0, 5)) }
            """)
        self.assertEqual(diags.items, [], diags.render("short"))
        syms = symbols(prog)
        self.assertIn("charmi.tag(Range(usize,0,4))", syms)
        self.assertIn("charmi.tag(Range(usize,0,5))", syms)
        self.assertEqual(len([s for s in syms if s.startswith("charmi.tag(")]), 2)


class ManglingTests(unittest.TestCase):
    def test_link_names(self):
        _, prog, diags = front("""
            fn max(comptime T: type, a: T, b: T) T { if a > b { a } else { b } }
            fn sum(comptime T: type, comptime n: usize, xs: [n]T) T { xs[0] }
            fn List(comptime T: type) type { return struct { len: usize, pub fn push(self: &mut Self) void {} } }
            fn f() void {
                let a = max(i32, 1, 2)
                let b = sum(i32, 3, [1, 2, 3])
                var l = List(u8) { len: 0 }
                l.push()
            }
            """)
        self.assertEqual(diags.items, [], diags.render("short"))
        syms = symbols(prog)
        self.assertIn("charmi.max(i32)", syms)
        self.assertIn("charmi.sum(i32,3)", syms)
        self.assertIn("charmi.List(u8).push", syms)
        for f in prog.functions:
            if f.symbol == "charmi.max(i32)":
                self.assertEqual(f.instance_text, "max(T = i32)")

    def test_alike_spellings_get_k_suffixes(self):
        # Two struct types made by one `struct` expression evaluated twice
        # (no constructor memoizes them) spell alike: the second instance's
        # link name gets `#1`, and every link name stays unique.
        _, prog, diags = front("""
            const TS: [2]type = comptime {
                var out: [2]type = [u8, u8]
                for i in 0usize..2 { out[i] = struct { v: u8 } }
                out
            }
            fn tag(comptime T: type) u32 { 1 }
            fn f() u32 { tag(TS[0]) +% tag(TS[1]) +% tag(TS[0]) }
            """)
        self.assertEqual(diags.items, [], diags.render("short"))
        tags = [s for s in symbols(prog) if s.startswith("charmi.tag(")]
        self.assertEqual(len(tags), 2)
        self.assertEqual(tags[0] + "#1", tags[1])
        self.assertEqual(len(set(symbols(prog))), len(symbols(prog)))

    def test_link_name_collision_is_i001(self):
        from charmi0 import cir, lower
        diags = Diagnostics()
        span = Span(SourceFile("x.charmi", "x"), 0, 1)
        a = cir.Function(name="a", symbol="charmi.f(u8)", params=[], ret=T.VOID, span=span)
        b = cir.Function(name="b", symbol="charmi.f(u8)", params=[], ret=T.VOID, span=span)
        lower.check_link_names([a, b], diags)
        self.assertEqual([d.code for d in diags.items], ["I001"])

    def test_link_suffix_hashes_long_text(self):
        self.assertEqual(CT.link_suffix("i32"), "i32")
        self.assertEqual(CT.link_suffix("?u8,[]i32"), "?u8,[]i32")
        long = CT.link_suffix("x" * 200)
        self.assertTrue(long.startswith("#"))
        self.assertEqual(len(long), 17)


class PrecheckMappingTests(unittest.TestCase):
    """Every L-code found while pre-checking becomes one C003 at the same
    span; everything else is dropped (decisions D-148)."""

    def test_l_codes_become_c003(self):
        src = SourceFile("x.charmi", "pub fn f(comptime T: type, x: T) void {}\n")
        span = Span(src, 38, 39)
        name = Span(src, 7, 8)
        diags = Diagnostics()
        diags.precheck_depth += 1
        diags.error("T001", "mismatched types", span)
        diags.error("L001", "Linear value `x` is not consumed on this path", span, label="goes out of scope")
        diags.error("B001", "use while mutably borrowed", span)
        diags.precheck_depth -= 1
        reported = D.precheck_errors(diags, 0, "f", name, ["T"])
        self.assertTrue(reported)
        self.assertEqual([d.code for d in diags.items], ["C003"])
        c = diags.items[0]
        self.assertEqual(c.span, span)
        self.assertIn("(L001)", c.message)
        self.assertIn("linear value `x`", c.message)
        self.assertIn(Label(name, "pre-checked with `T` linear"), c.secondary)
        self.assertIn("comptime assert_free(T)", c.help or "")

    def test_errors_of_real_work_stay(self):
        # Real work the pre-check causes (a constant, a real instance --
        # even inside the generic's own declaration) reports outside the
        # pre-check: its errors stay (decisions D-148).
        src = SourceFile("x.charmi", "pub fn f(comptime T: type) void {}\nconst X: u8 = 300\n")
        inside = Span(src, 0, 30)
        outside = Span(src, 50, 53)
        diags = Diagnostics()
        diags.precheck_depth += 1
        diags.error("T001", "dropped", inside)
        saved = diags.precheck_depth
        diags.precheck_depth = 0
        diags.error("T004", "integer 300 does not fit in `u8`", outside)
        diags.error("T001", "an error of a real instance", inside)
        diags.precheck_depth = saved
        diags.precheck_depth -= 1
        D.precheck_errors(diags, 0, "f", None, ["T"])
        self.assertEqual([d.code for d in diags.items], ["T004", "T001"])
        self.assertEqual(diags.items[1].message, "an error of a real instance")

    def test_the_error_limit_waits_for_the_mapping(self):
        diags = Diagnostics()
        src = SourceFile("x.charmi", "x")
        span = Span(src, 0, 1)
        diags.limit_suspended += 1
        diags.precheck_depth += 1
        for _ in range(D.MAX_ERRORS + 5):
            diags.error("T001", "dropped", span)
        diags.precheck_depth -= 1
        D.precheck_errors(diags, 0, "f", None, ["T"])
        diags.resume_limit()  # nothing left: no TooManyErrors
        self.assertEqual(diags.items, [])


class MemoTests(unittest.TestCase):
    def test_constructor_body_runs_once(self):
        uses = "\n".join(f"fn use{i}(x: List(u8)) usize {{ x.len }}" for i in range(10000))
        text = "fn List(comptime T: type) type { return struct { len: usize } }\n" + uses
        t0 = time.process_time()
        c, prog, diags = front(text)
        elapsed = time.process_time() - t0
        self.assertEqual(diags.items, [], diags.render("short"))
        made = [t for t in c.constructed if str(t) == "List(u8)"]
        self.assertEqual(len(made), 1)  # 10,000 uses, one evaluation of the body
        self.assertEqual(len(c.memo), 1)
        self.assertLess(elapsed, 20.0)

    @performance
    def test_a_thousand_instances_check_in_five_seconds(self):
        calls = " +% ".join(f"pick(u32, {i}, 1)" for i in range(1000))
        text = ("fn pick(comptime T: type, comptime k: u32, x: T) T { x +% k }\n"
                "fn f() u32 { " + calls + " }\n")
        best = float("inf")
        for _ in range(3):
            t0 = time.process_time()
            _, prog, diags = front(text)
            best = min(best, time.process_time() - t0)
            self.assertEqual(diags.items, [], diags.render("short"))
            if best < 5.0:
                break
        self.assertEqual(len([s for s in symbols(prog) if s.startswith("charmi.pick(")]), 1000)
        self.assertLess(best, 5.0)

    def test_memo_hit_costs_no_quota(self):
        # The constructor's call nests in a loop of 10 iterations; a hit
        # neither runs the body again nor ticks the quota.
        _, _, diags = front("""
            fn List(comptime T: type) type { return struct { len: usize } }
            const N: usize = {
                var n: usize = 0
                for i in 0..10 {
                    let t = List(u8)
                    n = n +% 1
                }
                n
            }
            """)
        self.assertEqual(diags.items, [], diags.render("short"))


class DeterminismTests(unittest.TestCase):
    """Type and instance names never contain a uid, so compiling a program
    twice in one process -- after compiling another one first, as the
    language server does -- gives byte-identical IR (spec 8.6)."""

    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp(prefix="charmi0-4b-")

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def emit(self, name: str, text: str) -> str:
        path = os.path.join(self.tmp, name + ".charmi")
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
        out = os.path.join(self.tmp, name + ".ll")
        diags = Diagnostics()
        opts = driver.Options(emit_llvm_path=out, output=None)
        driver.compile_file(path, opts, diags)
        self.assertFalse(diags.has_errors, diags.render("short"))
        with open(out, encoding="utf-8") as f:
            return f.read()

    def test_same_process_same_ir(self):
        prog = """
fn Pair(comptime A: type, comptime B: type) type {
    return struct { first: A, second: B, pub fn swap(self: Self) Pair(B, A) { Pair(B, A) { first: self.second, second: self.first } } }
}
fn Node(comptime T: type) type { return struct { v: T, next: ?*Node(T) } }
fn max(comptime T: type, a: T, b: T) T { if a > b { a } else { b } }
fn twice(comptime T: type, x: T) T { let f = fn |x| () T { x } f() }
pub fn main() i32 {
    let p = Pair(i32, u8) { first: 1, second: 2 }
    let q = p.swap()
    let n = Node(u8) { v: 1, next: null }
    max(i32, q.second, twice(i32, 3)) +% n.v as i32
}
"""
        other = """
fn Box(comptime T: type) type { return struct { v: T } }
fn id(comptime T: type, x: T) T { x }
pub fn main() i32 { let b = Box(u16) { v: 2 } id(i32, b.v as i32) }
"""
        first = self.emit("prog", prog)
        self.emit("other", other)
        second = self.emit("prog", prog)
        self.assertEqual(first, second)
        self.assertIn('@"charmi.max(i32)"', first)
        self.assertIn('@"charmi.Pair(i32,u8).swap"', first)

    def test_debug_info_names_instances(self):
        prog = ("fn max(comptime T: type, a: T, b: T) T { if a > b { a } else { b } }\n"
                "pub fn main() i32 { max(i32, 1, 2) }\n")
        path = os.path.join(self.tmp, "dbg.charmi")
        with open(path, "w", encoding="utf-8") as f:
            f.write(prog)
        out = os.path.join(self.tmp, "dbg.ll")
        diags = Diagnostics()
        driver.compile_file(path, driver.Options(emit_llvm_path=out, debug=True), diags)
        self.assertFalse(diags.has_errors, diags.render("short"))
        with open(out, encoding="utf-8") as f:
            ir = f.read()
        self.assertIn('DISubprogram(name: "max(i32)", linkageName: "charmi.max(i32)"', ir)


class ReviewFixTests(unittest.TestCase):
    """Phase 4b review fixes (decisions D-153)."""

    def test_type_parts_counts_a_tree(self):
        a = T.TupleType((T.U8, T.U8))
        b = T.TupleType((a, a))
        self.assertEqual(T.type_parts(T.U8, 10), 1)
        self.assertEqual(T.type_parts(a, 10), 3)
        self.assertEqual(T.type_parts(b, 10), 7)
        t: T.Type = T.U8
        for _ in range(200):
            t = T.TupleType((t, t))  # 2^201 leaves: the walk stops at the limit
        self.assertEqual(T.type_parts(t, 100), 101)

    def test_doubling_constructed_names_stay_short(self):
        # 24 levels of `Pair(A, A)`: names and link texts are cut, so the
        # check stays linear (D-153); the types stay distinct.
        lines = ["fn Pair(comptime A: type, comptime B: type) type { return struct { a: A, b: B } }",
                 "const A0 = u8"]
        for k in range(1, 25):
            lines.append(f"const A{k} = Pair(A{k - 1}, A{k - 1})")
        lines.append("fn size(comptime T: type) u8 { 1 }")
        lines.append("fn f() u8 { size(A24) +% size(A23) }")
        t0 = time.process_time()
        c, prog, diags = front("\n".join(lines) + "\n")
        self.assertEqual([d.code for d in diags.items], [])
        self.assertLess(time.process_time() - t0, 5.0)
        names = [st.name for st in prog.structs]
        self.assertTrue(max(len(n) for n in names) < 160, max(names, key=len))
        self.assertEqual(len(set(names)), len(names))  # `#k` where two cut names agree
        syms = symbols(prog)
        self.assertEqual(len(set(syms)), len(syms))

    def test_precheck_signature_instances_are_never_compiled(self):
        c, prog, diags = front("fn id(comptime T: type, x: T) T { x }\n"
                               "pub fn h(comptime T: type, x: T) T { id(T, x) }\n"
                               "fn f() u8 { h(u8, 1) }\n")
        self.assertEqual([d.code for d in diags.items], [])
        syms = symbols(prog)
        self.assertIn("charmi.id(u8)", syms)
        self.assertEqual([s for s in syms if "id(" in s], ["charmi.id(u8)"])
        self.assertEqual(len(prog.prechecks), 1)

    def test_dynamic_constructor_calls_share_the_memo(self):
        c, prog, diags = front("fn Wrap(comptime T: type) type { return struct { v: T } }\n"
                               "const D = comptime {\n"
                               "    var t: type = u8\n"
                               "    t = Wrap(t)\n"
                               "    Wrap(t)\n"
                               "}\n"
                               "const S = Wrap(Wrap(u8))\n")
        self.assertEqual([d.code for d in diags.items], [])
        d = c.entry.lookup("D")
        s = c.entry.lookup("S")
        assert isinstance(d, resolve.ConstSymbol) and isinstance(s, resolve.ConstSymbol)
        self.assertIsNotNone(d.value)
        self.assertIs(d.value.type_value, s.value.type_value)

    def test_member_link_names_differ_when_names_spell_alike(self):
        c, prog, diags = front("fn Named(comptime s: []u8) type { return struct { v: u8, "
                               "pub fn get(self: &Self) u8 { self.v } } }\n"
                               "fn f() u8 { Named(\"a b\") { v: 1 }.get() +% Named(\"a.b\") { v: 2 }.get() }\n")
        self.assertEqual([d.code for d in diags.items], [])
        gets = [s for s in symbols(prog) if s.endswith(".get") or ".get#" in s]
        self.assertEqual(len(gets), 2, symbols(prog))
        self.assertEqual(len(set(gets)), 2)


if __name__ == "__main__":
    unittest.main()
