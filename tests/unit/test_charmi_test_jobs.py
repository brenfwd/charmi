"""`charmi test` runs tests side by side and prints them in table order; `-o` keeps the test executable.

Two tests that each wait for the other's file can only pass when both run at once; the first of the table ends last."""

import os
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "tools"))
from xcli import compiler as xcompiler  # noqa: E402

TIMEOUT = 300  # only stops a hung compile
# `first` waits for the file `second` writes when it is done.
PAIR = '''import std.thread

fn meet(env: &Env, mine: []u8, theirs: []u8) !void {{
    env.fs().write_file(mine, "here")?
    while not env.fs().exists(theirs) {{ thread.yield_now() }}
}}

test "first" (env: &Env) {{ meet(env, "{0}/a", "{0}/b")? }}
test "second" (env: &Env) {{ meet(env, "{0}/b", "{0}/a")? }}
'''


@unittest.skipUnless(os.access(xcompiler.BINARY, os.X_OK), "no compiler built (./x build)")
class TestJobs(unittest.TestCase):
    def charmi_test(self, *words: str) -> subprocess.CompletedProcess:
        return subprocess.run([xcompiler.BINARY, "test", *words], env=xcompiler.own_std_env(), capture_output=True,
                              text=True, timeout=TIMEOUT, check=False)

    def test_two_tests_run_at_once_and_print_in_table_order(self):
        with tempfile.TemporaryDirectory() as tmp:
            file = os.path.join(tmp, "pair.charmi")
            with open(file, "w", encoding="utf-8") as f:
                f.write(PAIR.format(tmp))
            done = self.charmi_test(file, "-j", "2")
            lines = [line for line in done.stdout.splitlines() if line.startswith("test ")]
            self.assertEqual(lines, ['test pair: "first" ... ok', 'test pair: "second" ... ok',
                                     "test result: ok. 2 passed; 0 failed; 0 filtered out"], done.stderr)

    def test_output_keeps_the_executable(self):
        with tempfile.TemporaryDirectory() as tmp:
            file, out = os.path.join(tmp, "one.charmi"), os.path.join(tmp, "one-tests")
            with open(file, "w", encoding="utf-8") as f:
                f.write('test "one" { expect 1 == 1 }\n')
            done = self.charmi_test(file, "--no-run", "-o", out)
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertTrue(os.access(out, os.X_OK))


if __name__ == "__main__":
    unittest.main()
