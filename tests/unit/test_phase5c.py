"""Phase 5c: `linear dyn I` (spec 3.5; decisions D-235..D-239): the syntax,
`types.LinearDynType` (kinds, layout, display, link spelling), sema's
conversion and calls, the CIR dump, codegen (consuming slots and generated
entries, deterministic IR, DWARF, no allocation in the conversion), the
linearity and borrow rules, and the cost of many conversions."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

from charmi0 import ast, comptime, driver, parser, reflect
from charmi0 import types as T
from charmi0.diagnostics import Diagnostics, SourceFile
from tests.procs import performance  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
RUN_TESTS = ["linear_dyn_basic.charmi", "linear_dyn_containers.charmi", "linear_dyn_views.charmi",
             "std_io_interfaces.charmi"]

PRELUDE = """
import std.heap
import std.mem

extern "c" { fn printf(fmt: *u8, ...) i32 }

const Job = interface {
    const K: u32 = 1
    fn get(self: &Self) u32
    fn add(self: &mut Self) void
    fn done(self: Self) u32
    fn twice(self: Self) u32 { self.done() *% 2 }
}

const Step = struct {
    n: u32,
    pub fn get(self: &Step) u32 { self.n }
    pub fn add(self: &mut Step) void { self.n = self.n +% 1 }
    pub fn done(self: Step) u32 { self.n }
}

const Other = struct {
    n: u8,
    pub fn get(self: &Other) u32 { self.n as u32 }
    pub fn add(self: &mut Other) void {}
    pub fn done(self: Other) u32 { 3 }
    pub fn twice(self: Other) u32 { 4 }
}
"""

MAIN = PRELUDE + """
fn run(a: mem.Allocator) mem.AllocError!u32 {
    let b = mem.Box(Step).new(a, Step { n: 1 })?
    let c = match mem.Box(Other).new(a, Other { n: 2 }) {
        Ok(c) => c,
        Err(e) => {
            b.deinit()
            return Err(e)
        },
    }
    var ld = linear dyn Job(b)
    ld.add()
    let k = ld.K +% ld.get()
    let o = linear dyn Job(c)
    Ok(k +% ld.done() +% o.twice())
}

