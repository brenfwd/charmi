"""Python's sqlite3 as the reference: run a file's records in order and keep each query's rows."""

from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass, field

from .cases import TYPE_OF_LETTER, Case


@dataclass
class Answer:
    ok: bool  # SQLite accepted the statement
    columns: list[str]
    rows: list[list]
    error: str = ""
    view_columns: list[tuple[str, str]] = field(default_factory=list)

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
        view_columns: list[tuple[str, str]] = []
        if case.is_create_view:
            m = re.match(r"\s*create\s+(?:temp\s+|temporary\s+)?view\s+(?:if\s+not\s+exists\s+)?(\w+)\b", case.sql, re.I)
            if m:
                info = conn.execute(f'PRAGMA table_info("{m.group(1)}")').fetchall()
                view_columns = [(r[1], r[2] or "") for r in info]
        return Answer(True, columns, rows, view_columns=view_columns)
    except sqlite3.Error as e:
        return Answer(False, [], [], str(e))


def run_file(cases: list[Case]) -> dict[str, Answer]:
    conn = sqlite3.connect(":memory:")
    return {c.id: run_case(conn, c) for c in cases}
