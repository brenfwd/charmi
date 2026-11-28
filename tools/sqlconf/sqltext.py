"""SQL text helpers: tokens that matter to the splitter, SQL text to the Charmi tokens the statement macros read,
and the aliases a result column needs (std.db.orm wants a name for every one)."""

from __future__ import annotations

import re

CLAUSE_WORDS = {"from", "where", "group", "having", "window", "order", "limit", "union", "intersect", "except"}
PLAIN_COLUMN = re.compile(r"[A-Za-z_]\w*(\.[A-Za-z_]\w*)?")
ALIASED = re.compile(r"\bas\s+\w+\s*$", re.I)


def pieces(sql: str):
    """Yield (kind, text) over SQL: kind is 'string' ('..'), 'word', 'punct' or 'space'."""
    for m in re.finditer(r"'(?:[^']|'')*'|\"(?:[^\"]|\"\")*\"|\w+|\s+|.", sql, re.S):
        t = m.group()
        kind = "string" if t[0] in "'\"" else "word" if (t[0].isalnum() or t[0] == "_") else "space" if t.isspace() else "punct"
        yield kind, t


def strip_comments(sql: str) -> str:
    """`sql` without comments (a `--` inside a string stays)."""
    keep = lambda m: m.group() if m.group()[0] in "'\"" else " "
    return re.sub(r"'(?:[^']|'')*'|\"(?:[^\"]|\"\")*\"|--[^\n]*|/\*.*?\*/", keep, sql, flags=re.S)


def select_items(sql: str) -> tuple[int, int, list[str]] | None:
    """The statement's own SELECT list (the first SELECT outside parentheses, so after a WITH's CTEs): (start, end,
    items), the span of the text between SELECT [DISTINCT] and its end."""
    depth, start, items, current = 0, None, [], []
    pos = 0
    for kind, text in pieces(sql):
        low = text.lower()
        if start is None:
            if kind == "word" and low == "select" and depth == 0:
                start = pos + len(text)
            depth += (text == "(") - (text == ")")
        else:
            if depth == 0 and kind == "punct" and text == ",":
                items.append("".join(current)); current = []
            elif depth == 0 and ((kind == "word" and low in CLAUSE_WORDS) or text == ")" or text == ";"):
                items.append("".join(current))
                return start, pos, items
            else:
                if text == "(":
                    depth += 1
                elif text == ")":
                    depth -= 1
                current.append(text)
        pos += len(text)
    if start is None:
        return None
    items.append("".join(current))
    return start, pos, items


def add_aliases(sql: str) -> str:
    """Name every computed column of the statement's SELECT (`.. AS c1`); plain columns, aliased items and `*` stay."""
    found = select_items(sql)
    if not found:
        return sql
    start, end, items = found
    head = ""
    first = items[0]
    m = re.match(r"\s*(distinct|all)\b", first, re.I)
    if m:
        head, items[0] = first[:m.end()], first[m.end():]
    named = []
    for i, item in enumerate(items, 1):
        bare = item.strip()
        keep = PLAIN_COLUMN.fullmatch(bare) or ALIASED.search(bare) or bare.endswith("*")
        body = item.rstrip()
        named.append(item if keep else f"{body} AS c{i}{item[len(body):]}")
    return sql[:start] + head + ",".join(named) + sql[end:]


def result_names(sql: str, columns: list[str]) -> list[str]:
    """The names std.db.orm gives `columns` (SQLite's names of the statement's result columns): a plain `t.c` whose
    name an earlier column has is `t_c` (`x.a, y.a` of a self-join are `a` and `y_a`)."""
    found = select_items(sql)
    if not found or len(found[2]) != len(columns):
        return columns
    out: list[str] = []
    for item, name in zip(found[2], columns):
        bare = item.strip()
        qualified = PLAIN_COLUMN.fullmatch(bare) and "." in bare
        out.append(bare.replace(".", "_") if qualified and name in out else name)
    return out


def charmi_literal(text: str) -> str:
    """A SQL string's content as a Charmi string literal (a doubled quote stands for a quote, `\\` is an escape)."""
    return '"' + text.replace("\\", "\\\\").replace('"', '""') + '"'


def to_charmi_tokens(sql: str) -> str:
    """SQL text as the Charmi tokens of a statement macro: `'text'` becomes `"text"`, comments go."""
    out = []
    for kind, text in pieces(strip_comments(sql).rstrip().rstrip(";").rstrip()):
        if kind == "string" and text[0] == "'":
            out.append(charmi_literal(text[1:-1].replace("''", "'")))
        elif kind == "string" and re.fullmatch(r'"[A-Za-z_]\w*"', text):
            out.append(text[1:-1])
        else:
            out.append(text)
    return "".join(out)
