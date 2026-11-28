"""The diagnostic code registry, charmc/src/codes.charmi (w23): the file is the source of truth, and
tools/codes/mapping.tsv is the table it was renumbered from, so its shape is checked here without the compiler:
codes `L` + four digits grouped by letter, numbers rising inside a group, no duplicates, a kebab-case name and a
summary for every code, WARNING_CODES a subset, every code the corpus expects registered, and the registry
agreeing with the mapping table and with legacy_codes.charmi (the pre-w23 codes `charmi explain` still answers)."""

from __future__ import annotations

import os
import re
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
CODES = os.path.join(ROOT, "charmc", "src", "codes.charmi")
LEGACY = os.path.join(ROOT, "charmc", "src", "legacy_codes.charmi")
MAPPING = os.path.join(ROOT, "tools", "codes", "mapping.tsv")
BLOCKS = os.path.join(ROOT, "tools", "codes", "blocks.tsv")

LETTER_ORDER = "SNTLBPCMFKXI"
NEW_CODE = re.compile(r"[A-Z]\d{4}")
KEBAB = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
ROW = re.compile(r'^\s*\(\s*"([A-Z]\d{3,4})",\s*"((?:[^"\\]|\\.)+)",?\s*\),?\s*$', re.MULTILINE | re.DOTALL)


def read(path: str) -> str:
    with open(path, encoding="utf-8") as f:
        return f.read()


def read_table() -> tuple[list[tuple[str, str]], dict[str, str], list[str]]:
    """(ERROR_CODES rows of (code, summary), CODE_NAMES, WARNING_CODES) of codes.charmi."""
    errors, sep, rest = read(CODES).partition("pub const CODE_NAMES")
    assert sep, "CODE_NAMES declaration not found"
    names, sep, warnings = rest.partition("pub const WARNING_CODES")
    assert sep, "WARNING_CODES declaration not found"
    return (
        [(m.group(1), m.group(2)) for m in ROW.finditer(errors)],
        {m.group(1): m.group(2) for m in ROW.finditer(names)},
        re.findall(r'"([A-Z]\d{4})"', warnings.partition("\n]")[0]),
    )


def read_tsv(path: str) -> list[list[str]]:
    with open(path, encoding="utf-8") as f:
        return [line.rstrip("\n").split("\t") for line in f if line.strip() and not line.startswith("#")]


class CodeTableTests(unittest.TestCase):
    def test_codes_have_the_new_shape_and_no_duplicates(self) -> None:
        rows, _, _ = read_table()
        codes = [c for c, _ in rows]
        self.assertEqual(sorted({c for c in codes if codes.count(c) > 1}), [])
        for c in codes:
            self.assertTrue(NEW_CODE.fullmatch(c), c)

    def test_grouped_by_letter_with_rising_numbers(self) -> None:
        rows, _, _ = read_table()
        keys = [(LETTER_ORDER.index(c[0]), int(c[1:])) for c, _ in rows]
        self.assertEqual(keys, sorted(keys), "codes are ordered by letter (S N T L B P C M F K X I), then number")

    def test_every_code_has_a_summary_and_a_name(self) -> None:
        rows, names, _ = read_table()
        for c, summary in rows:
            self.assertTrue(summary.strip(), f"{c} has no summary")
            self.assertTrue(KEBAB.fullmatch(names.get(c, "")), f"{c} has no kebab-case name")
        self.assertEqual(sorted(names), sorted(c for c, _ in rows))

    def test_warnings_are_registered(self) -> None:
        rows, _, warnings = read_table()
        self.assertLessEqual(set(warnings), {c for c, _ in rows})

    def test_corpus_expectations_are_registered(self) -> None:
        known = {c for c, _ in read_table()[0]}
        pat = re.compile(r"^// expect-(?:error|warning): ([A-Z]\d{4}) at line", re.MULTILINE)
        unknown: dict[str, str] = {}
        for sub in ("reject", "warn", "run", "test"):
            for dirpath, _, files in os.walk(os.path.join(ROOT, "tests", sub)):
                for fn in files:
                    if not fn.endswith(".charmi"):
                        continue
                    path = os.path.join(dirpath, fn)
                    with open(path, encoding="utf-8", errors="replace") as f:
                        for code in pat.findall(f.read()):
                            if code not in known:
                                unknown[code] = os.path.relpath(path, ROOT)
        self.assertEqual(unknown, {})


class CodeMappingTests(unittest.TestCase):
    """tools/codes/mapping.tsv (docs/proposals/w23-error-codes.md): columns old, new, name, block, severity, kind,
    summary.  `move` and `merge` rows rename an existing code (several `merge` rows share their new code);
    `split` rows are codes a later lane carves out of their `old` code; `new` rows (old `-`) are codes born after the table was made."""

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
            self.assertIn(kind, ("move", "merge", "split", "new"), row)
            self.assertTrue(summary.strip(), row)

    def test_registry_is_the_mapping(self) -> None:
        rows, names, warnings = read_table()
        mapping = read_tsv(MAPPING)
        self.assertEqual(sorted(c for c, _ in rows), sorted({r[1] for r in mapping}))
        self.assertEqual(names, {r[1]: r[2] for r in mapping})
        self.assertEqual(sorted(warnings), sorted({r[1] for r in mapping if r[4] == "warning"}))

    def test_every_old_code_is_renamed_once(self) -> None:
        mapping = read_tsv(MAPPING)
        renames = [r[0] for r in mapping if r[5] != "split"]
        self.assertEqual(len(renames), len(set(renames)))
        for old in {r[0] for r in mapping}:
            self.assertIn(old, renames, f"{old} has split rows but no move or merge row")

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

    def test_legacy_table_is_the_renames(self) -> None:
        pairs = {m.group(1): m.group(2) for m in re.finditer(r'\("([A-Z]\d{3})", "([A-Z]\d{4})"\)', read(LEGACY))}
        renames = {r[0]: r[1] for r in read_tsv(MAPPING) if r[5] not in ("split", "new")}
        self.assertEqual(pairs, renames)


if __name__ == "__main__":
    unittest.main()
