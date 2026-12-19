#!/usr/bin/env python3
"""Fuzzer for the comptime SQL parser and checker (std.db.sql, std.db.orm statement macros; docs/tooling.md).

The parser reads macro `Tokens`, so it only exists at compile time: inputs go through the SQL conformance runner
(tools/sqlconf: a program per batch, each statement a typed macro call, SQLite's own answer from Python's sqlite3).

    ./x run -- uv run python -u tools/fuzz/sql.py --seed 1 --count 100 [--batch 25] [--kind valid|invalid|seeds|all]
    uv run python tools/fuzz/sql.py --seed 1 --count 5 --print            # the inputs of a campaign, no build

Input N of seed S is always the same text.  Properties checked per statement:
  agree     charmi accepts iff SQLite prepares it.  A false accept (checker accepts, SQLite refuses) is a bug; a
            false reject (checker refuses valid SQL) is counted as a gap and listed with --gaps.
  nocrash   no internal error (I0001/I0002), panic, interpreter OOB or step-limit message in any diagnostic.
  nohang    a batch compiles within --timeout; a timed-out batch is bisected to the statement.
  rows      a query's rows equal SQLite's (the conformance comparison).
Findings are minimized (statement-level bisection of the batch, then token deletion) into build/fuzz/sql/<n>.test,
a conformance-format record ready to copy under tests/run or tests/sql."""

from __future__ import annotations

import argparse
import os
import random
import re
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "tools"))
sys.path.insert(0, ROOT)

from sqlconf import build, runner  # noqa: E402
from sqlconf.cases import parse_test  # noqa: E402
from sqlconf.status import FAIL, PASS, REJECTED, UNSUPPORTED  # noqa: E402

CORPUS = os.path.join(ROOT, "tests", "sql")
SCHEMA_FILE = os.path.join(CORPUS, "sqlite", "torture_parser.test")
OUT = os.path.join(ROOT, "build", "fuzz", "sql")
CRASH = re.compile(r"internal|I000[12]|panic|out of bounds|step limit|stack overflow|SIGSEGV|assert", re.I)

LEXICON = ("SELECT FROM WHERE GROUP BY HAVING ORDER LIMIT OFFSET UNION ALL INTERSECT EXCEPT DISTINCT AS ON USING JOIN LEFT "
           "RIGHT FULL INNER CROSS NATURAL OUTER INSERT INTO VALUES UPDATE SET DELETE REPLACE RETURNING WITH RECURSIVE "
           "CASE WHEN THEN ELSE END CAST AND OR NOT IN IS NULL LIKE GLOB BETWEEN EXISTS COLLATE ESCAPE OVER PARTITION "
           "ROWS RANGE GROUPS PRECEDING FOLLOWING CURRENT ROW UNBOUNDED FILTER WINDOW NULLS FIRST LAST ASC DESC DO "
           "NOTHING CONFLICT MATERIALIZED TRUE FALSE ISNULL NOTNULL").split()
PUNCT = ["(", ")", ",", ";", ".", "*", "+", "-", "/", "%", "||", "=", "==", "<>", "!=", "<", "<=", ">", ">=", "<<", ">>",
         "&", "|", "~", "?", "?1", ":a", "$b"]
ATOMS = ["id", "name", "price", "qty", "1", "0", "-1", "2.5", "1e10", "9223372036854775807", "9223372036854775808",
         "0x7fffffff", "'x'", "''", "'it''s'", "X'ff'", "x''", "NULL", "t.id", "products.name", "\"name\"", "[name]"]
HUGE = ["9" * 400, "1e999", "0x" + "f" * 40, "." + "9" * 100, "a" * 600, '"' + "q" * 600 + '"']


class Rng:
    """Seeded choices; every input is a function of (seed, index)."""

    def __init__(self, seed: int, index: int, kind: str):
        self.r = random.Random(f"{seed}/{index}/{kind}")

    def pick(self, xs):
        return xs[self.r.randrange(len(xs))]

    def chance(self, p: float) -> bool:
        return self.r.random() < p

    def below(self, n: int) -> int:
        return self.r.randrange(n)


# ---- valid SQL: a grammar over the schema of torture_parser.test ----

