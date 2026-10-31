"""DWARF debug information (``-g``; spec 8.3, decisions D-098; charmi0/debuginfo.py).

The IR-level checks always run; the object-file checks use ``llvm-dwarfdump``
(DWARF verifier, line table, DIEs) and ``addr2line`` when they are installed.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
import unittest

from charmi0 import codegen, driver
from charmi0.__main__ import UsageError, parse_args
from charmi0.diagnostics import Diagnostics

UTIL = """\
pub fn twice(x: i32) i32 {
    let y = x +% x
    y
}
"""

MAIN = """\
import util

extern "c" { fn printf(fmt: *u8, ...) i32 }

const Node = struct {
    value: i32,
    next: ?*Node,
}

const Shape = enum { Circle(u32), Rect((u32, u32)), Empty }

const View = struct { items: []i32, name: []u8 }

fn area(s: Shape) u32 {
    match s {
        .Circle(r) => r *% r *% 3,
        .Rect((w, h)) => w *% h,
        .Empty => 0,
    }
}

fn sum(v: View) i32 {
    var total: i32 = 0
    for x in v.items {
        total = total +% x
    }
    total
}

pub fn main() i32 {
    let xs = [1, 2, 3]
    let v = View { items: &xs, name: "xs" }
    let n = Node { value: 7, next: null }
    let flag: bool = true
    let ratio: f64 = 1.5
    let pair = (3u8, 4u16)
    let k = 5
    let add = fn |&k| (a: i32) i32 { a +% k }
    let f: fn(i32) i32 = util.twice
    let total = sum(v) +% add(1) +% f(n.value)
    let a = area(Shape.Rect((2, 3)))
    unsafe { let _ = printf("%d %u %d %d\\n".ptr, total, a, flag as i32, pair.1 as i32) }
    0
}
"""

EXPECTED_OUTPUT = "26 6 1 4\n"


def function_bodies(ir_text: str) -> list[list[str]]:
    """The instruction lines of every defined function (labels, debug
    records and comments left out)."""
    out: list[list[str]] = []
    cur: list[str] | None = None
    for line in ir_text.split("\n"):
        s = line.strip()
        if s.startswith("define "):
            cur = []
            continue
        if cur is not None and s == "}":
            out.append(cur)
            cur = None
            continue
        if cur is None or s == "" or s == "{" or s.startswith(";") or s.startswith("#dbg"):
            continue
        if re.match(r'^[\w.$"-]+:', s):
            continue  # a block label
        cur.append(s)
    return out


class DebugInfoTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp(prefix="charmi-dbg-")
        with open(os.path.join(self.tmp, "util.charmi"), "w") as f:
            f.write(UTIL)
        self.main = os.path.join(self.tmp, "main.charmi")
        with open(self.main, "w") as f:
            f.write(MAIN)

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def compile(self, debug: bool, opt_level: object = 0, link: bool = False) -> driver.Result:
        out = os.path.join(self.tmp, "prog") if link else None
        opts = driver.Options(opt_level=opt_level, output=out, debug=debug)
        diags = Diagnostics()
        res = driver.compile_file(self.main, opts, diags)
        self.assertEqual(diags.items, [], diags.render("short"))
        self.assertIsNotNone(res.ir_text)
        return res

    def write_object(self, res: driver.Result, name: str) -> str:
        path = os.path.join(self.tmp, name)
        assert res.object_code is not None
        with open(path, "wb") as f:
            f.write(res.object_code)
        return path

    def test_ir_metadata(self):
        res = self.compile(True)
        ir_text = res.ir_text
        assert ir_text is not None
        self.assertEqual(ir_text.count("!DICompileUnit("), 1)
        self.assertIn("!llvm.dbg.cu", ir_text)
        self.assertIn('"Dwarf Version"', ir_text)
        self.assertIn('"Debug Info Version"', ir_text)
        defined = len(re.findall(r"^define ", ir_text, re.M))
        self.assertEqual(ir_text.count("!DISubprogram("), defined)
        for fn in re.findall(r"^define [^\n]*", ir_text, re.M):
            self.assertIn("!dbg !", fn)
        # One DIFile per source file, both modules.
        self.assertIn('filename: "main.charmi"', ir_text)
        self.assertIn('filename: "util.charmi"', ir_text)
        # Every instruction has a source location.
        for body in function_bodies(ir_text):
            for inst in body:
                self.assertIn("!dbg", inst, inst)
        # Parameters and named locals are declared (not temporaries).
        for name in ("s", "v", "xs", "n", "flag", "ratio", "pair", "k", "add", "f", "total", "a", "x", "y",
                     "self", "r", "w", "h"):
            self.assertRegex(ir_text, r'!DILocalVariable\([^)]*name: "' + name + '"', name)
        self.assertNotIn('name: "_', ir_text)
        declares = ir_text.count("call void @\"llvm.dbg.declare\"")
        self.assertEqual(declares, ir_text.count("!DILocalVariable("))
        self.assertRegex(ir_text, r'DILocalVariable\([^)]*arg: 1[^)]*name: "s"')
        # Types: a recursive struct through a forward declaration, an enum
        # with an enumeration tag and a payload union, a slice, a tuple.
        self.assertIn("DIFlagFwdDecl", ir_text)
        self.assertIn('name: "Shape.tag"', ir_text)
        self.assertIn("DW_TAG_union_type", ir_text)
        self.assertIn('name: "[]i32"', ir_text)
        self.assertIn('name: "(u8, u16)"', ir_text)
        self.assertIn('name: "fn(i32) i32"', ir_text)
        # The IR verifies (the debug info verifier included).
        codegen.parse_and_verify(ir_text)

    def test_without_g_no_debug_info(self):
        res = self.compile(False)
        assert res.ir_text is not None
        self.assertNotIn("!dbg", res.ir_text)
        self.assertNotIn("DICompileUnit", res.ir_text)
        self.assertNotIn("llvm.dbg", res.ir_text)

    def test_optimized_flag(self):
        res = self.compile(True, 2)
        assert res.ir_text is not None
        self.assertIn("isOptimized: true", res.ir_text)
        self.assertIn("DISPFlagOptimized", res.ir_text)
        res0 = self.compile(True, 0)
        assert res0.ir_text is not None
        self.assertIn("isOptimized: false", res0.ir_text)

    def test_runs_with_g_at_every_level(self):
        for level in (0, 2, "s"):
            res = self.compile(True, level, link=True)
            assert res.exe_path is not None
            proc = subprocess.run([res.exe_path], capture_output=True, text=True, timeout=30)
            self.assertEqual(proc.stdout, EXPECTED_OUTPUT, level)

    @unittest.skipIf(shutil.which("llvm-dwarfdump") is None, "llvm-dwarfdump not installed")
    def test_dwarf_verifies_and_has_lines_and_variables(self):
        for level in (0, 2):
            res = self.compile(True, level)
            obj = self.write_object(res, f"prog{level}.o")
            ver = subprocess.run(["llvm-dwarfdump", "--verify", obj], capture_output=True, text=True)
            self.assertEqual(ver.returncode, 0, ver.stdout + ver.stderr)
            self.assertIn("No errors.", ver.stdout)
        res = self.compile(True, 0)
        obj = self.write_object(res, "prog.o")
        lines = subprocess.run(["llvm-dwarfdump", "--debug-line", obj], capture_output=True, text=True).stdout
        rows: set[int] = set()
        for m in re.finditer(r"^0x[0-9a-f]+\s+(\d+)\s", lines, re.M):
            rows.add(int(m.group(1)))
        # `area`'s match arms, `sum`'s loop and add, `main`'s calls, util's add.
        for line in (14, 16, 17, 22, 24, 25, 30, 40, 41, 42, 2):
            self.assertIn(line, rows, sorted(rows))
        info = subprocess.run(["llvm-dwarfdump", "--debug-info", obj], capture_output=True, text=True).stdout
        self.assertIn('DW_AT_name\t("main.charmi")', info)
        self.assertIn('DW_AT_linkage_name\t("charmi.sum")', info)
        for name in ("area", "sum", "main", "util.twice"):
            self.assertIn('DW_AT_name\t("' + name + '")', info)
        self.assertRegex(info, r'DW_TAG_variable\n(?:\s+DW_AT_location[^\n]*\n(?:\s+\[[^\n]*\n)*)?'
                               r'\s+DW_AT_name\t\("total"\)\n[^\n]*\n\s+DW_AT_decl_line\t\(23\)')
        self.assertIn('DW_TAG_formal_parameter', info)
        self.assertRegex(info, r'DW_AT_decl_file\t\("[^"]*util\.charmi"\)')

    @unittest.skipIf(shutil.which("addr2line") is None or shutil.which("nm") is None, "binutils not installed")
    def test_executable_maps_addresses_to_lines(self):
        res = self.compile(True, 0, link=True)
        assert res.exe_path is not None
        syms = subprocess.run(["nm", res.exe_path], capture_output=True, text=True).stdout
        addr = ""
        for line in syms.split("\n"):
            parts = line.split()
            if len(parts) == 3 and parts[2] == "charmi.sum":
                addr = parts[0]
        self.assertNotEqual(addr, "")
        out = subprocess.run(["addr2line", "-e", res.exe_path, "0x" + addr], capture_output=True, text=True).stdout
        self.assertTrue(out.strip().endswith("main.charmi:22"), out)

    def test_cli_flags(self):
        args = parse_args(["build", "a.charmi", "-g"])
        self.assertTrue(args.debug)
        args = parse_args(["build", "a.charmi", "-g", "-g0"])
        self.assertFalse(args.debug)
        args = parse_args(["build", "a.charmi", "-O2"])
        self.assertFalse(args.debug)  # off by default at every level (D-098)
        args = parse_args(["run", "a.charmi", "-Os", "-g"])
        self.assertTrue(args.debug)
        with self.assertRaises(UsageError):
            parse_args(["check", "a.charmi", "-g"])


# Decisions D-099 (phase 2f review): programs that broke -g or its claims.
SHAPES = """\
extern "c" {
    fn printf(fmt: *u8, ...) i32
    fn exit(code: i32) never
}

