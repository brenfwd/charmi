"""./x check | build | test | fmt (tools/xcli/compiler.py): this tree's compiler checks and tests, an error line fails
even with exit 0, `./x test` sends each argument to `charmi test` or unittest, and a failed stage-0 build is reported."""

import contextlib
import io
import os
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "tools"))
from xcli import compiler as xcompiler  # noqa: E402
from xcli import compiler_gate  # noqa: E402

BORROW_ERROR = "error[B0001]: cannot mutably borrow `plant` while it is mutably borrowed\n"
STAGE0 = xcompiler.stage0.Stage0("charmi", xcompiler.stage0.CHARMI, "a test")


def build_runs(*results: tuple[str, int]) -> tuple[int, str, str, list]:
    """Runs cmd_build with stage 0 replaced, its runs giving `results` (output, exit status) in turn; returns (status,
    stdout, stderr, the environment of each run)."""
    jobs = iter([mock.Mock(stdout=output, returncode=returncode) for output, returncode in results])
    out, err = io.StringIO(), io.StringIO()
    with mock.patch.object(xcompiler.stage0, "find", return_value=STAGE0), \
            mock.patch.object(xcompiler.stage0, "build_argv", return_value=["charmi", "build"]), \
            mock.patch.object(xcompiler.stage0, "embed_std"), \
            mock.patch.object(xcompiler.os, "makedirs"), \
            mock.patch.object(xcompiler.subprocess, "run", side_effect=lambda *_, **__: next(jobs)) as run, \
            mock.patch.dict(xcompiler.os.environ, {}, clear=False), \
            contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        xcompiler.os.environ.pop("CHARMI_NO_CACHE", None)
        status = xcompiler.cmd_build([])
    assert all(call.args[0] == ["charmi", "build"] for call in run.call_args_list), "stage 0 builds build/bin/charmi"
    return status, out.getvalue(), err.getvalue(), [call.kwargs["env"] for call in run.call_args_list]


def build_with(output: str, returncode: int) -> tuple[int, str, str]:
    """Runs cmd_build with one stage 0 run that gives `output` and `returncode`; returns (status, stdout, stderr)."""
    status, out, err, _ = build_runs((output, returncode))
    return status, out, err


class LoopTest(unittest.TestCase):
    def loop(self, argv, built=True, corpus=0, test=0):
        calls, out = [], io.StringIO()
        with mock.patch.object(xcompiler, "current_binary", side_effect=lambda: calls.append("build") or built), \
                mock.patch.object(xcompiler, "cmd_corpus", side_effect=lambda a: calls.append(a) or corpus), \
                mock.patch.object(xcompiler, "cmd_test", side_effect=lambda a: calls.append(a) or test), \
                contextlib.redirect_stdout(out):
            status = xcompiler.cmd_loop(argv)
        return status, calls, out.getvalue()

    def test_it_builds_then_runs_the_cases_together_and_each_target(self):
        status, calls, out = self.loop(["-k", "run/a", "std/str.charmi", "-k", "run/b"])
        self.assertEqual((status, calls), (0, ["build", ["-k", "run/a", "-k", "run/b"], ["std/str.charmi"]]))
        self.assertRegex(out, r"x loop: ok \(build \d+ s, corpus \d+ s, test std/str.charmi \d+ s\)")

    def test_it_stops_at_the_first_failure(self):
        self.assertEqual(self.loop(["-k", "a", "t"], built=False)[:2], (1, ["build"]))
        status, calls, out = self.loop(["-k", "a", "t"], corpus=1)
        self.assertEqual((status, calls), (1, ["build", ["-k", "a"]]))
        self.assertIn("x loop: FAILED", out)


class OptimizedBuildTest(unittest.TestCase):
    def test_optimized_is_llvm_at_o2_and_the_default_is_native(self):
        calls = []
        with mock.patch.object(xcompiler.stage0, "find", return_value=STAGE0), \
                mock.patch.object(xcompiler.stage0, "embed_std"), \
                mock.patch.object(xcompiler.stage0, "build_argv", side_effect=lambda c, out, backend: [backend]), \
                mock.patch.object(xcompiler.subprocess, "run", side_effect=lambda argv, **_: calls.append(argv)), \
                contextlib.redirect_stderr(io.StringIO()):
            xcompiler.build_binary([], {})
            xcompiler.build_binary(["--optimized", "--timings"], {})
        self.assertEqual(calls, [["native"], ["llvm", "-O2", "--timings"]])