class Gen:
    TABLES = {"categories": ["id", "name", "parent_id"], "products": ["id", "name", "category_id", "price", "tags", "discontinued"],
              "orders": ["id", "product_id", "qty", "day", "customer"]}
    BINOPS = ["+", "-", "*", "/", "%", "||", "=", "==", "<>", "!=", "<", "<=", ">", ">=", "<<", ">>", "&", "|", "AND", "OR",
              "IS", "IS NOT", "LIKE", "GLOB", "IS DISTINCT FROM", "IS NOT DISTINCT FROM"]
    FUNCS = ["abs", "length", "lower", "upper", "coalesce", "ifnull", "nullif", "max", "min", "round", "substr", "typeof",
             "hex", "quote", "trim", "replace", "instr", "iif", "sum", "count", "avg", "total", "group_concat"]
    LITS = ["0", "1", "-7", "42", "3.14", ".5", "5.", "1e3", "1E-3", "0x1F", "9223372036854775807", "1_000", "'a'", "'it''s'",
            "''", "NULL", "TRUE", "FALSE", "X'00ff'", "x''", "CURRENT_TIMESTAMP", "CURRENT_DATE"]

    def __init__(self, rng: Rng, max_depth: int = 4):
        self.g = rng
        self.max_depth = max_depth
        self.scope: list[tuple[str, str]] = []  # (alias, table)

    def column(self) -> str:
        if not self.scope or self.g.chance(0.1):
            return self.g.pick(self.LITS)
        alias, table = self.g.pick(self.scope)
        col = self.g.pick(self.TABLES[table])
        return f"{alias}.{col}" if self.g.chance(0.5) else col

    def expr(self, d: int) -> str:
        g = self.g
        if d >= self.max_depth or g.chance(0.25):
            return self.column() if g.chance(0.6) else g.pick(self.LITS)
        k = g.below(16)
        e = lambda: self.expr(d + 1)
        if k < 5:
            return f"{e()} {g.pick(self.BINOPS)} {e()}"
        if k == 5:
            return f"({e()})"
        if k == 6:
            return f"{g.pick(['-', '+', '~', 'NOT '])}{e()}"
        if k == 7:
            args = ", ".join(e() for _ in range(g.below(3) + 1))
            return f"{g.pick(self.FUNCS)}({'DISTINCT ' if g.chance(0.1) else ''}{args})"
        if k == 8:
            whens = " ".join(f"WHEN {e()} THEN {e()}" for _ in range(g.below(3) + 1))
            return f"CASE {e() + ' ' if g.chance(0.4) else ''}{whens}{' ELSE ' + e() if g.chance(0.6) else ''} END"
        if k == 9:
            return f"CAST({e()} AS {g.pick(['INTEGER', 'TEXT', 'REAL', 'BLOB', 'NUMERIC', 'VARCHAR(10)'])})"
        if k == 10:
            return f"{e()} {g.pick(['', 'NOT '])}BETWEEN {e()} AND {e()}"
        if k == 11:
            rhs = f"({self.select(d + 1, 1)})" if g.chance(0.4) else "(" + ", ".join(e() for _ in range(g.below(3) + 1)) + ")"
            return f"{e()} {g.pick(['', 'NOT '])}IN {rhs}"
        if k == 12:
            return f"{g.pick(['', 'NOT '])}EXISTS ({self.select(d + 1, 1)})"
        if k == 13:
            return f"({self.select(d + 1, 1)})"
        if k == 14:
            return f"{e()} COLLATE {g.pick(['NOCASE', 'BINARY', 'RTRIM'])}"
        return f"{g.pick(['count', 'sum', 'max', 'row_number', 'rank', 'dense_rank', 'lag', 'first_value'])}({self.window_args()}) OVER {self.window(d)}"

    def window_args(self) -> str:
        return self.g.pick(["", "*", "1", self.column()])

    def window(self, d: int) -> str:
        g = self.g
        parts = []
        if g.chance(0.5):
            parts.append("PARTITION BY " + self.expr(d + 1))
        if g.chance(0.6):
            parts.append("ORDER BY " + self.expr(d + 1) + g.pick(["", " DESC", " ASC NULLS LAST"]))
        if g.chance(0.4):
            unit = g.pick(["ROWS", "RANGE", "GROUPS"])
            parts.append(f"{unit} BETWEEN {g.pick(['UNBOUNDED PRECEDING', '1 PRECEDING', 'CURRENT ROW'])} AND "
                         f"{g.pick(['UNBOUNDED FOLLOWING', '2 FOLLOWING', 'CURRENT ROW'])}"
                         f"{g.pick(['', ' EXCLUDE NO OTHERS', ' EXCLUDE TIES'])}")
        return "(" + " ".join(parts) + ")"

    def source(self, d: int) -> str:
        g = self.g
        table = g.pick(list(self.TABLES))
        alias = f"t{len(self.scope)}"
        if g.chance(0.15) and d < self.max_depth:
            saved = self.scope
            self.scope = []
            inner = self.select(d + 1, 0)
            self.scope = saved
            self.scope.append((alias, "categories"))
            return f"({inner}) AS {alias}"
        self.scope.append((alias, table))
        return f"{table} AS {alias}" if g.chance(0.6) else f"{table} {alias}"

    def from_clause(self, d: int) -> str:
        g = self.g
        out = self.source(d)
        for _ in range(g.below(3)):
            kind = g.pick(["JOIN", "INNER JOIN", "LEFT JOIN", "LEFT OUTER JOIN", "RIGHT JOIN", "FULL JOIN", "CROSS JOIN",
                           "NATURAL JOIN", "NATURAL LEFT JOIN"])
            src = self.source(d)
            if kind.startswith(("CROSS", "NATURAL")):
                out += f" {kind} {src}"
            elif g.chance(0.2):
                out += f" {kind} {src} USING (id)"
            else:
                out += f" {kind} {src} ON {self.expr(d + 1)}"
        return out

    def select_core(self, d: int, columns: int) -> str:
        g = self.g
        saved = self.scope
        self.scope = list(saved) if g.chance(0.3) else []
        has_from = g.chance(0.85)
        frm = self.from_clause(d) if has_from else ""
        n = columns or g.below(3) + 1
        if not has_from or g.chance(0.1) and not columns:
            cols = ", ".join(self.expr(d + 1) for _ in range(n))
        else:
            cols = ", ".join((f"{self.expr(d + 1)} AS c{i}" if g.chance(0.5) else self.expr(d + 1)) for i in range(n))
        q = f"SELECT {g.pick(['', 'DISTINCT ', 'ALL '])}{cols}"
        if has_from:
            q += f" FROM {frm}"
        if g.chance(0.5):
            q += f" WHERE {self.expr(d + 1)}"
        if g.chance(0.2):
            q += f" GROUP BY {self.expr(d + 1)}" + (f" HAVING {self.expr(d + 1)}" if g.chance(0.5) else "")
        if g.chance(0.1):
            q += f" WINDOW w AS {self.window(d)}"
        self.scope = saved
        return q

    def select(self, d: int, columns: int = 0) -> str:
        g = self.g
        q = self.select_core(d, columns)
        if g.chance(0.15) and d < self.max_depth:
            q += f" {g.pick(['UNION', 'UNION ALL', 'INTERSECT', 'EXCEPT'])} {self.select_core(d + 1, columns or 0)}"
        if g.chance(0.3):
            q += f" ORDER BY {g.pick(['1', self.expr(d + 1)])}{g.pick(['', ' DESC', ' ASC', ' COLLATE NOCASE'])}"
        if g.chance(0.3):
            q += f" LIMIT {g.pick(['1', '10', self.expr(d + 1)])}" + (f" OFFSET {g.pick(['0', '2'])}" if g.chance(0.4) else "")
        return q

    def cte(self, d: int) -> str:
        g = self.g
        names = []
        parts = []
        for i in range(g.below(2) + 1):
            name = f"cte{i}"
            cols = "(a, b)" if g.chance(0.4) else ""
            body = self.select(d + 1, 2 if cols else 0)
            parts.append(f"{name}{cols} AS {g.pick(['', 'MATERIALIZED ', 'NOT MATERIALIZED '])}({body})")
            names.append(name)
        return f"WITH {g.pick(['', 'RECURSIVE '])}" + ", ".join(parts)

    def returning(self) -> str:
        return self.g.pick(["", " RETURNING *", " RETURNING id", " RETURNING id AS x, name"])

    def statement(self) -> str:
        g = self.g
        k = g.below(10)
        if k < 4:
            return self.select(0)
        if k == 4:
            q = self.cte(0) + " " + self.select(0)
            return q
        self.scope = []
        if k in (5, 6):
            t = g.pick(["categories", "products"])
            cols = self.TABLES[t][1:3]
            self.scope = [(t, t)]
            verb = g.pick(["INSERT", "INSERT OR IGNORE", "INSERT OR REPLACE", "REPLACE"])
            if g.chance(0.7):
                src = "VALUES " + ", ".join("(" + ", ".join(self.g.pick(self.LITS) for _ in cols) + ")" for _ in range(g.below(2) + 1))
            else:
                src = self.select(1, len(cols))
            q = f"{verb} INTO {t}({', '.join(cols)}) {src}"
            if g.chance(0.4):
                q += (f" ON CONFLICT (id) DO UPDATE SET {cols[0]} = excluded.{cols[0]}"
                      + (f" WHERE {self.expr(2)}" if g.chance(0.3) else "") if g.chance(0.6) else " ON CONFLICT DO NOTHING")
            return q + self.returning()
        t = g.pick(["categories", "products", "orders"])
        self.scope = [(t, t)]
        if k in (7, 8):
            cols = self.TABLES[t][1:]
            sets = ", ".join(f"{c} = {self.expr(2)}" for c in cols[: g.below(len(cols)) + 1])
            return f"UPDATE {t} SET {sets}" + (f" WHERE {self.expr(2)}" if g.chance(0.7) else "") + self.returning()
        return f"DELETE FROM {t}" + (f" WHERE {self.expr(2)}" if g.chance(0.7) else "") + self.returning()


