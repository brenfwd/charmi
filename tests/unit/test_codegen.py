"""Unit tests for the Python codegen and driver and the CLI (__main__).

CIR is built by hand with ``cir.FunctionBuilder``; programs are compiled,
linked with the system C compiler and executed end to end.

Run: ``uv run python -m unittest tests.unit.test_codegen -v``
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
from tests import compiler


ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


# ---------------------------------------------------------------------------
# Small CIR construction helpers


# ---------------------------------------------------------------------------
# Build and run helpers


class CodegenTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp(prefix="charmi-test-")

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)


    def run_exe(self, exe: str) -> subprocess.CompletedProcess:
        return subprocess.run([exe], capture_output=True, text=True, timeout=30)


# ---------------------------------------------------------------------------
# Tests: end-to-end programs


# ---------------------------------------------------------------------------
# Tests: IR shape


# ---------------------------------------------------------------------------
# Tests: object emission and targets


# ---------------------------------------------------------------------------
# Tests: driver


# ---------------------------------------------------------------------------
# Tests: CLI


def run_cli(args: list[str], cwd: str | None = None,
            extra_env: dict[str, str] | None = None) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    env.update(extra_env or {})
    env["PYTHONPATH"] = ROOT + os.pathsep + env.get("PYTHONPATH", "")
    return subprocess.run(compiler.command() + args, cwd=cwd or ROOT,
                          capture_output=True, text=True, timeout=120, env=env)


class CliTests(CodegenTestCase):


    @gap("compiler/src/cli/TODO.md", "`charmi run` of several files")
    def test_run_several_files(self):
        ok = os.path.join(self.tmp, "ok.charmi")
        bad = os.path.join(self.tmp, "bad.charmi")
        with open(ok, "w", encoding="utf-8") as f:
            f.write("pub fn main() i32 {\n    3\n}\n")
        with open(bad, "w", encoding="utf-8") as f:
            f.write("pub fn main() i32 {\n    nope\n}\n")
        proc = run_cli(["run", "tests/run/hello.charmi", ok, "tests/run/main_void.charmi"])
        self.assertEqual(proc.returncode, 3, proc.stderr)
        self.assertEqual(proc.stdout.count("==> "), 3)
        self.assertIn("==> tests/run/hello.charmi <==\nHello, Charmi!\n", proc.stdout)
        proc = run_cli(["check", bad, "tests/run/hello.charmi", "--error-format=short"])
        self.assertEqual(proc.returncode, 1)
        self.assertIn("error[N0001]", proc.stderr)
        self.assertIn("==> tests/run/hello.charmi <==", proc.stdout)

    @gap("compiler/src/cli/TODO.md", "`charmi` usage text, memory statistics and IR options of tests/unit/test_codegen.py")
    def test_cli_exit_codes(self):
        proc = run_cli(["frob"])
        self.assertEqual(proc.returncode, 2)
        # An unknown command prints one error with a help line, not the overview (pkgcmd C3c).
        self.assertIn("unknown command `frob`", proc.stderr)
        self.assertIn("charmi help", proc.stderr)
        proc = run_cli(["--help"])
        self.assertEqual(proc.returncode, 0)
        self.assertIn("usage:", proc.stdout)
        # `test` with no FILE outside a package, or a DIR that is neither a
        # package nor the standard library: usage errors.
        proc = run_cli(["test"], cwd=self.tmp)
        self.assertEqual(proc.returncode, 2, proc.stderr)
        self.assertIn("usage:", proc.stderr)
        proc = run_cli(["test", self.tmp])
        self.assertEqual(proc.returncode, 2, proc.stderr)
        self.assertIn("neither a package", proc.stderr)
        missing = os.path.join(self.tmp, "missing.charmi")
        proc = run_cli(["check", missing, "--error-format=short"])
        self.assertEqual(proc.returncode, 1)
        self.assertEqual(proc.stdout, "")
        self.assertIn("error[K0301]", proc.stderr)
        self.assertNotIn("Traceback", proc.stderr)
        proc = run_cli(["build", missing])
        self.assertEqual(proc.returncode, 1)
        self.assertIn("error[K0301]: cannot read input file", proc.stderr)
        self.assertIn("aborting due to 1 previous error", proc.stderr)


FRONTEND_MODULES = ("lexer", "parser", "resolve", "sema", "lower", "linearity", "borrow")


def frontend_available() -> bool:
    return True


@unittest.skipUnless(frontend_available() and os.path.exists(os.path.join(ROOT, "tests", "run", "hello.charmi")),
                     "front end / tests/run/hello.charmi not available yet")
class SmokeTests(CodegenTestCase):
    def test_run_hello(self):
        proc = run_cli(["run", "tests/run/hello.charmi"])
        self.assertEqual(proc.stdout, "Hello, Charmi!\n", proc.stderr)
        self.assertEqual(proc.returncode, 0, proc.stderr)

    def write_src(self, name: str, text: str) -> str:
        path = os.path.join(self.tmp, name)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
        return path

    def test_run_forwards_stdout_stderr_status(self):
        path = self.write_src("io.charmi", (
            'extern "c" {\n'
            "    fn write(fd: i32, buf: *u8, n: usize) isize\n"
            "}\n\n"
            "pub fn main() i32 {\n"
            "    unsafe {\n"
            '        let _ = write(1, "out\\n".ptr, 4)\n'
            '        let _ = write(2, "err\\n".ptr, 4)\n'
            "    }\n"
            "    3\n"
            "}\n"
        ))
        proc = run_cli(["run", path, "-O2", "--", "x", "-y"])
        self.assertEqual(proc.stdout, "out\n")
        self.assertEqual(proc.stderr, "err\n")
        self.assertEqual(proc.returncode, 3)


    @gap("compiler/src/cli/TODO.md", "`charmi` usage text, memory statistics and IR options of tests/unit/test_codegen.py")
    def test_cross_target_emits_foreign_ir(self):
        ll = os.path.join(self.tmp, "cross.ll")
        out = os.path.join(self.tmp, "cross")
        proc = run_cli(["build", "tests/run/hello.charmi", "--target=aarch64-unknown-linux-llvm",
                        "-o", out, "--emit-llvm=" + ll, "--error-format=short"])
        # Linking needs an aarch64 sysroot, which the host may lack: either it
        # links, or it fails cleanly with F0201.
        if proc.returncode != 0:
            self.assertEqual(proc.returncode, 1)
            # a macOS host cannot build the Linux target's LLVM-libc runtime: F0203, still a clean failure
            self.assertRegex(proc.stderr, r"error\[F0203\]" if sys.platform == "darwin" else r"error\[F0201\]")
        with open(ll, encoding="utf-8") as f:
            self.assertIn('target triple = "aarch64-unknown-linux-llvm"', f.read())


class MemoryTests(CodegenTestCase):
    """The front end's data is freed once the CIR is made, and `--emit-llvm-raw` with
    `--stop-after=irbuild` writes the IR as it is made; neither changes what charmi produces."""

    @gap("compiler/src/cli/TODO.md", "`--emit-llvm`: the IR printer")
    def test_spilled_ir_is_the_whole_ir(self):
        whole = os.path.join(self.tmp, "whole.ll")
        spilled = os.path.join(self.tmp, "spilled.ll")
        proc = run_cli(["build", "tests/run/hello.charmi", "-o", os.path.join(self.tmp, "hello"),
                        "--emit-llvm-raw=" + whole])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        proc = run_cli(["build", "tests/run/hello.charmi", "-o", os.path.join(self.tmp, "unused"),
                        "--emit-llvm-raw=" + spilled, "--stop-after=irbuild"])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        with open(whole, "rb") as a, open(spilled, "rb") as b:
            self.assertEqual(a.read(), b.read())

    @gap("compiler/src/cli/TODO.md", "`charmi` usage text, memory statistics and IR options of tests/unit/test_codegen.py")
    def test_spilled_ir_unwritable_path_is_k0301(self):
        bad = os.path.join(self.tmp, "no-such-dir", "x.ll")
        proc = run_cli(["build", "tests/run/hello.charmi", "-o", os.path.join(self.tmp, "unused"),
                        "--emit-llvm-raw=" + bad, "--stop-after=irbuild", "--error-format=short"])
        self.assertEqual(proc.returncode, 1)
        self.assertIn("error[K0301]: cannot write `" + bad + "`", proc.stderr)

    def test_tests_and_no_main_after_the_front_end_is_freed(self):
        # `collect_tests` reads the HIR's tests and T0501 the syntax trees after lowering.
        src = os.path.join(self.tmp, "t.charmi")
        with open(src, "w", encoding="utf-8") as f:
            f.write('test "one" {\n}\n\ntest "two" {\n}\n')
        proc = run_cli(["test", src])
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("2 passed", proc.stdout + proc.stderr)
        proc = run_cli(["build", src, "-o", os.path.join(self.tmp, "t"), "--error-format=short"])
        self.assertEqual(proc.returncode, 1)
        self.assertIn("error[T0501]", proc.stderr)

    @gap("compiler/src/cli/TODO.md", "`charmi` usage text, memory statistics and IR options of tests/unit/test_codegen.py")
    def test_mem_stats_lines(self):
        # No build cache: a hit replays the compile and runs no stage.
        proc = run_cli(["check", "tests/run/hello.charmi"],
                       extra_env={"CHARMI_MEM_STATS": "1", "CHARMI_NO_CACHE": "1"})
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertRegex(proc.stderr, r"charmi mem: sema live \d+ MiB, peak \d+ MiB\n")


# A non-copyable by-pointer value moved into a call.
MOVE_INTO_CALL = """\
const Big = linear struct {
    data: [256]u8,
    n: u32,
}

