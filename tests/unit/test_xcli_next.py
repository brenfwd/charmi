"""./x next check (tools/xcli/next.py): a failing bench step fails the check and its errors are shown, like the test step's."""

import contextlib
import io
import os
import sys
import time
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "tools"))
from xcli import next as xnext  # noqa: E402
from xcli import next_gate  # noqa: E402

BORROW_ERROR = "error[B0001]: cannot mutably borrow `plant` while it is mutably borrowed\n"


class FakeJob:
    def __init__(self, output: str, returncode: int):
        self.output, self.returncode = output, returncode

    def communicate(self):
        return self.output, None


def check_with(test_job: FakeJob, bench_job: FakeJob) -> tuple[int, str, str]:
    """Runs cmd_check with the two compiler steps replaced; returns (status, stdout, stderr)."""
    by_subcommand = {"test": test_job, "bench": bench_job}
    out, err = io.StringIO(), io.StringIO()
    with mock.patch.object(xnext, "find_fast_charmc", return_value="charmc"), \
            mock.patch.object(xnext, "llvm_link_words", return_value=[]), \
            mock.patch.object(xnext.subprocess, "Popen", side_effect=lambda step, **_: by_subcommand[step[1]]), \
            contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        status = xnext.cmd_check([])
    return status, out.getvalue(), err.getvalue()


class CheckTest(unittest.TestCase):
    def test_both_steps_pass(self):
        status, out, _ = check_with(FakeJob("built 3 tests\n", 0), FakeJob("3 benchmarks\n", 0))
        self.assertEqual(status, 0)
        self.assertIn("3 benchmarks", out)

    def test_failing_bench_step_fails_the_check_and_shows_its_errors(self):
        status, out, err = check_with(FakeJob("built 3 tests\n", 0), FakeJob(BORROW_ERROR, 1))
        self.assertNotEqual(status, 0)
        self.assertIn(BORROW_ERROR, out)
        self.assertIn("bench step failed", err)

    def test_bench_error_with_exit_zero_still_fails(self):
        status, out, _ = check_with(FakeJob("", 0), FakeJob(BORROW_ERROR, 0))
        self.assertNotEqual(status, 0)
        self.assertIn(BORROW_ERROR, out)

    def test_failing_test_step_fails_the_check(self):
        status, _, err = check_with(FakeJob(BORROW_ERROR, 1), FakeJob("", 0))
        self.assertNotEqual(status, 0)
        self.assertIn("test step failed", err)


def build_runs(*results: tuple[str, int]) -> tuple[int, str, str, list]:
    """Runs cmd_build with stage 0 replaced, its runs giving `results` (output, exit status) in turn; returns (status,
    stdout, stderr, the environment of each run)."""
    jobs = iter([mock.Mock(stdout=output, returncode=returncode) for output, returncode in results])
    out, err = io.StringIO(), io.StringIO()
    compiler = xnext.stage0.Stage0("charmi", xnext.stage0.CHARMI, "a test")
    with mock.patch.object(xnext.stage0, "for_next", return_value=compiler), \
            mock.patch.object(xnext.stage0, "build_argv", return_value=["charmi", "build"]), \
            mock.patch.object(xnext.stage0, "embed_std"), \
            mock.patch.object(xnext.os, "makedirs"), \
            mock.patch.object(xnext.subprocess, "run", side_effect=lambda *_, **__: next(jobs)) as run, \
            mock.patch.dict(xnext.os.environ, {}, clear=False), \
            contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        xnext.os.environ.pop("CHARMI_NO_CACHE", None)
        status = xnext.cmd_build([])
    assert all(call.args[0] == ["charmi", "build"] for call in run.call_args_list), "stage 0 builds build/next/charmc"
    return status, out.getvalue(), err.getvalue(), [call.kwargs["env"] for call in run.call_args_list]


def build_with(output: str, returncode: int) -> tuple[int, str, str]:
    """Runs cmd_build with one stage 0 run that gives `output` and `returncode`; returns (status, stdout, stderr)."""
    status, out, err, _ = build_runs((output, returncode))
    return status, out, err


class BuildTest(unittest.TestCase):
    def test_a_good_build_says_so(self):
        status, out, _ = build_with("", 0)
        self.assertEqual(status, 0)
        self.assertIn("x next build: ok", out)

    def test_a_compile_error_is_shown_and_fails_even_with_exit_zero(self):
        status, out, err = build_with(BORROW_ERROR, 0)
        self.assertEqual(status, 1)
        self.assertIn(BORROW_ERROR, out)
        self.assertIn("x next build: FAILED", err)

    def test_a_failing_compiler_fails_the_build(self):
        status, _, err = build_with("", 3)
        self.assertEqual(status, 3)
        self.assertIn("FAILED (exit 3)", err)

    def test_a_stage0_internal_error_is_built_again_without_the_cache(self):
        died = "charmc: internal error (internal compiler error): body\n"
        status, out, err, envs = build_runs((died, xnext.STAGE0_INTERNAL_ERROR), ("", 0))
        self.assertEqual(status, 0)
        self.assertIn("x next build: ok", out)
        self.assertIn("building again without its cache", err)
        self.assertEqual([env.get("CHARMI_NO_CACHE") for env in envs], [None, "1"])

    def test_an_internal_error_without_the_cache_fails_the_build(self):
        died = "charmc: internal error (internal compiler error): body\n"
        status, _, err, envs = build_runs((died, xnext.STAGE0_INTERNAL_ERROR), (died, xnext.STAGE0_INTERNAL_ERROR))
        self.assertEqual(status, xnext.STAGE0_INTERNAL_ERROR)
        self.assertEqual(len(envs), 2)
        self.assertIn("FAILED (exit 101)", err)


