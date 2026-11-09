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


if __name__ == "__main__":
    unittest.main()
