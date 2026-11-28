"""tools/install.py: the layout, the stamp, the links and the rollback window (temp dirs only)."""

import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "tools"))
import install  # noqa: E402


def write(path: str, text: str) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write(text)


class InstallLayout(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        t = self.tmp.name
        self.root, self.share, self.links = t + "/root", t + "/share", t + "/bin"
        write(self.root + "/std/env.charmi", "std\n")
        write(self.root + "/build/bin/charmc", "compiler\n")
        os.symlink("charmc", self.root + "/build/bin/charmi")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def run_install(self, sha: str, keep: int = 3) -> str:
        return install.install(self.root, self.root + "/build/bin", self.share, self.links, sha, keep)

    def test_layout_stamp_and_links(self) -> None:
        dest = self.run_install("a" * 12)
        self.assertTrue(os.path.isfile(dest + "/std/env.charmi"))
        cid = install.compiler_id(dest + "/bin/charmc")
        with open(dest + "/INSTALL") as f:
            self.assertEqual(f.read(), "charmc=%s std=%s\n" % (cid, "a" * 12))
        self.assertEqual(os.readlink(self.links + "/charmc"), dest + "/bin/charmc")
        self.assertTrue(os.path.islink(dest + "/bin/charmi"))

    def test_std_is_a_snapshot(self) -> None:
        dest = self.run_install("a" * 12)
        write(self.root + "/std/env.charmi", "changed\n")
        with open(dest + "/std/env.charmi") as f:
            self.assertEqual(f.read(), "std\n")

    def test_keeps_three(self) -> None:
        for i, sha in enumerate(c * 12 for c in "abcde"):
            os.utime(self.run_install(sha) + "/INSTALL", (i, i))
        self.assertEqual(sorted(os.listdir(self.share)), ["c" * 12, "d" * 12, "e" * 12])

    def test_refuses_a_real_file(self) -> None:
        write(self.links + "/charmc", "mine")
        with self.assertRaises(SystemExit):
            self.run_install("a" * 12)


if __name__ == "__main__":
    unittest.main()