class StaleBinaryTest(unittest.TestCase):
    def test_a_source_edited_during_the_build_makes_the_binary_stale(self):
        import tempfile
        with tempfile.TemporaryDirectory() as root:
            sources = os.path.join(root, "src")
            os.makedirs(sources)
            source = os.path.join(sources, "a.charmi")
            binary = os.path.join(root, "charmc")
            with open(source, "w") as f:
                f.write("")
            os.utime(source, (1000, 1000))

            def build(*_, **__):
                now = time.time()
                os.utime(source, (now + 5, now + 5))  # edited while the build runs
                with open(binary, "w") as f:
                    f.write("")
                os.utime(binary, (now + 10, now + 10))  # written when the build ends, after the edit
                return mock.Mock(returncode=0, stdout="")

            compiler = mock.Mock(kind="other", origin="test", path="charmi")
            with mock.patch.object(xnext, "BINARY", binary), mock.patch.object(xnext, "SOURCES", sources), \
                    mock.patch.object(xnext.stage0, "for_next", return_value=compiler), \
                    mock.patch.object(xnext.stage0, "build_argv", return_value=["charmi", "build"]), \
                    mock.patch.object(xnext.subprocess, "run", side_effect=build), \
                    contextlib.redirect_stderr(io.StringIO()):
                xnext.build_binary([], {})
                self.assertFalse(xnext.binary_is_current())


class FmtCompilerTest(unittest.TestCase):
    """`./x next fmt` judges the tree with the new compiler's own `fmt`, built first when stale."""

    def setUp(self):
        compiler = xnext.stage0.Stage0("charmi", xnext.stage0.CHARMI, "a test")
        for patch in (mock.patch.object(xnext.stage0, "for_next", return_value=compiler),
                      mock.patch.object(xnext.stage0, "build_argv", return_value=["charmi", "build"]),
                      mock.patch.object(xnext.stage0, "embed_std")):
            patch.start()
            self.addCleanup(patch.stop)

    def test_a_current_binary_is_used_without_a_build(self):
        with mock.patch.object(xnext, "binary_is_current", return_value=True), \
                mock.patch.object(xnext.subprocess, "run") as run:
            self.assertEqual(xnext.BINARY, xnext.fmt_compiler())
        run.assert_not_called()

    def test_a_stale_binary_is_rebuilt_with_the_cache_on(self):
        built = mock.Mock(returncode=0, stdout="", stderr="")
        with mock.patch.object(xnext, "binary_is_current", return_value=False), \
                mock.patch.object(xnext.os.path, "exists", return_value=True), \
                mock.patch.object(xnext.os, "makedirs"), \
                mock.patch.dict(os.environ, {"CHARMI_NO_CACHE": "1"}), \
                mock.patch.object(xnext.subprocess, "run", return_value=built) as run:
            self.assertEqual(xnext.BINARY, xnext.fmt_compiler())
        self.assertNotIn("CHARMI_NO_CACHE", run.call_args.kwargs["env"])

    def test_the_installed_formatter_is_the_fallback_when_the_build_fails(self):
        failed = mock.Mock(returncode=1, stdout="error: x\n", stderr="")
        with mock.patch.object(xnext, "binary_is_current", return_value=False), \
                mock.patch.object(xnext, "find_fast_charmc", return_value="/installed/charmc"), \
                mock.patch.object(xnext.subprocess, "run", return_value=failed), \
                contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual("/installed/charmc", xnext.fmt_compiler())
        self.assertIn("installed compiler's fmt", err.getvalue())


class SelfhostStageZeroTest(unittest.TestCase):
    """`./x next selfhost` starts from a current build/next/charmc, the same one `./x next fmt` uses."""

    def test_a_stage0_that_cannot_be_made_current_stops_selfhost_before_any_stage(self):
        err = io.StringIO()
        with mock.patch.object(xnext, "current_binary", return_value=False) as current, \
                mock.patch.object(next_gate, "build_stage") as stage, \
                contextlib.redirect_stderr(err):
            self.assertEqual(1, next_gate.cmd_selfhost([]))
        current.assert_called_once_with()
        stage.assert_not_called()
        self.assertIn("could not be built", err.getvalue())

    def test_a_current_stage0_is_the_first_stage_compiler(self):
        with mock.patch.object(xnext, "current_binary", return_value=True), \
                mock.patch.object(next_gate.os, "makedirs"), \
                mock.patch.object(next_gate, "build_stage", return_value=(1, 0.0)) as stage, \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(1, next_gate.cmd_selfhost([]))
        self.assertEqual(next_gate.STAGE0, stage.call_args.args[0])


if __name__ == "__main__":
    unittest.main()
