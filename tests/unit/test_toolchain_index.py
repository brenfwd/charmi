"""tools/toolchain_index.py: the hash -> commit index of compiler builds (WK8); no compiles."""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
TOOL = os.path.join(ROOT, "tools", "toolchain_index.py")
sys.path.insert(0, os.path.join(ROOT, "tools"))

import toolchain_index  # noqa: E402


class IndexTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.index = os.path.join(self.tmp.name, "sub", "toolchains.txt")

    def build(self, name: str, content: bytes) -> str:
        p = os.path.join(self.tmp.name, name)
        with open(p, "wb") as f:
            f.write(content)
        return p

    def run_tool(self, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run([sys.executable, TOOL, *args, "--index", self.index], capture_output=True, text=True)

    def test_record_then_find_by_prefix(self) -> None:
        a, b = self.build("a", b"first build"), self.build("b", b"second build")
        self.assertTrue(toolchain_index.record(a, "c" * 40, self.index))
        self.assertTrue(toolchain_index.record(b, "d" * 40 + "+dirty", self.index))
        self.assertFalse(toolchain_index.record(a, "c" * 40, self.index))  # the same line twice
        ha = toolchain_index.hash_of(a)
        self.assertEqual(toolchain_index.find(ha[:12], self.index), ["c" * 40])
        self.assertEqual(toolchain_index.find(ha.upper()[:12], self.index), ["c" * 40])
        self.assertEqual(toolchain_index.find(toolchain_index.hash_of(b), self.index), ["d" * 40 + "+dirty"])
        self.assertEqual(len(toolchain_index.read(self.index)), 2)

    def test_find_command(self) -> None:
        a = self.build("a", b"only build")
        self.assertEqual(self.run_tool("record", a, "--commit", "abc123").returncode, 0)
        r = self.run_tool("find", toolchain_index.hash_of(a)[:12])
        self.assertEqual((r.returncode, r.stdout), (0, "abc123\n"))

    def test_unknown_and_malformed_hashes(self) -> None:
        r = self.run_tool("find", "0123456789ab")
        self.assertEqual(r.returncode, 1)
        self.assertIn("no build with hash 0123456789ab", r.stderr)
        self.assertIn("= help: check out a commit and run", r.stderr)
        r = self.run_tool("find", "xyz")
        self.assertEqual(r.returncode, 2)
        self.assertIn("8 to 64 hex digits", r.stderr)


if __name__ == "__main__":
    unittest.main()