pub fn main() i32 {
    var gpa = match heap.Gpa.init(heap.page()) { Ok(g) => g, Err(_) => return 1 }
    let n = match run(gpa.allocator()) { Ok(v) => v, Err(_) => 0 }
    unsafe { printf("%u\\n".ptr, n) }
    match gpa.deinit() { Ok(_) => 0, Err(_) => 2 }
}
"""


def parse_text(text: str) -> tuple[ast.Module, Diagnostics]:
    diags = Diagnostics()
    mod = parser.parse(SourceFile("t.charmi", text), diags)
    return mod, diags


class Tmp(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp(prefix="charmi-5c-")

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def write(self, text: str, name: str = "t.charmi") -> str:
        path = os.path.join(self.tmp, name)
        with open(path, "w") as fh:
            fh.write(text)
        return path

    def check(self, text: str) -> list[str]:
        diags = Diagnostics()
        driver.compile_file(self.write(text), driver.Options(check_only=True), diags)
        out: list[str] = []
        for d in diags.items:
            if d.severity == "error":
                out.append(d.code)
        return out

    def build(self, text: str, opt_level: object = 0, debug: bool = False) -> driver.Result:
        diags = Diagnostics()
        res = driver.compile_file(self.write(text), driver.Options(opt_level=opt_level, debug=debug), diags)
        self.assertEqual(diags.items, [], diags.render("short"))
        assert res.ir_text is not None
        return res


class ParserTests(unittest.TestCase):
    def test_type_and_conversion_forms(self):
        mod, diags = parse_text("fn f(x: linear dyn Task, y: [2]linear dyn Task, z: ?linear dyn Task) linear dyn Task {"
                                "\n    linear dyn Task(b)\n}\n")
        self.assertFalse(diags.has_errors, diags.render("short"))
        fn = mod.items[0]
        assert isinstance(fn, ast.FnDecl) and fn.body is not None
        p0 = fn.params[0].ty
        self.assertIsInstance(p0, ast.DynType)
        assert isinstance(p0, ast.DynType)
        self.assertTrue(p0.linear)
        assert fn.body.tail is not None
        self.assertIsInstance(fn.body.tail, ast.DynConvert)
        assert isinstance(fn.body.tail, ast.DynConvert)
        self.assertTrue(fn.body.tail.linear)

    def test_malformed_forms(self):
        for text in ("fn f(x: linear dyn &Task) void {}\n", "fn f() void {\n    let x = linear dyn Task(b, a)\n}\n",
                     "fn f(x: linear u8) void {}\n"):
            _, diags = parse_text(text)
            self.assertTrue(diags.has_errors, text)
            self.assertEqual(diags.items[0].code, "S001", text)


class TypeTests(unittest.TestCase):
    def test_kinds_layout_and_display(self):
        it = T.InterfaceType(name="Task")
        alloc = T.StructType(name="Allocator")
        alloc.fields = [T.StructField("raw", T.DynType(T.InterfaceType(name="RawAllocator"), False)),
                        T.StructField("depth", T.U16)]
        ld = T.LinearDynType(it, alloc)
        self.assertTrue(T.is_linear(ld))
        self.assertFalse(T.is_copyable(ld))
        self.assertTrue(T.contains_ref(ld))
        self.assertTrue(T.is_view(ld))
        self.assertTrue(T.is_linear(T.ArrayType(ld, 2)))
        self.assertEqual(str(ld), "linear dyn Task")
        self.assertEqual(ld, T.LinearDynType(it, None))  # by interface identity only
        self.assertNotEqual(ld, T.LinearDynType(T.InterfaceType(name="Task")))
        self.assertNotEqual(ld, T.DynType(it, True))
        self.assertEqual(T.size_of(ld), 8 + 24 + 8)
        self.assertEqual(T.align_of(ld), 8)
        self.assertEqual(reflect.kind_name(ld), "LinearDyn")
        self.assertNotEqual(comptime.type_link_text(ld), comptime.type_link_text(T.DynType(it, True)))
        keys = comptime.TypeKeys()
        self.assertNotEqual(comptime.type_key(ld, keys), comptime.type_key(T.DynType(it, True), keys))

    def test_consumer_field(self):
        lay = T.ViewLayout()
        lay.methods = ["a", "b"]
        lay.consts = [("K", T.U32)]
        lay.embeds = 1
        lay.consumers = ["done"]
        self.assertEqual(lay.consumer_field(0), 4)


class SemaTests(Tmp):
    def test_the_program_runs_clean(self):
        self.assertEqual(self.check(MAIN), [])

    def test_conversion_errors(self):
        self.assertEqual(self.check(PRELUDE + "fn f(s: Step) void {\n    let x = linear dyn Job(s)\n}\n"
                                    "pub fn main() void {}\n"), ["T001"])
        self.assertEqual(self.check(PRELUDE + "const Nope = struct { n: u8 }\nfn f(b: mem.Box(Nope)) void {\n"
                                    "    let x = linear dyn Job(b)\n}\npub fn main() void {}\n"), ["C005"])
        self.assertEqual(self.check(PRELUDE + "const V = interface { fn v(self: &Self) void }\n"
                                    "fn f(x: linear dyn V) void {}\npub fn main() void {}\n"), ["C007"])
        self.assertEqual(self.check(PRELUDE + "fn f(b: mem.Box(Step)) void {\n    comptime {\n"
                                    "        let x = linear dyn Job(b)\n    }\n}\npub fn main() void {}\n"), ["C008", "C001"])

    def test_calls(self):
        self.assertEqual(self.check(PRELUDE + "fn f(x: linear dyn Job) u32 {\n    x.add()\n    x.done()\n}\n"
                                    "pub fn main() void {}\n"), ["T006"])
        self.assertEqual(self.check(PRELUDE + "fn f(x: linear dyn Job) u32 {\n    let n = x.get()\n    n\n}\n"
                                    "pub fn main() void {}\n"), ["L001"])
        self.assertEqual(self.check(PRELUDE + "fn f(x: linear dyn Job) u32 {\n    x.done() +% x.done()\n}\n"
                                    "pub fn main() void {}\n"), ["L002"])

    def test_generic_argument_is_its_own_instance(self):
        text = PRELUDE + """
