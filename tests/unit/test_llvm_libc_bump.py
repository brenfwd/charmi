"""tools/llvm_libc_bump.py: the patch series applies unattended, also when `git am --3way` cannot merge."""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "tools"))

import llvm_libc_bump as bump  # noqa: E402

# Context of three lines each side; the target's outer lines differ, so a plain apply fails but -C1 works.  The
# `index` line names blobs the repository does not have: `--3way` has no base to merge from.
PATCH = """From 0000000000000000000000000000000000000000 Mon Sep 17 00:00:00 2001
From: A Author <author@example.com>
Date: Mon, 1 Jan 2026 00:00:00 +0000
Subject: [PATCH] add a line

---
 f.txt | 1 +
 1 file changed, 1 insertion(+)

diff --git a/f.txt b/f.txt
index 1111111..2222222 100644
--- a/f.txt
+++ b/f.txt
@@ -1,5 +1,6 @@
 one
 two
 three
+inserted
 four
 five
-- 
2.0.0

"""


def git(cwd: str, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout


class ApplySeriesTests(unittest.TestCase):
    def test_falls_back_to_apply_with_less_context_when_the_merge_cannot_run(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            git(d, "init", "-q")
            git(d, "config", "user.name", "t")
            git(d, "config", "user.email", "t@example.com")
            with open(os.path.join(d, "f.txt"), "w", encoding="utf-8") as f:
                f.write("ONE\ntwo\nthree\nfour\nFIVE\n")
            git(d, "add", ".")
            git(d, "commit", "-qm", "base")
            patch = os.path.join(d, "..", os.path.basename(d) + ".patch")
            with open(patch, "w", encoding="utf-8") as f:
                f.write(PATCH)
            try:
                done = bump.apply_series(d, [patch])
            finally:
                os.unlink(patch)
            self.assertEqual(done.returncode, 0, done.stderr)
            with open(os.path.join(d, "f.txt"), encoding="utf-8") as f:
                self.assertEqual(f.read(), "ONE\ntwo\nthree\ninserted\nfour\nFIVE\n")
            self.assertEqual(git(d, "log", "-1", "--format=%an|%s").strip(), "A Author|add a line")

    def test_a_patch_that_does_not_apply_at_all_fails(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            git(d, "init", "-q")
            with open(os.path.join(d, "f.txt"), "w", encoding="utf-8") as f:
                f.write("x\ny\nz\n")
            git(d, "add", ".")
            git(d, "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qm", "base")
            patch = os.path.join(d, "..", os.path.basename(d) + ".patch")
            with open(patch, "w", encoding="utf-8") as f:
                f.write(PATCH)
            try:
                done = bump.apply_series(d, [patch])
            finally:
                os.unlink(patch)
            self.assertNotEqual(done.returncode, 0)


if __name__ == "__main__":
    unittest.main()
