"""tools/sql_conformance.py: the SQL conformance runner (tools/sqlconf/), its corpus format, its status file, its
coverage table.  The corpus run itself is tests/unit/test_sql_conformance_corpus.py."""

from __future__ import annotations

import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "tools"))

from sqlconf import build, cases, compare, coverage, gen, oracle, runner, schema, sqltext, status  # noqa: E402

SHOP = """# a comment
statement ok
CREATE TABLE t(id INTEGER PRIMARY KEY, name TEXT NOT NULL, note TEXT)

statement ok
INSERT INTO t VALUES (1,'a',NULL),(2,'b','x')

query IT rowsort q1
SELECT id, name FROM t
----
1
a

statement error
SELEC 1
"""


class Format(unittest.TestCase):
    def test_records(self):
        found = cases.parse_test(SHOP, "f.test")
        self.assertEqual([c.kind for c in found], ["statement", "statement", "query", "statement"])
        self.assertEqual(found[2].types, "IT")
        self.assertEqual(found[2].sort, "rowsort")
        self.assertEqual(found[2].sql, "SELECT id, name FROM t")
        self.assertTrue(found[3].expect_error)
        self.assertEqual(found[0].id, "f.test:2")

    def test_unknown_header(self):
        with self.assertRaises(cases.CorpusError):
            cases.parse_test("bogus\nSELECT 1\n", "f.test")

    def test_statement_classes(self):
        found = cases.parse_test(SHOP, "f.test")
        self.assertTrue(found[0].is_create_table)
        self.assertTrue(found[1].is_dml)
        self.assertTrue(found[2].returns_rows)


class SqlText(unittest.TestCase):
    def test_aliases_computed_columns_only(self):
        self.assertEqual(sqltext.add_aliases("SELECT a, b+1, count(*) AS n, t.c FROM t"),
                         "SELECT a, b+1 AS c2, count(*) AS n, t.c FROM t")

    def test_aliases_distinct_and_compound(self):
        self.assertEqual(sqltext.add_aliases("SELECT DISTINCT a+1 FROM t UNION SELECT 2"),
                         "SELECT DISTINCT a+1 AS c1 FROM t UNION SELECT 2")

    def test_aliases_ignore_nested_commas(self):
        out = sqltext.add_aliases("SELECT coalesce(a, 1), (SELECT max(b) FROM u) FROM t")
        self.assertEqual(out.count(" AS "), 2)

    def test_aliases_the_select_after_with(self):
        self.assertEqual(sqltext.add_aliases("WITH s(n) AS (SELECT 1 UNION ALL SELECT n+1 FROM s) SELECT n, n*n FROM s"),
                         "WITH s(n) AS (SELECT 1 UNION ALL SELECT n+1 FROM s) SELECT n, n*n AS c2 FROM s")
    def test_a_repeated_qualified_column_is_named_by_its_table(self):
        self.assertEqual(sqltext.result_names("SELECT x.a, y.a FROM t AS x, t AS y", ["a", "a"]), ["a", "y_a"])
    def test_star_stays(self):
        self.assertEqual(sqltext.add_aliases("SELECT * FROM t"), "SELECT * FROM t")

    def test_tokens_quote_strings_and_keep_dashes_in_them(self):
        out = sqltext.to_charmi_tokens("SELECT 'it''s', 'a -- b', 'say \"x\"' -- gone\n;")
        self.assertEqual(out, 'SELECT "it\'s", "a -- b", "say ""x"""')

    def test_tokens_unquote_identifiers(self):
        self.assertEqual(sqltext.to_charmi_tokens('SELECT "a" FROM t'), "SELECT a FROM t")


