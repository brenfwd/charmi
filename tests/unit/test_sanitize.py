"""`--sanitize=address` and `--valgrind`: heap checking for Charmi's static executables.

* SanitizeFlagTests: `--sanitize=address` instruments the code (the `--emit-obj` object calls AddressSanitizer's
  checks); a target the static runtime is not built for is F0104; another sanitizer is a usage error.
* AddressSanitizerTests: a `--sanitize=address` executable links compiler-rt's ASan runtime built against LLVM-libc
  (tools/asan_rt_build.py) and is still static (tools/check_static.py); a clean program runs clean, and a heap
  overflow and a use-after-free stop it with ASan's report.
* ValgrindTests: `--valgrind` refuses a target Valgrind does not run on and `--c-malloc=scudo` (F0104: Scudo
  reserves more address space than Valgrind gives a program); a `--valgrind` executable is still static
  (tools/check_static.py), gives C code std's allocator (std.heap.cmalloc, whose Gpa issues the client requests)
  and runs the same outside Valgrind (the requests are no-ops); under memcheck, when `valgrind` is installed, a
  use-after-free and a heap overflow are reported, a clean program has no error and a leaked Gpa block is
  definitely lost.  `std.valgrind`'s requests
  are Valgrind's instruction sequence only under `--valgrind` (x86_64 and aarch64) and the constant 0 otherwise;
  they answer 0 outside Valgrind and reach Valgrind under it.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

from tests.unit.gaps import gap
from tests.unit.test_cross import charmi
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


# A read one byte past a 16-byte block, in a function of its own.
HELPER_OVERFLOW = """extern "c" {
    fn printf(fmt: *u8, ...) i32
    fn malloc(n: usize) ?*mut u8
    fn free(p: *mut u8) void
}

fn peek(p: *mut u8) u8 {
    // SAFETY: deliberately past the end, for ASan to report.
    unsafe { p.add(16).read() }
}

pub fn main() i32 {
    let p = unsafe { malloc(16) } ?? return 1
    unsafe { p.write(7) }
    let b = peek(p)
    unsafe { printf("%d\\n".ptr, b) }
    unsafe { free(p) }
    0
}
"""

# A C block nothing frees or points to.
LEAK = """extern "c" {
    fn malloc(n: usize) ?*mut u8
}

fn lose() void {
    let p = unsafe { malloc(48) } ?? return
    unsafe { p.write(1) }
}

pub fn main() i32 {
    lose()
    0
}
"""

# std's leak (tests/run/leak_check/leaks): a Box leaked before `env.finish()`.
STD_LEAK = """import std.mem
import std.mem.Box

fn run(env: &Env) !void {
    env.stdout().print("leaking one box\\n")?
    let b = Box(u32).init(env.allocator(), 7)?
    // SAFETY: a deliberate leak, for the check to find.
    unsafe { mem.leak(Box(u32), b) }
    Ok({})
}

pub fn main(env: Env) !void {
    let r = run(&env)
    env.finish()
    r
}
"""

# write(2) of 17 bytes from a 16-byte block: the overflow is in the system call's argument.
WRITE_OVERFLOW = """extern "c" {
    fn malloc(n: usize) ?*mut u8
    fn free(p: *mut u8) void
    fn write(fd: i32, p: *u8, n: usize) isize
}

pub fn main() i32 {
    let p = unsafe { malloc(16) } ?? return 1
    unsafe { p.write(65) }
    let n = unsafe { write(1, p, 17) }
    unsafe { free(p) }
    if n == 17 { 0 } else { 2 }
}
"""


def line_of(text: str, needle: str) -> int:
    """The 1-based line of ``text`` holding ``needle``."""
    return next(i for i, line in enumerate(text.splitlines(), 1) if needle in line)


class SanitizeFlagTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="charmi-sanitize-")
        self.addCleanup(self.tmp.cleanup)
        self.d = self.tmp.name
        self.src = write(os.path.join(self.d, "p.charmi"), CLEAN)

    @gap("compiler/src/cli/TODO.md", "`--valgrind`, `--sanitize`")
    def test_address_instruments_the_object(self):
        obj = os.path.join(self.d, "p.o")
        r = charmi(["build", self.src, "--sanitize=address", "--emit-obj", obj])
        self.assertEqual(r.returncode, 0, r.stderr)
        nm = subprocess.run(["nm", obj], capture_output=True, text=True)
        self.assertIn("__asan_report_", nm.stdout)

    @gap("compiler/src/cli/TODO.md", "`--valgrind`, `--sanitize`")
    def test_address_on_an_unsupported_target_is_f0104(self):
        exe = os.path.join(self.d, "p")
        r = charmi(["build", self.src, "--sanitize=address", "--target", "wasm32-wasi", "-o", exe])
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn("error[F0104]: `--sanitize=address` cannot link for this target", r.stderr)
        self.assertFalse(os.path.exists(exe))

    @gap("compiler/src/cli/TODO.md", "`--valgrind`, `--sanitize`")
    def test_other_sanitizers_are_usage_errors(self):
        r = charmi(["build", self.src, "--sanitize=thread"])
        self.assertEqual(r.returncode, 2)
        self.assertIn("invalid `--sanitize` value `thread` (expected `address`", r.stderr)


# ASan's report: its first line names the error, the faulting address and the registers (pinned up to the values).
ASAN_REPORT = r"==\d+==ERROR: AddressSanitizer: {what} on address 0x[0-9a-f]+ at pc 0x[0-9a-f]+ bp 0x[0-9a-f]+ sp 0x[0-9a-f]+"


def asan_runtime() -> str:
    """The ASan runtime entry for the host's LLVM-libc ("" when either is missing)."""
    import staticlink
    libc = staticlink.find_libc("x86_64", None)[0]
    return staticlink.find_vendored(staticlink.ASAN_RT, "x86_64", libc) if libc != "" else ""


