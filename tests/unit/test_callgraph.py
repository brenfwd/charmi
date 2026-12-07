"""Unit tests for: the call graph, recursion and stack bounds
(spec 5.5, 7.1, 8.1 steps 6 and 8, 8.3).

Covers ``callgraph.build`` (direct, extern and indirect edges, address-taken
functions, closures, calls in ``unsafe`` blocks), ``sccs``, P0201 (rejected
and accepted cycles, one error per group, the closing call, the notes),
sema of ``@recursive(max_depth = N)`` and ``@stack_hint(N)`` (the set gets
``StackExhausted``, T0707 / T0001 / I0002), the lowered prologue, codegen
(thread-local counts, the restore at every ``ret``, ``main`` setting the
stack limit, ``"warn-stack-size"``), the frame sizes LLVM reports and the
cross-check of that method against ``llc -stack-size-section`` and the
emitted assembly, the bounds (``compute_bounds`` on given frames, P0202 and
its notes), the stack-pointer test at run time, ``--main-stack`` /
``[package] main-stack``.
"""

from __future__ import annotations

import os
import re
import subprocess
import tempfile
import textwrap
import unittest

from tests import compiler


ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def write_program(directory: str, name: str, text: str) -> str:
    path = os.path.join(directory, name)
    with open(path, "w", encoding="utf-8") as f:
        f.write(textwrap.dedent(text))
    return path


# ---------------------------------------------------------------------------
# The graph


# ---------------------------------------------------------------------------
# P0201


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


# ---------------------------------------------------------------------------
# Run-time roots and reachability


class ReachabilityTests(unittest.TestCase):


    def test_emit_llvm_has_no_comptime_only_recursion(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = os.path.join(tmp, "out.ll")
            r = subprocess.run([*compiler.command(), "build",
                                os.path.join(ROOT, "tests", "run", "comptime_recursion.charmi"),
                                "-o", os.path.join(tmp, "a.out"), "--emit-llvm=" + out],
                               capture_output=True, text=True, cwd=ROOT)
            self.assertEqual(r.returncode, 0, r.stderr)
            with open(out) as f:
                text = f.read()
        self.assertNotIn("charmi.fib", text)  # no `fib` symbol (the format string names it)
        self.assertNotIn("@fib", text)
        self.assertIn('@"charmi:main"', text)


# ---------------------------------------------------------------------------
# Codegen


class CodegenTests(unittest.TestCase):

    def test_llvm_fatal_errors_are_reported(self):
        # bpfel has no thread-local storage: LLVM aborts while emitting the
        # object.  The emission runs in a child process, so the compiler
        # survives and reports F0201 with LLVM's message.
        with tempfile.TemporaryDirectory() as tmp:
            path = write_program(tmp, "r.charmi", RECURSIVE)
            r = subprocess.run([*compiler.command(), "build", path, "--target", "bpfel",
                                "-o", os.path.join(tmp, "r"), "--error-format=short"],
                               capture_output=True, text=True, cwd=ROOT)
        if "unknown target triple" in r.stderr:
            self.skipTest("llvmlite without the BPF target")
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn("error[F0201]: LLVM failure: LLVM stopped with signal 6 while emitting the object: "
                      "LLVM ERROR: Cannot select", r.stderr)


# ---------------------------------------------------------------------------
# Frame sizes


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


class FrameSizeTests(unittest.TestCase):


    def test_build_prints_no_frame_reports(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = write_program(tmp, "s.charmi", SIZES)
            r = subprocess.run([*compiler.command(), "build", path, "-o", os.path.join(tmp, "s")],
                               capture_output=True, text=True, cwd=ROOT)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stderr, "")

    def stack_report(self, text: str) -> str:
        # `--stack-report`'s stderr for a program built at -O0.
        with tempfile.TemporaryDirectory() as tmp:
            path = write_program(tmp, "app.charmi", text)
            r = subprocess.run([*compiler.command(), "build", "--stack-report", path, "-o", os.path.join(tmp, "app")],
                               capture_output=True, text=True, cwd=ROOT, env=dict(os.environ, CHARMI_NO_CACHE="1"))
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stderr

    def test_stack_report_rows_bound_each_entry(self):
        # One row per entry: `main` reaches `mid` through an indirect call, the thread through its closure; each
        # bound holds at least `mid`'s and `leaf`'s arrays (8000 + 16000 bytes), and the spawn's explicit size is
        # the stack it is measured against.
        err = self.stack_report(STACK_ENTRIES)
        self.assertIn("stack report: each entry's worst-case stack bound", err)
        main = re.search(r"main `main`: (\d+) bytes .* of 8388608 bytes \(8 MiB\)\n    path: main -> mid -> leaf\n", err)
        self.assertIsNotNone(main, err)
        self.assertGreaterEqual(int(main.group(1)), 24000)
        spawned = re.search(r"thread `\{closure@app.charmi:(\d+):\d+\}` spawned at \S+app.charmi:\d+:\d+: (\d+) bytes .*"
                            r" of 65536 bytes \(64 KiB\)\n    path: \{closure@app.charmi:\d+:\d+\} -> mid -> leaf\n", err)
        self.assertIsNotNone(spawned, err)
        self.assertGreaterEqual(int(spawned.group(2)), 24000)

    def test_stack_report_names_a_recursion(self):
        err = self.stack_report(FULL_DEPTH)
        self.assertRegex(err, r"path: main -> show -> depth \(recursion, bounded by its `@recursive` counts\)")

    def test_stack_report_lists_the_whole_path(self):
        # CHARMI_STACK_REPORT: the entry's bound, each recursion's pieces and the largest frames on stderr,
        # also when the bound fits.
        with tempfile.TemporaryDirectory() as tmp:
            path = write_program(tmp, "r.charmi", FULL_DEPTH)
            env = dict(os.environ, CHARMI_STACK_REPORT="1", CHARMI_NO_CACHE="1")
            r = subprocess.run([*compiler.command(), "build", path, "-o", os.path.join(tmp, "r")],
                               capture_output=True, text=True, cwd=ROOT, env=env)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertRegex(r.stderr, r"stack report: `[^`]+` may need \d+ bytes")
        self.assertIn("`depth` is `@recursive(max_depth = 30)`: up to 30 activations", r.stderr)
        self.assertIn("largest frames:", r.stderr)


# ---------------------------------------------------------------------------
# Bounds on given frames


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

STACK_ENTRIES = """
import std.heap
import std.thread

fn leaf(salt: u64) u64 {
    var buf = [0u64] ** 2000
    for i in 0usize..2000 { buf[i] = salt +% i as u64 }
    buf[1999]
}
fn mid(salt: u64) u64 {
    var buf = [0u64] ** 1000
    for i in 0usize..1000 { buf[i] = leaf(salt +% i as u64) }
    buf[999]
}
fn small(salt: u64) u64 { salt +% 1 }
fn pick(n: u64) fn(u64) u64 { if n == 0 { mid } else { small } }
pub fn main() i32 {
    let f = pick(0)
    let x = f(3)
    match thread.spawn(heap.page(), 64 * 1024, fn |x| () u64 { mid(x) }) {
        Ok(h) => { let _ = h.join() },
        Err(_) => {},
    }
    (x % 2).truncate(i32)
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


if __name__ == "__main__":
    unittest.main()
