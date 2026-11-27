"""One Charmi program per corpus file: a function per record (so a compile error maps to its record by line), run in
order by `main`, each query printing `<n>\\t<rows as JSON>`."""

from __future__ import annotations

from dataclasses import dataclass

from .cases import Case
from .oracle import Answer
from .schema import Table, View, schema_source
from .sqltext import charmi_literal, to_charmi_tokens

HEADER = """import std.db.orm
import std.db.sqlite
import std.env.Env
import std.json
import std.str.String

fn show(comptime R: type, env: &Env, name: []u8, rows: &orm.Rows(R)) !void {
    defer let text = json.to_bytes(orm.Rows(R), env.allocator(), rows)?
    env.println("{}\\t{}", name, text.as_slice())
    Ok()
}
"""

TYPED, FALLBACK, SKIPPED = "typed", "fallback", "skipped"


@dataclass
class Program:
    source: str
    ends: dict[str, int]  # case id -> the last line of its code
    starts: dict[str, int]  # case id -> the first line of its code

    def case_at(self, line: int) -> str | None:
        return next((cid for cid, s in self.starts.items() if s <= line <= self.ends[cid]), None)


def row_struct(name: str, answer: Answer, letters: str) -> str:
    types = answer.charmi_types(letters)
    fields = ", ".join(f"pub {c}: ?{t}" for c, t in zip(answer.columns, types))
    return f"const {name} = struct {{ {fields} }}\n"


def case_function(n: int, case: Case, answer: Answer, mode: str) -> str:
    """The code of record `n`: a typed statement macro, or (a statement the checker refused) `exec_sql`."""
    sig = f"fn case{n}(env: &Env, d: &mut Db) !void {{\n"
    sql = to_charmi_tokens(case.sql)
    if mode == FALLBACK:
        return sig + f"    d.exec_sql({charmi_literal(case.sql.rstrip().rstrip(';'))})?\n    Ok()\n}}\n"
    if case.returns_rows:
        shape = row_struct(f"Row{n}", answer, case.types)
        return (shape + sig + f"    defer let rows = d.query_as(Row{n}, {{\n{sql}\n    }})?\n"
                f'    show(Row{n}, env, "{n}", &rows)\n}}\n')
    return sig + f"    d.exec {{\n{sql}\n    }}?\n    Ok()\n}}\n"


def generate(cases: list[Case], answers: dict[str, Answer], tables: list[Table], modes: dict[str, str],
             views: list[View] = ()) -> Program:
    """`modes[id]` is TYPED (default), FALLBACK (run through `exec_sql`) or SKIPPED (left out)."""
    parts = [HEADER, schema_source(tables, views)]
    starts: dict[str, int] = {}
    ends: dict[str, int] = {}
    calls = []
    line = sum(p.count("\n") for p in parts) + 1
    for n, case in enumerate(cases, 1):
        mode = modes.get(case.id, TYPED)
        runs = answers[case.id].ok
        if mode == SKIPPED or mode == FALLBACK and not runs:
            continue
        text = "\n" + case_function(n, case, answers[case.id], mode)
        starts[case.id] = line + 1
        line += text.count("\n")
        ends[case.id] = line
        parts.append(text)
        if runs:  # SQLite refuses the rest: the code is only checked, never run
            calls.append(f"    case{n}(&env, &mut d)?\n")
    body = "".join(calls)
    parts.append("\npub fn main(env: Env) !void {\n    defer env.finish()\n"
                 '    var d = Db.open(env.allocator(), ":memory:")?\n    defer d.close()\n    d.create_tables()?\n'
                 + body + "    Ok()\n}\n")
    return Program("".join(parts), ends, starts)
