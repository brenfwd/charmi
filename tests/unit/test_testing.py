"""`test` blocks, std.testing and `charmi test` (spec 7.5, 8.4)
.

* sema: the function made for a test (display, link and set names), the
  order of ``HProgram.tests``, the generated runner, tests ignored by
  `build` / `run`, checked by `check`;
* the runner protocol: the test executable's argument (usage errors), the
  fd-3 verdict records, statuses;
* the CLI: discovery, `--filter` / `--exact`, capture, ordering, usage
  errors, determinism of the emitted IR;
* the reflection members of the test runner (``reflect.child_type``,
  ``int_member``, ``applies``).
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest

from tests.unit.gaps import gap
from tests import compiler


ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
# a target of another OS than the host's
FOREIGN = "x86_64-linux-gnu" if sys.platform == "darwin" else "aarch64-apple-darwin"
# test_large_function_checks_in_linear_memory: tracked linear locals, the linear fields of each (one node per
# field and one for the local), and `if`s (two blocks each) they live across
LARGE_FN_LOCALS = 500
LARGE_FN_FIELDS = 20
LARGE_FN_BRANCHES = 2500

PEAK_RSS = ("import resource, subprocess, sys\n"
            "r = subprocess.run(sys.argv[1:], capture_output=True, text=True)\n"
            "print(r.returncode, resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss)\n"
            "sys.stderr.write(r.stdout[-2000:] + r.stderr[-2000:])\n")

# ru_maxrss is in KB on Linux and in bytes on macOS (getrusage(2)).
RU_MAXRSS_PER_KB = 1024 if sys.platform == "darwin" else 1


def peak_rss_kb(args: list[str]) -> tuple[int, int, str]:
    """Runs the compiler with `args` in a fresh interpreter: its exit status, its peak RSS in KB (the child's
    ru_maxrss, alone in that interpreter) and the tail of its output."""
    proc = subprocess.run([sys.executable, "-I", "-c", PEAK_RSS] + compiler.command() + args,
                          cwd=ROOT, capture_output=True, text=True, timeout=600)
    rc, peak = proc.stdout.split()
    return int(rc), int(peak) // RU_MAXRSS_PER_KB, proc.stderr


def run_cli(args: list[str], cwd: str | None = None, env_extra: dict[str, str] | None = None
            ) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    env["PYTHONPATH"] = ROOT + os.pathsep + env.get("PYTHONPATH", "")
    if env_extra is not None:
        for k in env_extra:
            env[k] = env_extra[k]
    return subprocess.run(compiler.command() + args, cwd=cwd or ROOT, capture_output=True,
                          text=True, timeout=300, env=env)


SAMPLE = """\
import std.testing

const E = enum { BadDigit, Empty }

fn digit(c: u8) E!u32 {
    if c < 48 { return Err(E.BadDigit) }
    Ok((c -% 48) as u32)
}

/// Adds.
test "adds" {
    testing.expect_eq(u32, 3, 1 + 2)?
}

test "digits" {
    let d = digit(55)?
    testing.expect(d == 7)?
}

test "empty" {}
"""


PROTOCOL = """\
import std.testing

extern "c" { fn printf(fmt: *u8, ...) i32 }

test "passes" {
    testing.expect(true)?
}

test "fails" {
    unsafe { let _ = printf("out of fails\\n".ptr) }
    testing.expect_eq(u32, 1, 2)?
}

test "add numbers" {
    testing.expect_eq(u32, 4, 2 + 2)?
}
"""

# Fails on purpose: a failing test's captured stdout is in the report.
WHERE_AM_I = """\
import std.testing

extern "c" {
    fn printf(fmt: *u8, ...) i32
    fn getcwd(buf: *u8, n: usize) *u8
    fn getenv(name: *u8) *u8
}