class Schema(unittest.TestCase):
    def test_columns(self):
        table = schema.parse_create_table(
            "CREATE TABLE p (id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE, cat INTEGER REFERENCES c, "
            "price REAL NOT NULL, tags TEXT DEFAULT '[]', FOREIGN KEY (cat) REFERENCES c)")
        fields = [c.field() for c in table.columns]
        self.assertEqual(fields[0], "@orm.primary_key pub id: i64")
        self.assertEqual(fields[1], "@orm.unique pub name: []u8")
        self.assertEqual(fields[2], '@orm.references(table = "c") pub cat: ?i64')
        self.assertEqual(fields[3], "pub price: f64")
        self.assertEqual(fields[4], "@orm.default(\"'[]'\") pub tags: ?[]u8")
        self.assertEqual(len(fields), 5)

    def test_source_names_each_table(self):
        src = schema.schema_source([schema.parse_create_table("CREATE TABLE t(a INTEGER)")])
        self.assertIn("pub t: Row_t,", src)
        self.assertIn("pub const Db = orm.Database(Schema, sqlite.Driver)", src)

    def test_not_a_table(self):
        self.assertIsNone(schema.parse_create_table("CREATE INDEX i ON t(a)"))

    def test_create_view(self):
        t = schema.parse_create_table("CREATE TABLE t3(a INTEGER, b TEXT)")
        v = schema.parse_create_view("CREATE VIEW v3 AS SELECT a FROM t3", [("a", "INTEGER")])
        self.assertIsNotNone(v)
        src = schema.schema_source([t], [v])
        self.assertIn("pub const Row_v3 = struct {", src)
        self.assertIn("pub const View_v3 = orm.view(Row_v3, {", src)
        self.assertIn("pub v3: View_v3,", src)


class Oracle(unittest.TestCase):
    def test_answers_and_types(self):
        found = cases.parse_test(SHOP, "f.test")
        answers = oracle.run_file(found)
        self.assertTrue(answers[found[2].id].ok)
        self.assertEqual(answers[found[2].id].columns, ["id", "name"])
        self.assertEqual(answers[found[2].id].charmi_types(""), ["i64", "String"])
        self.assertFalse(answers[found[3].id].ok)


class Compare(unittest.TestCase):
    def test_equal_up_to_number_spelling(self):
        self.assertEqual(compare.rows_match(["a"], [[2.0]], '[{"a":2}]', "nosort"), "")

    def test_row_sort(self):
        self.assertEqual(compare.rows_match(["a"], [[1], [2]], '[{"a":2},{"a":1}]', "rowsort"), "")
        self.assertNotEqual(compare.rows_match(["a"], [[1], [2]], '[{"a":2},{"a":1}]', "nosort"), "")

    def test_differences_are_named(self):
        self.assertIn("1 rows, SQLite 2", compare.rows_match(["a"], [[1], [2]], '[{"a":1}]', "nosort"))
        self.assertIn("row 0", compare.rows_match(["a"], [[1]], '[{"a":3}]', "nosort"))
        self.assertIn("null", compare.rows_match(["a"], [[1]], '[{"a":null}]', "nosort"))


class Generated(unittest.TestCase):
    def program(self):
        found = runner.prepare(cases.parse_test(SHOP, "f.test"))
        run = runner.start(SHOP, "f.test")
        return found, gen.generate(run.cases, run.answers, run.tables, run.modes), run

    def test_program_shape(self):
        _, program, _ = self.program()
        self.assertIn("fn case3(env: &Env, d: &mut Db) !void", program.source)
        self.assertIn("const Row3 = struct { pub id: ?i64, pub name: ?String }", program.source)
        self.assertIn("d.create_tables()?", program.source)
        self.assertNotIn("case4(&env", program.source)  # SQLite refuses it: checked, never run

    def test_error_lines_map_to_their_record(self):
        _, program, run = self.program()
        query = run.cases[2]
        lines = program.source.split("\n")
        sql_line = next(n for n in range(program.starts[query.id], program.ends[query.id] + 1)
                        if "SELECT id, name FROM t" in lines[n - 1])
        self.assertEqual(program.case_at(sql_line), query.id)
        self.assertIsNone(program.case_at(1))

    def test_schema_statements_are_not_run_twice(self):
        _, program, run = self.program()
        self.assertNotIn(run.cases[0].id, program.starts)

    def test_refused_dml_falls_back_to_exec_sql(self):
        run = runner.start(SHOP, "f.test")
        run.settle(run.cases[1], "refused")
        self.assertEqual(run.results[run.cases[1].id].status, status.UNSUPPORTED)
        self.assertIn('d.exec_sql("INSERT INTO t', gen.generate(run.cases, run.answers, run.tables, run.modes).source)

    def test_refused_invalid_sql_is_the_right_answer(self):
        run = runner.start(SHOP, "f.test")
        run.settle(run.cases[3], "refused")
        self.assertEqual(run.results[run.cases[3].id].status, status.REJECTED)


