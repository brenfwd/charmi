"""Gaps: the tests of tests/unit that the compiler cannot pass yet, each tied to the row of a TODO.md that owns it.

A test method that needs what the compiler does not do yet is decorated `@gap(TODO, ROW)`: TODO is the path of the
owning directory's TODO.md (`compiler/src/cli/TODO.md`), ROW the text of a line `- gap: ROW` in that file's section
`## Gaps tests/unit skips`.  The test is skipped with the row as its reason, so a run lists what is missing and
where it is owned; the row is deleted, with its decorators, when the work lands.  test_gaps.py checks that every
decorator names a row that exists and every row is named.  `uv run python tests/unit/gaps.py` prints the count of
skipped tests per row.
"""

from __future__ import annotations

import ast
import collections
import os
import re
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
HERE = os.path.join(ROOT, "tests", "unit")
SECTION = "## Gaps tests/unit skips"
ROW_LINE = re.compile(r"^- gap: (.+)$", re.M)
# `@gap("compiler/src/cli/TODO.md", "`--target T`: cross builds")`, the two strings on one line.
DECORATOR = re.compile(r"""^\s*@gap\(\s*("(?:[^"\\]|\\.)*")\s*,\s*("(?:[^"\\]|\\.)*")\s*\)""", re.M)


def gap(todo: str, row: str):
    """Skips the test: the compiler lacks what ROW of TODO describes."""
    return unittest.skip(f"gap ({todo}): {row}")


def rows_of(todo: str) -> list[str]:
    """The `- gap: ROW` lines of the `## Gaps tests/unit skips` section of `todo`."""
    path = os.path.join(ROOT, todo)
    if not os.path.exists(path):
        return []
    text = open(path, encoding="utf-8").read()
    start = text.find(SECTION)
    if start < 0:
        return []
    end = text.find("\n## ", start + len(SECTION))
    return ROW_LINE.findall(text[start: end if end >= 0 else len(text)])


def uses() -> list[tuple[str, str, str]]:
    """Every decorator in tests/unit: (test file, TODO, ROW)."""
    found = []
    for name in sorted(os.listdir(HERE)):
        if name.endswith(".py") and name not in ("gaps.py", "test_gaps.py"):
            text = open(os.path.join(HERE, name), encoding="utf-8").read()
            for m in DECORATOR.finditer(text):
                found.append((name, ast.literal_eval(m.group(1)), ast.literal_eval(m.group(2))))
    return found


def main() -> int:
    counts = collections.Counter((todo, row) for _, todo, row in uses())
    for (todo, row), n in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0])):
        print(f"{n:4}  {todo}: {row}")
    print(f"{sum(counts.values())} skipped tests, {len(counts)} rows")
    return 0


if __name__ == "__main__":
    sys.exit(main())
