"""`make link-compiler` / `make uninstall` (the links `make install` makes): never replace or remove a file in
$(PREFIX)/bin that is not our link (fix19a-security A7)."""

import os
import shutil
import subprocess
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
BIN = os.path.join(ROOT, "build", "bin")
TIMEOUT = 60


@unittest.skipUnless(shutil.which("make"), "make is not installed")
class MakefileInstallTests(unittest.TestCase):
    def setUp(self) -> None:
        self.prefix = tempfile.mkdtemp(prefix="charmi make install ")  # spaces: every path is quoted
        self.addCleanup(shutil.rmtree, self.prefix, True)
        self.bin = os.path.join(self.prefix, "bin")

    def make(self, target: str) -> subprocess.CompletedProcess:
        return subprocess.run(["make", "--no-print-directory", "-C", ROOT, target, f"PREFIX={self.prefix}"],
                              capture_output=True, text=True, timeout=TIMEOUT, check=False)

    def write(self, name: str, text: str) -> str:
        os.makedirs(self.bin, exist_ok=True)
        path = os.path.join(self.bin, name)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
        return path

    def assertInstalledLink(self, name: str) -> None:
        """The link points at the versioned copy `<prefix>/share/charmi/<sha>/bin/<name>`."""
        target = os.readlink(os.path.join(self.bin, name))
        self.assertTrue(target.startswith(os.path.join(self.prefix, "share", "charmi") + os.sep), target)
        self.assertTrue(target.endswith(os.sep + os.path.join("bin", name)), target)

    def test_install_links_and_uninstall_removes_the_links(self) -> None:
        r = self.make("link-compiler")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertInstalledLink("charmi")
        r = self.make("uninstall")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(os.listdir(self.bin), [])

    def test_install_refuses_to_replace_a_regular_file(self) -> None:
        mine = self.write("charmi", "my own charmi\n")
        r = self.make("link-compiler")
        self.assertNotEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("is a file, not a link: not replacing it", r.stdout + r.stderr)
        self.assertFalse(os.path.islink(mine))
        with open(mine, encoding="utf-8") as f:
            self.assertEqual(f.read(), "my own charmi\n")

    def test_install_replaces_a_link_from_another_checkout(self) -> None:
        os.makedirs(self.bin)
        os.symlink("/elsewhere/build/bin/charmi", os.path.join(self.bin, "charmi"))
        r = self.make("link-compiler")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertInstalledLink("charmi")

    def test_uninstall_keeps_a_file(self) -> None:
        mine = self.write("charmi", "my own charmi\n")
        r = self.make("uninstall")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertTrue(os.path.isfile(mine))
        self.assertIn("kept", r.stdout)

    def test_uninstall_keeps_a_foreign_link(self) -> None:
        os.makedirs(self.bin)
        foreign = os.path.join(self.bin, "charmi")
        os.symlink("/elsewhere/build/bin/charmi", foreign)
        r = self.make("uninstall")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertTrue(os.path.islink(foreign))
        self.assertIn("kept", r.stdout)


if __name__ == "__main__":
    unittest.main()
