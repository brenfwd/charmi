"""gdb and lldb on a Charmi program built with -g (docs/debugging.md, docs/checklists/debugger.md).

`charmi gdb` / `charmi lldb` load charmc/debugger/*.py; each test drives the debugger in batch mode: break at a
function, step, list the locals, print values through the printers.  A test is skipped when its debugger is not
installed.  The `charmi_types` tests need no debugger.
"""

from __future__ import annotations

import os
import re
import shutil
import sys
import tempfile
import unittest

from tests.unit.test_cross import charmc

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(REPO, "charmc", "debugger"))
import charmi_types as ct  # noqa: E402

# Seconds one batch session may take (it only stops a hung debugger).
DEBUGGER_TIMEOUT = 120

PROGRAM = """\
import std.io
import std.collections.List
import std.collections.Map
import std.str.String

const Point = struct { x: i32, y: i32 }
const Shape = enum { Circle(f64), Rect(Point), Empty }
const Color = enum { Red, Green, Blue }
const Bad = enum { Parse, Range }

fn parse(ok: bool) Bad!i32 {
    if ok { return Ok(5) }
    Err(Bad.Range)
}

fn work(n: i32, p: Point, xs: []i32, name: []u8, opt: ?i32, none: ?i32, sh: Shape, c: Color, r: Bad!i32,
        list: &List(i32), map: &Map(u32, i32), s: &String) i32 {
    var total = n +% p.x
    total = total +% p.y
    if opt is Some(v) { total = total +% v }
    total +% name.len.truncate(i32) +% list.len().truncate(i32)
}

pub fn main(env: Env) !void {
    defer env.finish()
    let alloc = env.allocator()
    defer var list = List(i32).init(alloc)
    list.push(1)?
    list.push(2)?
    defer var map = Map(u32, i32).init(alloc)
    map.insert(7, 70)?
    defer var s = String.init(alloc)
    s.push_str("héllo")?
    let arr: [_]i32 = [10, 20, 30, 40]
    let p = Point { x: 3, y: 4 }
    let total = work(42, p, &arr, "name", Some(7), None, Shape.Rect(p), Color.Green, parse(false), &list, &map, &s)
    io.println(&mut env.stdout(), "{}", total)
}
"""

# What the printers show for `work`'s arguments, in both debuggers.
EXPECTED_ARGS = {
    "name": '"name"',
    "opt": "Some(7)",
    "none": "None",
    "c": "Green",
    "r": "Err(Range)",
    "s": '"héllo"',
}


class ProgramCase(unittest.TestCase):
    """Builds PROGRAM once with -g into a temporary directory; `debug` runs `charmi gdb|lldb ARGS`."""

    tmp: str
    exe: str

    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp = tempfile.mkdtemp(prefix="charmi-debugger-")
        src = os.path.join(cls.tmp, "prog.charmi")
        with open(src, "w") as f:
            f.write(PROGRAM)
        cls.exe = os.path.join(cls.tmp, "prog")
        r = charmc(["build", src, "-g", "-o", cls.exe])
        if r.returncode != 0:
            raise AssertionError(r.stderr)

    @classmethod
    def tearDownClass(cls) -> None:
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def debug(self, which: str, args: list[str]) -> str:
        r = charmc([which] + args, env_extra={"XDG_CACHE_HOME": self.tmp}, timeout=DEBUGGER_TIMEOUT)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return r.stdout


@unittest.skipIf(shutil.which("gdb") is None, "no gdb")
class GdbTests(ProgramCase):
    def run_gdb(self, commands: list[str]) -> str:
        args = ["-batch", "-nx", "-iex", "set debuginfod enabled off"]
        for c in commands:
            args += ["-ex", c]
        return self.debug("gdb", args + [self.exe])

    def test_break_step_and_print(self) -> None:
        out = self.run_gdb(["break work", "run", "info args", "next", "next", "info locals", "p p", "p p.x",
                            "p xs", "p xs.ptr[3]", "p sh", "p *list", "p *map", "p n", "bt 1"])
        self.assertRegex(out, r"Breakpoint 1, work \(n=42, ")
        for name, text in EXPECTED_ARGS.items():
            self.assertRegex(out, rf"\n{name} = (0x[0-9a-f]+ )?{re.escape(text)}\n")
        self.assertIn("xs = len=4 = {10, 20, 30, 40}\n", out)
        self.assertIn("sh = Rect({x = 3, y = 4})\n", out)
        self.assertIn("total = 49\n", out)  # after two `next`s: 42 + 3 + 4
        self.assertIn("= {x = 3, y = 4}\n", out)
        self.assertIn("= 3\n", out)
        self.assertIn("= 40\n", out)
        self.assertIn("= len=2 = {1, 2}\n", out)
        self.assertIn("= len=1 = {[7] = 70}\n", out)
        self.assertIn("= 42\n", out)
        self.assertRegex(out, r"#0  work \(.*\) at .*prog\.charmi:\d+")

    def test_print_init(self) -> None:
        out = self.debug("gdb", ["--print-init"])
        self.assertRegex(out, r"^source .*/charmi/debugger/charmi_gdb\.py\n$")
        self.assertTrue(os.path.isfile(out.split(" ", 1)[1].strip()))


