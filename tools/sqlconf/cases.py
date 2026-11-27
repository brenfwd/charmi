"""The corpus format: sqllogictest records (`statement ok|error`, `query <types> <sort> <label>`), one record per
blank-line-separated block.  Expected rows after `----` are ignored: Python's sqlite3 is the oracle."""

from __future__ import annotations

import re
from dataclasses import dataclass

TYPE_OF_LETTER = {"I": "i64", "R": "f64", "T": "String"}
SORT_MODES = ("nosort", "rowsort", "valuesort")


@dataclass
class Case:
    id: str  # "<file>:<line>" of the record's header
    kind: str  # "statement" | "query"
    sql: str
    expect_error: bool = False  # `statement error`
    types: str = ""  # one letter per column (I, R, T), or empty: taken from the oracle's rows
    sort: str = "nosort"

    @property
    def is_dml(self) -> bool:
        return bool(re.match(r"\s*(insert|update|delete|replace)\b", self.sql, re.I)) and not self.returns_rows

    @property
    def returns_rows(self) -> bool:
        return self.kind == "query" or bool(re.search(r"\breturning\b", self.sql, re.I))

    @property
    def is_create_table(self) -> bool:
        return bool(re.match(r"\s*create\s+table\b", self.sql, re.I))

    @property
    def is_create_view(self) -> bool:
        return bool(re.match(r"\s*create\s+(?:temp\s+|temporary\s+)?view\b", self.sql, re.I))


class CorpusError(ValueError):
    pass


def parse_test(text: str, file: str) -> list[Case]:
    """The records of one `.test` file, in order."""
    cases: list[Case] = []
    block: list[tuple[int, str]] = []
    for number, line in enumerate(text.split("\n") + [""], 1):
        if line.strip():
            block.append((number, line))
        elif block:
            case = parse_block(block, file)
            if case:
                cases.append(case)
            block = []
    return cases


def parse_block(block: list[tuple[int, str]], file: str) -> Case | None:
    lines = [(n, l) for n, l in block if not l.startswith("#")]
    if not lines:
        return None
    number, header = lines[0]
    body = []
    for _, line in lines[1:]:
        if line.strip() == "----":
            break
        body.append(line)
    sql = "\n".join(body).strip()
    words = header.split()
    case_id = f"{file}:{number}"
    if words[0] == "statement" and len(words) == 2 and words[1] in ("ok", "error"):
        return Case(case_id, "statement", sql, expect_error=words[1] == "error")
    if words[0] == "query":
        types = words[1] if len(words) > 1 and re.fullmatch(r"[ITR]+", words[1]) else ""
        sort = next((w for w in words[1:] if w in SORT_MODES), "nosort")
        return Case(case_id, "query", sql, types=types, sort=sort)
    raise CorpusError(f"{case_id}: unknown record header {header!r}")