test "where" {
    var buf: [4096]u8 = [0u8] ** 4096
    unsafe {
        let _ = getcwd(buf.ptr, 4096)
        let _ = printf("cwd=%s\\ntmpdir=%s\\n".ptr, buf.ptr, getenv("TMPDIR".ptr))
    }
    testing.expect(false)?
}
"""


class CliTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp(prefix="charmi-testing-")

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def write(self, rel: str, text: str) -> str:
        path = os.path.join(self.tmp, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(textwrap.dedent(text))
        return path


    @gap("compiler/src/cli/TODO.md", "`--emit-llvm`: the IR printer")
    def test_build_and_run_ignore_tests(self):
        path = self.write("broken.charmi", """\
            test "broken" {
                let x: u32 = nope
            }
            pub fn main() i32 { 0 }
            """)
        ll = os.path.join(self.tmp, "broken.ll")
        proc = run_cli(["build", path, "-o", os.path.join(self.tmp, "broken"), f"--emit-llvm={ll}"])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        with open(ll, encoding="utf-8") as f:
            self.assertNotIn("charmi:test", f.read())
        proc = run_cli(["run", path])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        proc = run_cli(["check", path, "--error-format=short"])
        self.assertEqual(proc.returncode, 1)
        self.assertIn("error[N0001]", proc.stderr)
        proc = run_cli(["test", path, "--error-format=short"])
        self.assertEqual(proc.returncode, 1)
        self.assertEqual(proc.stdout, "")

    @gap("compiler/src/cli/TODO.md", "`charmi test --exact`")
    def test_filters(self):
        path = self.write("filters.charmi", PROTOCOL)
        proc = run_cli(["test", path, "--filter", "pass"])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stdout, 'test filters: "passes" ... ok\n\n'
                                      "test result: ok. 1 passed; 0 failed; 2 filtered out\n")
        proc = run_cli(["test", path, "--filter", "pass", "--filter=numbers"])
        self.assertEqual(proc.stdout.count(" ... ok"), 2)
        proc = run_cli(["test", path, "--filter", "add", "--exact"])
        self.assertEqual(proc.stdout, "test result: ok. 0 passed; 0 failed; 3 filtered out\n")
        proc = run_cli(["test", path, "--filter", "filters: add numbers", "--exact"])
        self.assertEqual(proc.returncode, 0)
        self.assertIn('test filters: "add numbers" ... ok', proc.stdout)
        proc = run_cli(["test", path, "--filter", "nothing matches this"])
        self.assertEqual(proc.returncode, 0)
        self.assertEqual(proc.stdout, "test result: ok. 0 passed; 0 failed; 3 filtered out\n")
        # Diagnostics never depend on the filter: a broken test elsewhere
        # still stops the run.
        bad = self.write("filters_bad.charmi", PROTOCOL + 'test "bad" { let x: u32 = nope }\n')
        proc = run_cli(["test", bad, "--filter", "passes", "--error-format=short"])
        self.assertEqual(proc.returncode, 1)
        self.assertIn("error[N0001]", proc.stderr)

    def test_report_and_capture(self):
        path = self.write("report.charmi", PROTOCOL)
        proc = run_cli(["test", path])
        self.assertEqual(proc.returncode, 1)
        self.assertEqual(proc.stdout, 'test report: "passes" ... ok\n'
                                      'test report: "fails" ... FAILED\n'
                                      'test report: "add numbers" ... ok\n'
                                      '\n'
                                      '---- report: "fails" ----\n'
                                      'expect_eq failed: expected 1, actual 2\n'
                                      '---- report: "fails" stdout ----\n'
                                      'out of fails\n'
                                      '\n'
                                      'test result: FAILED. 2 passed; 1 failed; 0 filtered out\n')

    @gap("compiler/src/driver/test/TODO.md", "`charmi test` command-line behaviour of tests/unit/test_testing.py")
    def test_concurrent_runs_get_distinct_working_directories(self):
        """Two `charmi test` runs of one module in one directory (ci.sh runs the `-O0` and `-O2 -g` std
        variants so) give their test binaries each a fresh working directory and TMPDIR."""
        path = self.write("where.charmi", WHERE_AM_I)
        cmd = compiler.command() + ["test", path]
        env = dict(os.environ)
        env["PYTHONPATH"] = ROOT + os.pathsep + env.get("PYTHONPATH", "")
        procs = [subprocess.Popen(cmd, cwd=self.tmp, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                  text=True) for _ in range(2)]
        seen = []
        for proc in procs:
            out, _ = proc.communicate(timeout=600)
            where = re.search(r"^cwd=(.*)\ntmpdir=(.*)$", out, re.M)
            self.assertIsNotNone(where, out)
            seen.append(where.groups())
        (cwd_a, tmp_a), (cwd_b, tmp_b) = seen
        self.assertNotEqual(cwd_a, cwd_b)
        self.assertNotEqual(tmp_a, tmp_b)
        for cwd, tmpdir in seen:
            self.assertNotEqual(os.path.realpath(cwd), os.path.realpath(self.tmp))
            self.assertEqual(cwd, tmpdir)
            self.assertFalse(os.path.exists(cwd), "removed with the run")

    @gap("compiler/src/driver/test/TODO.md", "`charmi test` command-line behaviour of tests/unit/test_testing.py")
    def test_several_files(self):
        a = self.write("a.charmi", 'import std.testing\ntest "a" { testing.expect(true)? }\n')
        b = self.write("b.charmi", 'import std.testing\ntest "b" { testing.expect(false)? }\n')
        proc = run_cli(["test", a, b])
        self.assertEqual(proc.returncode, 1)
        self.assertIn(f"==> {a} <==\ntest a: \"a\" ... ok", proc.stdout)
        self.assertIn(f"==> {b} <==\ntest b: \"b\" ... FAILED", proc.stdout)

    @gap("compiler/src/driver/test/TODO.md", "`charmi test` command-line behaviour of tests/unit/test_testing.py")
    def test_std_file_by_path(self):
        """A std file given by path keeps its owner markers."""
        proc = run_cli(["test", os.path.join(ROOT, "std", "collections.charmi")])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("test result: ok.", proc.stdout)

    @gap("compiler/src/sema/TODO.md", "not implemented: `?` in a closure whose result is not written")
    def test_std_file_by_path_is_its_std_module(self):
        """A std file given by path is its `std.*` module, also when its directory becomes a source root: type
        names print with the `std.` prefix (std/testing.charmi's own expect_eq tests check them)."""
        full = os.path.join(ROOT, "std", "testing.charmi")
        for path in (full, os.path.relpath(full, ROOT)):
            proc = run_cli(["test", path], cwd=ROOT)
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            self.assertIn("test std.testing: ", proc.stdout)
            self.assertIn("test result: ok.", proc.stdout)

    @gap("compiler/src/driver/test/TODO.md", "`charmi test` command-line behaviour of tests/unit/test_testing.py")
    def test_package_order(self):
        """A package is one executable: modules by path, tests in source
        order; `tests/` is searched after `src`."""
        root = os.path.join(self.tmp, "pkg")
        self.write("pkg/charmi.toml", '[package]\nname = "pkg"\nversion = "0.1.0"\n')
        self.write("pkg/src/zeta.charmi", 'import std.testing\ntest "z2" {}\ntest "z1" {}\n')
        self.write("pkg/src/alpha/beta.charmi", 'package alpha\nimport std.testing\npub fn one() u32 { 1 }\n'
                                                'test "b" {}\n')
        self.write("pkg/tests/check.charmi", 'import std.testing\nimport alpha.beta\n'
                                             'test "c" { testing.expect(beta.one() == 1)? }\n')
        proc = run_cli(["test", root])
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stdout, 'test alpha.beta: "b" ... ok\n'
                                      'test check: "c" ... ok\n'
                                      'test zeta: "z2" ... ok\n'
                                      'test zeta: "z1" ... ok\n'
                                      '\n'
                                      'test result: ok. 4 passed; 0 failed; 0 filtered out\n')
        proc = run_cli(["test"], cwd=os.path.join(root, "src"))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("4 passed", proc.stdout)

    def test_std_is_found_from_any_directory(self):
        # charmi finds the std beside its executable (Linux: /proc/self/exe; macOS: _NSGetExecutablePath),
        # not only in the working directory: without --stdlib, from a directory outside the checkout.
        path = self.write("here.charmi", 'import std.mem\n\ntest "here" { }\n')
        env = {k: v for k, v in os.environ.items() if k != "CHARMI_STDLIB"}
        proc = subprocess.run(compiler.command() + ["test", path], cwd=self.tmp, capture_output=True, text=True,
                              timeout=300, env=env)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("1 passed", proc.stdout)

    @gap("compiler/src/driver/test/TODO.md", "`charmi test` command-line behaviour of tests/unit/test_testing.py")
    def test_usage_errors(self):
        # `--target` of another OS than the host's needs `--no-run`
        path = self.write("u.charmi", 'test "u" {}\n')
        for argv in (["test", path, "-o", "x"], ["test", path, "--nope"], ["test", self.tmp],
                     ["test", path, "--exact"], ["test", path, "--target", FOREIGN],
                     ["test", path, "--timeout", "x"], ["test", path, "--timeout=-1"], ["test", path, "--timeout"]):
            proc = run_cli(argv)
            self.assertEqual(proc.returncode, 2, argv)
            self.assertIn("usage:", proc.stderr)

    @gap("compiler/src/driver/test/TODO.md", "`charmi test` command-line behaviour of tests/unit/test_testing.py")
    def test_check_tests_catches_a_type_error_only_a_test_file_has(self):
        """`check --tests`: the package and its test files, front end only; same diagnostics as `test`, and JSON."""
        root = os.path.join(self.tmp, "pkgchk")
        os.makedirs(os.path.join(root, "src"))
        for name, text in (("charmi.toml", "[package]\nname = \"pkgchk\"\nversion = \"0.1.0\"\n"),
                           ("src/main.charmi", "pub fn add(a: i32, b: i32) i32 { a + b }\n\npub fn main() void {}\n"),
                           ("src/x_tests.charmi", "import main.add\n\ntest \"t\" {\n    let x: bool = add(1, 2)\n}\n")):
            with open(os.path.join(root, name), "w") as f:
                f.write(text)
        self.assertEqual(run_cli(["check"], cwd=root).returncode, 0)
        bad = run_cli(["check", "--tests"], cwd=root)
        self.assertEqual(bad.returncode, 1)
        self.assertIn("T0001", bad.stderr)
        self.assertEqual(bad.stderr, run_cli(["test", "--no-run"], cwd=root).stderr)
        js = run_cli(["check", "--tests", "--json"], cwd=root)
        self.assertIn('"code":"T0001"', js.stdout)
        self.assertIn('"type":"finished"', js.stdout)
        with open(os.path.join(root, "src/x_tests.charmi"), "w") as f:
            f.write("import main.add\n\ntest \"t\" {\n    let x: i32 = add(1, 2)\n}\n")
        good = run_cli(["check", "--tests"], cwd=root)
        self.assertEqual(good.returncode, 0, good.stderr)
        self.assertIn("front end only", good.stdout)

    @gap("compiler/src/driver/test/TODO.md", "`charmi test` command-line behaviour of tests/unit/test_testing.py")
    def test_build_without_main(self):
        """Review 5a #4: `build` / `run` of a module without `main` is T0501
        (at the first test, naming `charmi test`), not a linker error;
        `check` and `test` accept it."""
        path = self.write("only.charmi", 'import std.testing\n\ntest "t" { testing.expect(true)? }\n')
        for argv in (["build", path, "-o", os.path.join(self.tmp, "only"), "--error-format=short"],
                     ["run", path, "--error-format=short"]):
            proc = run_cli(argv)
            self.assertEqual(proc.returncode, 1, argv)
            self.assertIn(f"{path}:3:1: error[T0501]: the entry module has no `main` function", proc.stderr)
            self.assertNotIn("F0201", proc.stderr)
        self.assertEqual(run_cli(["check", path]).returncode, 0)
        self.assertEqual(run_cli(["test", path]).returncode, 0)
        lib = self.write("lib.charmi", "fn f() u32 { 1 }\n")
        proc = run_cli(["build", lib, "-o", os.path.join(self.tmp, "lib"), "--error-format=short"])
        self.assertEqual(proc.returncode, 1)
        self.assertIn(f"{lib}:1:1: error[T0501]", proc.stderr)

    @gap("compiler/src/driver/test/TODO.md", "`charmi test` command-line behaviour of tests/unit/test_testing.py")
    def test_a_library_main_in_a_package_is_not_checked(self):
        """`charmi test FILE` of a package module that is not its entry: its `main`
        is a plain function, not the program's; a file in no package keeps T0501."""
        self.write("pkg/charmi.toml", '[package]\nname = "pkg"\n')
        self.write("pkg/src/main.charmi", "pub fn main() void {}\n")
        tool = self.write("pkg/src/tool.charmi",
                         'import std.testing\n\npub fn main(argv: [][]u8) u8 { 0 }\n\ntest "t" { testing.expect(true)? }\n')
        proc = run_cli(["test", tool])
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertNotIn("T0501", proc.stderr)
        alone = self.write("alone.charmi", 'pub fn main(argv: [][]u8) u8 { 0 }\n')
        proc = run_cli(["test", alone, "--error-format=short"])
        self.assertEqual(proc.returncode, 1)
        self.assertIn("error[T0501]", proc.stderr)

    @gap("compiler/src/driver/test/TODO.md", "`charmi test` command-line behaviour of tests/unit/test_testing.py")
    def test_check_takes_a_package_directory(self):
        """`charmi check DIR` is the package at DIR (as `test DIR`): `.` and a path;
        a directory without charmi.toml is a clear error with help."""
        pkg = os.path.dirname(os.path.dirname(self.write("pkg/src/main.charmi", "pub fn main() void {}\n")))
        self.write("pkg/charmi.toml", "[package]\nname = \"pkg\"\n")
        proc = run_cli(["check", pkg])
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertNotIn("K0301", proc.stderr)
        proc = run_cli(["check", "."], cwd=pkg)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertNotIn("K0301", proc.stderr)
        bare = os.path.dirname(self.write("bare/x.txt", ""))
        proc = run_cli(["check", bare])
        self.assertEqual(proc.returncode, 2, proc.stderr)
        self.assertIn("has no charmi.toml", proc.stderr)
        self.assertIn("help:", proc.stderr)

    @gap("compiler/src/cli/TODO.md", "`charmi test --no-run`, `--timeout`")
    def test_timeout(self):
        """Review 5a #3: a test still running after `--timeout SECS` is
        killed and FAILED, and the next test still runs."""
        path = self.write("hang.charmi", """\
            import std.testing
            test "spins" {
                var i: u32 = 0
                loop {
                    i = i +% 1
                }
            }
            test "after" { testing.expect(true)? }
            """)
        proc = run_cli(["test", path, "--timeout", "1"])
        self.assertEqual(proc.returncode, 1, proc.stderr)
        self.assertIn('test hang: "spins" ... FAILED', proc.stdout)
        self.assertIn('test hang: "after" ... ok', proc.stdout)
        self.assertIn("timed out: still running after 1 s", proc.stdout)

    @gap("compiler/src/cli/TODO.md", "`--emit-llvm`: the IR printer")
    def test_deterministic_ir(self):
        path = self.write("det.charmi", PROTOCOL)
        texts = []
        for seed in ("1", "12345"):
            ll = os.path.join(self.tmp, f"det{seed}.ll")
            proc = run_cli(["test", path, f"--emit-llvm={ll}"], env_extra={"PYTHONHASHSEED": seed})
            self.assertEqual(proc.returncode, 1, proc.stderr)
            with open(ll, encoding="utf-8") as f:
                texts.append(f.read())
        self.assertEqual(texts[0], texts[1])
        self.assertIn('define internal i32 @"charmi:test_main"', texts[0])
        self.assertIn("define i32 @main(i32", texts[0])

    @gap("compiler/src/cli/TODO.md", "`--main-stack SIZE`")
    def test_runner_frame_does_not_grow_with_the_tests(self):
        """Each test's case is its own `charmi:test_case.K` function, so `charmi:test_main`'s frame (reported by
        P0202 under a tiny `--main-stack`) is the same for 1 and for 100 tests."""
        def main_frame(count: int) -> int:
            body = "".join(f'test "t{i}" {{\n    try testing.expect({i} > 0)\n}}\n\n' for i in range(1, count + 1))
            path = self.write(f"frame{count}.charmi", "import std.testing\n\n" + body)
            proc = run_cli(["test", path, "--main-stack", "4096"])
            self.assertEqual(proc.returncode, 1, proc.stderr)
            self.assertIn("error[P0202]", proc.stderr)
            frame = re.search(r"`charmi:test_main` \([^)]*\): a frame of (\d+) bytes", proc.stderr)
            self.assertIsNotNone(frame, proc.stderr)
            self.assertIn("`charmi:test_case.0`", proc.stderr)
            return int(frame.group(1))
        self.assertEqual(main_frame(1), main_frame(100))

    @gap("compiler/src/cli/TODO.md", "`--emit-llvm`: the IR printer")
    def test_debug_info_names_tests(self):
        """With -g a test's DISubprogram is named `test "name"`."""
        path = self.write("dbg.charmi", PROTOCOL)
        ll = os.path.join(self.tmp, "dbg.ll")
        proc = run_cli(["test", path, "-g", f"--emit-llvm={ll}"])
        self.assertEqual(proc.returncode, 1, proc.stderr)
        with open(ll, encoding="utf-8") as f:
            text = f.read()
        self.assertIn('DISubprogram(name: "test \\22passes\\22"', text)
        self.assertIn('DISubprogram(name: "charmi:test_main"', text)

    def test_fuzz_env_values(self):
        """A bad CHARMI_FUZZ_SEED / CHARMI_FUZZ_CASES fails the fuzz block and names the variable."""
        path = self.write("fuzz_env.charmi", """\
            import std.testing

            fuzz "env" (n: u8) {
                testing.expect(n >= 0)?
            }
            """)
        proc = run_cli(["test", path])
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        for name, value, why in [
            ("CHARMI_FUZZ_SEED", "banana", "is not a number: write decimal"),
            ("CHARMI_FUZZ_SEED", "0x1FFFFFFFFFFFFFFFF", "is not a number: write decimal or 0x followed by hexadecimal digits (at most 64 bits)"),
            ("CHARMI_FUZZ_CASES", "lots", "must be a whole number of cases, at least 1"),
            ("CHARMI_FUZZ_CASES", "0", "must be a whole number of cases, at least 1"),
            ("CHARMI_FUZZ_CASES", "0x1FFFFFFFFFFFFFFFF", "must be a whole number of cases, at least 1"),
        ]:
            with self.subTest(name=name, value=value):
                proc = run_cli(["test", path], env_extra={name: value})
                self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
                self.assertIn('"env" ... FAILED', proc.stdout)
                self.assertIn(f"{name} {why}", proc.stdout)
        good = run_cli(["test", path], env_extra={"CHARMI_FUZZ_SEED": "0x10", "CHARMI_FUZZ_CASES": "3"})
        self.assertEqual(good.returncode, 0, good.stdout + good.stderr)

    @gap("compiler/src/cli/TODO.md", "`charmi test --no-run`, `--timeout`")
    def test_many_tests_build_in_linear_memory(self):
        """The generated runner is not linearity-checked: its blocks and tracked nodes both grow with the
        test count, so the checker's dense state table was quadratic (1,500 tests: past 8 GB; std's 491:
        4.3 GB).  The peak is the child's ru_maxrss, a count, not a timing."""
        tests = "".join(f'test "t{i}" {{ testing.expect({i} >= 0)? }}\n' for i in range(1500))
        path = self.write("many.charmi", "import std.testing\n\n" + tests)
        rc, kb, out = peak_rss_kb(["test", path, "--no-run", "--no-cache"])
        self.assertEqual(rc, 0, out)
        self.assertLess(kb, 1024 * 1024, "peak RSS of `charmi test` on 1,500 tests, in KB")

    def test_large_function_checks_in_linear_memory(self):
        """The linearity checker's per-block states share copy-on-write chunks of nodes: one function with
        500 tracked linear locals of 21 nodes each live across about 5,000 blocks took several GB in the
        dense blocks x nodes table.  The peak is the child's ru_maxrss, a count, not a timing."""
        fields = [f"a{j}" for j in range(LARGE_FN_FIELDS)]
        lines = ["const R = linear struct {",
                 "    pub fn done(self: Self) void { let R {} = self }",
                 "}", "", "const P = linear struct {"]
        lines += [f"    {f}: R," for f in fields]
        lines += ["    pub fn done(self: Self) void {", f"        let P {{ {', '.join(fields)} }} = self"]
        lines += [f"        {f}.done()" for f in fields]
        lines += ["    }", "}", "", "fn tick() void {}", "", "fn f(c: bool) void {"]
        make = "P { " + ", ".join(f"{f}: R {{}}" for f in fields) + " }"
        lines += [f"    let r{i} = {make}" for i in range(LARGE_FN_LOCALS)]
        lines += ["    if c { tick() }"] * LARGE_FN_BRANCHES
        lines += [f"    r{i}.done()" for i in range(LARGE_FN_LOCALS)]
        lines += ["}", "", "pub fn main(env: Env) !void {", "    defer env.finish()", "    f(true)", "    Ok()", "}"]
        path = self.write("large_fn.charmi", "\n".join(lines) + "\n")
        rc, kb, out = peak_rss_kb(["check", path, "--no-cache"])
        self.assertEqual(rc, 0, out)
        self.assertLess(kb, 1024 * 1024, "peak RSS of `charmi check` on one function of 5,000 blocks, in KB")


if __name__ == "__main__":
    unittest.main()