def own_run(argv: list[str], command: str = "test", built: bool = True) -> tuple[int, list, str]:
    """Runs `./x COMMAND ARGV` with the build and the compiler run replaced; returns (status, the argv and env of
    each compiler run, stderr)."""
    runs = []
    err = io.StringIO()
    with mock.patch.object(xcompiler, "current_binary", return_value=built), \
            mock.patch.object(xcompiler, "llvm_lld_words", return_value=["--link-arg=libLLVM.a"]), \
            mock.patch.object(xcompiler, "test_files", side_effect=lambda d: [d + "/a_test.charmi"]), \
            mock.patch.object(xcompiler, "source_dir", side_effect=lambda d: "compiler/src/" + d), \
            mock.patch.object(xcompiler, "run", side_effect=lambda a, cwd, env: runs.append((a, cwd, env)) or 0), \
            contextlib.redirect_stderr(err):
        status = xcompiler.HANDLERS[command](argv)
    return status, runs, err.getvalue()


class OwnCompilerTest(unittest.TestCase):
    """`./x test` and `check`: this tree's compiler, and no other, runs the package's tests."""

    def test_the_whole_package_is_tested_by_build_bin_charmi_uncached(self):
        status, runs, _ = own_run([])
        self.assertEqual(status, 0)
        [(argv, cwd, env)] = runs
        self.assertEqual(argv, [xcompiler.BINARY, "test", "--link-arg=libLLVM.a"])
        self.assertEqual(cwd, xcompiler.PACKAGE)
        self.assertEqual(env["CHARMI_NO_CACHE"], "1")
        self.assertEqual(env["CHARMI_STDLIB"], os.path.join(xcompiler.ROOT, "std"))

    def test_directories_and_filters_pass_through(self):
        _, runs, _ = own_run(["--filter", "cir", "jobs"])
        [(argv, _, _)] = runs
        self.assertEqual(argv[3:], ["--filter", "cir", "compiler/src/jobs"])

    def test_an_option_keeps_its_value(self):
        self.assertEqual(xcompiler.split_test_words(["-j", "4", "sema", "--no-run"]), (["-j", "4", "--no-run"], ["sema"]))

    def test_check_builds_the_tests_and_runs_none(self):
        _, runs, _ = own_run([], command="check")
        [(argv, _, _)] = runs
        self.assertEqual(argv[:4], [xcompiler.BINARY, "test", "--link-arg=libLLVM.a", "--no-run"])

    def test_a_compiler_that_cannot_be_built_fails_before_any_run(self):
        status, runs, err = own_run([], built=False)
        self.assertEqual((status, runs), (1, []))
        self.assertIn("could not be built", err)


class BuildTest(unittest.TestCase):
    def test_a_good_build_says_so(self):
        status, out, _ = build_with("", 0)
        self.assertEqual(status, 0)
        self.assertIn("x build: ok", out)

    def test_a_compile_error_is_shown_and_fails_even_with_exit_zero(self):
        status, out, err = build_with(BORROW_ERROR, 0)
        self.assertEqual(status, 1)
        self.assertIn(BORROW_ERROR, out)
        self.assertIn("x build: FAILED", err)

    def test_a_failing_compiler_fails_the_build(self):
        status, _, err = build_with("", 3)
        self.assertEqual(status, 3)
        self.assertIn("FAILED (exit 3)", err)

    def test_a_failed_build_runs_stage0_once(self):
        _, _, _, envs = build_runs((BORROW_ERROR, 1))
        self.assertEqual(len(envs), 1)


def check_with(output: str, returncode: int, argv: list[str]) -> tuple[int, list, str, str]:
    """Runs `./x check FILE...` with a current build/bin/charmi whose runs give `output` and `returncode`; returns
    (status, the commands run, stdout, stderr)."""
    done = mock.Mock(stdout=output, returncode=returncode)
    out, err = io.StringIO(), io.StringIO()
    with mock.patch.object(xcompiler, "current_binary", return_value=True), \
            mock.patch.object(xcompiler.subprocess, "run", return_value=done) as run, \
            contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        status = xcompiler.cmd_check(argv)
    return status, [c.args[0] for c in run.call_args_list], out.getvalue(), err.getvalue()


class CheckFileTest(unittest.TestCase):
    def test_each_file_is_checked(self):
        _, commands, _, _ = check_with("", 0, ["a.charmi", "b.charmi"])
        self.assertEqual(commands, [[xcompiler.BINARY, "check", os.path.abspath(f)] for f in ("a.charmi", "b.charmi")])

    def test_a_file_of_the_compiler_is_checked_by_stage_0_without_a_build(self):
        own = os.path.join(xcompiler.PACKAGE, "src", "main.charmi")
        with mock.patch.object(xcompiler.stage0, "find", return_value=STAGE0), \
                mock.patch.object(xcompiler, "build_binary") as build:
            _, commands, _, _ = check_with("", 0, [own])
        self.assertEqual(commands, [[STAGE0.path, "check", own]])
        build.assert_not_called()

    def test_an_error_line_fails_even_with_exit_zero(self):
        status, _, out, err = check_with(BORROW_ERROR, 0, ["a.charmi"])
        self.assertEqual(status, 1)
        self.assertIn(BORROW_ERROR, out)
        self.assertIn("failed", err)


