"""Unit tests for charmi0.codegen, charmi0.driver and the CLI (__main__).

CIR is built by hand with ``cir.FunctionBuilder``; programs are compiled,
linked with the system C compiler and executed end to end.

Run: ``uv run python -m unittest tests.unit.test_codegen -v``
"""

from __future__ import annotations

import importlib.util
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

from tests import compiler

import llvmlite.binding as llvm


ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


# ---------------------------------------------------------------------------
# Small CIR construction helpers


# ---------------------------------------------------------------------------
# Build and run helpers


class CodegenTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp(prefix="charmi0-test-")

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)


    def run_exe(self, exe: str) -> subprocess.CompletedProcess:
        return subprocess.run([exe], capture_output=True, text=True, timeout=30)


def define_and_declare_lines(ir_text: str) -> list[str]:
    out = []
    for line in ir_text.splitlines():
        if line.startswith("define ") or line.startswith("declare "):
            out.append(line)
    return out


def llvm_printed_attrs_ok(ir_text: str) -> bool:
    """For LLVM-printed IR: every define/declare references an attribute group
    containing `nounwind`."""
    groups: dict[str, str] = {}
    for line in ir_text.splitlines():
        mt = re.match(r"attributes (#\d+) = \{(.*)\}", line)
        if mt:
            groups[mt.group(1)] = mt.group(2)
    lines = define_and_declare_lines(ir_text)
    if not lines:
        return False
    for line in lines:
        refs = re.findall(r"#\d+", line)
        if not any("nounwind" in groups.get(r, "").split() for r in refs) and " nounwind" not in line:
            return False
    return True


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


def run_cli(args: list[str], cwd: str | None = None) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    env["PYTHONPATH"] = ROOT + os.pathsep + env.get("PYTHONPATH", "")
    return subprocess.run(compiler.command() + args, cwd=cwd or ROOT,
                          capture_output=True, text=True, timeout=120, env=env)


class CliTests(CodegenTestCase):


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
        self.assertIn("error[N001]", proc.stderr)
        self.assertIn("==> tests/run/hello.charmi <==", proc.stdout)

    def test_cli_exit_codes(self):
        proc = run_cli(["frob"])
        self.assertEqual(proc.returncode, 2)
        self.assertIn("usage:", proc.stderr)
        proc = run_cli(["--help"])
        self.assertEqual(proc.returncode, 0)
        self.assertIn("usage:", proc.stdout)
        # `test` with no FILE outside a package, or a DIR that is neither a
        # package nor the standard library: usage errors (phase 5a, D-216).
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
        self.assertIn("error[D001]", proc.stderr)
        self.assertNotIn("Traceback", proc.stderr)
        proc = run_cli(["build", missing])
        self.assertEqual(proc.returncode, 1)
        self.assertIn("error[D001]: cannot read input file", proc.stderr)
        self.assertIn("aborting due to 1 previous error", proc.stderr)


FRONTEND_MODULES = ("lexer", "parser", "resolve", "sema", "lower", "linearity", "borrow")


def frontend_available() -> bool:
    for name in FRONTEND_MODULES:
        if importlib.util.find_spec("charmi0." + name) is None:
            return False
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


    def test_cross_target_emits_foreign_ir(self):
        ll = os.path.join(self.tmp, "cross.ll")
        out = os.path.join(self.tmp, "cross")
        proc = run_cli(["build", "tests/run/hello.charmi", "--target=aarch64-unknown-linux-gnu",
                        "-o", out, "--emit-llvm=" + ll, "--error-format=short"])
        # Linking needs an aarch64 sysroot, which the host may lack: either it
        # links, or it fails cleanly with D002.
        if proc.returncode != 0:
            self.assertEqual(proc.returncode, 1)
            self.assertIn("error[D002]", proc.stderr)
        with open(ll, encoding="utf-8") as f:
            self.assertIn('target triple = "aarch64-unknown-linux-gnu"', f.read())


class RunExecutableTests(CodegenTestCase):
    def test_forwards_args_stdio_and_status(self):
        script = os.path.join(self.tmp, "echo.sh")
        with open(script, "w", encoding="utf-8") as f:
            f.write('#!/bin/sh\necho "out:$1:$2"\necho "err:$#" >&2\nexit 7\n')
        os.chmod(script, 0o755)
        code = ("import sys\nfrom charmi0 import driver\n"
                f"sys.exit(driver.run_executable({script!r}, ['a b', '-c']))\n")
        env = dict(os.environ)
        env["PYTHONPATH"] = ROOT + os.pathsep + env.get("PYTHONPATH", "")
        proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=env, timeout=60)
        self.assertEqual(proc.stdout, "out:a b:-c\n")
        self.assertEqual(proc.stderr, "err:2\n")
        self.assertEqual(proc.returncode, 7)


if __name__ == "__main__":
    unittest.main()
