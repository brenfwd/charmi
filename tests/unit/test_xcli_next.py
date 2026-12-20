"""./x next check (tools/xcli/next.py): a failing bench step fails the check and its errors are shown, like the test step's."""

import contextlib
import io
import os
import sys
import tempfile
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


def check_with(test_job: FakeJob, bench_job: FakeJob, record: str | None = None) -> tuple[int, str, str, list[str]]:
    """Runs cmd_check with the two compiler steps replaced and the std copy's record in the file `record` (a new
    temporary one by default); returns (status, stdout, stderr, the order the steps started and ended in)."""
    by_subcommand = {"test": test_job, "bench": bench_job}
    order: list[str] = []

    def start(step, **_):
        job = by_subcommand[step[1]]
        order.append(f"start {step[1]}")
        end = job.communicate
        job.communicate = lambda: (order.append(f"end {step[1]}"), end())[1]
        return job

    out, err = io.StringIO(), io.StringIO()
    with tempfile.TemporaryDirectory() as tmp, \
            mock.patch.object(xnext, "find_fast_charmc", return_value="charmc"), \
            mock.patch.object(xnext, "llvm_link_words", return_value=[]), \
            mock.patch.object(xnext, "STD_COPY_RECORD", record or os.path.join(tmp, "embedded-std.checked")), \
            mock.patch.object(xnext.subprocess, "Popen", side_effect=start), \
            contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        status = xnext.cmd_check([])
    return status, out.getvalue(), err.getvalue(), order


class CheckTest(unittest.TestCase):
    def test_both_steps_pass(self):
        status, out, _, _ = check_with(FakeJob("built 3 tests\n", 0), FakeJob("3 benchmarks\n", 0))
        self.assertEqual(status, 0)
        self.assertIn("3 benchmarks", out)

    def test_failing_bench_step_fails_the_check_and_shows_its_errors(self):
        status, out, err, _ = check_with(FakeJob("built 3 tests\n", 0), FakeJob(BORROW_ERROR, 1))
        self.assertNotEqual(status, 0)
        self.assertIn(BORROW_ERROR, out)
        self.assertIn("bench step failed", err)

    def test_bench_error_with_exit_zero_still_fails(self):
        status, out, _, _ = check_with(FakeJob("", 0), FakeJob(BORROW_ERROR, 0))
        self.assertNotEqual(status, 0)
        self.assertIn(BORROW_ERROR, out)

    def test_failing_test_step_fails_the_check(self):
        status, _, err, _ = check_with(FakeJob(BORROW_ERROR, 1), FakeJob("", 0))
        self.assertNotEqual(status, 0)
        self.assertIn("test step failed", err)

    def test_the_steps_run_one_after_the_other_until_a_build_made_the_std_copy(self):
        with tempfile.TemporaryDirectory() as tmp:
            record = os.path.join(tmp, "embedded-std.checked")
            orders = [check_with(FakeJob("", 0), FakeJob("", 0), record)[3] for _ in range(2)]
        self.assertEqual(orders[0], ["start test", "end test", "start bench", "end bench"])
        self.assertEqual(orders[1], ["start test", "start bench", "end test", "end bench"])

    def test_a_failed_build_step_keeps_the_steps_one_after_the_other(self):
        step_failed = "error[K0206]: the build step of `[[build.step]]` `out = \"target/embedded-std\"` failed\n"
        with tempfile.TemporaryDirectory() as tmp:
            record = os.path.join(tmp, "embedded-std.checked")
            check_with(FakeJob(step_failed, 1), FakeJob("", 0), record)
            order = check_with(FakeJob(BORROW_ERROR, 1), FakeJob("", 0), record)[3]
            after_a_compile_error = check_with(FakeJob("", 0), FakeJob("", 0), record)[3]
        self.assertEqual(order, ["start test", "end test", "start bench", "end bench"])
        self.assertEqual(after_a_compile_error, ["start test", "start bench", "end test", "end bench"])


