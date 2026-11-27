"""preflight catches unconverted defer_let pairs (with a fix command and --fix); no tool runs `git stash`."""

from __future__ import annotations

import contextlib
import io
import os
import re
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "tools"))

import preflight  # noqa: E402

PAIR = "fn f() {\n    var x = make()\n    defer x.deinit()\n    use(x)\n}\n"
CONVERTED = "fn f() {\n    defer var x = make()\n    use(x)\n}\n"


class PreflightDeferLet(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        os.makedirs(os.path.join(self.tmp.name, "std"))
        self.rel = "std/a.charmi"
        self.path = os.path.join(self.tmp.name, self.rel)
        with open(self.path, "w") as f:
            f.write(PAIR)

    def test_reports_then_fixes(self) -> None:
        self.assertEqual(preflight.unconverted_defer_let([self.rel], self.tmp.name), [self.rel])
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(preflight.unconverted_defer_let([self.rel], self.tmp.name, fix=True), [])
        with open(self.path) as f:
            self.assertEqual(f.read(), CONVERTED)

    def test_ignores_other_trees_and_deleted_files(self) -> None:
        self.assertEqual(preflight.unconverted_defer_let(["tests/run/a.charmi", "std/gone.charmi"], self.tmp.name), [])


class NoGitStash(unittest.TestCase):
    """`git stash` is shared by every worktree: one lane pops another's. Tools use a temp worktree or `git show`."""

    def test_no_tool_invokes_git_stash(self) -> None:
        files = subprocess.run(["git", "ls-files", "tools", "x", "ci.sh", ".xcli"], cwd=ROOT,
                               capture_output=True, text=True, check=True).stdout.split()
        pat = re.compile(r"""git\b[^\n]*\bstash\b|["']stash["']""")
        me = os.path.relpath(__file__, ROOT)
        hits = []
        for rel in files:
            path = os.path.join(ROOT, rel)
            if rel == me or not os.path.isfile(path):
                continue
            with open(path, errors="replace") as f:
                hits += [f"{rel}:{n}" for n, line in enumerate(f, 1) if pat.search(line)]
        self.assertEqual(hits, [])


if __name__ == "__main__":
    unittest.main()
