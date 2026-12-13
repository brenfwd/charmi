"""./x next check (tools/xcli/next.py): a failing bench step fails the check and its errors are shown, like the test step's."""

import contextlib
import io
import os
import sys
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "tools"))
from xcli import next as xnext  # noqa: E402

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


if __name__ == "__main__":
    unittest.main()
