"""Lookup tables: a name is derived from its enum, and a key table is a `static_map`.

Two findings, both a table written by hand that the language can write:

1. A tuple array or slice of (enum variant, string literal) pairs, in either order: the text of a variant is
   derived from the enum with `std.meta.variant` (`text_of`, `from_text`; `@variant.rename("word")` on a
   variant whose spelling an outside format fixes), so the table cannot drift from the enum.  Precedent: Zig's
   `@tagName` with `std.meta.stringToEnum`, serde's `rename_all`.
2. A fixed array of (key, value) pairs searched by a linear loop (a `for` over it that compares and returns a
   value; a yes-or-no test is not a lookup): use `static_map` (`std.collections.map`), which is
   built at compile time, binary-searched when large, and refuses a repeated key.

Both run over every `.charmi` file under charmc2/src and report `path:line: message`.  The tree has no finding;
there is no list of exceptions.  Run: `python3 charmc2/tests/tables.py` (or `./x next lint`).
"""

from __future__ import annotations

import os
import re
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(os.path.dirname(HERE), "src")

VARIANT = r"(?:[A-Z]\w*)?\.[A-Z]\w*"
STRING = r'"(?:[^"\\\n]|\\.)*"'
# `(.Variant, "word"` or `("word", .Variant)`: a row of a name table (more columns may follow).
# The `(` starts a tuple, not a call (`f(.V, "x")`): no name, `)`, `]` or `?` before it.
ROW = re.compile(rf"(?<![\w)\]?!>])\(\s*(?:{VARIANT}\s*,\s*{STRING}|{STRING}\s*,\s*{VARIANT})\s*[,)]")
# The name of a fixed array of tuples: `const T: [_](K, V) = [`, `let t: [3]([]u8, u8) = &[`.
PAIR_TABLE = re.compile(r"\b(?:const|let)\s+(\w+)\s*:\s*\[[^\]\n]*\]\([^=\n]*=\s*&?\[")
# A `return` of something but `true` or `false`: a lookup gives a value; a yes-or-no test of a range or of a
# composite key is not a map.
VALUE_RETURN = re.compile(r"\breturn\s+(?!true\b|false\b)")
LOOP = re.compile(r"\bfor\b[^\n{]*\bin\s+&?(\w+)\b")
LINE_COMMENT = re.compile(r"//[^\n]*")
GAP = 3  # lines between two rows that still make one table
BODY = 4  # lines after a `for` that count as its body


def without_comments(text: str) -> list[str]:
    """The lines of `text`, comments emptied (a `//` inside a string literal is kept)."""
    out = []
    for line in text.split("\n"):
        out.append(re.sub(rf"({STRING})|//[^\n]*", lambda m: m.group(1) or "", line))
    return out


def derivable_tables(lines: list[str]) -> list[int]:
    """Lines (1-based) where two or more name rows lie within `GAP` lines of each other: the first row of each."""
    rows = [i for i, line in enumerate(lines) if ROW.search(line)]
    found = []
    for a, b in zip(rows, rows[1:]):
        if b - a <= GAP and (not found or a > found[-1][1]):
            found.append((a + 1, b))
    return [first for first, _ in found]


def searched_tables(lines: list[str]) -> list[int]:
    """Lines (1-based) of a `for` over a fixed table of pairs that compares and returns."""
    tables = {m.group(1) for line in lines for m in PAIR_TABLE.finditer(line)}
    found = []
    for i, line in enumerate(lines):
        loop = LOOP.search(line)
        if not loop or loop.group(1) not in tables:
            continue
        body = " ".join(lines[i : i + BODY])
        if "==" in body and VALUE_RETURN.search(body):
            found.append(i + 1)
    return found


def findings(root: str) -> list[str]:
    out = []
    for directory, _, names in os.walk(root):
        for name in sorted(names):
            if not name.endswith(".charmi"):
                continue
            path = os.path.join(directory, name)
            with open(path, encoding="utf-8") as f:
                lines = without_comments(f.read())
            rel = os.path.relpath(path, root).replace(os.sep, "/")
            out += [f"{rel}:{n}: names of enum variants written by hand: derive them with `std.meta.variant`"
                    for n in derivable_tables(lines)]
            out += [f"{rel}:{n}: a table of pairs searched by a linear loop: use `static_map`"
                    for n in searched_tables(lines)]
    return sorted(out)


class Detectors(unittest.TestCase):
    def test_a_name_table_of_variants_is_found_in_both_orders(self) -> None:
        text = 'const T: [_](Op, []u8) = [\n    (Op.Add, "add"),\n    (.Sub, "sub"),\n]\n'
        self.assertEqual(derivable_tables(text.split("\n")), [2])
        text = 'const W: [_]([]u8, Op) = [\n    ("a", .Add),\n    ("b", .Sub),\n]\n'
        self.assertEqual(derivable_tables(text.split("\n")), [2])

    def test_one_row_and_unrelated_pairs_are_not_a_table(self) -> None:
        self.assertEqual(derivable_tables(['let one = (.Add, "add")', "", "", "", "", '(.Sub, "sub")']), [])
        self.assertEqual(derivable_tables(['    ("a", 1),', '    ("b", 2),']), [])

    def test_two_tables_are_two_findings(self) -> None:
        rows = ['(.A, "a"),', '(.B, "b"),', "", "", "", "", '(.C, "c"),', '(.D, "d"),']
        self.assertEqual(derivable_tables(rows), [1, 7])

    def test_a_linear_search_of_a_pair_table_is_found(self) -> None:
        text = 'const T: [_]([]u8, u32) = [("a", 1), ("b", 2)]\nfn f(k: []u8) ?u32 {\n    for row in &T { if row.0 == k { return Some(row.1) } }\n    None\n}'
        self.assertEqual(searched_tables(text.split("\n")), [3])
        text = "let t: [2](u8, u8) = &[(1, 2), (3, 4)]\nfor (a, b) in t { if a == k { return b } }"
        self.assertEqual(searched_tables(text.split("\n")), [2])

    def test_a_yes_or_no_test_is_not_a_lookup(self) -> None:
        text = "let r: [2](u8, u8) = [(1, 2), (3, 4)]\nfor (a, b) in r { if x == a and y <= b { return true } }"
        self.assertEqual(searched_tables(text.split("\n")), [])

    def test_a_loop_that_only_runs_each_case_is_not_a_search(self) -> None:
        text = 'let cases: [_]([]u8, u32) = [("a", 1), ("b", 2)]\nfor (text, n) in cases {\n    expect parse(text) == n\n}'
        self.assertEqual(searched_tables(text.split("\n")), [])

    def test_comments_are_not_code(self) -> None:
        self.assertEqual(without_comments('x // (.A, "a")\ny = "//"'), ["x ", 'y = "//"'])


class RealTree(unittest.TestCase):
    def test_no_table_to_derive_or_to_turn_into_a_static_map(self) -> None:
        self.assertEqual(findings(SRC), [])


if __name__ == "__main__":
    unittest.main()
