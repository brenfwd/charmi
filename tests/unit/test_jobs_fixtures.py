"""compiler/src/jobs/fixtures/checks: what jobs refuses, at compile time or by stopping the process.

Each fixture is a module of the `jobs` directory, copied with `base` and `jobs` into a scratch package.
`// expect-error: CODE` wants that error from `charmi test`, `// expect: ok` a clean build, and
`// expect-fatal: TEXT` a test run that fails with TEXT.  A scope's job may borrow what outlives the
`scope` call but not a local of its body (B0101); a future's job owns what it captures (C0005); a scope
whose job waits for the scope stops the process."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
import unittest

from tests import compiler

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
PACKAGE = os.path.join(ROOT, "compiler")
FIXTURES = os.path.join(PACKAGE, "src", "jobs", "fixtures", "checks")
EXPECT = re.compile(r"^// expect(-error|-fatal)?: (.+)$", re.MULTILINE)
# The directories the fixtures compile against: `jobs` and what it imports (compiler/tests/layers.tsv).
DIRS = ("base", "jobs")


def scratch_package(into: str) -> None:
    """A package holding only the directories the fixtures need, without their fixtures; `../std` (the manifest's
    build step copies it) is this checkout's."""
    os.symlink(os.path.join(ROOT, "std"), os.path.join(os.path.dirname(into), "std"))
    with open(os.path.join(PACKAGE, "charmi.toml")) as f:
        manifest = "".join(line for line in f if "plugins" not in line)
    with open(os.path.join(into, "charmi.toml"), "w") as f:
        f.write(manifest)
    for d in DIRS:
        shutil.copytree(os.path.join(PACKAGE, "src", d), os.path.join(into, "src", d),
                        ignore=shutil.ignore_patterns("fixtures"))


class JobCheckTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.root = tempfile.mkdtemp(prefix="charmi-job-borrows-")
        cls.dir = os.path.join(cls.root, "pkg")
        os.mkdir(cls.dir)
        scratch_package(cls.dir)

    def setUp(self) -> None:
        compiler.skip_without_charmi(self)

    @classmethod
    def tearDownClass(cls) -> None:
        shutil.rmtree(cls.root)

    def compile(self, fixture: str) -> subprocess.CompletedProcess[str]:
        module = os.path.join("src", "jobs", "check_" + fixture.removesuffix(".charmi.in") + ".charmi")
        shutil.copy(os.path.join(FIXTURES, fixture), os.path.join(self.dir, module))
        try:
            env = {**os.environ, "CHARMI_STDLIB": os.path.join(ROOT, "std")}
            return subprocess.run([*compiler.command(), "test", module], cwd=self.dir, env=env,
                                  capture_output=True, text=True, timeout=600)
        finally:
            os.unlink(os.path.join(self.dir, module))

    def test_fixtures(self) -> None:
        fixtures = sorted(f for f in os.listdir(FIXTURES) if f.endswith(".charmi.in"))
        self.assertTrue(fixtures)
        for fixture in fixtures:
            with self.subTest(fixture=fixture):
                with open(os.path.join(FIXTURES, fixture)) as f:
                    want = EXPECT.search(f.read())
                self.assertIsNotNone(want, "no `// expect` line")
                kind, what = want.group(1), want.group(2)
                r = self.compile(fixture)
                out = r.stdout + r.stderr
                if kind is None:
                    self.assertEqual((what, r.returncode), ("ok", 0), out)
                elif kind == "-error":
                    self.assertNotEqual(r.returncode, 0, out)
                    self.assertIn("error[" + what + "]", out)
                else:
                    self.assertNotEqual(r.returncode, 0, out)
                    self.assertIn(what, out)


if __name__ == "__main__":
    unittest.main()