fn take(b: Big) u32 {
    let Big { data: _, n } = b
    n
}

pub fn main() i32 {
    let b = Big { data: [0u8] ** 256, n: 3 }
    take(b).truncate(i32)
}
"""


class MoveForwardTests(CodegenTestCase):
    """Move forwarding and caller-kept parameters (`codegen.forwards_moves`) are -O0 only: -O2's IR stays the one
    the wasm seed's codegen makes, so the wasm route's HEAD charmi equals stage 2 (ci.sh --bootstrap)."""

    def callee_ir(self, level: str) -> str:
        src = os.path.join(self.tmp, "move.charmi")
        with open(src, "w", encoding="utf-8") as f:
            f.write(MOVE_INTO_CALL)
        exe = os.path.join(self.tmp, "move" + level)
        ll = exe + ".ll"
        proc = run_cli(["build", src, "-" + level, "-o", exe, "--emit-llvm=" + ll, "--error-format=short"])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(self.run_exe(exe).returncode, 3)
        with open(ll, encoding="utf-8") as f:
            m = re.search(r"^define internal i32 @charmi\.take\(.*?^}", f.read(), re.M | re.S)
        self.assertIsNotNone(m)
        return m.group(0)

    @gap("compiler/src/cli/TODO.md", "`--emit-llvm`: the IR printer")
    def test_o0_callee_uses_the_callers_memory(self):
        body = self.callee_ir("O0")
        self.assertNotIn("%b.0 = alloca", body)
        self.assertNotIn("llvm.memcpy", body)

    @gap("compiler/src/cli/TODO.md", "`--emit-llvm`: the IR printer")
    def test_o2_callee_keeps_its_entry_copy(self):
        body = self.callee_ir("O2")
        self.assertIn("%b.0 = alloca", body)
        self.assertIn("llvm.memcpy", body)


# Two block-scoped arrays a stack slot could share; in `escaping`, a pointer cast keeps every borrowed local's slot
# (codegen.lifetimes).
SCOPED_LOCALS = """\
fn fill(xs: &mut [512]u64, v: u64) u64 {
    for i in 0usize..512 { xs[i] = v }
    xs[511]
}

