"""Python's sqlite3 as the reference: run a file's records in order and keep each query's rows."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass

from .cases import TYPE_OF_LETTER, Case


@dataclass
class Answer:
    ok: bool  # SQLite accepted the statement
    columns: list[str]
    rows: list[list]
    error: str = ""

    def charmi_types(self, letters: str) -> list[str]:
        """A column's Charmi type: from the record's type letters, else from the first non-NULL value."""
        if letters:
            return [TYPE_OF_LETTER[c] for c in letters]
        out = []
        for i in range(len(self.columns)):
            value = next((r[i] for r in self.rows if r[i] is not None), 0)
            out.append("f64" if isinstance(value, float) else "i64" if isinstance(value, int) else "String")
        return out


def run_case(conn: sqlite3.Connection, case: Case) -> Answer:
    try:
        cur = conn.execute(case.sql)
        columns = [d[0] for d in cur.description or []]
        rows = [list(r) for r in cur.fetchall()]
        conn.commit()
        return Answer(True, columns, rows)
    except sqlite3.Error as e:
        return Answer(False, [], [], str(e))


def run_file(cases: list[Case]) -> dict[str, Answer]:
    conn = sqlite3.connect(":memory:")
    return {c.id: run_case(conn, c) for c in cases}