@unittest.skipIf(shutil.which("lldb") is None, "no lldb")
class LldbTests(ProgramCase):
    def run_lldb(self, commands: list[str]) -> str:
        args = ["--no-lldbinit", "-b"]
        for c in commands:
            args += ["-o", c]
        return self.debug("lldb", args + [self.exe])

    def test_break_step_and_print(self) -> None:
        out = self.run_lldb(["b work", "run", "frame variable", "next", "next", "v total", "v p.x", "v xs",
                             "v xs[3]", "v opt.Some", "v sh", "v sh.Rect.y", "v *list", "v list[1]", "v *map",
                             "p n", "p p.x", "bt 1"])
        self.assertRegex(out, r"stop reason = breakpoint 1\.1")
        for name, text in EXPECTED_ARGS.items():
            self.assertRegex(out, rf"\) {name} = (0x[0-9a-f]+ )?{re.escape(text)}\n")
        self.assertIn(") xs = len=4 {\n  [0] = 10\n  [1] = 20\n  [2] = 30\n  [3] = 40\n}\n", out)
        self.assertIn(") total = 49\n", out)
        self.assertIn(") p.x = 3\n", out)
        self.assertIn(") xs[3] = 40\n", out)
        self.assertIn(") opt.Some = 7\n", out)
        self.assertIn(") sh = Rect({x = 3, y = 4})\n", out)
        self.assertIn(") sh.Rect.y = 4\n", out)
        self.assertIn(") list[1] = 2\n", out)
        self.assertIn("[7] = 70\n", out)
        self.assertRegex(out, r"frame #0: .*`work\(n=42, ")

    def test_print_init(self) -> None:
        out = self.debug("lldb", ["--print-init"])
        self.assertRegex(out, r"^command script import .*/charmi/debugger/charmi_lldb\.py\n$")


class DebugInfoTests(ProgramCase):
    """The DWARF details the debuggers depend on, read from the LLVM IR (no debugger needed)."""

    def test_functions_are_named_as_in_the_source(self) -> None:
        # A linkageName (`charmi.work`) would be the name gdb shows and breaks on.
        ll = os.path.join(self.tmp, "prog.ll")
        r = charmc(["build", os.path.join(self.tmp, "prog.charmi"), "-g", "--emit-llvm=" + ll,
                    "-o", os.path.join(self.tmp, "prog2")])
        self.assertEqual(r.returncode, 0, r.stderr)
        with open(ll) as f:
            subprograms = [line for line in f if "DISubprogram(" in line and 'name: "work"' in line]
        self.assertEqual(len(subprograms), 1)
        self.assertNotIn("linkageName", subprograms[0])


class KindTests(unittest.TestCase):
    """charmi_types.kind_of: which printer a DWARF type gets."""

    def test_kinds(self) -> None:
        cases = [
            ("[]i32", ["ptr", "len"], ct.SLICE),
            ("[]mut Point", ["ptr", "len"], ct.SLICE),
            ("[]u8", ["ptr", "len"], ct.BYTES),
            ("std.str.String", ["alloc", "bytes"], ct.STRING),
            ("std.collections.List(i32)", ["buf", "len", "alloc"], ct.LIST),
            ("std.collections.map.Map(u32, i32)", ["ctrl", "keys", "vals", "cap", "len", "tombs", "alloc"], ct.MAP),
            ("?i32", ["tag", "payload"], ct.OPTIONAL),
            ("Bad!i32", ["tag", "payload"], ct.ERROR_UNION),
            ("Shape", ["tag", "payload"], ct.ENUM),
            ("Color", ["tag"], ct.ENUM),
            ("(i32, bool)", ["0", "1"], ct.TUPLE),
            ("Point", ["x", "y"], None),
            ("Tagged", ["tag", "name", "id"], None),
        ]
        for name, fields, kind in cases:
            self.assertEqual(ct.kind_of(name, fields), kind, name)

    def test_map_control_bytes(self) -> None:
        # slot 0 full (tag 0x12), slot 1 empty (0x80), slot 2 deleted (0xfe), rest empty
        word = 0x12 | (0x80 << 8) | (0xFE << 16) | int.from_bytes(b"\x80" * 5, "little") << 24
        self.assertEqual([ct.ctrl_full([word], s) for s in range(4)], [True, False, False, False])

    def test_text(self) -> None:
        self.assertEqual(ct.utf8_text(b'a"b\n\xff'), '"a\\"b\\n�"')
        self.assertEqual(ct.variant_text("Some", "7"), "Some(7)")
        self.assertEqual(ct.variant_text("None", None), "None")


if __name__ == "__main__":
    unittest.main()