fn scoped(n: u64) u64 {
    var t: u64 = 0
    if n > 1 {
        var first: [512]u64 = [0u64] ** 512
        t = t +% fill(&mut first, n)
    }
    if n > 2 {
        var second: [512]u64 = [0u64] ** 512
        t = t +% fill(&mut second, n)
    }
    t
}

fn escaping(n: u64) u64 {
    var t: u64 = 0
    if n > 3 {
        var raw: [512]u64 = [0u64] ** 512
        let p = &mut raw as *mut [512]u64
        t = fill(unsafe { &mut *p }, n)
    }
    t
}

pub fn main() i32 {
    (scoped(5) +% escaping(5) -% 15).truncate(i32)
}
"""


class LifetimeMarkerTests(CodegenTestCase):
    """`llvm.lifetime.start/end` for scoped locals (codegen.lifetimes): at -O1 and above with
    CHARMI_LIFETIME_MARKERS=1 (phase A, until the wasm seed makes them), never for a local whose address escapes."""

    def scoped_ir(self, level: str, markers: bool, fn: str = "scoped") -> str:
        src = os.path.join(self.tmp, "scoped.charmi")
        with open(src, "w", encoding="utf-8") as f:
            f.write(SCOPED_LOCALS)
        exe = os.path.join(self.tmp, "scoped" + level + str(markers))
        ll = exe + ".ll"
        env = {"CHARMI_LIFETIME_MARKERS": "1" if markers else "0", "CHARMI_NO_CACHE": "1"}
        proc = run_cli(["build", src, "-" + level, "-o", exe, "--emit-llvm=" + ll, "--error-format=short"],
                       extra_env=env)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(self.run_exe(exe).returncode, 0)
        with open(ll, encoding="utf-8") as f:
            m = re.search(r"^define internal i64 @charmi\." + fn + r"\(.*?^}", f.read(), re.M | re.S)
        self.assertIsNotNone(m)
        return m.group(0)

    def marked(self, body: str, name: str) -> bool:
        return re.search(r"lifetime\.(start|end)\.p0\((i64 -1, )?ptr %" + name + r"\.\d+\)", body) is not None

    @gap("compiler/src/cli/TODO.md", "`--emit-llvm`: the IR printer")
    def test_o2_marks_scoped_locals_not_escaping_ones(self):
        body = self.scoped_ir("O2", True)
        self.assertTrue(self.marked(body, "first"), body)
        self.assertTrue(self.marked(body, "second"), body)
        self.assertFalse(self.marked(self.scoped_ir("O2", True, "escaping"), "raw"))

    @gap("compiler/src/cli/TODO.md", "`--emit-llvm`: the IR printer")
    def test_off_without_the_variable_and_at_o0(self):
        self.assertNotIn("llvm.lifetime", self.scoped_ir("O2", False))
        self.assertNotIn("llvm.lifetime", self.scoped_ir("O0", True))


if __name__ == "__main__":
    unittest.main()


FLOAT_MAC = """
import std.math.float
@export("mac32") pub fn mac32(x: f32, y: f32, z: f32) f32 { x * y + z }
@export("mac64") pub fn mac64(x: f64, y: f64, z: f64) f64 { x * y + z }
const V = Vector(4, f32)
@export("macv") pub fn macv(x: f32, y: f32, z: f32) f32 {
    let v = V.from_array([x, y, x, y]) * V.splat(y) + V.splat(z)
    v[0] + v[3]
}
@export("fused") pub fn fused(x: f64, y: f64, z: f64) f64 { float.fma(x, y, z) }
pub fn main(env: Env) !void { env.finish() }
"""


class StrictFloatTests(CodegenTestCase):
    """Float arithmetic is strict IEEE: no fmuladd, no fast-math flags; `fma` is the only fusion."""

    @gap("compiler/src/cli/TODO.md", "`--emit-llvm`: the IR printer")
    def test_o2_mul_add_is_never_fused(self):
        src = os.path.join(self.tmp, "mac.charmi")
        with open(src, "w", encoding="utf-8") as f:
            f.write(FLOAT_MAC)
        ll = os.path.join(self.tmp, "mac.ll")
        proc = run_cli(["build", src, "-O2", "-o", os.path.join(self.tmp, "mac"), "--emit-llvm=" + ll,
                        "--error-format=short"])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        with open(ll, encoding="utf-8") as f:
            ir = f.read()
        self.assertNotIn("fmuladd", ir)
        self.assertNotRegex(ir, r"\b(fast|contract|reassoc|nnan|ninf|nsz|arcp|afn)\b")
        self.assertRegex(ir, r"\bfmul\b")
        self.assertEqual(len(re.findall(r"llvm\.fma\.f64", ir)) > 0, True)  # only the explicit fma