def valid_sql(rng: Rng) -> str:
    return Gen(rng, max_depth=2 + rng.below(4)).statement()


def deep_sql(rng: Rng) -> str:
    """Deep nesting: parentheses, unary chains, NOT chains, subquery chains."""
    n = 5 + rng.below(40)
    kind = rng.below(4)
    if kind == 0:
        return "SELECT " + "(" * n + "1" + ")" * n + " AS c"
    if kind == 1:
        return "SELECT " + "-" * n + "1 AS c"
    if kind == 2:
        return "SELECT " + "NOT " * n + "1 AS c"
    return "SELECT 1" + " + 1" * (n * 5) + " AS c"


# ---- invalid SQL: token soup and mutations ----

def tokens(sql: str) -> list[str]:
    return re.findall(r"'(?:[^']|'')*'|\"(?:[^\"]|\"\")*\"|X'[0-9a-fA-F]*'|\w+|\s+|[<>!=|]{1,2}|.", sql, re.S)


def soup(rng: Rng) -> str:
    words = LEXICON + PUNCT + ATOMS + list(Gen.TABLES)
    return " ".join(rng.pick(words) for _ in range(rng.below(14) + 1))


def mutate(rng: Rng, sql: str) -> str:
    toks = [t for t in tokens(sql) if not t.isspace()]
    for _ in range(rng.below(3) + 1):
        if not toks:
            break
        i = rng.below(len(toks))
        op = rng.below(11)
        if op == 0:
            del toks[i]
        elif op == 1:
            toks.insert(i, toks[i])
        elif op == 2 and len(toks) > 1:
            j = rng.below(len(toks))
            toks[i], toks[j] = toks[j], toks[i]
        elif op == 3:
            toks = toks[:i]
        elif op == 4:
            toks.insert(i, rng.pick(["(", ")"]))
        elif op == 5:
            toks.insert(i, rng.pick(["'", '"', "'abc", "\"abc"]))
        elif op == 6:
            toks[i] = rng.pick(HUGE)
        elif op == 7:
            toks.insert(i, rng.pick(LEXICON))
        elif op == 8:
            toks[i] = rng.pick(PUNCT)
        elif op == 9:
            toks[i] = rng.pick(LEXICON + ATOMS)
        else:
            toks.insert(i, rng.pick(["\x00", "\xff", "é", " ", "\U0001f600", "`", "@", "\\", "#"]))
    return " ".join(toks)


