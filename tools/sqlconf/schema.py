"""Charmi schema structs from a file's `CREATE TABLE` statements (std.db.orm declares tables as structs)."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from .sqltext import pieces, strip_comments, to_charmi_tokens

SQL_TO_CHARMI = {"int": "i64", "integer": "i64", "bigint": "i64", "text": "[]u8", "varchar": "[]u8", "char": "[]u8",
               "clob": "[]u8", "real": "f64", "float": "f64", "double": "f64", "numeric": "f64"}
TABLE_CONSTRAINT = ("primary", "unique", "foreign", "check", "constraint")


@dataclass
class Column:
    name: str
    type: str
    nullable: bool = True
    primary_key: bool = False
    unique: bool = False
    references: str = ""
    default: str = ""

    def field(self) -> str:
        notes = ""
        if self.primary_key:
            notes += "@orm.primary_key "
        if self.unique:
            notes += "@orm.unique "
        if self.references:
            notes += f'@orm.references(table = "{self.references}") '
        if self.default:
            notes += f'@orm.default("{self.default}") '
        ty = f"?{self.type}" if self.nullable else self.type
        return f"{notes}pub {self.name}: {ty}"


@dataclass
class Table:
    name: str
    columns: list[Column] = field(default_factory=list)

    @property
    def struct(self) -> str:
        return "Row_" + self.name

    def declaration(self) -> str:
        body = "".join(f"    {c.field()},\n" for c in self.columns)
        return f"pub const {self.struct} = struct {{\n{body}}}\n"


def split_top(text: str) -> list[str]:
    """`text` split at its top-level commas."""
    parts, depth, current = [], 0, []
    for _, t in pieces(text):
        if t == "," and depth == 0:
            parts.append("".join(current)); current = []
            continue
        depth += (t == "(") - (t == ")")
        current.append(t)
    parts.append("".join(current))
    return [p.strip() for p in parts if p.strip()]


def parse_column(definition: str) -> Column | None:
    words = definition.split()
    if not words or words[0].lower() in TABLE_CONSTRAINT:
        return None
    ctype = SQL_TO_CHARMI.get(re.sub(r"\(.*", "", words[1]).lower(), "[]u8") if len(words) > 1 else "[]u8"
    low = definition.lower()
    col = Column(words[0].strip('"`'), ctype)
    col.primary_key = "primary key" in low
    col.nullable = "not null" not in low and not col.primary_key
    col.unique = bool(re.search(r"\bunique\b", low))
    ref = re.search(r"\breferences\s+(\w+)", definition, re.I)
    col.references = ref.group(1) if ref else ""
    default = re.search(r"\bdefault\s+('(?:[^']|'')*'|[\w.+-]+)", definition, re.I)
    col.default = default.group(1).replace('"', '\\"') if default else ""
    return col


def parse_create_table(sql: str) -> Table | None:
    m = re.match(r"\s*create\s+table\s+(?:if\s+not\s+exists\s+)?(\w+)\s*\((.*)\)\s*;?\s*$", strip_comments(sql), re.I | re.S)
    if not m:
        return None
    table = Table(m.group(1))
    table.columns = [c for c in map(parse_column, split_top(m.group(2))) if c]
    return table


@dataclass
class View:
    name: str
    columns: list[Column] = field(default_factory=list)
    select_sql: str = ""

    @property
    def row_struct(self) -> str:
        return "Row_" + self.name

    @property
    def view_type(self) -> str:
        return "View_" + self.name

    def declaration(self) -> str:
        body = "".join(f"    {c.field()},\n" for c in self.columns)
        sql = to_charmi_tokens(self.select_sql)
        return (f"pub const {self.row_struct} = struct {{\n{body}}}\n"
                f"pub const {self.view_type} = orm.view({self.row_struct}, {{\n{sql}\n}})\n")


def parse_create_view(sql: str, cols: list[tuple[str, str]]) -> View | None:
    m = re.match(
        r"\s*create\s+(?:temp\s+|temporary\s+)?view\s+(?:if\s+not\s+exists\s+)?(\w+)\s+as\s+(.*?)\s*;?\s*$",
        strip_comments(sql), re.I | re.S)
    if not m or not cols:
        return None
    columns = [
        Column(name, SQL_TO_CHARMI.get(re.sub(r"\(.*", "", ctype).lower(), "[]u8"), nullable=True)
        for name, ctype in cols
    ]
    return View(m.group(1), columns, m.group(2))


def schema_source(tables: list[Table], views: list[View] = ()) -> str:
    """The Charmi declarations: a struct per table, `orm.view` per view, `Schema`, and `Db`."""
    fields = ("".join(f"    pub {t.name}: {t.struct},\n" for t in tables)
              + "".join(f"    pub {v.name}: {v.view_type},\n" for v in views))
    return ("".join(t.declaration() for t in tables)
            + "".join(v.declaration() for v in views)
            + f"pub const Schema = struct {{\n{fields}}}\n"
            + "pub const Db = orm.Database(Schema, sqlite.Driver)\n")