@linux_x86
class AddressSanitizerTests(unittest.TestCase):
    def setUp(self):
        if asan_runtime() == "":
            self.skipTest("no ASan runtime entry: build it with `./x deps build asan-rt` (tools/asan_rt_build.py)")
        self.tmp = tempfile.TemporaryDirectory(prefix="charmi-asan-")
        self.addCleanup(self.tmp.cleanup)
        self.d = self.tmp.name

    def build(self, text: str, extra: list[str] | None = None) -> str:
        src = write(os.path.join(self.d, "a.charmi"), text)
        exe = os.path.join(self.d, "a")
        r = charmi(["build", src, "--sanitize=address", "-o", exe] + (extra or []))
        self.assertEqual(r.returncode, 0, r.stderr)
        return exe

    def run_alone(self, exe: str) -> subprocess.CompletedProcess:
        """Runs ``exe`` with no external symbolizer to find: what it prints is the runtime's own symbolization."""
        env = {k: v for k, v in os.environ.items() if not k.endswith("SAN_OPTIONS") and k != "ASAN_SYMBOLIZER_PATH"}
        env["PATH"] = self.d
        return subprocess.run([exe], capture_output=True, text=True, errors="replace", env=env,
                              timeout=60)

    def test_clean_program_is_static_and_runs_clean(self):
        exe = self.build(CLEAN)
        self.assertEqual(check_static.problems(exe), [])
        nm = subprocess.run(["nm", exe], capture_output=True, text=True)
        self.assertIn("__asan_init", nm.stdout)
        out = run_with_timeout([exe], 60)
        self.assertEqual((out.returncode, out.stdout, out.stderr), (0, "sum 332833500\n", ""))

    def test_aarch64_overflow_is_reported_under_qemu(self):
        qemu = shutil.which("qemu-aarch64")
        if qemu is None:
            self.skipTest("qemu-aarch64 is not installed")
        src = write(os.path.join(self.d, "a.charmi"), OVERFLOW)
        exe = os.path.join(self.d, "a64")
        r = charmi(["build", src, "--sanitize=address", "--target", "aarch64-unknown-linux-llvm", "-o", exe])
        if "error[F0202]" in r.stderr:
            self.skipTest("no aarch64 ASan runtime entry: `./x deps build asan-rt --arch aarch64`")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(check_static.problems(exe), [])
        out = run_with_timeout([qemu, exe], 120)
        self.assertEqual(out.returncode, 1, out.stderr)
        self.assertNotIn("<unknown module>", out.stderr)
        self.assertRegex(out.stderr, re.compile("^" + ASAN_REPORT.format(what="heap-buffer-overflow") + "$", re.M))

    def test_overflow_and_use_after_free_are_reported(self):
        for text, what in ((OVERFLOW, "heap-buffer-overflow"), (USE_AFTER_FREE, "heap-use-after-free")):
            with self.subTest(what=what):
                exe = self.build(text)
                out = run_with_timeout([exe], 60)
                self.assertEqual(out.returncode, 1, out.stderr)
                self.assertEqual(out.stdout, "")
                self.assertRegex(out.stderr, re.compile("^" + ASAN_REPORT.format(what=what) + "$", re.M))
                self.assertIn("READ of size 1", out.stderr)


    def test_report_names_the_function_and_line(self):
        exe = self.build(HELPER_OVERFLOW, ["-g"])
        out = self.run_alone(exe)
        self.assertEqual(out.returncode, 1, out.stderr)
        self.assertNotIn("<unknown module>", out.stderr)
        src = os.path.join(self.d, "a.charmi")
        self.assertRegex(out.stderr, re.compile(r"^    #0 0x[0-9a-f]+ in charmi\.peek " + re.escape(src)
                                                + ":" + str(line_of(HELPER_OVERFLOW, "p.add(16)")) + r":\d+$", re.M))
        self.assertRegex(out.stderr, re.compile(r"^    #1 0x[0-9a-f]+ in charmi:main " + re.escape(src)
                                                + ":" + str(line_of(HELPER_OVERFLOW, "malloc(16)")) + r":\d+$", re.M))

    def test_report_without_debug_information_names_the_function_and_offset(self):
        exe = self.build(HELPER_OVERFLOW)
        out = self.run_alone(exe)
        self.assertEqual(out.returncode, 1, out.stderr)
        self.assertRegex(out.stderr, re.compile(r"^    #0 0x[0-9a-f]+ in charmi\.peek\+0x[0-9a-f]+ \("
                                                + re.escape(exe) + r"\+0x[0-9a-f]+\)$", re.M))

    def test_leak_is_reported_once(self):
        exe = self.build(LEAK, ["-g"])
        out = self.run_alone(exe)
        self.assertEqual((out.returncode, out.stdout), (1, ""), out.stderr)
        self.assertIn("ERROR: LeakSanitizer: detected memory leaks", out.stderr)
        self.assertIn("Direct leak of 48 byte(s) in 1 object(s) allocated from:", out.stderr)
        self.assertRegex(out.stderr, re.compile(r"^    #1 0x[0-9a-f]+ in charmi\.lose ", re.M))
        self.assertIn("SUMMARY: AddressSanitizer: 48 byte(s) leaked in 1 allocation(s).", out.stderr)
        # `--leak-check` reports std's own leak itself: LeakSanitizer does not report it again.
        exe = self.build(STD_LEAK, ["--leak-check"])
        out = self.run_alone(exe)
        self.assertEqual((out.returncode, out.stdout, out.stderr),
                         (1, "leaking one box\n", "error: 1 allocations (4 bytes) still live at exit\n"))

    def test_overflow_into_a_system_call_is_reported(self):
        exe = self.build(WRITE_OVERFLOW, ["-g"])
        out = self.run_alone(exe)
        self.assertEqual(out.returncode, 1, out.stderr)
        self.assertRegex(out.stderr, re.compile("^" + ASAN_REPORT.format(what="heap-buffer-overflow") + "$", re.M))
        self.assertIn("READ of size 17", out.stderr)
        self.assertRegex(out.stderr, re.compile(r"^    #0 0x[0-9a-f]+ in write\b", re.M))


