"""tests/charmc/ir_golden.py: the table is well formed and covers the inputs, and the selection works."""

from __future__ import annotations

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import ir_golden  # noqa: E402


class IrGoldenTable(unittest.TestCase):
    def test_table_rows_are_sorted_hashes(self):
        rows = ir_golden.read_table()
        self.assertEqual(list(rows), sorted(rows))
        for path, (hir, cir) in rows.items():
            self.assertEqual((len(hir), len(cir)), (ir_golden.DIGEST, ir_golden.DIGEST), path)

    def test_table_names_exactly_the_inputs(self):
        names = {i.name for i in ir_golden.inputs()}
        self.assertEqual(names, set(ir_golden.read_table()))

    def test_skipped_inputs_are_not_inputs(self):
        names = {i.name for i in ir_golden.inputs()}
        self.assertFalse(names & set(ir_golden.SKIP))

    def test_selection(self):
        all_inputs = ir_golden.inputs()
        some = ir_golden.select(all_inputs, ["std/json"], False)
        self.assertTrue(some and all("std/json" in i.name for i in some))
        fast = ir_golden.select(all_inputs, [], True)
        self.assertTrue(0 < len(fast) < len(all_inputs))
        self.assertEqual(ir_golden.select(all_inputs, [], False), all_inputs)


if __name__ == "__main__":
    unittest.main()