fn Hold(comptime T: type) type {
    return linear struct {
        x: T,
        const Self = @This()
        pub fn take(self: Self) T {
            let Self { x } = self
            x
        }
    }
}
fn f(a: Hold(linear dyn Job), b: Hold(dyn Job)) u32 {
    let v = b.take()
    a.take().done() +% v.get()
}
pub fn main() void {}
"""
        self.assertEqual(self.check(text), [])


class CirTests(Tmp):
    def test_dump(self):
        diags = Diagnostics()
        res = driver.compile_file(self.write(MAIN), driver.Options(check_only=True), diags)
        self.assertFalse(diags.has_errors, diags.render("short"))
        from charmi0 import cir
        assert res.program is not None
        text = cir.format_program(res.program)
        self.assertRegex(text, r"make_linear_dyn move %_\d+, @vtable\.Step\.Job : linear dyn Job")
        self.assertRegex(text, r"linear_dyn_view move %_\d+ : dyn Job")
        self.assertRegex(text, r"call consume <Job\.done #0>\(move %_\d+\)")
        self.assertRegex(text, r"call consume <Job\.twice #1>\(move %_\d+\)")
        self.assertIn("    consume #0 done = @charmi:ldyn.Step.Job.done", text)
        self.assertIn("    consume #1 twice = @charmi:ldyn.Step.Job.twice", text)


class CodegenTests(Tmp):
    def test_tables_and_entries(self):
        ir_text = self.build(MAIN).ir_text
        assert ir_text is not None
        entries = sorted(set(re.findall(r'define [^@]*@"(charmi:ldyn\.[^"]*)"', ir_text)))
        self.assertEqual(entries, ["charmi:ldyn.Other.Job.done", "charmi:ldyn.Other.Job.twice",
                                   "charmi:ldyn.Step.Job.done", "charmi:ldyn.Step.Job.twice"])
        table = re.search(r'^@"vtable\.Step\.Job" = private unnamed_addr constant \{([^}]*)\}', ir_text, re.M)
        assert table is not None
        self.assertEqual(table.group(1).count("ptr"), 4)  # get, add, done, twice (K is an i32)
        # The box is freed only inside the entries (through `unbox`), never at the conversion.
        main = ir_text[ir_text.index('define internal i32 @"charmi:run"') if 'define internal i32 @"charmi:run"'
                       in ir_text else 0:]
        self.assertNotIn("Box(Step).unbox", main[:main.find("\n}\n")])

    def test_ir_is_the_same_across_compiles(self):
        path = os.path.join(ROOT, "tests", "run", "linear_dyn_basic.charmi")
        outs: list[str] = []
        for seed in ("0", "4242"):
            env = dict(os.environ)
            env["PYTHONHASHSEED"] = seed
            ll = os.path.join(self.tmp, "t" + seed + ".ll")
            r = subprocess.run([sys.executable, "-m", "charmi0", "build", path, "-o", os.path.join(self.tmp, "t" + seed),
                                "--emit-llvm=" + ll], cwd=ROOT, env=env, capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            with open(ll) as fh:
                outs.append(fh.read())
        self.assertEqual(outs[0], outs[1])

    def test_4h_programs_are_unchanged(self):
        # No conversion: a table of an interface with a consuming member has
        # no consuming slots.
        text = PRELUDE + """
pub fn main() i32 {
    var s = Step { n: 1 }
    let v = dyn Job(&mut s)
    v.add()
    let n = v.get()
    if n == 2 { 0 } else { 1 }
}
"""
        ir_text = self.build(text).ir_text
        assert ir_text is not None
        self.assertNotIn("ldyn.", ir_text)
        table = re.search(r'^@"vtable\.Step\.Job" = private unnamed_addr constant \{([^}]*)\}', ir_text, re.M)
        assert table is not None
        self.assertEqual(table.group(1).count("ptr"), 2)

    @unittest.skipIf(shutil.which("llvm-dwarfdump") is None, "llvm-dwarfdump not installed")
    def test_dwarf_verifies(self):
        for level in (0, 2, "s"):
            res = self.build(MAIN, level, True)
            obj = os.path.join(self.tmp, "o.o")
            assert res.object_code is not None
            with open(obj, "wb") as fh:
                fh.write(res.object_code)
            ver = subprocess.run(["llvm-dwarfdump", "--verify", obj], capture_output=True, text=True)
            self.assertEqual(ver.returncode, 0, ver.stdout[-2000:] + ver.stderr)
            if level == 0:
                info = subprocess.run(["llvm-dwarfdump", "--debug-info", obj], capture_output=True, text=True).stdout
                self.assertIn('("linear dyn Job")', info)
                self.assertIn('("alloc")', info)


class BorrowTests(Tmp):
    def test_view_and_arena_loans(self):
        text = PRELUDE + """
