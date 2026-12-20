"""`charmi new`, `charmi init` and `charmi clean`, run as a user runs them: the tree's own compiler
(build/bin/charmi, `./x build`) in a temporary directory outside every package.

A new package must build, run, test, format and lint clean with no further step (the 15-minute start), a
library package must test clean, `init` must overwrite nothing, and `clean` must remove `target/` only."""

import os
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "tools"))
from xcli import compiler as xcompiler  # noqa: E402

CHARMC = xcompiler.BINARY
TIMEOUT = 300  # only stops a hung compile


@unittest.skipUnless(os.access(CHARMC, os.X_OK), "build/bin/charmi is not built (`./x build`)")
class NewPackageTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="charmi-new-")
        self.addCleanup(shutil.rmtree, self.tmp)

    def charmi(self, cwd: str, *argv: str) -> subprocess.CompletedProcess:
        return subprocess.run([CHARMC, *argv], cwd=cwd, env=xcompiler.own_std_env(), capture_output=True, text=True,
                              timeout=TIMEOUT, check=False)

    def ok(self, cwd: str, *argv: str) -> subprocess.CompletedProcess:
        proc = self.charmi(cwd, *argv)
        self.assertEqual(proc.returncode, 0, f"charmi {' '.join(argv)}:\n{proc.stdout}{proc.stderr}")
        return proc

    def test_a_new_program_runs_tests_formats_and_lints_clean(self):
        made = self.ok(self.tmp, "new", "hello")
        self.assertIn("Created program package `hello` in hello/", made.stderr)
        self.assertIn("Next: cd hello && charmi run", made.stderr)
        pkg = os.path.join(self.tmp, "hello")
        self.assertEqual(sorted(os.listdir(os.path.join(pkg, "src"))), ["main.charmi"])
        with open(os.path.join(pkg, ".gitignore"), encoding="utf-8") as f:
            self.assertEqual(f.read(), "/target/\n")
        if shutil.which("git"):
            self.assertTrue(os.path.isdir(os.path.join(pkg, ".git")))
        self.assertEqual(self.ok(pkg, "run").stdout, "Hello, world!\n")
        self.assertIn("1 passed; 0 failed", self.ok(pkg, "test").stdout)
        self.ok(pkg, "fmt", "--check", ".")
        self.assertEqual(self.ok(pkg, "lint").stdout + self.ok(pkg, "lint").stderr, "")
        self.ok(pkg, "build")
        self.assertTrue(os.path.isdir(os.path.join(pkg, "target")))

        removed = self.ok(pkg, "clean")
        self.assertIn("Removed target/", removed.stderr)
        self.assertFalse(os.path.exists(os.path.join(pkg, "target")))
        self.assertTrue(os.path.isfile(os.path.join(pkg, "src", "main.charmi")))
        self.assertIn("Nothing to remove", self.ok(pkg, "clean").stderr)

    def test_a_new_library_tests_clean_and_is_named_by_its_key(self):
        self.ok(self.tmp, "new", "my-lib", "--lib", "--no-git")
        pkg = os.path.join(self.tmp, "my-lib")
        self.assertEqual(os.listdir(os.path.join(pkg, "src")), ["my_lib.charmi"])
        self.assertFalse(os.path.exists(os.path.join(pkg, ".git")))
        self.assertIn("1 passed; 0 failed", self.ok(pkg, "test").stdout)

    def test_new_refuses_an_existing_directory_and_a_bad_name(self):
        os.mkdir(os.path.join(self.tmp, "taken"))
        taken = self.charmi(self.tmp, "new", "taken")
        self.assertEqual(taken.returncode, 1)
        self.assertIn("`taken` already exists", taken.stderr)
        self.assertIn("charmi init taken", taken.stderr)
        bad = self.charmi(self.tmp, "new", "2fast")
        self.assertEqual(bad.returncode, 1)
        self.assertIn("`2fast` cannot name a package", bad.stderr)
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "2fast")))

    def test_init_makes_a_package_here_and_overwrites_nothing(self):
        here = os.path.join(self.tmp, "tool")
        os.mkdir(here)
        with open(os.path.join(here, ".gitignore"), "w", encoding="utf-8") as f:
            f.write("*.log\n")
        made = self.ok(here, "init", "--no-git")
        self.assertIn("Created program package `tool`", made.stderr)
        with open(os.path.join(here, ".gitignore"), encoding="utf-8") as f:
            self.assertEqual(f.read(), "*.log\n")
        with open(os.path.join(here, "charmi.toml"), encoding="utf-8") as f:
            self.assertIn('name = "tool"', f.read())
        again = self.charmi(here, "init")
        self.assertEqual(again.returncode, 1)
        self.assertIn("already holds a package", again.stderr)

    def test_clean_outside_a_package_is_refused(self):
        proc = self.charmi(self.tmp, "clean")
        self.assertEqual(proc.returncode, 1)
        self.assertIn("no `charmi.toml` here", proc.stderr)


if __name__ == "__main__":
    unittest.main()
