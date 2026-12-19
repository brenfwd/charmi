"""Every `@gap(TODO, ROW)` of tests/unit names a row of TODO's `## Gaps tests/unit skips` section, and every such row
is named by a test (tests/unit/gaps.py)."""

from __future__ import annotations

import os
import unittest

from tests.unit import gaps

C = os.path.join(gaps.ROOT, "compiler", "src")


class GapRowTests(unittest.TestCase):
    def test_every_decorator_names_a_row(self) -> None:
        for name, todo, row in gaps.uses():
            self.assertIn(row, gaps.rows_of(todo), f"tests/unit/{name}: no `- gap: {row}` in {todo} ({gaps.SECTION})")

    def test_every_row_is_named(self) -> None:
        named = {(todo, row) for _, todo, row in gaps.uses()}
        for top, _, files in os.walk(C):
            if "TODO.md" in files:
                todo = os.path.relpath(os.path.join(top, "TODO.md"), gaps.ROOT)
                for row in gaps.rows_of(todo):
                    self.assertIn((todo, row), named, f"{todo}: `- gap: {row}` skips no test: delete the row")


if __name__ == "__main__":
    unittest.main()