# Leaks one block of the process Gpa (`--leak-check`) and leaves through `process.exit`, which skips std's own check.
# The block is leaked in a function of its own: a pointer in a frame still live at the exit (`main`'s) would make it
# "still reachable" to memcheck, not lost.
GPA_LEAK = """import std.mem
import std.mem.Box
import std.process

fn leak_one(env: &Env) !void {
    let b = Box(u64).init(env.allocator(), 42)?
    // SAFETY: the leak is the point of the test
    unsafe { mem.leak(Box(u64), b) }
    Ok({})
}

pub fn main(env: Env) !void {
    errdefer env.finish()
    leak_one(&env)?
    env.finish()
    process.exit(0)
}
"""

# Hands memcheck a block of its own (std.valgrind), writes inside it, frees it, and prints the Valgrind layers.
REQUESTS = """import std.valgrind

extern "c" {
    fn printf(fmt: *u8, ...) i32
}

pub fn main(env: Env) !void {
    var buf: [64]u8 = [0u8] ** 64
    valgrind.malloclike(buf[16..32], 8, true)
    buf[20] = 7
    valgrind.freelike(buf[16..32], 8)
    unsafe { printf("layers %zu\\n".ptr, valgrind.layers()) }
    env.finish()
    Ok({})
}
"""

X86_64_REQUEST = "xchgq %rbx, %rbx"
AARCH64_REQUEST = "orr x10, x10, x10"


class ValgrindTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="charmi-valgrind-")
        self.addCleanup(self.tmp.cleanup)
        self.d = self.tmp.name

    def build(self, text: str, extra: list[str] | None = None) -> tuple[str, subprocess.CompletedProcess]:
        src = write(os.path.join(self.d, "v.charmi"), text)
        exe = os.path.join(self.d, "v")
        return exe, charmi(["build", src, "--valgrind", "-o", exe] + (extra or []))

    @gap("compiler/src/cli/TODO.md", "`--valgrind`, `--sanitize`")
    def test_unsupported_target_and_scudo_are_f0104(self):
        _, r = self.build(CLEAN, ["--target", "wasm32-wasi"])
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn("error[F0104]: `--valgrind` needs a Linux x86_64 or aarch64 target", r.stderr)
        # a Linux target: on a macOS host the default target would fail the target check first
        linux = ["--target", "aarch64-unknown-linux-llvm"] if sys.platform == "darwin" else []
        _, r = self.build(CLEAN, ["--c-malloc=scudo"] + linux)
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn("error[F0104]: `--valgrind` cannot run Scudo (`--c-malloc=scudo`)", r.stderr)

    @gap("compiler/src/cli/TODO.md", "`--valgrind`, `--sanitize`")
    @linux_x86
    def test_static_std_malloc_and_unchanged_outside_valgrind(self):
        for flags in ([], ["--c-malloc=charmi"]):
            with self.subTest(flags=flags):
                exe, r = self.build(CLEAN, flags)
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertEqual(check_static.problems(exe), [])
                nm = subprocess.run(["nm", exe], capture_output=True, text=True)
                self.assertIn("std.heap.cmalloc", nm.stdout)
                self.assertNotIn("scudo", nm.stdout)
                out = run_with_timeout([exe], 60)
                self.assertEqual((out.returncode, out.stdout), (0, "sum 332833500\n"))

    def emitted_ir(self, flags: list[str]) -> str:
        src = write(os.path.join(self.d, "r.charmi"), REQUESTS)
        ll = os.path.join(self.d, "r.ll")
        r = charmi(["build", src, "-o", os.path.join(self.d, "r"), f"--emit-llvm={ll}"] + flags)
        self.assertEqual(r.returncode, 0, r.stderr)
        with open(ll, encoding="utf-8") as f:
            return f.read()

    @gap("compiler/src/cli/TODO.md", "`--emit-llvm`: the IR printer")
    @linux_x86
    def test_client_request_is_emitted_only_under_valgrind(self):
        self.assertIn(X86_64_REQUEST, self.emitted_ir(["--valgrind"]))
        self.assertIn(AARCH64_REQUEST, self.emitted_ir(["--valgrind", "--target", "aarch64-linux"]))
        plain = self.emitted_ir([])
        self.assertNotIn(X86_64_REQUEST, plain)
        self.assertNotIn("asm sideeffect", plain)

    @gap("compiler/src/cli/TODO.md", "`--valgrind`, `--sanitize`")
    @linux_x86
    def test_client_requests_answer_0_outside_valgrind(self):
        for flags in ([], ["--valgrind"]):
            with self.subTest(flags=flags):
                src = write(os.path.join(self.d, "r.charmi"), REQUESTS)
                exe = os.path.join(self.d, "r")
                r = charmi(["build", src, "-o", exe] + flags)
                self.assertEqual(r.returncode, 0, r.stderr)
                out = run_with_timeout([exe], 60)
                self.assertEqual((out.returncode, out.stdout), (0, "layers 0\n"), out.stderr)

    @gap("compiler/src/cli/TODO.md", "`--valgrind`, `--sanitize`")
    @linux_x86
    def test_client_requests_reach_valgrind(self):
        vg = shutil.which("valgrind")
        if vg is None:
            self.skipTest("valgrind is not installed")
        exe, r = self.build(REQUESTS)
        self.assertEqual(r.returncode, 0, r.stderr)
        out = run_with_timeout([vg, "-q", "--error-exitcode=99", exe], 300)
        self.assertEqual((out.returncode, out.stdout), (0, "layers 1\n"), out.stderr)

    @gap("compiler/src/cli/TODO.md", "`--valgrind`, `--sanitize`")
    @linux_x86
    def test_memcheck_sees_the_gpa_s_blocks(self):
        vg = shutil.which("valgrind")
        if vg is None:
            self.skipTest("valgrind is not installed")
        exe, r = self.build(CLEAN, ["--leak-check"])
        self.assertEqual(r.returncode, 0, r.stderr)
        clean = run_with_timeout([vg, "-q", "--error-exitcode=99", "--leak-check=full", exe], 300)
        self.assertEqual((clean.returncode, clean.stdout), (0, "sum 332833500\n"), clean.stderr)
        exe, r = self.build(GPA_LEAK, ["--leak-check"])
        self.assertEqual(r.returncode, 0, r.stderr)
        leak = run_with_timeout([vg, "--leak-check=full", exe], 300)
        self.assertIn("definitely lost: 8 bytes in 1 blocks", leak.stderr)

    @gap("compiler/src/cli/TODO.md", "`--valgrind`, `--sanitize`")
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
