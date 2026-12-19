"""./x check | build | test | fmt (tools/xcli/compiler.py): stage 0 checks and tests, an error line fails even with
exit 0, `./x test` sends each argument to `charmi test` or unittest, and `./x fmt` uses the tree's own build."""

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


def check_with(output: str, returncode: int, argv: list[str]) -> tuple[int, list, str, str]:
    """Runs cmd_check with stage 0 replaced; returns (status, the commands run, stdout, stderr)."""
    done = mock.Mock(stdout=output, returncode=returncode)
    out, err = io.StringIO(), io.StringIO()
    with mock.patch.object(xcompiler.stage0, "find", return_value=STAGE0), \
            mock.patch.object(xcompiler.subprocess, "run", return_value=done) as run, \
            contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        status = xcompiler.cmd_check(argv)
    return status, [c.args[0] for c in run.call_args_list], out.getvalue(), err.getvalue()


class CheckTest(unittest.TestCase):
    def test_no_file_builds_the_package(self):
        with mock.patch.object(xcompiler, "cmd_build", return_value=0) as build:
            self.assertEqual(xcompiler.cmd_check([]), 0)
        build.assert_called_once_with([])

    def test_each_file_is_checked(self):
        _, commands, _, _ = check_with("", 0, ["a.charmi", "b.charmi"])
        self.assertEqual([c[2] for c in commands], [os.path.abspath("a.charmi"), os.path.abspath("b.charmi")])

    def test_an_error_line_fails_even_with_exit_zero(self):
        status, _, out, err = check_with(BORROW_ERROR, 0, ["a.charmi"])
        self.assertEqual(status, 1)
        self.assertIn(BORROW_ERROR, out)
        self.assertIn("failed", err)


def build_with(output: str, returncode: int) -> tuple[int, str, str]:
    """Runs cmd_build with the compiler replaced; returns (status, stdout, stderr)."""
    done = mock.Mock(stdout=output, returncode=returncode)
    out, err = io.StringIO(), io.StringIO()
    with mock.patch.object(xcompiler.stage0, "find", return_value=STAGE0), \
            mock.patch.object(xcompiler.stage0, "build_argv", return_value=["charmi", "build"]), \
            mock.patch.object(xcompiler.stage0, "embed_std"), \
            mock.patch.object(xcompiler.os, "makedirs"), \
            mock.patch.object(xcompiler.subprocess, "run", return_value=done) as run, \
            contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        status = xcompiler.cmd_build([])
    assert run.call_args.args[0] == ["charmi", "build"], "stage 0's command builds build/bin/charmi"
    return status, out.getvalue(), err.getvalue()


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


class TestTargetsTest(unittest.TestCase):
    """`charmi test DIR` runs a directory's own files: a directory whose every test module is chosen is one target."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name
        for name in ("a.charmi", "b.charmi"):
            with open(os.path.join(self.dir, name), "w", encoding="utf-8") as f:
                f.write('test "t" {}\n')

    def test_a_whole_directory_is_one_target(self):
        files = [os.path.join(self.dir, n) for n in ("a.charmi", "b.charmi")]
        self.assertEqual(xcompiler.test_targets(files), [self.dir])

    def test_some_files_of_a_directory_run_one_by_one(self):
        one = os.path.join(self.dir, "a.charmi")
        self.assertEqual(xcompiler.test_targets([one]), [one])

    def test_a_unittest_module_goes_to_unittest(self):
        with mock.patch.object(xcompiler, "run", return_value=0) as run, \
                mock.patch.object(xcompiler, "stage0_compiler") as stage0:
            self.assertEqual(xcompiler.cmd_test(["tests.unit.test_xcli_compiler"]), 0)
        stage0.assert_not_called()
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

    def test_fmt_fails_when_the_build_fails(self):
        failed = mock.Mock(returncode=1, stdout="error: x\n", stderr="")
        with mock.patch.object(xcompiler, "binary_is_current", return_value=False), \
                mock.patch.object(xcompiler.os, "makedirs"), \
                mock.patch.object(xcompiler.subprocess, "run", return_value=failed), \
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
