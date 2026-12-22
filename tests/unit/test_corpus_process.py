"""tests/corpus_runner/process.py: a case that grows past the memory limit is stopped and says so, one killed from outside
runs once more, and a plain run keeps its output, input and exit status."""

import os
import signal
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "tests"))
from corpus_runner import process  # noqa: E402

HANG = 60.0  # stops a broken test; nothing waits for it


def run(code: str, stdin: str | None = None) -> process.ProcResult:
    return process.run_process([sys.executable, "-c", code], HANG, ROOT, stdin=stdin)


class RunProcessTest(unittest.TestCase):
    def test_output_input_and_status_are_kept(self):
        got = run("import sys; print(sys.stdin.read().upper()); print('e', file=sys.stderr); sys.exit(3)", stdin="hi")
        self.assertEqual((got.returncode, got.stdout, got.stderr), (3, "HI\n", "e\n"))
        self.assertEqual((got.timed_out, got.start_error), (False, ""))

    def test_input_reaches_a_process_that_outlives_many_looks_at_its_memory(self):
        with mock.patch.object(process, "MEMORY_POLL", 0.001):
            self.assertEqual(run("import sys; print(sys.stdin.read())", stdin="late").stdout, "late\n")
            big = "x" * (1 << 20)  # more than a pipe holds
            self.assertEqual(run("import sys; print(len(sys.stdin.read()))", stdin=big).stdout, f"{1 << 20}\n")
            self.assertEqual(run("print(1)", stdin=big).stdout, "1\n")  # ends without reading it

    def test_a_missing_program_is_a_start_error(self):
        got = process.run_process(["/no/such/program"], HANG, ROOT)
        self.assertIn("cannot execute /no/such/program", got.start_error)

    @unittest.skipUnless(os.path.isdir("/proc/self"), "the limit reads /proc")
    def test_a_process_over_the_memory_limit_is_stopped_and_named(self):
        with mock.patch.object(process, "MEMORY_LIMIT", 100 << 20):
            got = run("import signal; held = b'x' * (200 << 20); signal.pause()")
        self.assertIn("used more than 100 MiB of memory", got.start_error)
        self.assertFalse(got.timed_out)

    def test_a_process_killed_from_outside_runs_once_more(self):
        with tempfile.TemporaryDirectory() as tmp:
            mark = os.path.join(tmp, "ran")
            once = f"import os\nif not os.path.exists({mark!r}): open({mark!r}, 'w').close(); os.kill(os.getpid(), 9)\nprint('ok')"
            self.assertEqual(run(once).stdout, "ok\n")
        self.assertEqual(run("import os; os.kill(os.getpid(), 9)").returncode, -signal.SIGKILL)


if __name__ == "__main__":
    unittest.main()