class Diagnostics(unittest.TestCase):
    def test_compile_errors_carry_their_line(self):
        text = "error[C0005]: no column `x`\n  --> /tmp/w/src/main.charmi:42:9\n   |\nerror: aborting due to 1 previous error\n"
        self.assertEqual([(int(m.group(2)), m.group(1)) for m in build.DIAGNOSTIC.finditer(text)], [(42, "no column `x`")])

    def test_output_lines(self):
        self.assertEqual(build.parse_output('3\t[{"a":1}]\nnoise\n12\t[]\n'), {3: '[{"a":1}]', 12: "[]"})


class Statuses(unittest.TestCase):
    def results(self, **kw):
        return [status.Result(k.replace("_", ":"), v) for k, v in kw.items()]

    def test_regression_improvement_and_listing(self):
        expected = {"f:1": "pass", "f:2": "unsupported", "f:3": "pass", "f:4": "fail"}
        diff = status.compare(expected, self.results(f_1="fail", f_2="pass", f_5="pass"))
        self.assertEqual(diff.regressions, ["f:1: pass -> fail"])
        self.assertEqual(diff.improvements, ["f:2: unsupported -> pass"])
        self.assertEqual(diff.unlisted, ["f:5: pass"])
        self.assertEqual(diff.missing, ["f:3", "f:4"])
        self.assertTrue(diff.failed)

    def test_improvements_alone_pass(self):
        diff = status.compare({"f:1": "unsupported", "f:2": "fail"}, self.results(f_1="pass", f_2="unsupported"))
        self.assertFalse(diff.failed)
        self.assertEqual(len(diff.improvements), 2)

    def test_rejected_equals_pass(self):
        self.assertFalse(status.compare({"f:1": "rejected"}, self.results(f_1="pass")).failed)

    def test_file_round_trip(self):
        import tempfile
        path = os.path.join(tempfile.mkdtemp(prefix="sqlconf-"), "expected.tsv")
        status.write_expected(path, self.results(f_2="fail", f_1="pass"))
        self.assertEqual(status.read_expected(path), {"f:1": "pass", "f:2": "fail"})


class Coverage(unittest.TestCase):
    def test_constructs(self):
        names = coverage.constructs_of("SELECT a, sum(b) OVER (ORDER BY c) FROM t LEFT JOIN u ON 1 WHERE x IN (SELECT 1)")
        for want in ("Window functions (OVER)", "LEFT / RIGHT / FULL JOIN", "Subquery (scalar, IN, EXISTS)", "LIKE / GLOB / BETWEEN / IN"):
            self.assertIn(want, names)

    def test_keywords_in_strings_do_not_count(self):
        self.assertNotIn("WHERE", coverage.constructs_of("SELECT 'where is it'"))

    def test_table_counts_by_status(self):
        out = coverage.table({"a:1": "SELECT 1 FROM t WHERE 1", "a:2": "SELECT 2 FROM t WHERE 2"}, {"a:1": "pass", "a:2": "unsupported"})
        self.assertIn("| WHERE | 2 | 1 | 0 | 1 | 0 |", out)

    def test_splice(self):
        doc = f"x\n{coverage.BEGIN}\nold\n{coverage.END}\ny\n"
        self.assertEqual(coverage.splice(doc, "new"), f"x\n{coverage.BEGIN}\nnew\n{coverage.END}\ny\n")

    def test_doc_table_is_current(self):
        import sql_conformance
        with open(sql_conformance.DOC, encoding="utf-8") as f:
            doc = f.read()
        self.assertEqual(coverage.splice(doc, sql_conformance.coverage_table()), doc,
                         "run `uv run python tools/sql_conformance.py docs`")


if __name__ == "__main__":
    unittest.main()
