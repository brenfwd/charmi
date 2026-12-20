"""./x next (tools/xcli/compiler.py): check and test use this tree's compiler; a failed stage-0 build is reported."""

import contextlib
import io
import os
import sys
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "tools"))
from xcli import compiler as xcompiler  # noqa: E402
from xcli import compiler_gate  # noqa: E402

BORROW_ERROR = "error[B0001]: cannot mutably borrow `plant` while it is mutably borrowed\n"


def build_runs(*results: tuple[str, int]) -> tuple[int, str, str, list]:
    """Runs cmd_build with stage 0 replaced, its runs giving `results` (output, exit status) in turn; returns (status,
    stdout, stderr, the environment of each run)."""
    jobs = iter([mock.Mock(stdout=output, returncode=returncode) for output, returncode in results])
    out, err = io.StringIO(), io.StringIO()
    compiler = xcompiler.stage0.Stage0("charmi", xcompiler.stage0.CHARMI, "a test")
    with mock.patch.object(xcompiler.stage0, "for_next", return_value=compiler), \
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


def own_run(argv: list[str], command: str = "test", built: bool = True) -> tuple[int, list, str]:
    """Runs `./x next COMMAND ARGV` with the build and the compiler run replaced; returns (status, the argv and env of
    each compiler run, stderr)."""
    runs = []
    err = io.StringIO()
    with mock.patch.object(xcompiler, "current_binary", return_value=built), \
            mock.patch.object(xcompiler, "llvm_lld_words", return_value=["--link-arg=libLLVM.a"]), \
            mock.patch.object(xcompiler, "test_files", side_effect=lambda d: [d + "/a_test.charmi"]), \
            mock.patch.object(xcompiler, "source_dir", side_effect=lambda d: "compiler/src/" + d), \
            mock.patch.object(xcompiler, "run", side_effect=lambda a, cwd, env: runs.append((a, cwd, env)) or 0), \
            contextlib.redirect_stderr(err):
        status = xcompiler.COMMANDS[command](argv)
    return status, runs, err.getvalue()


class OwnCompilerTest(unittest.TestCase):
    """`./x test` and `check`: this tree's compiler, and no other, runs the package's tests."""

    def test_the_whole_package_is_tested_by_build_next_charmc_uncached(self):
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
        self.assertEqual(argv[3:], ["--filter", "cir", "compiler/src/jobs/a_test.charmi"])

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


class FmtCompilerTest(unittest.TestCase):
    """`./x fmt` judges the tree with the new compiler's own `fmt`, built first when stale."""

    def setUp(self):
        compiler = xcompiler.stage0.Stage0("charmi", xcompiler.stage0.CHARMI, "a test")
        for patch in (mock.patch.object(xcompiler.stage0, "for_next", return_value=compiler),
                      mock.patch.object(xcompiler.stage0, "build_argv", return_value=["charmi", "build"]),
                      mock.patch.object(xcompiler.stage0, "embed_std")):
            patch.start()
            self.addCleanup(patch.stop)

    def test_a_current_binary_is_used_without_a_build(self):
        with mock.patch.object(xcompiler, "binary_is_current", return_value=True), \
                mock.patch.object(xcompiler.subprocess, "run") as run:
            self.assertEqual(xcompiler.BINARY, xcompiler.fmt_compiler())
        run.assert_not_called()

    def test_a_stale_binary_is_rebuilt_with_the_cache_on(self):
        built = mock.Mock(returncode=0, stdout="", stderr="")
        with mock.patch.object(xcompiler, "binary_is_current", return_value=False), \
                mock.patch.object(xcompiler.os.path, "exists", return_value=True), \
                mock.patch.object(xcompiler.os, "makedirs"), \
                mock.patch.dict(os.environ, {"CHARMI_NO_CACHE": "1"}), \
                mock.patch.object(xcompiler.subprocess, "run", return_value=built) as run:
            self.assertEqual(xcompiler.BINARY, xcompiler.fmt_compiler())
        self.assertNotIn("CHARMI_NO_CACHE", run.call_args.kwargs["env"])

    def test_fmt_fails_when_the_tree_cannot_be_built(self):
        failed = mock.Mock(returncode=1, stdout="error: x\n", stderr="")
        with mock.patch.object(xcompiler, "binary_is_current", return_value=False), \
                mock.patch.object(xcompiler.subprocess, "run", return_value=failed), \
                contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertIsNone(xcompiler.fmt_compiler())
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
