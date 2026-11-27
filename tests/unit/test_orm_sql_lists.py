"""The editor's view of std.db.orm's SQL stays the translator's: the VS Code injection grammar generated from
the language server's lists (editors/vscode/syntaxes/charmi-orm-sql.tmLanguage.json) is current.  The server's
function list is generated from the dialect's table (tests/unit/test_sql_grammar.py checks it)."""

from __future__ import annotations

import importlib.util
import os
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
GENERATOR = os.path.join(ROOT, "editors/vscode/scripts/gen_orm_sql_grammar.py")


def load_generator():
    spec = importlib.util.spec_from_file_location("gen_orm_sql_grammar", GENERATOR)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def read(rel: str) -> str:
    with open(os.path.join(ROOT, rel)) as f:
        return f.read()


class OrmSqlListsTest(unittest.TestCase):
    def test_functions_are_listed_once(self):
        gen = load_generator()
        _, lsp_funcs = gen.sql_lists(read("charmc/src/lsp/features_sql.charmi"))
        self.assertTrue(lsp_funcs)
        self.assertEqual(len(lsp_funcs), len(set(lsp_funcs)), "a function is listed twice")

    def test_grammar_is_generated(self):
        gen = load_generator()
        self.assertEqual(
            read("editors/vscode/syntaxes/charmi-orm-sql.tmLanguage.json"),
            gen.render(),
            "run: uv run python editors/vscode/scripts/gen_orm_sql_grammar.py",
        )


if __name__ == "__main__":
    unittest.main()
