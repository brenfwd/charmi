"""std/db/sql/sqlite/grammar.charmi is SQLite's own grammar, current with the vendored sources (third_party/deps.toml
`sqlite-grammar`), and the language server's SQL function list is the dialect's table (tools/sql_grammar.py)."""

from __future__ import annotations

import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "tools"))

import sql_grammar  # noqa: E402

HINT = "run: uv run python tools/sql_grammar.py"


class SqlGrammarTest(unittest.TestCase):
    def test_generated_files_are_current(self) -> None:
        for path, text in sql_grammar.outputs().items():
            with self.subTest(path=os.path.relpath(path, ROOT)), open(path, encoding="utf-8") as f:
                self.assertEqual(f.read(), text, HINT)

    def test_lemon_conditions(self) -> None:
        lines = ["%ifdef A", "a ::= X.", "%else", "a ::= Y.", "%endif", "%if !B && (C || A)", "b ::= Z.", "%endif"]
        out = sql_grammar.preprocess(lines, {"C": "1"}, "%")
        self.assertEqual([l for l in out if l], ["a ::= Y.", "b ::= Z."])

    def test_c_conditions_and_zero_defines(self) -> None:
        lines = ["#if defined(A) || defined(B)", "#  define M 0", "#else", "#  define M 0x4", "#endif"]
        self.assertEqual(sql_grammar.keyword_masks(sql_grammar.preprocess(lines, {"B": "0"}, "#")), {"M": 4})

    def test_rules_drop_aliases_and_code(self) -> None:
        src = "%left PLUS.\n%left STAR.\nexpr(A) ::= expr(B) PLUS|MINUS expr(C). [PLUS] { A = f(B, \"}\", C); }\n"
        g = sql_grammar.read_grammar(src, {})
        self.assertEqual(g.productions, [("expr", ["expr", "PLUS|MINUS", "expr"], "PLUS")])
        self.assertEqual(g.precedence, [("PLUS", 1, "Left"), ("STAR", 2, "Left")])

    def test_sqlite_tables(self) -> None:
        text = sql_grammar.outputs()[sql_grammar.OUT]
        self.assertIn('kw("SELECT", "SELECT", false)', text)
        self.assertIn('kw("KEY", "KEY", true)', text)  # a keyword that may name a column
        self.assertNotIn('kw("WITHIN"', text)  # SQLITE_ENABLE_ORDERED_SET_AGGREGATES is off
        self.assertIn('rule("cmd", "with DELETE FROM xfullname indexed_opt where_opt_ret", "")', text)

    def test_every_function_reaches_the_language_server(self) -> None:
        rows = sql_grammar.lsp_functions(sql_grammar.read_functions())
        names = [n for n, _ in rows]
        self.assertEqual(len(names), len(set(names)), "a function is listed twice")
        for name in ("sqrt", "jsonb_set", "string_agg", "row_number", "unixepoch", "iif"):
            self.assertIn(name, names)

    def test_every_operator_and_keyword_reaches_the_language_server(self) -> None:
        ops = sql_grammar.lsp_operators(sql_grammar.read_operators())
        spellings = [s for s, _ in ops]
        self.assertEqual(len(spellings), len(set(spellings)), "an operator is listed twice")
        for op in ("||", "->", "->>", "IS DISTINCT FROM", "BETWEEN", "LIKE"):
            self.assertIn(op, spellings)
        lsp_text = sql_grammar.outputs()[sql_grammar.LSP]
        for kw in ('"WINDOW"', '"OVER"', '"PARTITION"', '"RETURNING"', '"MATERIALIZED"'):
            self.assertIn(kw, lsp_text)


if __name__ == "__main__":
    unittest.main()
