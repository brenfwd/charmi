"""`charmi test --list` and `--fail-fast` (phase 12i unit 1, D-2072), from the outside.

    uv run python -m unittest tests.charmc.test_test_flags   (CHARMC=path overrides the binary)
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, ROOT)
from tests import compiler as _compiler  # noqa: E402

TIMEOUT = 300.0

MAIN = """import std.testing

pub fn main(env: Env) !void {
    env.finish()
    Ok()
}

test "a passes" {}

test "b fails" {
    testing.expect(false)?
}

test "c passes" {}

test "d fails" {
    testing.expect(false)?
}
"""


def _available() -> bool:
    try:
        _compiler.command()
        return True
    except RuntimeError:
        return False


if not _available():
    raise unittest.SkipTest("no charmc built (uv run python tests/charmc/wasm_build.py)")


class TestFlags(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp = tempfile.mkdtemp(prefix="charmi-testflags-")
        cls.pkg = os.path.join(cls.tmp, "flags")
        os.makedirs(os.path.join(cls.pkg, "src"))
        with open(os.path.join(cls.pkg, "charmi.toml"), "w", encoding="utf-8") as f:
            f.write('[package]\nname = "flags"\n')
        with open(os.path.join(cls.pkg, "src", "main.charmi"), "w", encoding="utf-8") as f:
            f.write(MAIN)
        cls.env = dict(os.environ, HOME=cls.tmp, XDG_CACHE_HOME=os.path.join(cls.tmp, ".cache"))

    @classmethod
    def tearDownClass(cls) -> None:
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test(self, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run([*_compiler.command(), "test", *args], cwd=self.pkg, env=self.env,
                              stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=TIMEOUT)

    def test_list(self) -> None:
        r = self.test("--list")
        self.assertEqual((r.returncode, r.stdout), (0, 'main: "a passes"\nmain: "b fails"\nmain: "c passes"\n'
                                                       'main: "d fails"\n\n4 tests\n'))
        r = self.test("--list", "--filter", "pass")
        self.assertEqual((r.returncode, r.stdout), (0, 'main: "a passes"\nmain: "c passes"\n\n2 tests\n'))

    def test_filter_by_listed_label(self) -> None:
        # D-2072: a line `--list` prints can be pasted into `--filter ... --exact`.
        r = self.test("--list", "--filter", 'main: "c passes"', "--exact")
        self.assertEqual((r.returncode, r.stdout), (0, 'main: "c passes"\n\n1 test\n'))

    def test_fail_fast(self) -> None:
        r = self.test("--fail-fast")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn('test main: "a passes" ... ok\ntest main: "b fails" ... FAILED\n', r.stdout)
        self.assertNotIn("c passes", r.stdout)
        self.assertIn("test result: FAILED. 1 passed; 1 failed; 0 filtered out\n", r.stdout)
        self.assertTrue(r.stdout.endswith("2 tests not run: stopped at the first failure (--fail-fast)\n"), r.stdout)
        # Without it every test runs.
        r = self.test()
        self.assertIn("test result: FAILED. 2 passed; 2 failed; 0 filtered out\n", r.stdout)

    def test_shuffle_with_a_fixed_seed(self) -> None:
        # D-2073: the order depends on the seed (and the test count) only; the seed is printed.
        r = self.test("--list", "--seed", "1")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stderr, "shuffle seed: 1 (repeat the order with --seed 1)\n")
        order = r.stdout
        self.assertEqual(self.test("--list", "--seed", "1").stdout, order)
        self.assertEqual(self.test("--list", "--seed=1").stdout, order)
        self.assertEqual(sorted(order.splitlines()[:4]), ['main: "a passes"', 'main: "b fails"', 'main: "c passes"',
                                                           'main: "d fails"'])
        self.assertEqual(order.splitlines()[-1], "4 tests")
        # Seeds 1 and 2 give different orders over four tests (checked once, fixed by the algorithm).
        self.assertNotEqual(self.test("--list", "--seed", "2").stdout, order)

    def test_shuffle_run_prints_the_seed(self) -> None:
        r = self.test("--seed", "7")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertTrue(r.stdout.startswith("shuffle seed: 7 (repeat the order with --seed 7)\n"), r.stdout)
        lines = [ln for ln in r.stdout.splitlines() if ln.startswith("test ") and " ... " in ln]
        again = [ln for ln in self.test("--seed", "7").stdout.splitlines() if ln.startswith("test ") and " ... " in ln]
        self.assertEqual(lines, again)
        self.assertEqual(len(lines), 4)
        # --shuffle alone draws a seed and prints it, a nine-digit number at most.
        r = self.test("--shuffle", "--list")
        self.assertRegex(r.stderr, r"^shuffle seed: \d{1,9} \(repeat the order with --seed \d{1,9}\)\n$")

    def test_seed_errors(self) -> None:
        r = self.test("--seed", "x")
        self.assertEqual(r.returncode, 2)
        self.assertIn("invalid --seed `x` (expected a whole number below 1000000000)", r.stderr)

    def test_help(self) -> None:
        r = subprocess.run([*_compiler.command(), "help", "test"], capture_output=True, text=True, timeout=TIMEOUT)
        self.assertIn("--list prints the selected tests' names", r.stdout)
        self.assertIn("--fail-fast stops at the first failing test", r.stdout)
        self.assertIn("--shuffle runs the tests in a", r.stdout)
        self.assertIn("--jobs N (-j N, or auto) runs a workspace's members N at", r.stdout)


if __name__ == "__main__":
    unittest.main()
