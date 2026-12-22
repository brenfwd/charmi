"""tools/preflight.py: `--only CHECK` runs one check (the queue's eviction probes), and every check that ran logs its time."""

import contextlib
import io
import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

TOOLS = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "tools")
sys.path.insert(0, TOOLS)
import preflight  # noqa: E402


class OnlyTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = tmp.name
        subprocess.run(["git", "init", "-q", self.root], check=True)
        self.fmt = self.patch("fmt_compiler", mock.Mock(return_value=""))
        self.lint = self.patch("lint", mock.Mock(run_lint=mock.Mock(return_value=0)))

    def patch(self, name, value):
        patcher = mock.patch.object(preflight, name, value)
        patcher.start()
        self.addCleanup(patcher.stop)
        return value

    def run_only(self, *only, quiet=False):
        err = io.StringIO()
        with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
            code = preflight.run_preflight(self.root, quiet=quiet, only=set(only) or None)
        return code, err.getvalue()

    def test_a_tracked_executable_fails_and_a_fixture_does_not(self):
        os.makedirs(os.path.join(self.root, "src", "fixtures"))
        for path, data in (("src/fixtures/a.o", b"\x7fELF"), ("src/a.charmi", b"fn"), ("src/probe", b"\x7fELF...")):
            with open(os.path.join(self.root, path), "wb") as f:
                f.write(data)
        subprocess.run(["git", "add", "src/fixtures", "src/a.charmi"], cwd=self.root, check=True)
        self.assertEqual(self.run_only("scratch")[0], 0)
        subprocess.run(["git", "add", "src/probe"], cwd=self.root, check=True)
        code, err = self.run_only("scratch")
        self.assertEqual(code, 1)
        self.assertIn("tracked executables", err)
        self.assertIn("src/probe", err)
        self.assertNotIn("a.o", err)

    def test_only_lint_does_not_run_fmt(self):
        code, err = self.run_only("lint")
        self.assertEqual(code, 0)
        self.lint.run_lint.assert_called_once()
        self.fmt.assert_not_called()
        self.assertIn("preflight: lint 0 s", err)
        self.assertNotIn("preflight: fmt", err)

    def test_only_fmt_skips_the_lint_tests(self):
        self.run_only("fmt")
        self.lint.run_lint.assert_not_called()
        self.fmt.assert_called_once()

    def test_a_red_lint_probe_fails(self):
        self.lint.run_lint.return_value = 1
        code, err = self.run_only("lint")
        self.assertEqual(code, 1)
        self.assertIn("preflight: FAIL: lint", err)

    def test_everything_runs_by_default_and_each_check_logs_its_time(self):
        code, err = self.run_only()
        self.assertEqual(code, 0)
        self.fmt.assert_called_once()
        self.assertIn("preflight: SKIP fmt", err)
        for check in ("scratch", "lint", "fmt"):
            self.assertIn(f"preflight: {check} ", err)

    def test_quiet_prints_no_times(self):
        self.assertNotIn("preflight: lint ", self.run_only(quiet=True)[1])

    def test_the_names_are_the_argument_choices(self):
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            preflight.main(["--root", self.root, "--only", "nope"])


if __name__ == "__main__":
    unittest.main()
