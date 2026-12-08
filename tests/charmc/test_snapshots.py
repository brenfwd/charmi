"""`testing.expect_snapshot` and `charmi test --update-snapshots`, from the outside.

    uv run python -m unittest tests.charmc.test_snapshots   (CHARMC=path overrides the binary)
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

fn page(title: []u8) []u8 {
    if title == "home" { "<h1>home</h1>\\n<p>WORDS</p>\\n" } else { "?" }
}

test "two snapshots" {
    testing.expect_snapshot("home page", page("home"))?
    testing.expect_snapshot("other", page("x"))?
}
"""

BAD_NAME = """import std.testing

pub fn main(env: Env) !void {
    env.finish()
    Ok()
}

test "bad name" {
    testing.expect_snapshot("a/b", "x")?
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


class TestSnapshots(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp(prefix="charmi-snapshots-")
        self.pkg = os.path.join(self.tmp, "snap")
        os.makedirs(os.path.join(self.pkg, "src"))
        with open(os.path.join(self.pkg, "charmi.toml"), "w", encoding="utf-8") as f:
            f.write('[package]\nname = "snap"\n')
        self.env = dict(os.environ, HOME=self.tmp, XDG_CACHE_HOME=os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache"))
        self.snaps = os.path.join(self.pkg, "src", "snapshots", "main")

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def write_main(self, text: str) -> None:
        with open(os.path.join(self.pkg, "src", "main.charmi"), "w", encoding="utf-8") as f:
            f.write(text)

    def run_test(self, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run([*_compiler.command(), "test", *args], cwd=self.pkg, env=self.env,
                              stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=TIMEOUT)

    def snapshot(self, name: str) -> str:
        with open(os.path.join(self.snaps, name + ".snap"), encoding="utf-8") as f:
            return f.read()

    def test_record_compare_update(self) -> None:
        self.write_main(MAIN)
        # Not recorded: the test fails, names the snapshot and the command, and writes nothing.
        r = self.run_test()
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("snapshot `home page` is not recorded yet", r.stdout)
        self.assertIn("charmi test --update-snapshots", r.stdout)
        self.assertFalse(os.path.exists(self.snaps))
        # --update-snapshots writes both (one run per snapshot) and the test passes.
        r = self.run_test("--update-snapshots")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn('test main: "two snapshots" ... ok', r.stdout)
        self.assertEqual(r.stdout.count("updated "), 2, r.stdout)
        self.assertEqual(self.snapshot("home page"), "<h1>home</h1>\n<p>WORDS</p>\n")
        self.assertEqual(self.snapshot("other"), "?")
        r = self.run_test()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        # A change fails at its first differing line, expected and actual.
        self.write_main(MAIN.replace("WORDS", "words"))
        r = self.run_test()
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("snapshot `home page` differs at line 2: expected `<p>WORDS</p>`, actual `<p>words</p>`",
                      r.stdout)
        self.assertEqual(self.snapshot("home page"), "<h1>home</h1>\n<p>WORDS</p>\n")
        r = self.run_test("--update-snapshots")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.snapshot("home page"), "<h1>home</h1>\n<p>words</p>\n")

    def test_bad_name_is_a_compile_error(self) -> None:
        self.write_main(BAD_NAME)
        r = self.run_test()
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        out = r.stdout + r.stderr
        self.assertIn("a snapshot's name is its file's name", out)
        self.assertIn("main.charmi:9:", out)


if __name__ == "__main__":
    unittest.main()
