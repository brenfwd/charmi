"""Row comparison: the checker's JSON rows against the oracle's, tolerant of int/float spelling and sort modes."""

from __future__ import annotations

import json
import math


def same_value(a, b) -> bool:
    if isinstance(a, (int, float)) and isinstance(b, (int, float)) and not isinstance(a, bool):
        return math.isclose(a, b, rel_tol=1e-9, abs_tol=1e-9)
    return a == b


def sort_key(row: list) -> str:
    return json.dumps([round(v, 6) if isinstance(v, float) else v for v in row], sort_keys=True, default=str)


def tuples(columns: list[str], rows: list[dict]) -> list[list]:
    return [[row.get(c) for c in columns] for row in rows]


def rows_match(columns: list[str], want: list[list], got_json: str, sort: str) -> str:
    """"" when equal, else a one-line difference."""
    try:
        got = tuples(columns, json.loads(got_json))
    except (ValueError, AttributeError) as e:
        return f"unreadable rows: {e}"
    if sort == "valuesort":
        want, got = [[v] for r in want for v in r], [[v] for r in got for v in r]
    if sort in ("rowsort", "valuesort"):
        want, got = sorted(want, key=sort_key), sorted(got, key=sort_key)
    if len(want) != len(got):
        return f"{len(got)} rows, SQLite {len(want)}"
    for i, (w, g) in enumerate(zip(want, got)):
        if len(w) != len(g) or not all(same_value(x, y) for x, y in zip(w, g)):
            return f"row {i}: {json.dumps(g)[:80]}, SQLite {json.dumps(w, default=str)[:80]}"
    return ""
