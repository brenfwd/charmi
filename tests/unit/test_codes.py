"""The diagnostic code registry, charmc/src/codes.charmi (D-1600): the file is
the source of truth, edited by hand, so its shape is checked here without the
compiler: codes grouped by letter, numbers rising inside a group, no
duplicates, the declared array lengths right, WARNING_CODES a subset, and every
code the corpus expects registered."""

from __future__ import annotations

import os
import re
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
CODES = os.path.join(ROOT, "charmc", "src", "codes.charmi")

ROW = re.compile(r'^\s*\(\s*"([A-Z])(\d{3})",\s*"((?:[^"\\]|\\.)+)",?\s*\),?\s*$', re.MULTILINE | re.DOTALL)


def read_table() -> tuple[list[tuple[str, int, str]], int, list[str], int]:
    """(rows of (letter, number, summary), declared length, warning codes, declared warning length)."""
    with open(CODES, encoding="utf-8") as f:
        text = f.read()
    head, _, tail = text.partition("pub const WARNING_CODES")
    # The lengths are inferred (`[_]T`): a declared number is still checked when one is written.
    m = re.search(r"ERROR_CODES(?:: \[(\d+|_)\]| = StaticMap)", head)
    assert m is not None, "ERROR_CODES declaration not found"
    rows = [(r.group(1), int(r.group(2)), r.group(3)) for r in ROW.finditer(head)]
    w = re.match(r": \[(\d+|_)\]\[\]u8 = \[([^\]]*)\]", tail)
    assert w is not None, "WARNING_CODES declaration not found"
    warnings = re.findall(r'"([A-Z]\d{3})"', w.group(2))
    declared = len(rows) if m.group(1) in ("_", None) else int(m.group(1))
    declared_warnings = len(warnings) if w.group(1) == "_" else int(w.group(1))
    return rows, declared, warnings, declared_warnings


class CodeTableTests(unittest.TestCase):
    def test_declared_length_matches_rows(self) -> None:
        rows, n, _, _ = read_table()
        self.assertEqual(len(rows), n, "raise or lower the ERROR_CODES array length when adding a code")

    def test_no_duplicates(self) -> None:
        rows, _, _, _ = read_table()
        names = [f"{c}{n:03d}" for c, n, _ in rows]
        self.assertEqual(sorted(set(n for n in names if names.count(n) > 1)), [])

    def test_grouped_by_letter_with_rising_numbers(self) -> None:
        rows, _, _, _ = read_table()
        seen: list[str] = []
        prev = (None, 0)
        for c, n, _ in rows:
            if c != prev[0]:
                self.assertNotIn(c, seen, f"{c}{n:03d}: the {c} codes are not contiguous")
                seen.append(c)
            else:
                self.assertGreater(n, prev[1], f"{c}{n:03d} is out of order")
            prev = (c, n)

    def test_every_code_has_a_summary(self) -> None:
        rows, _, _, _ = read_table()
        for c, n, summary in rows:
            self.assertTrue(summary.strip(), f"{c}{n:03d} has no summary")

    def test_warnings_are_registered(self) -> None:
        rows, _, warnings, n = read_table()
        known = {f"{c}{k:03d}" for c, k, _ in rows}
        self.assertEqual(len(warnings), n)
        for w in warnings:
            self.assertIn(w, known)

    def test_corpus_expectations_are_registered(self) -> None:
        rows, _, _, _ = read_table()
        known = {f"{c}{k:03d}" for c, k, _ in rows}
        pat = re.compile(r"^// expect-(?:error|warning): ([A-Z]\d{3}) at line", re.MULTILINE)
        unknown: dict[str, str] = {}
        for sub in ("reject", "warn", "run", "test"):
            base = os.path.join(ROOT, "tests", sub)
            for dirpath, _, files in os.walk(base):
                for fn in files:
                    if not fn.endswith(".charmi"):
                        continue
                    path = os.path.join(dirpath, fn)
                    with open(path, encoding="utf-8", errors="replace") as f:
                        for code in pat.findall(f.read()):
                            if code not in known:
                                unknown[code] = os.path.relpath(path, ROOT)
        self.assertEqual(unknown, {})


if __name__ == "__main__":
    unittest.main()
