"""Sealed binaries, rung 1: `env.seal()` installs a seccomp allowlist derived from the call
graph, `charmi build --seal-report` prints it, and F0205 refuses a sealing program that reaches a C function no table
knows.  Linux only (elsewhere the seal is a no-op)."""

from __future__ import annotations

import os
import shutil
import signal
import subprocess
import sys
import tempfile
import unittest

from tests.unit.gaps import gap
from tests import compiler

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# A system call the program cannot reach through std: `getppid`, made through LLVM-libc's raw `syscall`, which the
# seal tables map to `seccomp` only.  `sealed` decides whether the program seals first.
RAW_CALL = """
import std.io
import std.target

extern "c" {
    fn syscall(n: i64, ...) i64
}

pub fn main(env: Env) !void {
    defer env.finish()
    SEAL
    io.println(&mut env.stdout(), "before")?
    let nr: i64 = if target.arch == .X86_64 { 110 } else { 173 }
    // SAFETY: getppid takes no arguments.
    let r = unsafe { syscall(nr) }
    io.println(&mut env.stdout(), "after {}", r > 0)?
    Ok()
}
"""

WORKS = """
import std.collections.List
import std.io

pub fn main(env: Env) !void {
    defer env.finish()
    env.seal()
    var xs = List(u64).init(env.allocator())
    defer xs.deinit()
    for i in 0..1000 { xs.push(i as u64)? }
    let start = env.clock().now()
    let later = env.clock().now()
    io.println(&mut env.stdout(), "sealed {} {}", xs.len(), later.since(start).is_some())?
    Ok()
}
"""

UNKNOWN = """
import std.io

extern "c" {
    fn getppid() i32
}

pub fn main(env: Env) !void {
    defer env.finish()
    env.seal()
    // SAFETY: no arguments.
    let p = unsafe { getppid() }
    io.println(&mut env.stdout(), "{}", p)?
    Ok()
}
"""

# A test build has no `main`: every `pub` function is a call graph root, std's `Env.seal` among them, yet nothing
# seals, so a C function no table knows is no F0205 (train 16: every charmi module's tests were refused).
UNKNOWN_IN_TEST = """
extern "c" {
    fn getppid() i32
}

test "an unknown C function in a test build" {
    // SAFETY: no arguments.
    let _ = unsafe { getppid() }
}
"""


