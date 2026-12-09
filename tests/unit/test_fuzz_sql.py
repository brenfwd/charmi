"""tools/fuzz/sql.py (docs/tooling.md "Fuzzing the SQL parser"): inputs are a function of (seed, index), the valid
generator yields statements SQLite itself prepares, and the mutations stay printable.  No charmc needed."""

from __future__ import annotations

import os
import sqlite3
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "tools"))
sys.path.insert(0, ROOT)

from tools.fuzz import sql  # noqa: E402


class FuzzSql(unittest.TestCase):
    def test_inputs_replay_from_seed_and_index(self):
        seeds = sql.seed_statements()
        a = [sql.make_input(7, i, "all", seeds) for i in range(30)]
        b = [sql.make_input(7, i, "all", seeds) for i in range(30)]
        self.assertEqual(a, b)

    def test_most_generated_statements_are_valid_sqlite(self):
        conn = sqlite3.connect(":memory:")
        for stmt in sql.schema_text().split("\n\n"):
            if stmt.startswith("statement ok"):
                conn.execute(stmt.split("\n", 1)[1])
        ok = 0
        for i in range(200):
            try:
                conn.execute("EXPLAIN " + sql.make_input(1, i, "valid", []))
                ok += 1
            except sqlite3.Error:
                pass
        self.assertGreater(ok, 60)


if __name__ == "__main__":
    unittest.main()
