"""examples/orm: SQL written in a query is checked against the schema when the program compiles.

Each case is a small package depending on examples/orm/orm whose one query is wrong; `charmc check` must reject
it with C011 at the SQL token that is wrong (file:line:col) and the message, help included
(examples/orm/README.md, docs/decisions/unassigned/sql-comptime-example.md).
"""

from __future__ import annotations

import os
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
     "cannot compare `age` (an integer) with text"),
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
]


def check(query: str) -> subprocess.CompletedProcess:
    with tempfile.TemporaryDirectory(prefix="charmi-orm-") as d:
        with open(os.path.join(d, "charmi.toml"), "w", encoding="utf-8") as f:
            f.write(f'[package]\nname = "bad_query"\nversion = "0.1.0"\n\n[dependencies]\norm = {{ path = "{LIBRARY}" }}\n')
        os.makedirs(os.path.join(d, "src"))
        with open(os.path.join(d, "src", "main.charmi"), "w", encoding="utf-8") as f:
            f.write(PRELUDE + QUERY_PREFIX + query + " }?\n    rows.deinit()\n    Ok()\n}\n\n"
                    "pub fn main() i32 { 0 }\n")
        return subprocess.run(compiler.command() + ["check", "src/main.charmi"], cwd=d, capture_output=True,
                              text=True, timeout=TIMEOUT)


class QueryErrorTests(unittest.TestCase):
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