def seed_statements() -> list[str]:
    out = []
    for path in sorted(os.listdir(os.path.join(CORPUS, "sqlite"))):
        with open(os.path.join(CORPUS, "sqlite", path), encoding="utf-8") as f:
            out += [c.sql for c in parse_test(f.read(), path) if not c.is_create_table and c.sql.strip()]
    return out


def make_input(seed: int, index: int, kind: str, seeds: list[str]) -> str:
    rng = Rng(seed, index, kind)
    pick = kind if kind != "all" else rng.pick(["valid", "valid", "invalid", "seeds"])
    if pick == "valid":
        return deep_sql(rng) if rng.chance(0.1) else valid_sql(rng)
    if pick == "seeds":
        return mutate(rng, rng.pick(seeds)) if rng.chance(0.8) else rng.pick(seeds)
    return soup(rng) if rng.chance(0.3) else mutate(rng, valid_sql(rng))


# ---- running ----

def one_line(sql: str) -> str:
    return " ".join(sql.replace("\r", " ").replace("\n", " ").split())


def lex_safe(sql: str) -> bool:
    """Text the Charmi lexer takes whole: balanced, printable, no stray characters (those get a batch of their own)."""
    return sql.isprintable() and sql.count("(") == sql.count(")") and sql.count("'") % 2 == 0 and sql.count('"') % 2 == 0 \
        and not re.search(r"[`@\\#\[\]{}]", sql) and "--" not in sql and "/*" not in sql


