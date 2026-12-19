"""std.table tables are .rodata with no run-time initializer (docs: std.table).

Builds tests/run/table_columns_1k.charmi with --emit-llvm: every frozen array of the table is a
`private constant`, no global is writable, and there are no constructors."""

from __future__ import annotations

import os
import unittest

from tests.unit.gaps import gap
from tests.unit.test_comptime import ROOT, build

TABLE_TEST = os.path.join(ROOT, "tests", "run", "table_columns_1k.charmi")


def static_globals(ir: str) -> list[str]:
    return [line for line in ir.splitlines() if line.startswith("@.static.") or line.startswith('@".static.')]


class TableRodataTests(unittest.TestCase):
    def setUp(self):
        with open(TABLE_TEST, encoding="utf-8") as f:
            self.ir, _ = build(self, f.read())

    @gap("compiler/src/cli/TODO.md", "`--emit-llvm`: the IR printer")
    def test_columns_ranges_and_index_are_private_constants(self):
        defs = static_globals(self.ir)
        # id, owner and solid columns, the ranges and the index's keys and values: at least these six.
        self.assertGreaterEqual(len(defs), 6, defs)
        for d in defs:
            self.assertIn("private constant", d)

    @gap("compiler/src/cli/TODO.md", "`--emit-llvm`: the IR printer")
    def test_no_writable_table_global_and_no_constructor(self):
        self.assertNotIn("llvm.global_ctors", self.ir)
        for line in self.ir.splitlines():
            if line.startswith("@") and " = " in line and "external" not in line and "global " in line.split("(")[0]:
                # The only writable globals are the runtime's own (process state, heap stripe).
                self.assertRegex(line, r'^@("charmi:|\.charmi\.)', line)

    @gap("compiler/src/cli/TODO.md", "`--emit-llvm`: the IR printer")
    def test_the_columns_are_in_the_data(self):
        # The 1,000-row u32 `id` column is 4,000 bytes of constant data, the bool `solid` column 1,000.
        defs = "\n".join(static_globals(self.ir))
        self.assertIn("[4000 x i8]", defs)
        self.assertIn("[1000 x i8]", defs)


if __name__ == "__main__":
    unittest.main()
