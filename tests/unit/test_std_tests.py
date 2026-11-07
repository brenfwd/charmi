"""The standard library's test policy (phase 5a, decisions D-217): every
module under ``std/`` ships its own `test` blocks -- so later slices (5b-5g)
land each module with tests covering every `pub` function, error paths
included -- and `charmi0 test std` runs them (``./ci.sh``).  This fails when
a module has none."""

from __future__ import annotations

import os
import unittest

from charmi0 import ast, parser, project
from charmi0.diagnostics import Diagnostics, SourceFile


class StdTestPolicyTests(unittest.TestCase):
    def test_every_std_module_has_tests(self):
        std = project.default_stdlib()
        files = project.module_files_under(std)
        self.assertGreater(len(files), 2)
        missing: list[str] = []
        for path in files:
            with open(path, encoding="utf-8") as f:
                text = f.read()
            diags = Diagnostics()
            module = parser.parse(SourceFile(path, text), diags)
            self.assertFalse(diags.has_errors, diags.render("short"))
            count = 0
            for item in module.items:
                if isinstance(item, ast.TestDecl):
                    count += 1
            rel = os.path.relpath(path, std)
            # std.llvm's tests are the package tests/llvm: they need LLVM,
            # which `charmi0 test std` never links (phase 8a, D-473).
            if rel == "llvm.charmi" or rel.startswith("llvm" + os.sep):
                self.assertEqual(count, 0, rel)
                continue
            # std.heap.cexport only exports std.heap.cmalloc's functions under the
            # C names; its tests are cmalloc's and tests/unit/test_c_malloc.py
            # (phase 7g, D-510), since a test executable would export `malloc`.
            if rel == os.path.join("heap", "cexport.charmi"):
                self.assertEqual(count, 0, rel)
                continue
            if count == 0:
                missing.append(rel)
        self.assertEqual(missing, [], "std modules without `test` blocks (decisions D-217): " + ", ".join(missing))


if __name__ == "__main__":
    unittest.main()