def schema_text() -> str:
    with open(SCHEMA_FILE, encoding="utf-8") as f:
        cases = [c for c in parse_test(f.read(), "schema") if c.is_create_table]
    return "".join(f"statement ok\n{c.sql}\n\n" for c in cases)


def batch_text(stmts: list[str]) -> str:
    body = ""
    for s in stmts:
        s = one_line(s)
        head = "query" if re.match(r"\s*(select|with)\b", s, re.I) else "statement ok"
        body += f"{head}\n{s}\n\n"
    return schema_text() + body


class Hang(Exception):
    pass


def run_batch(stmts: list[str], charmi: list[str], timeout: int) -> tuple[list[tuple[str, str, str]], list[str]]:
    """(findings, results) of a batch: findings are (kind, sql, message); results are one status word per statement."""
    build.TIMEOUT = timeout
    text = batch_text(stmts)
    run = runner.start(text, "fuzz")
    fuzz_cases = run.cases[len(parse_test(schema_text(), "s")):]
    findings, stderrs = [], []
    real = build.build_and_run

    def spy(c, w, s):
        try:
            o = real(c, w, s)
        except subprocess.TimeoutExpired:
            raise Hang()
        stderrs.append(o.stderr)
        return o

    build.build_and_run = spy
    try:
        try:
            outcome = runner.compile_and_run(run, charmi)
            runner.judge(run, outcome)
        except runner.BuildBroken as e:
            findings.append(("build-broken", "", str(e)[:300]))
    finally:
        build.build_and_run = real
    statuses = []
    for case in fuzz_cases:
        r = run.results.get(case.id)
        st = r.status if r else "unrun"
        statuses.append(st)
        answer = run.answers[case.id]
        if r and CRASH.search(r.detail or ""):
            findings.append(("crash", case.sql, r.detail))
        elif r and st == FAIL and "SQLite refuses" in (r.detail or ""):
            findings.append(("false-accept", case.sql, r.detail))
        elif r and st == FAIL:
            findings.append(("wrong-rows", case.sql, (r.detail or "")[:300]))
        elif r and st == UNSUPPORTED and answer.ok:
            findings.append(("false-reject", case.sql, r.detail))
    for err in stderrs:
        for line in err.splitlines():
            if CRASH.search(line) and not line.startswith("error"):
                findings.append(("crash-stderr", "", line[:300]))
                break
    return findings, statuses


