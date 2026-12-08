"""The standard library's test policy: every
module under ``std/`` ships its own `test` blocks -- so later slices (5b-5g)
land each module with tests covering every `pub` function, error paths
included -- and `charmc test std` runs them (``./ci.sh``).  This fails when
a module has none."""

from __future__ import annotations

import os
import re
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
TEST_DECL = re.compile(r'^test\s+"', re.M)


class StdTestPolicyTests(unittest.TestCase):
    def test_every_std_module_has_tests(self):
        std = os.path.join(ROOT, "std")
        files = sorted(os.path.join(d, f) for d, _, fs in os.walk(std) for f in fs if f.endswith(".charmi"))
        self.assertGreater(len(files), 2)
        missing: list[str] = []
        for path in files:
            with open(path, encoding="utf-8") as f:
                count = len(TEST_DECL.findall(f.read()))
            rel = os.path.relpath(path, std)
            # std.llvm's tests are the package tests/llvm: they need LLVM,
            # which `charmc test std` never links.
            if rel == "llvm.charmi" or rel.startswith("llvm" + os.sep):
                self.assertEqual(count, 0, rel)
                continue
            # std.awslc (generated bindings) links aws-lc, which `charmc test std` never builds:
            # its tests are the package tests/awslc (tests/unit/test_awslc.py).
            # std.blake2_raw (generated bindings) is covered by std.crypto.hash's KATs; std.wamr_raw by pkg/wasm's,
            # std.turbojpeg_raw by pkg/image's, std.lz4_raw by std.compress.lz4's.
            if rel in ("awslc.charmi", "awslc/ssl.charmi", "blake2_raw.charmi", "wamr_raw.charmi", "turbojpeg_raw.charmi", "lz4_raw.charmi"):
                self.assertEqual(count, 0, rel)
                continue
            # std.sqlite3 (generated bindings), std.db.sqlite and std.db.migrate link libsqlite3.a, which `charmc test
            # std` never builds: their tests are the package tests/sqlite (tests/unit/test_sqlite.py).
            if rel in ("sqlite3.charmi", os.path.join("db", "sqlite.charmi"), os.path.join("db", "migrate.charmi")):
                self.assertEqual(count, 0, rel)
                continue
            # std.heap.cexport only exports std.heap.cmalloc's functions under the
            # C names; its tests are cmalloc's and tests/unit/test_c_malloc.py
            # since a test executable would export `malloc`.
            if rel == os.path.join("heap", "cexport.charmi"):
                self.assertEqual(count, 0, rel)
                continue
            # A submodule split out of an over-2,000-line parent (w23 r-split-5) is tested by its parent's blocks,
            # which exercise the public face; its own tests move in as the code does.
            parent = os.path.join(std, os.path.dirname(rel) + ".charmi")
            if count == 0 and os.path.dirname(rel) and os.path.exists(parent):
                with open(parent, encoding="utf-8") as f:
                    count = len(TEST_DECL.findall(f.read()))
            if count == 0:
                missing.append(rel)
        self.assertEqual(missing, [], "std modules without `test` blocks: " + ", ".join(missing))


if __name__ == "__main__":
    unittest.main()
