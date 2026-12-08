"""./x lint (tools/lint.py), its preflight step, and the gate's CHARMI_TIMEOUT_SCALE default in ./x test.
Fixtures and mocks only: no compiler, no real unittest subprocess."""

import contextlib
import io
import os
import subprocess
import sys
import unittest
import unittest.mock as mock

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "tools"))
import lint  # noqa: E402
import preflight  # noqa: E402
from xcli import build, registry  # noqa: E402

FAILING = """ERROR: test_rows (tests.unit.test_codes.CodeTableTests)
Traceback (most recent call last):
AssertionError: boom
FAILED (errors=1)
"""
PASSING = "Ran 3 tests in 0.1s\n\nOK (skipped=2)\n"


def completed(code: int, err: str) -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess([], code, stdout="", stderr=err)


class LintTests(unittest.TestCase):
    def run_lint(self, outputs: list) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(lint.subprocess, "run", side_effect=outputs), \
                mock.patch.object(lint.ratchet, "run", return_value=0), \
                mock.patch.object(lint.style_lint, "run", return_value=0), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = lint.run_lint(ROOT)
        return rc, out.getvalue(), err.getvalue()

    def test_the_named_checks_are_the_requested_ones(self):
        targets = [c.target for c in lint.LINT_CHECKS]
        self.assertEqual(targets, ["tests.unit.test_codes", "tests.charmc.test_checkkey.FieldListTests",
                                   "tests.unit.test_harness.CorpusLintTests", "tests.unit.test_cli_flags",
                                   "tests.unit.test_by_example.ByExample.test_every_page_shows_its_program",
                                   "tests.unit.test_std_tests", "tests.unit.test_std_str.StdStrSource",
                                   "tests.unit.test_decision_ids"])

    def test_all_passing_is_exit_0_with_the_skip_count(self):
        rc, out, err = self.run_lint([completed(0, PASSING)] * len(lint.LINT_CHECKS))
        self.assertEqual((rc, err), (0, ""))
        checks = len(lint.LINT_CHECKS)
        self.assertIn(f"lint: ok ({checks} checks, {2 * checks} test(s) skipped)", out)

    def test_each_failing_check_is_one_line_naming_the_test_and_the_fix(self):
        results = [completed(1, FAILING), completed(0, PASSING), completed(1, FAILING)]
        results += [completed(0, PASSING)] * (len(lint.LINT_CHECKS) - len(results))
        rc, out, err = self.run_lint(results)
        self.assertEqual(rc, 1)
        lines = err.splitlines()
        self.assertEqual(len(lines), 2)
        self.assertTrue(lines[0].startswith("lint: FAIL error codes: test_rows (tests.unit.test_codes.CodeTableTests); fix: "))
        self.assertTrue(lines[1].startswith("lint: FAIL corpus lint: "))
        self.assertEqual(out, "")

    def test_a_crash_without_a_test_name_reports_the_last_line(self):
        with mock.patch.object(lint.subprocess, "run", return_value=completed(2, "usage: nothing\n")):
            result = lint.run_check(lint.LINT_CHECKS[0], ROOT)
        self.assertFalse(result.ok)
        self.assertEqual(result.first_failure, "usage: nothing")

    def test_registry_and_preflight_know_lint(self):
        self.assertIsNotNone(registry.lookup("lint"))
        with mock.patch.object(preflight.lint, "run_lint", return_value=1) as run, \
                mock.patch.object(preflight, "check_scratch_tracked", return_value=[]), \
                contextlib.redirect_stderr(io.StringIO()) as err:
            rc = preflight.run_preflight(ROOT, base="HEAD", quiet=True)
        self.assertEqual(rc, 1)
        run.assert_called_once()
        self.assertIn("preflight: FAIL: lint", err.getvalue())


class TimeoutScaleTests(unittest.TestCase):
    def exported_scale(self, env: dict) -> str | None:
        with mock.patch.dict(os.environ, env, clear=False), \
                mock.patch.object(build, "ensure_test_charmc"), \
                mock.patch.object(build, "exec_or_report", return_value=0), \
                mock.patch.object(build.os, "chdir"):
            if "CHARMI_TIMEOUT_SCALE" not in env:
                os.environ.pop("CHARMI_TIMEOUT_SCALE", None)
            build.cmd_test(["tests.unit.test_codes"])
            return os.environ.get("CHARMI_TIMEOUT_SCALE")

    def test_defaults_to_the_gates_3(self):
        self.assertEqual(self.exported_scale({}), "3")

    def test_an_explicit_value_wins(self):
        self.assertEqual(self.exported_scale({"CHARMI_TIMEOUT_SCALE": "7"}), "7")


if __name__ == "__main__":
    unittest.main()
