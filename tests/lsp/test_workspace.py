"""The language server across the members of a workspace (phase 12e item 12, D-2034): a document of a member
finds its package through the workspace root, hover and go-to-definition follow a path dependency on another
member into that member's source, and a document of the library member is checked in its own package.

    uv run python -m unittest tests.lsp.test_workspace
"""

from __future__ import annotations

import os
import shutil
import tempfile
import textwrap
import unittest
import urllib.parse

from tests.lsp.lsp_client import LspClient, find

FILES = {
    "charmi.toml": '[workspace]\nmembers = ["crates/*"]\n',
    "crates/app/charmi.toml": '[package]\nname = "app"\n\n[dependencies]\nutil = { path = "../util" }\n',
    "crates/app/src/main.charmi": """\
        import util

        pub fn main() i32 {
            util.double(21)
        }
        """,
    "crates/util/charmi.toml": '[package]\nname = "util"\n',
    "crates/util/src/util.charmi": """\
        /// Twice `n`.
        pub fn double(n: i32) i32 { n *% 2 }
        """,
}


def uri_of(path: str) -> str:
    return "file://" + urllib.parse.quote(os.path.abspath(path))


def hover_text(r: object) -> str:
    if not isinstance(r, dict):
        return ""
    c = r.get("contents")
    return str(c.get("value", "")) if isinstance(c, dict) else str(c)


class WorkspaceLspTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix="charmi-lsp-ws-"))
        self.texts: dict[str, str] = {}
        for rel, text in FILES.items():
            path = os.path.join(self.tmp, rel)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            self.texts[rel] = textwrap.dedent(text)
            with open(path, "w", encoding="utf-8") as f:
                f.write(self.texts[rel])
        self.c = LspClient()
        self.c.initialize()

    def tearDown(self) -> None:
        code = self.c.shutdown_and_exit()
        shutil.rmtree(self.tmp, ignore_errors=True)
        self.assertEqual(code, 0)

    def uri(self, rel: str) -> str:
        return uri_of(os.path.join(self.tmp, rel))

    def test_definition_and_hover_cross_members(self) -> None:
        rel = "crates/app/src/main.charmi"
        uri, text = self.uri(rel), self.texts[rel]
        self.assertEqual(self.c.open(uri, text), [])
        line, ch = find(text, "double", 0, 1)
        r = self.c.request("textDocument/definition", self.c.pos(uri, line, ch))
        self.assertEqual(r[0]["uri"], self.uri("crates/util/src/util.charmi"))
        h = hover_text(self.c.request("textDocument/hover", self.c.pos(uri, line, ch)))
        self.assertIn("fn double(n: i32) i32", h)
        self.assertIn("Twice `n`.", h)

    def test_a_library_member_is_checked_in_its_own_package(self) -> None:
        rel = "crates/util/src/util.charmi"
        uri, text = self.uri(rel), self.texts[rel]
        self.assertEqual(self.c.open(uri, text), [])
        line, ch = find(text, "double", 0, 1)
        h = hover_text(self.c.request("textDocument/hover", self.c.pos(uri, line, ch)))
        self.assertIn("fn double(n: i32) i32", h)
        # An error in the library member shows on the app's use too once the app is opened.
        self.c.change(uri, 2, [{"text": text.replace("n *% 2", "n *% true")}])
        self.assertTrue(self.c.diagnostics_for(uri, 2))


if __name__ == "__main__":
    unittest.main()
