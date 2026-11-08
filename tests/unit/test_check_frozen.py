"""tools/check_frozen.py (phase 8za items 4 and 8) on a temporary git
repository: trailers, merges, renames, uncommitted changes, the missing tag
and the Seed-fix table."""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
TOOL = os.path.join(ROOT, "tools", "check_frozen.py")


class CheckFrozenTests(unittest.TestCase):
    def setUp(self) -> None:
        self.d = tempfile.mkdtemp()
        self.git("init", "-q", "-b", "master")
        self.git("config", "user.email", "t@example.com")
        self.git("config", "user.name", "t")
        self.write("charmi0/sema.py", "x = 1\n")
        self.write("charmi0/lsp/server.py", "v = 1\n")
        self.write("charmc/a.charmi", "\n")
        self.write("docs/bootstrap.md", "# b\n")
        self.commit("seed")
        self.git("tag", "-a", "charmi0-seed-1", "-m", "seed")

    def tearDown(self) -> None:
        shutil.rmtree(self.d, ignore_errors=True)

    def git(self, *args: str) -> str:
        return subprocess.run(["git", *args], cwd=self.d, capture_output=True, text=True, check=True).stdout

    def write(self, rel: str, text: str) -> None:
        p = os.path.join(self.d, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w") as f:
            f.write(text)

    def commit(self, msg: str) -> None:
        self.git("add", "-A")
        self.git("commit", "-q", "-m", msg)

    def run_tool(self, *args: str, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
        e = dict(os.environ, CHARMI_FROZEN_ROOT=self.d)
        e.pop("CHARMI_SEED_TAG_PENDING", None)
        if env:
            e.update(env)
        return subprocess.run(["python3", "-I", TOOL, *args], capture_output=True, text=True, env=e, timeout=60)

    def test_clean(self) -> None:
        p = self.run_tool()
        self.assertEqual(p.returncode, 0, p.stdout)

    def test_no_trailer_fails(self) -> None:
        self.write("charmi0/sema.py", "x = 2\n")
        self.commit("tweak")
        p = self.run_tool()
        self.assertEqual(p.returncode, 1)
        self.assertIn("without a `Seed-fix:` trailer", p.stdout)

    def test_seed_fix_passes(self) -> None:
        self.write("charmi0/sema.py", "x = 2\n")
        self.commit("fix a crash\n\nSeed-fix: the seed build crashed")
        self.assertEqual(self.run_tool().returncode, 0)

    def test_tooling_fix(self) -> None:
        self.write("charmi0/lsp/server.py", "v = 2\n")
        self.commit("lsp\n\nTooling-fix: hover")
        self.assertEqual(self.run_tool().returncode, 0)
        self.write("charmi0/lsp/server.py", "v = 3\n")
        self.commit("lsp again")
        self.assertIn("Tooling-fix", self.run_tool().stdout)

    def test_charmi0_and_charmc_need_seed_fix(self) -> None:
        self.write("charmi0/lsp/server.py", "v = 2\n")
        self.write("charmc/a.charmi", "// x\n")
        self.commit("both\n\nTooling-fix: x")
        self.assertIn("charmi0/ and charmc/", self.run_tool().stdout)

    def test_rename_out_counts(self) -> None:
        self.git("mv", "charmi0/sema.py", "sema.py")
        self.commit("move")
        self.assertEqual(self.run_tool().returncode, 1)

    def test_merge_first_parent(self) -> None:
        self.git("checkout", "-q", "-b", "side")
        self.write("other.txt", "1\n")
        self.commit("side")
        self.git("checkout", "-q", "master")
        self.write("other2.txt", "1\n")
        self.commit("main")
        self.git("merge", "-q", "--no-ff", "-m", "merge", "side")
        self.assertEqual(self.run_tool().returncode, 0)

    def test_uncommitted_warns(self) -> None:
        self.write("charmi0/lsp/server.py", "v = 9\n")
        os.makedirs(os.path.join(self.d, "charmi0", "__pycache__"), exist_ok=True)
        self.write("charmi0/__pycache__/x.pyc", "z")
        p = self.run_tool()
        self.assertEqual(p.returncode, 0)
        self.assertIn("WARN", p.stdout)
        self.assertIn("Tooling-fix", p.stdout)
        self.assertNotIn("__pycache__", p.stdout)

    def test_no_tag(self) -> None:
        self.git("tag", "-d", "charmi0-seed-1")
        p = self.run_tool()
        self.assertEqual(p.returncode, 1)
        self.assertIn("git fetch --tags", p.stdout)
        p = self.run_tool(env={"CHARMI_SEED_TAG_PENDING": "1"})
        self.assertEqual(p.returncode, 0)
        self.assertIn("seed: SKIP (no tag)", p.stdout)

    def test_no_git(self) -> None:
        shutil.rmtree(os.path.join(self.d, ".git"))
        p = self.run_tool()
        self.assertEqual(p.returncode, 0)
        self.assertIn("WARN", p.stdout)

    def test_stale_table(self) -> None:
        self.write("docs/bootstrap.md", "# b\n<!-- seed-fix table (tools/check_frozen.py --table) -->\n"
                   "| trailer | reason | commit |\n|---|---|---|\n| (none yet) | | |\n<!-- end seed-fix table -->\n")
        self.commit("docs")
        self.assertEqual(self.run_tool().returncode, 0)
        self.write("charmi0/sema.py", "x = 2\n")
        self.commit("fix\n\nSeed-fix: crash")
        p = self.run_tool()
        self.assertEqual(p.returncode, 1)
        self.assertIn("stale", p.stdout)
        self.assertIn("| Seed-fix | crash | fix |", self.run_tool("--table").stdout)


if __name__ == "__main__":
    unittest.main()
