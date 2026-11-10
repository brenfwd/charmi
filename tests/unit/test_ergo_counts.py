"""tools/ergo_counts.py (phase 11a, D-1601): the row table is well formed and each
pattern counts what its name says on sample lines."""

from __future__ import annotations

import os
import re
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "tools"))
import ergo_counts as ec  # noqa: E402


def matches(row: str, line: str) -> bool:
    pattern = {r[0]: r[1] for r in ec.ROWS}[row]
    return re.search(pattern, line) is not None


class RowTests(unittest.TestCase):
    def test_names_unique_and_patterns_compile(self) -> None:
        self.assertEqual(len(ec.NAMES), len(set(ec.NAMES)))
        for _, pattern, _ in ec.ROWS:
            re.compile(pattern)

    def test_sample_lines(self) -> None:
        yes = [
            ("release", "    list.deinit()"),
            ("errdefer", "    errdefer buf.deinit()"),
            ("defer-call", "    defer buf.deinit()"),
            ("ok-unit", "    Ok({})"),
            ("none-empty", "        None => {},"),
            ("arm-return", "        _ => return Err(Abort.Internal),"),
            ("internal", "    let x = f() ?? return Err(Abort.Internal)"),
            ("tag-const", "const K_A: u8 = 3"),
            (".get(as usize)", "    xs.get(i as usize)"),
            ("packed-key", "    let k = (a << 32) | b"),
            ("[0]T = []", "const E: [0]u32 = []"),
            ("coalesce-&0", "    *(m.get(k) ?? &0)"),
            ("name-arm", '        .Red => "Red",'),
        ]
        for row, line in yes:
            self.assertTrue(matches(row, line), f"{row}: {line}")
        no = [
            ("release", "    let r = list.deinit()"),
            ("defer-call", "    defer { log() }"),
            ("none-empty", "        None => return,"),
            ("tag-const", "const K: usize = N"),
        ]
        for row, line in no:
            self.assertFalse(matches(row, line), f"{row}: {line}")

    def test_literal_chain_counts_runs(self) -> None:
        run = ['if x == "a" {', '} else if x == "b" {', '} else if x == "c" {', '} else if x == "d" {', "}"]
        self.assertEqual(ec.count_runs(run + ["let y = 1"] + run[:3], 4), 1)
        self.assertEqual(ec.count_runs(run[:3], 4), 0)

    def test_compute_selects_rows(self) -> None:
        r = ec.compute(["lines", "functions"])
        self.assertEqual(list(r), ["lines", "functions"])
        self.assertEqual(set(r["lines"]), set(ec.TARGETS))
        self.assertGreater(r["functions"]["std"], 1000)
        self.assertIn("| `lines` |", ec.markdown(r))


if __name__ == "__main__":
    unittest.main()
