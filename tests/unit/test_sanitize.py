"""`--sanitize=address` and `--valgrind`: heap checking for Charmi's static executables (decision sanitizers).

* SanitizeFlagTests: `--sanitize=address` instruments the code (the `--emit-obj` object calls AddressSanitizer's
  checks) and stops at the link with D014 (no static ASan runtime against LLVM-libc yet); another sanitizer is a
  usage error.
* ValgrindTests: `--valgrind` refuses a target Valgrind does not run on and `--c-malloc=charmi` (D014); a
  `--valgrind` executable is still static (tools/check_static.py), wraps the C allocator (`__wrap_malloc`) and runs
  the same outside Valgrind (the client requests are no-ops); under memcheck, when `valgrind` is installed, a
  use-after-free and a heap overflow are reported and a clean program has no error.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import unittest

from tests.unit.test_cross import charmi0
from tests.unit.test_static import run_with_timeout, write

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(REPO, "tools"))
import check_static  # noqa: E402

linux_x86 = unittest.skipUnless(sys.platform.startswith("linux") and os.uname().machine == "x86_64",
                                "Valgrind's x86_64 Linux host")

# Grows a list (realloc), allocates over-aligned and zeroed blocks through std, frees everything.
CLEAN = """import std.collections.List

extern "c" {
    fn printf(fmt: *u8, ...) i32
}

fn squares(env: &Env) !u64 {
    var l = List(u64).init(env.allocator())
    defer l.deinit()
    var i: u64 = 0
    while i < 1000 {
        l.push(i *% i)?
        i = i +% 1
    }
    var sum: u64 = 0
    for x in l.as_slice() { sum = sum +% x }
    Ok(sum)
}

pub fn main(env: Env) !void {
    errdefer env.finish()
    let sum = squares(&env)?
    unsafe { printf("sum %llu\\n".ptr, sum) }
    env.finish()
    Ok({})
}
"""

# Reads one byte of a 16-byte block: `{at}` is `free(p)` then offset 0 (a use after free), or offset 16 (past the end).
BAD = """extern "c" {
    fn printf(fmt: *u8, ...) i32
    fn malloc(n: usize) ?*mut u8
    fn free(p: *mut u8) void
}

pub fn main() i32 {
    let p = unsafe { malloc(16) } ?? return 1
    unsafe { p.write(7) }
    BEFORE
    // SAFETY: deliberately wrong, for memcheck to report.
    let b = unsafe { p.add(OFFSET).read() }
    unsafe { printf("%d\\n".ptr, b) }
    AFTER
    0
}
"""
USE_AFTER_FREE = BAD.replace("BEFORE", "unsafe { free(p) }").replace("OFFSET", "0").replace("AFTER", "")
OVERFLOW = BAD.replace("BEFORE", "").replace("OFFSET", "16").replace("AFTER", "unsafe { free(p) }")


class SanitizeFlagTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="charmi-sanitize-")
        self.addCleanup(self.tmp.cleanup)
        self.d = self.tmp.name
        self.src = write(os.path.join(self.d, "p.charmi"), CLEAN)

    def test_address_instruments_and_refuses_the_link(self):
        obj = os.path.join(self.d, "p.o")
        r = charmi0(["build", self.src, "--sanitize=address", "--emit-obj", obj])
        self.assertEqual(r.returncode, 0, r.stderr)
        nm = subprocess.run(["nm", obj], capture_output=True, text=True)
        self.assertIn("__asan_report_", nm.stdout)
        r = charmi0(["build", self.src, "--sanitize=address", "-o", os.path.join(self.d, "p")])
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn("error[D014]: `--sanitize=address` cannot link yet", r.stderr)
        self.assertIn("build with `--valgrind`", r.stderr)
        self.assertFalse(os.path.exists(os.path.join(self.d, "p")))

    def test_other_sanitizers_are_usage_errors(self):
        r = charmi0(["build", self.src, "--sanitize=thread"])
        self.assertEqual(r.returncode, 2)
        self.assertIn("invalid `--sanitize` value `thread` (expected `address`", r.stderr)


class ValgrindTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="charmi-valgrind-")
        self.addCleanup(self.tmp.cleanup)
        self.d = self.tmp.name

    def build(self, text: str, extra: list[str] | None = None) -> tuple[str, subprocess.CompletedProcess]:
        src = write(os.path.join(self.d, "v.charmi"), text)
        exe = os.path.join(self.d, "v")
        return exe, charmi0(["build", src, "--valgrind", "-o", exe] + (extra or []))

    def test_unsupported_target_and_charmi_malloc_are_d014(self):
        _, r = self.build(CLEAN, ["--target", "wasm32-wasi"])
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn("error[D014]: `--valgrind` needs a Linux x86_64 or aarch64 target", r.stderr)
        _, r = self.build(CLEAN, ["--c-malloc=charmi"])
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn("`--valgrind` wraps C's own allocator, which `--c-malloc=charmi` replaces", r.stderr)

    @linux_x86
    def test_static_wrapped_and_unchanged_outside_valgrind(self):
        exe, r = self.build(CLEAN)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(check_static.problems(exe), [])
        nm = subprocess.run(["nm", exe], capture_output=True, text=True)
        self.assertIn("__wrap_malloc", nm.stdout)
        out = run_with_timeout([exe], 60)
        self.assertEqual((out.returncode, out.stdout), (0, "sum 332833500\n"))

    @linux_x86
    def test_memcheck_reports_use_after_free_and_overflow(self):
        vg = shutil.which("valgrind")
        if vg is None:
            self.skipTest("valgrind is not installed")
        exe, r = self.build(CLEAN)
        self.assertEqual(r.returncode, 0, r.stderr)
        clean = run_with_timeout([vg, "-q", "--error-exitcode=99", exe], 300)
        self.assertEqual(clean.returncode, 0, clean.stderr)
        for text, what in ((USE_AFTER_FREE, "inside a block of size 16 free'd"),
                           (OVERFLOW, "0 bytes after a block of size 16 alloc'd")):
            with self.subTest(what=what):
                exe, r = self.build(text)
                self.assertEqual(r.returncode, 0, r.stderr)
                bad = run_with_timeout([vg, "-q", "--error-exitcode=99", exe], 300)
                self.assertEqual(bad.returncode, 99, bad.stderr)
                self.assertIn("Invalid read of size 1", bad.stderr)
                self.assertIn(what, bad.stderr)


if __name__ == "__main__":
    unittest.main()
