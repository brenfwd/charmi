"""build/dev/charmc's content stamp (tools/xcli/common.py stale_source)."""

import os
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "tools"))
from xcli import common  # noqa: E402


class DevStampTests(unittest.TestCase):
    """build/dev/charmc built from other charmc/src contents is stale though no file is newer than it."""

    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d)
        git = lambda *a: subprocess.run(["git", "-C", self.d, *a], check=True, capture_output=True)  # noqa: E731
        git("init", "-q")
        os.makedirs(os.path.join(self.d, "charmc", "src"))
        with open(os.path.join(self.d, "charmc", "src", "main.charmi"), "w", encoding="utf-8") as f:
            f.write("fn main() {}\n")
        git("add", ".")
        self.charmc = os.path.join(self.d, "charmc.bin")
        with open(self.charmc, "w", encoding="utf-8") as f:
            f.write("")
        os.utime(self.charmc, (2**31, 2**31))  # newer than every source file: the mtime check passes

    def stamp(self, key: str) -> None:
        with open(self.charmc + common.DEV_STAMP_SUFFIX, "w", encoding="utf-8") as f:
            f.write(f"src {key}\nbase abc\n")

    def test_the_stamp_of_this_tree_is_current(self):
        self.stamp(common.source_key(self.d))
        self.assertIsNone(common.stale_source(self.charmc, self.d))

    def test_the_stamp_of_another_tree_is_stale(self):
        self.stamp("0" * 64)
        self.assertEqual(common.stale_source(self.charmc, self.d), os.path.join(self.d, "charmc", "src"))

    def test_no_stamp_falls_back_to_mtimes(self):
        self.assertIsNone(common.stale_source(self.charmc, self.d))

    def test_the_shell_key_is_the_python_key(self):
        sh = subprocess.run("git ls-files -s -- charmc/src | sha256sum | cut -c1-64", shell=True, cwd=self.d,
                            capture_output=True, text=True, check=True)
        self.assertEqual(sh.stdout.strip(), common.source_key(self.d))


if __name__ == "__main__":
    unittest.main()
