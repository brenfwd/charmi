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


MAPPING = os.path.join(ROOT, "tools", "codes", "mapping.tsv")
BLOCKS = os.path.join(ROOT, "tools", "codes", "blocks.tsv")
NEW_CODE = re.compile(r"[A-Z]\d{4}")
KEBAB = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")


def read_tsv(path: str) -> list[list[str]]:
    with open(path, encoding="utf-8") as f:
        return [line.rstrip("\n").split("\t") for line in f if line.strip() and not line.startswith("#")]


class CodeMappingTests(unittest.TestCase):
    """tools/codes/mapping.tsv, the renumbering table (docs/proposals/w23-error-codes.md): columns old, new,
    name, block, severity, kind, summary.  `move` and `merge` rows rename an existing code (several `merge`
    rows share their new code); `split` rows are codes a later lane carves out of their `old` code."""

    def test_rows_are_well_formed(self) -> None:
        blocks = {b for b, _ in read_tsv(BLOCKS)}
        for row in read_tsv(MAPPING):
            self.assertEqual(len(row), 7, row)
            _, new, name, block, severity, kind, summary = row
            self.assertTrue(NEW_CODE.fullmatch(new), row)
            self.assertTrue(KEBAB.fullmatch(name), row)
            self.assertEqual(new[:3], block, row)
            self.assertIn(block, blocks, row)
            self.assertIn(severity, ("error", "warning"), row)
            self.assertIn(kind, ("move", "merge", "split"), row)
            self.assertTrue(summary.strip(), row)

    def test_every_registered_code_is_renamed_once(self) -> None:
        rows, _, warnings, _ = read_table()
        known = {f"{c}{k:03d}" for c, k, _ in rows}
        mapping = read_tsv(MAPPING)
        renames = [r for r in mapping if r[5] != "split"]
        self.assertEqual(sorted(r[0] for r in renames), sorted(known))
        for old, _, _, _, severity, _, _ in renames:
            self.assertEqual(severity == "warning", old in warnings, old)
        for r in mapping:
            self.assertIn(r[0], known, r)

    def test_new_codes_and_names_are_one_to_one(self) -> None:
        names_of: dict[str, set[str]] = {}
        codes_of: dict[str, set[str]] = {}
        kinds_of: dict[str, list[str]] = {}
        for _, new, name, _, _, kind, _ in read_tsv(MAPPING):
            names_of.setdefault(new, set()).add(name)
            codes_of.setdefault(name, set()).add(new)
            kinds_of.setdefault(new, []).append(kind)
        self.assertEqual({c: n for c, n in names_of.items() if len(n) > 1}, {})
        self.assertEqual({n: c for n, c in codes_of.items() if len(c) > 1}, {})
        for new, kinds in kinds_of.items():
            expected = ["merge"] * len(kinds) if len(kinds) > 1 else kinds
            self.assertEqual(kinds, expected, f"{new}: only `merge` rows share a new code")
            if len(kinds) == 1:
                self.assertNotEqual(kinds[0], "merge", f"{new}: a `merge` row needs another row with its code")


if __name__ == "__main__":
    unittest.main()
