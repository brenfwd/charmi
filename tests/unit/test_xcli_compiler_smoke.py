"""`./x smoke` (tools/xcli/compiler_smoke.py): the pure parts, and a run against a fake compiler script."""

import os
import stat
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "tools"))
from xcli import compiler_smoke as smoke  # noqa: E402

# A compiler that prints what a working one prints for the smoke commands; FAIL_ON=<command> makes that one exit 70.
FAKE = """#!/bin/sh
[ "$1" = "$FAIL_ON" ] && { echo "error: a file outside every source root" >&2; exit 70; }
[ -n "$CHARMI_STDLIB$CHARMC" ] && exit 99
case "$1" in
  --version) echo charmi-fake ;;
  run) echo Hello ;;
  build) printf '#!/bin/sh\\necho Hello\\n' > "$3"; chmod +x "$3" ;;
  test) echo "test result: ok. 1 passed; 0 failed" ;;
esac
"""


class PureTest(unittest.TestCase):
    def test_the_steps_cover_one_file_and_package_commands(self):
        names = [s.name for s in smoke.steps()]
        self.assertEqual(names, ["version", "run hello", "build hello", "check hello", "test one file",
                                 "run package", "test package"])

    def test_verdict_names_the_exit_status(self):
        step = smoke.Step("x", ["run"])
        self.assertEqual(smoke.verdict(step, 70, "", "boom"), "exit 70")
        self.assertEqual(smoke.verdict(step, -9, "", ""), "killed by signal 9")
        self.assertEqual(smoke.verdict(step, 0, "", ""), "")

    def test_verdict_compares_stdout_exactly(self):
        step = smoke.Step("x", ["run"], stdout="Hello\n")
        self.assertEqual(smoke.verdict(step, 0, "Hello\n", "Hello\n"), "")
        self.assertIn("wanted", smoke.verdict(step, 0, "Hello", "Hello"))

    def test_verdict_wants_the_expected_output_text(self):
        step = smoke.Step("x", ["test"], expect_in_output=["1 passed"])
        self.assertIn("1 passed", smoke.verdict(step, 0, "", "0 passed"))
        self.assertEqual(smoke.verdict(step, 0, "", "ok. 1 passed"), "")

    def test_describe_prints_command_and_the_first_lines_only(self):
        step = smoke.Step("run hello", ["run"])
        text = smoke.describe(step, "exit 70", ["charmi", "run", "h.charmi"], "\n".join(f"l{n}" for n in range(50)))
        self.assertIn("charmi run h.charmi", text)
        self.assertIn("exit 70", text)
        self.assertEqual(text.count("    l"), smoke.SHOWN_LINES)

    def test_the_toolchain_variables_are_dropped(self):
        env = smoke.clean_env({"CHARMI_STDLIB": "/s", "CHARMC": "/c", "PATH": "/bin"})
        self.assertEqual(env, {"PATH": "/bin"})


class RunTest(unittest.TestCase):
    def fake(self, directory):
        path = os.path.join(directory, "fake-compiler")
        with open(path, "w", encoding="utf-8") as f:
            f.write(FAKE)
        os.chmod(path, os.stat(path).st_mode | stat.S_IXUSR)
        return path

    def test_a_working_compiler_passes_with_the_toolchain_variables_unset(self):
        os.environ["CHARMI_STDLIB"] = "/set"
        self.addCleanup(os.environ.pop, "CHARMI_STDLIB", None)
        with tempfile.TemporaryDirectory() as d, tempfile.TemporaryDirectory() as work:
            self.assertEqual(smoke.smoke(self.fake(d), work), [])

    def test_a_failing_command_is_reported_with_its_output(self):
        os.environ["FAIL_ON"] = "run"
        self.addCleanup(os.environ.pop, "FAIL_ON", None)
        with tempfile.TemporaryDirectory() as d, tempfile.TemporaryDirectory() as work:
            failures = smoke.smoke(self.fake(d), work)
        self.assertEqual(len(failures), 2)  # `run hello` and `run package`
        self.assertIn("exit 70", failures[0])
        self.assertIn("outside every source root", failures[0])


if __name__ == "__main__":
    unittest.main()
