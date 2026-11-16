"""examples/orm: SQL written in a query is checked against the schema when the program compiles.

Each case is a small package depending on examples/orm/orm whose one query is wrong; `charmc check` must reject
it with C011 at the SQL token that is wrong (file:line:col) and the message, help included
(examples/orm/README.md, docs/decisions/unassigned/sql-comptime-example.md).
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
import unittest

from tests import compiler

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
LIBRARY = os.path.join(ROOT, "examples", "orm", "orm")
TIMEOUT = 300

PRELUDE = """import orm.sql

const User = struct {
    @sql.primary_key pub id: i64,
    pub name: []u8,
    pub age: i32,
    pub nickname: ?[]u8,
}

const Post = struct {
    @sql.primary_key pub id: i64,
    pub author: i64,
    pub title: []u8,
}

const Db = sql.Database(struct { pub users: User, pub posts: Post })

fn run(db: &mut Db) sql.DbError!void {
    let min: i32 = 3
    let name: []u8 = "x"
    let wide: u64 = 3
"""
# The query line is line 23 of src/main.charmi; `QUERY` is its text after `    let rows = db.query() { `.
QUERY_LINE = PRELUDE.count("\n") + 1
QUERY_PREFIX = "    let rows = db.query() { "

# (the query, the column of the token the error is at, the message)
BAD = [
    ("SELECT nme FROM users", "nme",
     "no column `nme` in the tables of FROM\n  help: did you mean `name`?"),
    ("SELECT name FROM user", "user",
     "no table `user` in the schema\n  help: did you mean `users`?"),
    ("SELECT name FROM users WHERE age > \"old\"", "\"old\"",
     "cannot compare `age` (an integer) with text\n  help: compare `age` (an integer) with a value of that kind,"
     " or bind a Charmi value as a `$parameter`"),
    ("SELECT name FROM users WHERE nickname = NULL", "=",
     "a comparison with NULL is never true\n  help: write `IS NULL` or `IS NOT NULL`"),
    ("SELECT id FROM users u JOIN posts p ON p.author = u.id", "id",
     "`id` is a column of both `u` and `p`\n  help: write `u.id` or name the other table"),
    ("SELECT name, COUNT(*) FROM users", "name",
     "`name` is neither grouped nor aggregated\n  help: add `GROUP BY name` or use it inside COUNT, SUM, MIN, MAX or AVG"),
    ("SELECT u.title FROM users u", "title", "table `users` has no column `title`"),
    ("SELECT name FROM users LIMIT \"ten\"", "\"ten\"",
     "LIMIT takes a number or a `$parameter`, not `\"ten\"`"),
    ("SELECT SUM(name) FROM users", "name",
     "SUM adds numbers, and `name` (text) is not one"),
    ("SELECT name FROM users WHERE", "WHERE",
     "expected a condition, found the end of the query"),
    ("SELECT name FROM users WHERE COUNT(*) > 1", "COUNT",
     "an aggregate cannot be used in WHERE\n  help: filter groups after GROUP BY with `HAVING`"),
    ("SELECT name FROM users u JOIN posts p ON COUNT(p.id) > 1", "COUNT",
     "an aggregate cannot be used in ON\n  help: filter groups after GROUP BY with `HAVING`"),
    ("SELECT name FROM users WHERE name = \"a\\nb\"", "\"a",
     "SQL text has no escapes\n  help: write the character itself, or bind the value as a `$parameter`"),
    ("SELECT * FROM users u JOIN posts p ON p.author = u.id", "*",
     "`*` names `id` twice: it is a column of both `u` and `p`\n"
     "  help: list the columns instead, renaming one: `p.id AS p_id`"),
]


def package(d: str, main: str) -> None:
    """A package in `d` depending on the ORM, whose src/main.charmi is `main`."""
    with open(os.path.join(d, "charmi.toml"), "w", encoding="utf-8") as f:
        f.write(f'[package]\nname = "orm_case"\nversion = "0.1.0"\n\n[dependencies]\norm = {{ path = "{LIBRARY}" }}\n')
    os.makedirs(os.path.join(d, "src"))
    with open(os.path.join(d, "src", "main.charmi"), "w", encoding="utf-8") as f:
        f.write(main)


def charmc(d: str, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(compiler.command() + list(args), cwd=d, capture_output=True, text=True, timeout=TIMEOUT)


def check(query: str) -> subprocess.CompletedProcess:
    with tempfile.TemporaryDirectory(prefix="charmi-orm-") as d:
        package(d, PRELUDE + QUERY_PREFIX + query + " }?\n    rows.deinit()\n    Ok()\n}\n\npub fn main() i32 { 0 }\n")
        return charmc(d, "check", "src/main.charmi")


def doc_example() -> str:
    """The usage example at the top of orm/src/sql.charmi, as a program."""
    with open(os.path.join(LIBRARY, "src", "sql.charmi"), encoding="utf-8") as f:
        header = f.read().split("\n\n")[0]
    lines = [m.group(1) for m in re.finditer(r"^//     (.*)$", header, re.M)]
    body = [line for line in lines if not line.startswith(("const ", "    ", "}"))]
    types = [line for line in lines if line not in body]
    return ("import orm.sql\n\n" + "\n".join(types) + "\n\npub fn main(env: Env) !void {\n    defer env.finish()\n"
            "    var out = env.stdout()\n    let alloc = env.allocator()\n"
            + "".join("    " + line + "\n" for line in body) + "    Ok()\n}\n")


# Run-time behaviour the compile-time checks cannot show: a self-join reads each
# side through its own alias (and only the LEFT side is nullable), LIMIT /
# OFFSET take `$n`, OFFSET without LIMIT runs, text literals keep `'` and
# non-ASCII bytes, an aggregate in HAVING makes a grouped query.
RUN_MAIN = r"""import orm.sql

const Emp = struct {
    @sql.primary_key pub id: i64,
    pub name: []u8,
    pub boss: ?i64,
}

const Db = sql.Database(struct { pub emps: Emp })

pub fn main(env: Env) !void {
    defer env.finish()
    var out = env.stdout()
    var db = Db.open(env.allocator(), ":memory:")?
    defer db.close()
    db.create_tables()?
    let _ = db.insert(&Emp { id: 1, name: "Ada", boss: None })?
    let _ = db.insert(&Emp { id: 2, name: "Bob", boss: Some(1) })?
    let _ = db.insert(&Emp { id: 3, name: "caf\u{e9}'s", boss: Some(1) })?
    let pairs = db.query() { SELECT a.name, b.name AS boss_name FROM emps a LEFT JOIN emps b ON a.boss = b.id ORDER BY a.id }?
    defer pairs.deinit()
    for r in pairs.as_slice() {
        let boss = match &r.boss_name { Some(n) => n.as_bytes(), None => "-" }
        out.println("{} <- {}", &r.name, boss)?
    }
    let n: i64 = 1
    let page = db.query() { SELECT name FROM emps ORDER BY id LIMIT $n OFFSET $n }?
    defer page.deinit()
    for r in page.as_slice() { out.println("page {}", &r.name)? }
    let rest = db.query() { SELECT id FROM emps ORDER BY id OFFSET 2 }?
    defer rest.deinit()
    for r in rest.as_slice() { out.println("rest {}", r.id)? }
    let quoted = db.query() { SELECT id FROM emps WHERE name = "café's" }?
    defer quoted.deinit()
    out.println("quoted {}", quoted.len())?
    let bosses = db.query() { SELECT boss, COUNT(*) AS n FROM emps GROUP BY boss HAVING COUNT(*) > $n }?
    defer bosses.deinit()
    for r in bosses.as_slice() { out.println("boss {} has {}", r.boss ?? 0, r.n)? }
    Ok()
}
"""

RUN_OUT = """Ada <- -
Bob <- Ada
café's <- Ada
page Bob
rest 3
quoted 1
boss 1 has 2
"""


class QueryErrorTests(unittest.TestCase):
    def test_two_primary_keys_are_an_error(self) -> None:
        with tempfile.TemporaryDirectory(prefix="charmi-orm-") as d:
            package(d, "import orm.sql\n\nconst T = struct { @sql.primary_key pub a: i64, @sql.primary_key pub b: i64 }\n"
                       "const Db = sql.Database(struct { pub ts: T })\n\n"
                       "pub fn main() i32 {\n    let _ = Db.CREATE\n    0\n}\n")
            proc = charmc(d, "check", "src/main.charmi")
        self.assertNotEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("error[C011]: a table has one primary key, and `a` is already it", proc.stderr)

    def test_the_query_runs_and_reads_the_right_rows(self) -> None:
        with tempfile.TemporaryDirectory(prefix="charmi-orm-") as d:
            package(d, RUN_MAIN)
            proc = charmc(d, "run")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(proc.stdout, RUN_OUT)

    def test_the_doc_example_runs(self) -> None:
        with tempfile.TemporaryDirectory(prefix="charmi-orm-") as d:
            package(d, doc_example())
            proc = charmc(d, "run")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(proc.stdout, "Ada 36\n")

    @unittest.skipUnless(shutil.which("readelf"), "no readelf")
    def test_sqlite_is_linked_statically(self) -> None:
        """The demo links the vendored SQLite: no libsqlite3 among its dynamic dependencies."""
        demo = os.path.join(ROOT, "examples", "orm", "demo")
        with tempfile.TemporaryDirectory(prefix="charmi-orm-") as d:
            exe = os.path.join(d, "demo")
            proc = charmc(demo, "build", "-o", exe)
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            dynamic = subprocess.run(["readelf", "-d", exe], capture_output=True, text=True, timeout=60).stdout
            self.assertNotIn("sqlite", dynamic)
            run = subprocess.run([exe], capture_output=True, text=True, timeout=60)
        self.assertEqual(run.returncode, 0, run.stderr)
        with open(os.path.join(demo, "src", "main.charmi.out"), encoding="utf-8") as f:
            self.assertEqual(run.stdout, f.read())

    def test_errors_point_at_the_sql_token(self) -> None:
        for query, token, message in BAD:
            with self.subTest(query=query):
                proc = check(query)
                self.assertNotEqual(proc.returncode, 0, proc.stdout + proc.stderr)
                self.assertIn("error[C011]: " + message + "\n", proc.stderr)
                col = len(QUERY_PREFIX) + query.index(token) + 1
                self.assertIn(f"--> src/main.charmi:{QUERY_LINE}:{col}\n", proc.stderr)

    def test_a_parameter_of_the_wrong_type_is_an_error_at_it(self) -> None:
        proc = check("SELECT name FROM users WHERE age > $wide")
        self.assertNotEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("error[T001]: mismatched types: expected `i32`, found `u64`", proc.stderr)
        col = len(QUERY_PREFIX) + len("SELECT name FROM users WHERE age > $") + 1
        self.assertIn(f"--> src/main.charmi:{QUERY_LINE}:{col}\n", proc.stderr)

    def test_a_good_query_checks(self) -> None:
        proc = check("SELECT u.name, p.title FROM users u LEFT JOIN posts p ON p.author = u.id "
                     "WHERE u.age >= $min AND u.name LIKE $name ORDER BY u.age DESC LIMIT 10")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)


if __name__ == "__main__":
    unittest.main()
