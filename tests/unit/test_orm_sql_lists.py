"""The editor's view of std.db.orm's SQL stays the translator's: the language server's function list
(charmc/src/lsp/features_sql.charmi `SQL_FUNCTIONS`) names exactly the functions of
std/db/orm/parse/funcs.charmi `FUNCS`, and the VS Code injection grammar generated from the server's lists
(editors/vscode/syntaxes/charmi-orm-sql.tmLanguage.json) is current."""

from __future__ import annotations

import importlib.util
import os
import re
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
    def test_functions_match_the_translator(self):
        gen = load_generator()
        _, lsp_funcs = gen.sql_lists(read("charmc/src/lsp/features_sql.charmi"))
        std = read("std/db/orm/parse/funcs.charmi").split("pub const FUNCS = [")[1].split("\n]")[0]
        std_funcs = {n.lower() for n in re.findall(r'func\("([A-Z_]+)"', std)}
        self.assertTrue(std_funcs)
        self.assertEqual(len(lsp_funcs), len(set(lsp_funcs)), "a function is listed twice")
        self.assertEqual(set(lsp_funcs), std_funcs)

    def test_grammar_is_generated(self):
        gen = load_generator()
        self.assertEqual(
            read("editors/vscode/syntaxes/charmi-orm-sql.tmLanguage.json"),
            gen.render(),
            "run: uv run python editors/vscode/scripts/gen_orm_sql_grammar.py",
        )


if __name__ == "__main__":
    unittest.main()
