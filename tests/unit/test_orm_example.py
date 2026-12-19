"""std.db.orm (and examples/orm, its demo): SQL written in a statement is checked against the schema when the
program compiles.

Each case is a small package whose one statement is wrong; `charmi check` must reject it with C0005 at the SQL
token that is wrong (file:line:col) and the message, help included (docs/std/30-typed-sql.md).  The run cases
show what the checks cannot: rows read through the right alias, NULLs, transactions, a failing allocator.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

from tests.unit.gaps import gap
from tests import compiler

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "tools"))
import cdep_build  # noqa: E402

LIBRARY = os.path.join(ROOT, "std", "db", "orm.charmi")
TIMEOUT = 300

PRELUDE = """import std.db.orm
import std.db.sqlite

const User = struct {
    @orm.primary_key pub id: i64,
    pub name: []u8,
    pub age: i32,
    pub nickname: ?[]u8,
}

const Post = struct {
    @orm.primary_key pub id: i64,
    pub author: i64,
    pub title: []u8,
}

const Db = orm.Database(struct { pub users: User, pub posts: Post }, sqlite.Driver)

fn run(db: &mut Db) orm.DbError!void {
    let min: i32 = 3
    let name: []u8 = "x"
    let wide: u64 = 3
"""
# The query line is line 23 of src/main.charmi; `QUERY` is its text after `    let rows = db.query { `.
QUERY_LINE = PRELUDE.count("\n") + 1
QUERY_PREFIX = "    let rows = db.query { "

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
     "`name` is neither grouped nor aggregated\n  help: add `GROUP BY name` or use it inside an aggregate"
     " (count, sum, min, max, avg)"),
    ("SELECT u.title FROM users u", "title", "`u` has no column `title`"),
    ("SELECT name FROM users LIMIT \"ten\"", "\"ten\"", "LIMIT takes a number, not text"),
    ("SELECT SUM(name) FROM users", "name", "`SUM` takes a number here, and this is `name` (text)"),
    ("SELECT name FROM users WHERE", "WHERE", "expected a value, found the end of the statement"),
    ("SELECT name FROM users WHERE COUNT(*) > 1", "COUNT",
     "an aggregate cannot be used in WHERE\n  help: filter groups after GROUP BY with `HAVING`"),
    ("SELECT name FROM users u JOIN posts p ON COUNT(p.id) > 1", "COUNT",
     "an aggregate cannot be used in ON\n  help: filter groups after GROUP BY with `HAVING`"),
    ("SELECT name FROM users WHERE name = \"a\\u{e9}b\"", "\"a",
     "this escape has no SQL spelling here\n  help: write the character itself, or bind the value as a `$parameter`"),
    ("SELECT row_number() AS n FROM users", "row_number",
     "`row_number` is a window function: it needs `OVER (..)`\n  help: write `row_number(..) OVER (PARTITION BY .. ORDER BY ..)`"),
    ("SELECT lag(age) OVER v AS a FROM users WINDOW w AS (ORDER BY id)", "v",
     "no window `v` in this SELECT\n  help: did you mean `w`?"),
    ("SELECT sum(age) OVER (ORDER BY id ROWS BETWEEN 2 FOLLOWING AND CURRENT ROW) AS s FROM users", "CURRENT",
     "this frame ends before it starts"),
    ("SELECT name FROM users WHERE rank() OVER (ORDER BY age) = 1", "rank",
     "a window function cannot be used in WHERE"),
    ("SELECT upper(name) OVER () AS n FROM users", "OVER",
     "`upper` is not an aggregate or a window function, so it takes no OVER"),
    ("SELECT count(*) OVER (PARTION BY age) AS n FROM users", "PARTION",
     "expected PARTITION BY, ORDER BY or a frame in the window, found `PARTION`\n  help: did you mean `PARTITION`?"),
    ("SELECT count(*) OVER (ORDER BY id ROWS BETWEN 1 PRECEDING AND CURRENT ROW) AS n FROM users", "BETWEN",
     "expected BETWEEN, UNBOUNDED, CURRENT ROW or an offset in the frame, found `BETWEN`\n  help: did you mean `BETWEEN`?"),
    ("SELECT count(*) OVER (GROUPS 1 PRECEDING) AS n FROM users", "GROUPS",
     "a GROUPS frame counts the ORDER BY's groups of equal rows, and this window has no ORDER BY"),
    ("SELECT name, max(age) FROM users", "name",
     "`name` is neither grouped nor aggregated\n  help: to read the row that holds the min or max, order by it and take one: `ORDER BY x DESC LIMIT 1`,"
     " or compare with a subquery: `WHERE x = (SELECT max(x) FROM ..)`; else `GROUP BY name`"),
    ("SELECT * FROM users u JOIN posts p ON p.author = u.id", "*",
     "two result columns are named `id`\n  help: rename one with `AS other_name`"),
    ("SELECT name FROM users WHERE age >", ">", "`>` needs a value on its right"),
    ("SELECT name FROM users WHERE age > 30 AND", "AND", "`AND` needs a condition after it"),
    ("SELECT name FROM users WHERE IS NULL", "IS", "`IS` needs a value on its left"),
    ("SELECT name FROM users WHERE name = age + 1", "age",
     "cannot compare `name` (text) with an integer\n  help: compare `name` (text) with a value of that kind,"
     " or bind a Charmi value as a `$parameter`"),
    ("SELECT name FROM users WHERE age IN (1, \"x\")", "\"x\"",
     "cannot compare `age` (an integer) with text\n  help: compare `age` (an integer) with a value of that kind,"
     " or bind a Charmi value as a `$parameter`"),
    ("SELECT name FROM users u WHERE EXISTS (SELECT 1 FROM post p WHERE p.author = u.id)", "post",
     "no table `post` in the schema\n  help: did you mean `posts`?"),
    ("SELECT a.age, COUNT(*) AS n FROM users a JOIN users b ON a.id = b.id GROUP BY b.age", "a.age",
     "`age` is neither grouped nor aggregated\n  help: add `GROUP BY age` or use it inside an aggregate"
     " (count, sum, min, max, avg)"),
    # Writes, expressions and functions (std.db.orm)
    ("UPDATE users SET age = \"x\" RETURNING id", "\"x\"",
     "`age` is an integer, and this is text\n  help: give the column a value of its type, or CAST it"),
    ("INSERT INTO users (name) VALUES (\"x\") RETURNING id", "users",
     "this INSERT leaves out `age`, which is NOT NULL and has no default\n"
     "  help: give `age` a value, or the field `@orm.default(..)`"),
    ("DELETE FROM user RETURNING id", "user", "no table `user` in the schema\n  help: did you mean `users`?"),
    ("SELECT id FROM users WHERE name", "name",
     "a condition is true or false, and this is `name` (text)"),
    ("SELECT lowr(name) AS n FROM users", "lowr", "unknown SQL function `lowr`\n  help: did you mean `lower`?"),
    ("INSERT INTO users (id, name, age) VALUES (1, \"x\", 2) ON CONFLICT (name) DO NOTHING RETURNING id", "name) DO",
     "`name` is not unique, so no row conflicts on it"),
    ("SELECT CASE WHEN age > 1 THEN name ELSE age END AS x FROM users", "age END",
     "this is an integer, and the values it goes with are text"),
    ("SELECT name + 1 AS x FROM users", "+", "arithmetic needs numbers, and one side is `name` (text)"),
    ("SELECT name FROM users WHERE age > ?1", "?", "a parameter is `$name` here"),
    ("SELECT age * 2 FROM users", "age", "this result column has no name\n  help: name it: `.. AS name`"),
    ("WITH old AS (SELECT name FROM users WHERE age > 60) SELECT nme FROM old", "nme",
     "no column `nme` in the tables of FROM\n  help: did you mean `name`?"),
    ("UPDATE users SET nickname = $min ?? nickname, age = NULL RETURNING id", "NULL R",
     "`age` is NOT NULL\n  help: give it a value, or make the field `?T`"),
    # The tables SQLite keeps (std-orm-3)
    ("SELECT name FROM pragma_table_info", "pragma_table_info",
     "`pragma_table_info` takes an argument\n  help: write `pragma_table_info(\"table\")`"),
    ("SELECT data_version FROM pragma_data_version(\"x\")", "pragma_data_version",
     "`pragma_data_version` takes no argument\n  help: write `pragma_data_version` alone"),
    ("SELECT nme FROM sqlite_master", "nme", "no column `nme` in the tables of FROM\n  help: did you mean `name`?"),
]


def package(d: str, main: str) -> None:
    """A package in `d` whose src/main.charmi is `main` (std.db.orm needs no dependency)."""
    with open(os.path.join(d, "charmi.toml"), "w", encoding="utf-8") as f:
        f.write('[package]\nname = "orm_case"\nversion = "0.1.0"\n')
    os.makedirs(os.path.join(d, "src"))
    with open(os.path.join(d, "src", "main.charmi"), "w", encoding="utf-8") as f:
        f.write(main)


def charmi(d: str, *args: str) -> subprocess.CompletedProcess:
    """`charmi ARGS` in `d`; charmi links the static libsqlite3.a of tools/cdep_build.py (std.sqlite3)."""
    cdep_build.host_lib_dir("sqlite")  # the host entry charmi links (built when missing: one clang call)
    return subprocess.run(compiler.command() + list(args), cwd=d, capture_output=True, text=True, timeout=TIMEOUT)


def check(query: str) -> subprocess.CompletedProcess:
    with tempfile.TemporaryDirectory(prefix="charmi-orm-") as d:
        package(d, PRELUDE + QUERY_PREFIX + query + " }?\n    rows.deinit()\n    Ok()\n}\n\npub fn main() i32 { 0 }\n")
        return charmi(d, "check", "src/main.charmi")


def doc_example() -> str:
    """The usage example at the top of std/db/orm.charmi, as a program."""
    with open(LIBRARY, encoding="utf-8") as f:
        header = f.read().split("\n\n")[0]
    lines = [m.group(1) for m in re.finditer(r"^//     (.*)$", header, re.M)]
    lines = [line for line in lines if not line.startswith("import ")]
    body = [line for line in lines if not line.startswith(("const ", "    ", "}"))]
    types = [line for line in lines if line not in body]
    return ("import std.db.orm\nimport std.db.sqlite\n\n" + "\n".join(types) + "\n\npub fn main(env: Env) !void {\n    defer env.finish()\n"
            "    var out = env.stdout()\n    let alloc = env.allocator()\n"
            + "".join("    " + line + "\n" for line in body) + "    Ok()\n}\n")


# Run-time behaviour the compile-time checks cannot show: a self-join reads each
# side through its own alias (and only the LEFT side is nullable), LIMIT /
# OFFSET take `$n`, `LIMIT -1 OFFSET n` reads the rest, text literals keep `'` and
# non-ASCII bytes, an aggregate in HAVING makes a grouped query.
RUN_MAIN = r"""import std.db.orm
import std.db.sqlite

const Emp = struct {
    @orm.primary_key pub id: i64,
    pub name: []u8,
    pub boss: ?i64,
    pub level: i32,
}

const Db = orm.Database(struct { pub emps: Emp }, sqlite.Driver)

pub fn main(env: Env) !void {
    defer env.finish()
    var out = env.stdout()
    var db = Db.open(env.allocator(), ":memory:")?
    defer db.close()
    db.create_tables()?
    let _ = db.insert(&Emp { id: 1, name: "Ada", boss: None, level: 3 })?
    let _ = db.insert(&Emp { id: 2, name: "Bob", boss: Some(1), level: 1 })?
    let _ = db.insert(&Emp { id: 3, name: "caf\u{e9}'s", boss: Some(1), level: 2 })?
    let pairs = db.query { SELECT a.name, b.name AS boss_name FROM emps a LEFT JOIN emps b ON a.boss = b.id ORDER BY a.id }?
    defer pairs.deinit()
    for r in pairs.as_slice() {
        let boss = match &r.boss_name { Some(n) => n.as_bytes(), None => "-" }
        out.println("{} <- {}", &r.name, boss)?
    }
    let n: i64 = 1
    let page = db.query { SELECT name FROM emps ORDER BY id LIMIT $n OFFSET $n }?
    defer page.deinit()
    for r in page.as_slice() { out.println("page {}", &r.name)? }
    let rest = db.query { SELECT id FROM emps ORDER BY id LIMIT -1 OFFSET 2 }?
    defer rest.deinit()
    for r in rest.as_slice() { out.println("rest {}", r.id)? }
    let quoted = db.query { SELECT id FROM emps WHERE name = "café's" }?
    defer quoted.deinit()
    out.println("quoted {}", quoted.len())?
    let bosses = db.query { SELECT boss, COUNT(*) AS n FROM emps GROUP BY boss HAVING COUNT(*) > $n }?
    defer bosses.deinit()
    for r in bosses.as_slice() { out.println("boss {} has {}", r.boss ?? 0, r.n)? }
    // MIN/MAX keep the column's type; `a = b + $x` types `$x` and is checked; a sign after a comparison keeps its left side
    let top = db.query { SELECT MAX(level) FROM emps }?
    defer top.deinit()
    for r in top.as_slice() {
        let max_level: i32 = r.max_level ?? 0
        out.println("max {}", max_level)?
    }
    let d: i64 = 2
    let sum = db.query { SELECT name FROM emps WHERE level = id + $d AND level > -5 ORDER BY id }?
    defer sum.deinit()
    for r in sum.as_slice() { out.println("sum {}", &r.name)? }
    // IN, BETWEEN, NOT LIKE, `_` and suffixes in numbers, case-insensitive names, an alias in ORDER BY
    let sets = db.query { SELECT name FROM emps WHERE id IN (1, $d) AND level BETWEEN 1 AND 2_0i32 AND name NOT LIKE "B%" }?
    defer sets.deinit()
    for r in sets.as_slice() { out.println("in {}", &r.name)? }
    let loud = db.query { SELECT NAME FROM EMPS E WHERE e.Level > 2 }?
    defer loud.deinit()
    for r in loud.as_slice() { out.println("loud {}", &r.name)? }
    let last = db.query { SELECT name AS who FROM emps ORDER BY who DESC LIMIT 1 }?
    defer last.deinit()
    for r in last.as_slice() { out.println("who {}", &r.who)? }
    // two COUNTs over one column of a self-join get two names
    let counts = db.query { SELECT COUNT(a.id), COUNT(b.id) FROM emps a LEFT JOIN emps b ON a.boss = b.id }?
    defer counts.deinit()
    for r in counts.as_slice() { out.println("counts {} {}", r.count_id, r.count_b_id)? }
    // a statement text that is not NUL-terminated
    var st = db.connection().statement("SELECT sqlite_version()")?
    defer st.finish()
    if st.step()? { out.println("sqlite {}", st.column_text(0)?)? }
    // a query inside a transaction
    var tx = db.transaction()?
    errdefer tx.rollback()
    let inside = tx.query { SELECT COUNT(*) AS n FROM emps }?
    var n: i64 = 0
    for r in inside.as_slice() { n = r.n }
    inside.deinit()
    out.println("tx {}", n)?
    tx.commit()?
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
max 3
sum Ada
in Ada
loud Ada
who café's
counts 3 2
sqlite {version}
tx 3
"""


def sqlite_version() -> str:
    """The version third_party/deps.toml pins."""
    return cdep_build.lib_of("sqlite").version


# A fixed buffer too small for the connection's allocations: every size either runs or fails with an error
# (the rows pushed before the failure are released by `List.push`, the row being pushed by the disposable Row).
OOM_MAIN = r"""import std.db.orm
import std.db.sqlite
import std.heap
import std.mem.Allocator

const Emp = struct {
    @orm.primary_key pub id: i64,
    pub name: []u8,
}

const Db = orm.Database(struct { pub emps: Emp }, sqlite.Driver)

fn run_in(alloc: Allocator) orm.DbError!usize {
    var db = Db.open(alloc, ":memory:")?
    defer db.close()
    db.create_tables()?
    let _ = db.insert(&Emp { id: 1, name: "Ada" })?
    let _ = db.insert(&Emp { id: 2, name: "Bob" })?
    let _ = db.insert(&Emp { id: 3, name: "Cy" })?
    let rows = db.query { SELECT name FROM emps }?
    defer rows.deinit()
    Ok(rows.len())
}

/// 0 when the buffer is too small for the work (any error), else the row count.
fn attempt(buf: []mut u8) usize {
    var fb = heap.FixedBuffer.init(buf)
    match run_in(fb.allocator()) {
        Ok(n) => n,
        Err(_) => 0,
    }
}

pub fn main(env: Env) !void {
    defer env.finish()
    var out = env.stdout()
    var small: [512]u8 = [0] ** 512
    var big: [1048576]u8 = [0] ** 1048576
    let a = attempt(&mut small)
    let c = attempt(&mut big)
    out.println("small {} big {}", a, c)?
    Ok()
}
"""


class QueryErrorTests(unittest.TestCase):
    def test_two_primary_keys_are_an_error(self) -> None:
        with tempfile.TemporaryDirectory(prefix="charmi-orm-") as d:
            package(d, "import std.db.orm\nimport std.db.sqlite\n\nconst T = struct { @orm.primary_key pub a: i64, @orm.primary_key pub b: i64 }\n"
                       "const Db = orm.Database(struct { pub ts: T }, sqlite.Driver)\n\n"
                       "pub fn main() i32 {\n    let _ = Db.CREATE\n    0\n}\n")
            proc = charmi(d, "check", "src/main.charmi")
        self.assertNotEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("error[C0005]: a table has one primary key, and `a` is already it", proc.stderr)

    @gap("compiler/src/sema/TODO.md", "not implemented: a type body outside a declaration")
    def test_the_query_runs_and_reads_the_right_rows(self) -> None:
        with tempfile.TemporaryDirectory(prefix="charmi-orm-") as d:
            package(d, RUN_MAIN)
            proc = charmi(d, "run")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(proc.stdout, RUN_OUT.replace("{version}", sqlite_version()))

    @gap("compiler/src/sema/TODO.md", "not implemented: a type body outside a declaration")
    def test_a_failing_allocator_leaves_no_row_behind(self) -> None:
        with tempfile.TemporaryDirectory(prefix="charmi-orm-") as d:
            package(d, OOM_MAIN)
            proc = charmi(d, "run")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(proc.stdout, "small 0 big 3\n")

    def test_a_schema_has_as_many_tables_as_it_needs(self) -> None:
        tables = "".join(f"pub t{i}: T, " for i in range(40))
        with tempfile.TemporaryDirectory(prefix="charmi-orm-") as d:
            package(d, "import std.db.orm\nimport std.db.sqlite\n\nconst T = struct { @orm.primary_key pub a: i64 }\n"
                       f"const Db = orm.Database(struct {{ {tables}}}, sqlite.Driver)\n\n"
                       "pub fn main() i32 {\n    let _ = Db.CREATE\n    0\n}\n")
            proc = charmi(d, "check", "src/main.charmi")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)

    @gap("compiler/src/sema/TODO.md", "not implemented: a type body outside a declaration")
    def test_the_doc_example_runs(self) -> None:
        with tempfile.TemporaryDirectory(prefix="charmi-orm-") as d:
            package(d, doc_example())
            proc = charmi(d, "run")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(proc.stdout, "Ada 36\n")

    @gap("compiler/src/sema/TODO.md", "not implemented: a type body outside a declaration")
    @unittest.skipUnless(shutil.which("readelf"), "no readelf")
    def test_sqlite_is_linked_statically(self) -> None:
        """The demo links the vendored SQLite: no libsqlite3 among its dynamic dependencies."""
        demo = os.path.join(ROOT, "examples", "orm", "demo")
        with tempfile.TemporaryDirectory(prefix="charmi-orm-") as d:
            exe = os.path.join(d, "demo")
            proc = charmi(demo, "build", "-o", exe)
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            dynamic = subprocess.run(["readelf", "-d", exe], capture_output=True, text=True, timeout=60).stdout
            self.assertNotIn("sqlite", dynamic)
            run = subprocess.run([exe], capture_output=True, text=True, timeout=60)
        self.assertEqual(run.returncode, 0, run.stderr)
        with open(os.path.join(demo, "src", "main.charmi.out"), encoding="utf-8") as f:
            self.assertEqual(run.stdout, f.read())

    @gap("compiler/src/sema/TODO.md", "ICE: interp: a place without a type")
    def test_errors_point_at_the_sql_token(self) -> None:
        for query, token, message in BAD:
            with self.subTest(query=query):
                proc = check(query)
                self.assertNotEqual(proc.returncode, 0, proc.stdout + proc.stderr)
                message, _, help_line = message.partition("\n  help: ")
                self.assertIn("error[C0005]: " + message + "\n", proc.stderr)
                if help_line:
                    self.assertIn("= help: " + help_line + "\n", proc.stderr)
                col = len(QUERY_PREFIX) + query.index(token) + 1
                self.assertIn(f"--> src/main.charmi:{QUERY_LINE}:{col}\n", proc.stderr)

    @gap("compiler/src/sema/TODO.md", "not implemented: a type body outside a declaration")
    def test_a_parameter_of_the_wrong_type_is_an_error_at_it(self) -> None:
        # An integer of another width is taken; text is not.
        proc = check("SELECT name FROM users WHERE age > $name")
        self.assertNotEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        col = len(QUERY_PREFIX) + len("SELECT name FROM users WHERE age > $") + 1
        self.assertIn(f"--> src/main.charmi:{QUERY_LINE}:{col}\n", proc.stderr)

    @gap("compiler/src/sema/TODO.md", "not implemented: a type body outside a declaration")
    def test_a_good_query_checks(self) -> None:
        proc = check("SELECT u.name, p.title FROM users u LEFT JOIN posts p ON p.author = u.id "
                     "WHERE u.age >= $min AND u.name LIKE $name ORDER BY u.age DESC LIMIT 10")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)


if __name__ == "__main__":
    unittest.main()
