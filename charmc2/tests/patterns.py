"""Defect patterns that reviews found in the new compiler's sources, each a rule with no exceptions.

- vacuous-test: a `return Ok()` inside a `test` block ends the test as passed before it checked anything.  A
  test that cannot run returns `testing.skip(why)`; a value it needs and does not get is a failure,
  `Err(testing.fail(why))`.
- typed-variant-names: a `match` whose every arm maps a variant to a string of its own name
  (`.Abs64 => "Abs64"`).  The names are the enum's own: read them from `E.variants` (`v.name`), so that a
  renamed or added variant cannot leave the table behind.

Each rule is precise enough that every hit is a real fix: there is no baseline and no allowlist.
`charmc2/src/lint/TODO.md` has the matching `charmi lint` rules.

Run: `python3 charmc2/tests/patterns.py` (or `./x next lint`).
"""

from __future__ import annotations

import os
import re
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SOURCES = os.path.join(os.path.dirname(HERE), "src")

TEST_START = re.compile(r'^test\s+"')
VACUOUS = re.compile(r"\breturn\s+Ok\(\)")
MATCH_START = re.compile(r"\bmatch\b.*\{\s*$")
NAME_ARM = re.compile(r'^\s*\.(\w+)\s*=>\s*"(\w+)",?\s*$')
ARM = re.compile(r"^\s*[.\w|( ]+=>")


def vacuous_tests(lines: list[str]) -> list[int]:
    """The line numbers of each `return Ok()` inside a top-level `test` block."""
    found: list[int] = []
    inside = False
    for number, line in enumerate(lines, 1):
        if TEST_START.match(line):
            inside = True
        elif inside and line == "}":
            inside = False
        elif inside and VACUOUS.search(line):
            found.append(number)
    return found


def typed_variant_names(lines: list[str]) -> list[int]:
    """The line number of each `match` of two or more arms, every one `.Name => "Name"`."""
    found: list[int] = []
    for start, line in enumerate(lines):
        if not MATCH_START.search(line):
            continue
        indent = len(line) - len(line.lstrip())
        arms = 0
        own_names = True
        for body in lines[start + 1 :]:
            if body.strip() == "}" and len(body) - len(body.lstrip()) == indent:
                break
            if not ARM.match(body):
                continue
            arms += 1
            named = NAME_ARM.match(body)
            if named is None or named.group(1) != named.group(2):
                own_names = False
                break
        if own_names and arms >= 2:
            found.append(start + 1)
    return found


RULES = {"vacuous-test": vacuous_tests, "typed-variant-names": typed_variant_names}


def findings(root: str) -> list[str]:
    """`FILE:LINE: RULE` for every hit below `root`, in path order."""
    out: list[str] = []
    for folder, dirs, files in os.walk(root):
        dirs.sort()
        for name in sorted(files):
            if not name.endswith(".charmi"):
                continue
            path = os.path.join(folder, name)
            with open(path, encoding="utf-8") as f:
                lines = f.read().split("\n")
            rel = os.path.relpath(path, root)
            for rule, check in RULES.items():
                out += [f"{rel}:{number}: {rule}" for number in check(lines)]
    return out


class RealTree(unittest.TestCase):
    def test_no_source_has_a_pattern(self) -> None:
        self.assertEqual(findings(SOURCES), [])


class Detection(unittest.TestCase):
    """Each rule finds its pattern and spares the forms it asks for."""

    def test_vacuous_test(self) -> None:
        text = [
            'test "a" {',
            "    let x = f() ?? return Ok()",
            "}",
            'test "b" {',
            '    let y = g() ?? return Err(testing.fail("no g"))',
            '    let z = h() ?? return testing.skip("no tool")',
            "}",
            "fn k() !void {",
            "    return Ok()",
            "}",
        ]
        self.assertEqual(vacuous_tests(text), [2])

    def test_typed_variant_names(self) -> None:
        text = [
            "    pub fn text(self: &K) []u8 {",
            "        match *self {",
            '            .Abs64 => "Abs64",',
            '            .Pc32 => "Pc32",',
            "        }",
            "    }",
            "    pub fn other(self: &K) []u8 {",
            "        match *self {",
            '            .Abs64 => "Abs64",',
            '            .Pc32 => "pc32",',
            "        }",
            "    }",
        ]
        self.assertEqual(typed_variant_names(text), [2])


if __name__ == "__main__":
    unittest.main()