def bisect_hang(stmts: list[str], charmi: list[str], timeout: int) -> str:
    """The one statement that hangs a batch (or the shortest hanging group)."""
    while len(stmts) > 1:
        half = stmts[: len(stmts) // 2]
        try:
            run_batch(half, charmi, timeout)
            stmts = stmts[len(stmts) // 2:]
        except Hang:
            stmts = half
    return stmts[0]


def minimize(sql: str, kind: str, charmi: list[str], timeout: int) -> str:
    """Delete tokens while the same kind of finding stays."""
    toks = [t for t in tokens(sql) if not t.isspace()]

    def holds(ts: list[str]) -> bool:
        try:
            found, _ = run_batch([" ".join(ts)], charmi, timeout)
        except Hang:
            return kind == "hang"
        return any(f[0] == kind for f in found)

    i = 0
    while i < len(toks) and len(toks) > 1:
        trial = toks[:i] + toks[i + 1:]
        if holds(trial):
            toks = trial
        else:
            i += 1
    return " ".join(toks)


def record_finding(kind: str, sql: str, message: str, seed: int, n: int) -> None:
    os.makedirs(OUT, exist_ok=True)
    path = os.path.join(OUT, f"{seed}-{n}.test")
    with open(path, "w", encoding="utf-8") as f:
        f.write(f"# {kind}: {message}\n# seed {seed}, input {n}\n" + batch_text([sql]))
    print(f"  -> {os.path.relpath(path, ROOT)}", flush=True)


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--start", type=int, default=0)
    ap.add_argument("--count", type=int, default=100)
    ap.add_argument("--batch", type=int, default=25)
    ap.add_argument("--kind", default="all", choices=["valid", "invalid", "seeds", "all"])
    ap.add_argument("--timeout", type=int, default=300, help="seconds per batch build")
    ap.add_argument("--print", action="store_true", help="print the inputs and stop")
    ap.add_argument("--rows", action="store_true", help="report row differences (noisy: the checker's data lags SQLite's when it refused a write)")
    ap.add_argument("--gaps", action="store_true", help="list false rejects too")
    ap.add_argument("--charmi", default=os.environ.get("CHARMI", os.path.join(ROOT, "build", "dev", "charmi")))
    args = ap.parse_args(argv)
    seeds = seed_statements()
    inputs = [make_input(args.seed, i, args.kind, seeds) for i in range(args.start, args.start + args.count)]
    if args.print:
        for i, s in enumerate(inputs, args.start):
            print(f"{i}\t{one_line(s)!r}")
        return 0
    charmi = [args.charmi]
    from tests import compiler  # noqa: E402
    import cdep_build  # noqa: E402
    cdep_build.host_lib_dir("sqlite")
    index = {s: i for i, s in zip(range(args.start, args.start + args.count), inputs)}
    safe = [s for s in inputs if lex_safe(s)]
    hostile = [s for s in inputs if not lex_safe(s)]
    # Statements the Charmi lexer cannot take whole run alone (a lexing error ends the whole batch's compile).
    groups = [safe[i:i + args.batch] for i in range(0, len(safe), args.batch)] + [[s] for s in hostile[:20]]
    totals = {"inputs": len(inputs), "accept_agree": 0, "reject_agree": 0, "false_accept": 0, "false_reject": 0,
              "crash": 0, "hang": 0, "wrong_rows": 0, "hostile_skipped": max(0, len(hostile) - 20)}
    real_findings = 0
    for group in groups:
        try:
            found, statuses = run_batch(group, charmi, args.timeout)
        except Hang:
            culprit = bisect_hang(group, charmi, args.timeout)
            print(f"HANG input {index[culprit]}: {one_line(culprit)[:200]}")
            totals["hang"] += 1
            record_finding("hang", culprit, "build timed out", args.seed, index[culprit])
            real_findings += 1
            continue
        totals["accept_agree"] += statuses.count(PASS)
        totals["reject_agree"] += statuses.count(REJECTED)
        for kind, sql, message in found:
            key = {"false-accept": "false_accept", "false-reject": "false_reject", "wrong-rows": "wrong_rows"}.get(kind, "crash")
            totals[key] += 1
            if (kind == "false-reject" and not args.gaps) or (kind == "wrong-rows" and not args.rows):
                continue
            real_findings += 1
            n = index.get(sql, -1)
            print(f"{kind.upper()} input {n}: {one_line(sql)[:300]}\n    {one_line(message)[:300]}", flush=True)
            if sql and kind != "false-reject":
                small = minimize(sql, kind, charmi, args.timeout)
                print(f"    minimized: {small}", flush=True)
                record_finding(kind, small, message, args.seed, n)
    agreed = totals["accept_agree"] + totals["reject_agree"]
    judged = agreed + totals["false_accept"] + totals["false_reject"] + totals["wrong_rows"]
    print(f"seed {args.seed} inputs {args.start}..{args.start + args.count - 1} kind {args.kind}: {totals}; "
          f"agreement {agreed}/{judged}")
    return 1 if real_findings else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