# What the pinned stage 0 reports from a saved query table (the false cycle of a check and its closure's instance).
FALSE_CYCLE = "error[T0002]: the instance of `lend_from` depends on itself\n"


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
    """Runs cmd_build with stage 0 giving `output` and `returncode`, with its cache and without (a failed build is
    run again without it); returns (status, stdout, stderr)."""
    status, out, err, _ = build_runs((output, returncode), (output, returncode))
    return status, out, err


def own_run(argv: list[str], command: str = "test", built: bool = True) -> tuple[int, list, str]:
    """Runs `./x next COMMAND --own ARGV` with the build and the compiler run replaced; returns (status, the argv and
    env of each compiler run, stderr)."""
    runs = []
    err = io.StringIO()
    with mock.patch.object(xnext, "current_binary", return_value=built), \
            mock.patch.object(xnext, "llvm_lld_words", return_value=["--link-arg=libLLVM.a"]), \
            mock.patch.object(xnext, "test_files", side_effect=lambda d: [d + "/a_test.charmi"]), \
            mock.patch.object(xnext, "source_dir", side_effect=lambda d: "charmc2/src/" + d), \
            mock.patch.object(xnext, "run", side_effect=lambda a, cwd, env: runs.append((a, cwd, env)) or 0), \
            contextlib.redirect_stderr(err):
        status = xnext.COMMANDS[command](["--own", *argv])
    return status, runs, err.getvalue()


class OwnCompilerTest(unittest.TestCase):
    """`./x next test --own` and `check --own`: this tree's compiler runs the package's tests."""

    def test_the_whole_package_is_tested_by_build_next_charmc_uncached(self):
        status, runs, _ = own_run([])
        self.assertEqual(status, 0)
        [(argv, cwd, env)] = runs
        self.assertEqual(argv, [xnext.BINARY, "test", "--link-arg=libLLVM.a"])
        self.assertEqual(cwd, xnext.PACKAGE)
        self.assertEqual(env["CHARMI_NO_CACHE"], "1")
        self.assertEqual(env["CHARMI_STDLIB"], os.path.join(xnext.ROOT, "std"))

    def test_directories_and_filters_pass_through(self):
        _, runs, _ = own_run(["--filter", "cir", "jobs"])
        [(argv, _, _)] = runs
        self.assertEqual(argv[3:], ["--filter", "cir", "charmc2/src/jobs/a_test.charmi"])

    def test_check_own_builds_the_tests_and_runs_none(self):
        _, runs, _ = own_run([], command="check")
        [(argv, _, _)] = runs
        self.assertEqual(argv[:4], [xnext.BINARY, "test", "--link-arg=libLLVM.a", "--no-run"])

    def test_a_compiler_that_cannot_be_built_fails_before_any_run(self):
        status, runs, err = own_run([], built=False)
        self.assertEqual((status, runs), (1, []))
        self.assertIn("could not be built", err)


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

    def test_a_good_build_runs_stage0_once(self):
        _, _, _, envs = build_runs(("", 0))
        self.assertEqual(len(envs), 1)

    def test_a_build_that_fails_on_the_saved_table_is_built_again_without_the_cache(self):
        died = "charmc: internal error (internal compiler error): body\n"
        for output, returncode in ((died, 101), (FALSE_CYCLE, 1), (FALSE_CYCLE, 0)):
            status, out, err, envs = build_runs((output, returncode), ("", 0))
            self.assertEqual(status, 0)
            self.assertIn("x next build: ok", out)
            self.assertIn("building again without its cache", err)
            self.assertEqual([env.get("CHARMI_NO_CACHE") for env in envs], [None, "1"])

    def test_a_failure_without_the_cache_fails_the_build(self):
        status, out, err, envs = build_runs((FALSE_CYCLE, 1), (BORROW_ERROR, 1))
        self.assertEqual(status, 1)
        self.assertEqual(len(envs), 2)
        self.assertIn(BORROW_ERROR, out)
        self.assertNotIn(FALSE_CYCLE, out)
        self.assertIn("FAILED (exit 1)", err)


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