fn f(j: linear dyn Job) u32 {
    var x = j
    let v = dyn Job(&mut x)
    let n = x.get()
    v.add()
    n +% x.done()
}
pub fn main() void {}
"""
        self.assertEqual(self.check(text), ["B001"])
        text2 = PRELUDE + """
fn f() mem.AllocError!u32 {
    var ar = heap.Arena.init(heap.page())?
    let b = match mem.Box(Step).new(ar.allocator(), Step { n: 1 }) {
        Ok(b) => b,
        Err(e) => {
            ar.deinit()
            return Err(e)
        },
    }
    let ld = linear dyn Job(b)
    ar.deinit()
    Ok(ld.done())
}
pub fn main() void {}
"""
        self.assertEqual(self.check(text2), ["L008"])


class LinearityTests(Tmp):
    def test_for_consumes_each_element(self):
        text = PRELUDE + """
fn f(a: [2]linear dyn Job) u32 {
    var n: u32 = 0
    for j in a { n = n +% j.done() }
    n
}
fn g(a: [2]linear dyn Job) void {
    for j in a { let k = j.get() }
}
pub fn main() void {}
"""
        self.assertEqual(self.check(text), ["L001"])


# The baseline program's check + codegen CPU time on the reference machine
# (16 cores): 3.4-5.6 s measured at load ~35 (2026-11-01), so about 3 s idle.
BASE_SECONDS = 3.0


@performance
class PerformanceTests(Tmp):
    def test_many_conversions(self):
        # 100 types, one 10-member interface with 2 consuming members, 1,000
        # conversions (10 per type, one function each), each consumed.  The
        # baseline is the same program unboxing each box instead: the
        # conversions, tables and entries add under 2 s to check + codegen.
        members = []
        k = 0
        while k < 8:
            members.append(f"    fn m{k}(self: &Self) u32")
            k += 1
        members.append("    fn c0(self: Self) u32")
        members.append("    fn c1(self: Self) u32")
        parts = ["import std.mem\n", "const I = interface {\n" + "\n".join(members) + "\n}\n"]
        t = 0
        while t < 100:
            body = "".join(f"    pub fn m{k}(self: &S{t}) u32 {{ {k} }}\n" for k in range(8))
            parts.append(f"const S{t} = struct {{\n    n: u32,\n{body}    pub fn c0(self: S{t}) u32 {{ self.n }}\n"
                         f"    pub fn c1(self: S{t}) u32 {{ 1 }}\n}}\n")
            t += 1
        base = "".join(parts)

        def program(use: str) -> str:
            fns: list[str] = []
            n = 0
            t2 = 0
            while t2 < 100:
                r = 0
                while r < 10:
                    fns.append(f"fn run{n}(a: mem.Allocator) u32 {{\n    match mem.Box(S{t2}).new(a, S{t2} {{ n: {r} }}) {{\n"
                               f"        Ok(b) => {{\n            let x = {use}\n            x.c0()\n        }},\n"
                               "        Err(_) => 0,\n    }\n}\n")
                    r += 1
                    n += 1
                t2 += 1
            return base + "".join(fns) + "pub fn main() void {}\n"

        def once(path: str) -> float:
            # CPU time of this process for one check + codegen of ``path``.
            start = time.process_time()
            diags = Diagnostics()
            driver.compile_file(path, driver.Options(), diags)
            used = time.process_time() - start
            self.assertFalse(diags.has_errors, diags.render("short")[:2000])
            return used

        paths = [self.write(program("b.unbox()"), "base.charmi"), self.write(program("linear dyn I(b)"), "dyn.charmi")]
        once(paths[0])  # warm-up (imports, the std modules' first parse): not counted
        # Three (baseline, conversions) pairs, each measured back to back so
        # both see the same load (CPU time still grows with it: cache and
        # memory contention); the pair with the best ratio counts.
        best = None
        for _ in range(3):
            t0 = once(paths[0])
            t1 = once(paths[1])
            if best is None or (t1 - t0) / t0 < (best[1] - best[0]) / best[0]:
                best = (t0, t1)
        t0, t1 = best
        # 2 s on the reference machine, where the baseline takes BASE_SECONDS
        # when it is idle; a slower or loaded host (a bigger baseline) gets
        # the same bound relative to its speed.
        budget = 2.0 * max(1.0, t0 / BASE_SECONDS)
        self.assertLess(t1 - t0, budget, f"{t0:.2f}s -> {t1:.2f}s (budget {budget:.2f}s)")


if __name__ == "__main__":
    unittest.main()