class TestArgumentsTest(unittest.TestCase):
    """`./x test` takes compiler directories, `.charmi` files and tests/unit modules."""

    def test_a_charmi_file_runs_in_the_compiler(self):
        with tempfile.NamedTemporaryFile(suffix=".charmi") as probe, \
                mock.patch.object(xcompiler, "current_binary", return_value=True), \
                mock.patch.object(xcompiler, "run", return_value=0) as run:
            self.assertEqual(xcompiler.cmd_test([probe.name]), 0)
        self.assertEqual(run.call_args.args[0][-1], probe.name)

    def test_a_unittest_module_goes_to_unittest(self):
        with mock.patch.object(xcompiler, "run", return_value=0) as run, \
                mock.patch.object(xcompiler, "current_binary") as current:
            self.assertEqual(xcompiler.cmd_test(["tests.unit.test_xcli_compiler"]), 0)
        current.assert_not_called()
        self.assertEqual(run.call_args.args[0][-1], "tests.unit.test_xcli_compiler")


class FmtCompilerTest(unittest.TestCase):
    """`./x fmt` judges compiler/src with the tree's own `fmt`, built first when stale."""

    def setUp(self):
        for patch in (mock.patch.object(xcompiler.stage0, "find", return_value=STAGE0),
                      mock.patch.object(xcompiler.stage0, "build_argv", return_value=["charmi", "build"]),
                      mock.patch.object(xcompiler.stage0, "embed_std")):
            patch.start()
            self.addCleanup(patch.stop)

    def test_a_current_binary_is_used_without_a_build(self):
        with mock.patch.object(xcompiler, "binary_is_current", return_value=True), \
                mock.patch.object(xcompiler.subprocess, "run") as run:
            self.assertTrue(xcompiler.current_binary())
        run.assert_not_called()

    def test_a_stale_binary_is_rebuilt_with_the_cache_on(self):
        built = mock.Mock(returncode=0, stdout="", stderr="")
        with mock.patch.object(xcompiler, "binary_is_current", return_value=False), \
                mock.patch.object(xcompiler.os.path, "exists", return_value=True), \
                mock.patch.object(xcompiler.os, "makedirs"), \
                mock.patch.dict(os.environ, {"CHARMI_NO_CACHE": "1"}), \
                mock.patch.object(xcompiler.subprocess, "run", return_value=built) as run:
            self.assertTrue(xcompiler.current_binary())
        self.assertNotIn("CHARMI_NO_CACHE", run.call_args.kwargs["env"])

    def test_fmt_fails_when_the_tree_cannot_be_built(self):
        failed = mock.Mock(returncode=1, stdout="error: x\n", stderr="")
        with mock.patch.object(xcompiler, "binary_is_current", return_value=False), \
                mock.patch.object(xcompiler.subprocess, "run", return_value=failed), \
                mock.patch.object(xcompiler.os, "makedirs"), \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(xcompiler.cmd_fmt([]), 1)
        self.assertIn("could not be built", err.getvalue())


class SelfhostStageZeroTest(unittest.TestCase):
    """`./x selfhost` starts from a current build/bin/charmi, the same one `./x fmt` uses."""

    def test_a_stage0_that_cannot_be_made_current_stops_selfhost_before_any_stage(self):
        err = io.StringIO()
        with mock.patch.object(xcompiler, "current_binary", return_value=False) as current, \
                mock.patch.object(compiler_gate, "build_stage") as stage, \
                contextlib.redirect_stderr(err):
            self.assertEqual(1, compiler_gate.cmd_selfhost([]))
        current.assert_called_once_with()
        stage.assert_not_called()
        self.assertIn("could not be built", err.getvalue())

    def test_a_current_stage0_is_the_first_stage_compiler(self):
        with mock.patch.object(xcompiler, "current_binary", return_value=True), \
                mock.patch.object(compiler_gate.os, "makedirs"), \
                mock.patch.object(compiler_gate, "build_stage", return_value=(1, 0.0)) as stage, \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(1, compiler_gate.cmd_selfhost([]))
        self.assertEqual(compiler_gate.STAGE0, stage.call_args.args[0])


if __name__ == "__main__":
    unittest.main()
