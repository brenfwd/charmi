"""Grammar constructs a case uses (by pattern on its SQL) and the coverage table built from expected statuses."""

from __future__ import annotations

import re

from .status import PASS, REJECTED, UNSUPPORTED, FAIL

CONSTRUCTS = [
    ("SELECT list and expressions", r"\bselect\b"),
    ("WHERE", r"\bwhere\b"),
    ("DISTINCT", r"\bdistinct\b"),
    ("Aggregate functions", r"\b(count|sum|avg|min|max|total|group_concat)\s*\("),
    ("GROUP BY / HAVING", r"\b(group\s+by|having)\b"),
    ("ORDER BY / LIMIT / OFFSET", r"\b(order\s+by|limit)\b"),
    ("Inner / cross JOIN", r"\b(join|cross)\b|from\s+\w+\s+\w*\s*,\s*\w+"),
    ("LEFT / RIGHT / FULL JOIN", r"\b(left|right|full)\s+(outer\s+)?join\b"),
    ("USING / NATURAL", r"\b(using|natural)\b"),
    ("Compound (UNION, INTERSECT, EXCEPT)", r"\b(union|intersect|except)\b"),
    ("WITH / recursive CTE", r"\bwith\b"),
    ("Subquery (scalar, IN, EXISTS)", r"\(\s*select\b|\bexists\b"),
    ("CASE", r"\bcase\b"),
    ("CAST", r"\bcast\s*\("),
    ("LIKE / GLOB / BETWEEN / IN", r"\b(like|glob|between|in)\b"),
    ("IS [NOT] NULL / IS DISTINCT FROM", r"\bis\b"),
    ("Window functions (OVER)", r"\bover\b|\bwindow\b"),
    ("FILTER clause", r"\bfilter\s*\("),
    ("VALUES", r"\bvalues\b"),
    ("INSERT / UPSERT / RETURNING", r"\b(insert|replace|returning|on\s+conflict)\b"),
    ("UPDATE / DELETE", r"\b(update|delete)\b"),
    ("JSON functions and operators", r"\bjson\w*\s*\(|->>?"),
    ("Scalar functions", r"\b(abs|round|coalesce|ifnull|nullif|substr|length|lower|upper|printf|date|typeof)\s*\("),
    ("String literals and `||`", r"'|\|\|"),
    ("DDL (CREATE / DROP)", r"\b(create|drop)\b"),
]
COMPILED = [(name, re.compile(rx, re.I)) for name, rx in CONSTRUCTS]
BEGIN, END = "<!-- sql-conformance:begin -->", "<!-- sql-conformance:end -->"


def constructs_of(sql: str) -> list[str]:
    bare = re.sub(r"'(?:[^']|'')*'", "'", sql)
    return [name for name, rx in COMPILED if rx.search(sql if name.startswith("String") else bare)]


def table(cases: dict[str, str], statuses: dict[str, str]) -> str:
    """Markdown rows per construct: how many corpus cases use it and how each stands."""
    counts: dict[str, dict[str, int]] = {name: {} for name, _ in CONSTRUCTS}
    for cid, sql in cases.items():
        for name in constructs_of(sql):
            status = statuses.get(cid, UNSUPPORTED)
            counts[name][status] = counts[name].get(status, 0) + 1
    lines = ["| Construct | Cases | Pass | Rejected as invalid | Not yet supported | Fail |", "|---|---:|---:|---:|---:|---:|"]
    for name, by in counts.items():
        total = sum(by.values())
        if total:
            lines.append(f"| {name} | {total} | {by.get(PASS, 0)} | {by.get(REJECTED, 0)} | {by.get(UNSUPPORTED, 0)} | {by.get(FAIL, 0)} |")
    return "\n".join(lines)


def splice(doc: str, body: str) -> str:
    """`doc` with the text between the markers replaced by `body`."""
    head, _, rest = doc.partition(BEGIN)
    _, _, tail = rest.partition(END)
    return f"{head}{BEGIN}\n{body}\n{END}{tail}"
