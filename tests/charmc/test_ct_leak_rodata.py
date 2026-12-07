"""A comptime `List.leak()` result is static data (lane ct-alloc-2): tests/run/ct_alloc_leak.charmi's `SQUARES`
(1,000 `u64`) and `BLOCKS` (1,000 decoded JSON objects) are private constants in the IR, not run-time code.  The
values themselves are checked by that run test.

    uv run python -m unittest tests.charmc.test_ct_leak_rodata   (CHARMC=path overrides the binary)
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, ROOT)
from tests import compiler as _compiler  # noqa: E402
from tests.charmc.test_charmi_cmd import CharmiTest, TIMEOUT  # noqa: E402

PROGRAM = os.path.join(ROOT, "tests", "run", "ct_alloc_leak.charmi")


class ComptimeLeakRodataTest(CharmiTest):
    def test_leaked_lists_are_constants(self) -> None:
        ll = os.path.join(self.tmp, "a.ll")
        env = dict(os.environ)
        env["HOME"] = self.home
        env["XDG_CACHE_HOME"] = os.path.join(self.home, ".cache")
        r = subprocess.run([*_compiler.command(), "build", PROGRAM, "-o", os.path.join(self.tmp, "a.out"),
                            "--emit-llvm=" + ll], cwd=self.work, env=env, stdin=subprocess.DEVNULL,
                           capture_output=True, text=True, timeout=TIMEOUT)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        with open(ll, encoding="utf-8") as f:
            ir = f.read()
        # 1,000 u64 squares and 1,000 { u32, bool } blocks: two 8,000-byte constant blobs.
        blobs = re.findall(r"^@\S+ = private constant \[8000 x i8\]", ir, re.M)
        self.assertEqual(len(blobs), 2, "expected the two leaked lists as private constants")
        self.assertIn('c"grass_block\\00"', ir)

    def test_static_json_document_is_rodata(self) -> None:
        ll = os.path.join(self.tmp, "json.ll")
        env = dict(os.environ)
        env["HOME"] = self.home
        env["XDG_CACHE_HOME"] = os.path.join(self.home, ".cache")
        prog = os.path.join(ROOT, "tests", "run", "json_static_document.charmi")
        r = subprocess.run([*_compiler.command(), "build", prog, "-o", os.path.join(self.tmp, "json.out"),
                            "--emit-llvm=" + ll], cwd=self.work, env=env, stdin=subprocess.DEVNULL,
                           capture_output=True, text=True, timeout=TIMEOUT)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        with open(ll, encoding="utf-8") as f:
            ir = f.read()
        self.assertNotIn("global_ctors", ir)
        # `DOC` has 12 Node values (40 bytes each on 64-bit -> 480 bytes) in .rodata.
        self.assertIsNotNone(re.search(r"^@\S+ = private constant \[480 x i8\]", ir, re.M),
                             "expected DOC nodes in .rodata")
        self.assertIn('c"a12hi!bnestedk-42\\00"', ir)


if __name__ == "__main__":
    unittest.main()