const N = struct { f: fn(N) i32, v: i32 }
const E = enum { A(i32), F(fn(E) i32) }
const H = [2305843009213693952]u8
const Big = struct { pad: [2305843009213693930]u8, tail: u8, x: i32 }

fn get_v(n: N) i32 { n.v }
fn eval(e: E) i32 { match e { .A(v) => v, .F(_) => 0 } }
fn huge(h: &H, b: &Big) void {}

fn finish(code: i32) never {
    unsafe { exit(code) }
}

fn sum(n: N, e: E, x: i32) i32 {
    var total: i32 = 0
    defer {
        total = total +% 0
    }
    total = (n.f)(n) +% eval(e) +% x
    total
}

pub fn main() i32 {
    let n = N { f: get_v, v: 4 }
    let e = E.A(3)
    let x = 1 let x = x +% 1 let x = x +% 10
    let total = sum(n, e, x)
    unsafe { let _ = printf("%d\\n".ptr, total) }
    finish(0)
}
"""


class DebugInfoReviewTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp(prefix="charmi-dbg2-")

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def compile_file(self, path: str, opt_level: object = 0, link: bool = False) -> driver.Result:
        out = os.path.join(self.tmp, "prog") if link else None
        diags = Diagnostics()
        res = driver.compile_file(path, driver.Options(opt_level=opt_level, output=out, debug=True), diags)
        self.assertEqual(diags.items, [], diags.render("short"))
        self.assertIsNotNone(res.object_code)
        return res

    def compile_src(self, src: str, opt_level: object = 0, link: bool = False) -> driver.Result:
        path = os.path.join(self.tmp, "shapes.charmi")
        with open(path, "w") as f:
            f.write(src)
        return self.compile_file(path, opt_level, link)

    def verify(self, res: driver.Result, name: str) -> str:
        obj = os.path.join(self.tmp, name)
        assert res.object_code is not None
        with open(obj, "wb") as f:
            f.write(res.object_code)
        ver = subprocess.run(["llvm-dwarfdump", "--verify", obj], capture_output=True, text=True)
        self.assertEqual(ver.returncode, 0, ver.stdout[-3000:] + ver.stderr)
        self.assertIn("No errors.", ver.stdout)
        return obj

    def test_recursive_fn_types_huge_types_and_unreachable(self):
        # A struct / enum named by value in its own `fn` field (forward
        # declaration), a type of 2^61 bytes behind a reference (sizes left out; D-234 makes bigger values T021), and the
        # `unreachable` after `exit` (it has a `!dbg` too).
        for level in (0, 2, "s"):
            res = self.compile_src(SHAPES, level, link=True)
            assert res.exe_path is not None
            proc = subprocess.run([res.exe_path], capture_output=True, text=True, timeout=30)
            self.assertEqual(proc.stdout, "19\n", level)
        res = self.compile_src(SHAPES)
        ir_text = res.ir_text
        assert ir_text is not None
        self.assertIn("unreachable, !dbg !", ir_text)
        for body in function_bodies(ir_text):
            for inst in body:
                self.assertIn("!dbg", inst, inst)
        self.assertNotIn("18446744073709551616", ir_text)
        self.assertIn("nameTableKind: None", ir_text)
        codegen.parse_and_verify(ir_text)

    def test_shadowing_lets_on_one_line_are_three_variables(self):
        res = self.compile_src(SHAPES)
        ir_text = res.ir_text
        assert ir_text is not None
        xs: list[str] = []
        for line in ir_text.split("\n"):
            if "distinct !DILocalVariable(" in line and 'name: "x"' in line and "line: 31," in line:
                xs.append(line)
        self.assertEqual(len(xs), 3, xs)  # distinct nodes, one per `let`

    @unittest.skipIf(shutil.which("llvm-dwarfdump") is None, "llvm-dwarfdump not installed")
    def test_optimized_objects_verify(self):
        # -O2 / -Os location lists use DW_OP_convert, whose base types LLVM
        # leaves out of `.debug_names`; charmi0 emits no such table.
        here = os.path.dirname(os.path.abspath(__file__))
        send_all = os.path.join(os.path.dirname(here), "run", "send_all.charmi")
        for level in (0, 2, "s"):
            obj = self.verify(self.compile_file(send_all, level), "send_all" + str(level) + ".o")
            sections = subprocess.run(["llvm-objdump", "-h", obj], capture_output=True, text=True).stdout
            self.assertNotIn(".debug_names", sections)
        for level in (0, 2, "s"):
            self.verify(self.compile_src(SHAPES, level), "shapes" + str(level) + ".o")

    @unittest.skipIf(shutil.which("llvm-dwarfdump") is None, "llvm-dwarfdump not installed")
    def test_every_statement_line_has_a_row_at_O0(self):
        # -O0 -g runs no SROA, so the store of `var total` (line 20) and the
        # defer body (line 22) keep their line-table rows.
        obj = self.verify(self.compile_src(SHAPES), "lines.o")
        lines = subprocess.run(["llvm-dwarfdump", "--debug-line", obj], capture_output=True, text=True).stdout
        rows: set[int] = set()
        for m in re.finditer(r"^0x[0-9a-f]+\s+(\d+)\s", lines, re.M):
            rows.add(int(m.group(1)))
        for line in (16, 20, 22, 24, 25, 29, 30, 31, 32, 33, 34):
            self.assertIn(line, rows, sorted(rows))


if __name__ == "__main__":
    unittest.main()