@unittest.skipUnless(sys.platform.startswith("linux"), "seccomp is Linux's")
class SealTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp(prefix="charmi-seal-")

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def build(self, text: str, *flags: str) -> subprocess.CompletedProcess[str]:
        path = os.path.join(self.tmp, "main.charmi")
        with open(path, "w") as fh:
            fh.write(text)
        exe = os.path.join(self.tmp, "prog")
        return subprocess.run([*compiler.command(), "build", path, "-o", exe, *flags], cwd=ROOT,
                              capture_output=True, text=True, timeout=600)

    def run_built(self) -> subprocess.CompletedProcess[str]:
        return subprocess.run([os.path.join(self.tmp, "prog")], capture_output=True, text=True, timeout=60)

    @gap("compiler/src/driver/build/TODO.md", "linking with the vendored libraries of a target (F0201, F0202)")
    def test_sealed_program_still_works(self) -> None:
        b = self.build(WORKS)
        self.assertEqual(b.returncode, 0, b.stdout + b.stderr)
        r = self.run_built()
        self.assertEqual((r.returncode, r.stdout), (0, "sealed 1000 true\n"), r.stderr)

    @gap("compiler/src/driver/build/TODO.md", "linking with the vendored libraries of a target (F0201, F0202)")
    def test_unreached_syscall_kills_a_sealed_program(self) -> None:
        b = self.build(RAW_CALL.replace("SEAL", "env.seal()"))
        self.assertEqual(b.returncode, 0, b.stdout + b.stderr)
        r = self.run_built()
        self.assertEqual(r.returncode, -signal.SIGSYS, r.stdout + r.stderr)
        self.assertEqual(r.stdout, "before\n")

    def test_unsealed_program_makes_the_call(self) -> None:
        b = self.build(RAW_CALL.replace("SEAL", ""))
        self.assertEqual(b.returncode, 0, b.stdout + b.stderr)
        r = self.run_built()
        self.assertEqual((r.returncode, r.stdout), (0, "before\nafter true\n"), r.stderr)

    @gap("compiler/src/driver/build/TODO.md", "linking with the vendored libraries of a target (F0201, F0202)")
    def test_audit_seal_logs_and_allows(self) -> None:
        b = self.build(RAW_CALL.replace("SEAL", "env.seal_audit()"))
        self.assertEqual(b.returncode, 0, b.stdout + b.stderr)
        r = self.run_built()
        self.assertEqual((r.returncode, r.stdout), (0, "before\nafter true\n"), r.stderr)

    @gap("compiler/src/cli/TODO.md", "`--seal-report`")
    def test_report_lists_allowed_and_denied(self) -> None:
        b = self.build(WORKS, "--seal-report")
        self.assertEqual(b.returncode, 0, b.stdout + b.stderr)
        lines = b.stdout.splitlines()
        arch = "aarch64" if os.uname().machine in ("aarch64", "arm64") else "x86_64"
        self.assertEqual(lines[0], f"seal: {arch}-linux, env.seal() is reached")
        allowed = lines[1].split(":", 1)[1].split()
        for name in ("write", "mmap", "futex", "exit_group", "seccomp", "getrandom"):
            self.assertIn(name, allowed)
        for name in ("execve", "socket", "connect", "openat", "tkill", "prctl"):
            self.assertNotIn(name, allowed)
        self.assertIn("execve", lines[2])
        self.assertIn("paths: not restricted", lines[3])

    @gap("compiler/src/cli/TODO.md", "`--seal-report`")
    def test_report_without_seal(self) -> None:
        b = self.build('import std.io\n\npub fn main(env: Env) !void {\n    defer env.finish()\n'
                       '    io.println(&mut env.stdout(), "hi")?\n    Ok()\n}\n', "--seal-report")
        self.assertEqual(b.returncode, 0, b.stdout + b.stderr)
        self.assertIn("env.seal() is not called", b.stdout.splitlines()[0])

    @gap("compiler/src/driver/build/TODO.md", "linking with the vendored libraries of a target (F0201, F0202)")
    def test_unknown_c_function_is_f0205(self) -> None:
        b = self.build(UNKNOWN)
        self.assertNotEqual(b.returncode, 0)
        out = b.stdout + b.stderr
        self.assertIn("F0205", out)
        self.assertIn("`env.seal()` cannot derive a system call policy: `getppid` is a C function with no system call "
                      "entry", out)
        self.assertIn("add the function and the Linux system calls it makes to compiler/src/checkers/seal.charmi's `LIBC` (`Uses { c: \"getppid\"", out)

    def test_unknown_c_function_in_a_test_build_is_not_f0205(self) -> None:
        path = os.path.join(self.tmp, "t.charmi")
        with open(path, "w") as fh:
            fh.write(UNKNOWN_IN_TEST)
        r = subprocess.run([*compiler.command(), "test", path], cwd=ROOT, capture_output=True, text=True,
                           timeout=600)
        self.assertNotIn("F0205", r.stdout + r.stderr)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_sealing_program_tests_link_in_both_profiles(self) -> None:
        # A dev test build keeps std.sys.seccomp's call to `charmi_seal_syscalls`, so charmi defines it in test
        # builds too (fix-seal-dev-link: a charmi older than the seal codegen failed the dev build with F0202 while
        # --release optimized the call away).
        path = os.path.join(self.tmp, "t.charmi")
        with open(path, "w") as fh:
            fh.write(WORKS + '\ntest "a sealing program\'s tests" {\n    let _ = 1\n}\n')
        for flags in ([], ["--release"]):
            r = subprocess.run([*compiler.command(), "test", path, *flags], cwd=ROOT, capture_output=True, text=True,
                               timeout=600)
            self.assertEqual(r.returncode, 0, f"{flags}: {r.stdout}{r.stderr}")
            self.assertIn("1 passed", r.stdout, flags)


if __name__ == "__main__":
    unittest.main()
