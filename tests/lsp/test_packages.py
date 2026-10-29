"""The language server inside a package (phase 2.1, spec 7.6), end to end:
definition, hover and references across the modules of a package,
completion of module paths and item names after ``import``, diagnostics
of modules that are not the entry module, and open documents seen by the
documents that import them (overlay)."""

from __future__ import annotations

import os
import shutil
import tempfile
import textwrap
import unittest
import urllib.parse

from tests.lsp.lsp_client import LspClient, find

FILES = {
    "charmi.toml": '[package]\nname = "lspdemo"\n',
    "src/main.charmi": """\
        import util
        import net.http.client
        import net.http.client as hc
        import util.Point
        import shapes.*

        pub fn main() i32 {
            let p = Point { x: 1, y: 2 }
            let a = util.helper(p.x)
            let b = client.get() +% hc.get()
            a +% b +% area(p.y)
        }
        """,
    "src/util.charmi": """\
        /// Doubles a number.
        pub fn helper(n: i32) i32 { n *% 2 }

        pub const Point = struct {
            pub x: i32,
            pub y: i32,
        }

        fn private_thing() void {}
        """,
    "src/net/http/client.charmi": """\
        package net.http

        pub fn get() i32 { 1 }
        """,
    "src/shapes.charmi": """\
        pub fn area(n: i32) i32 { n *% n }
        """,
    # Imports util but is not imported by main: found by references through
    # the package's source roots.
    "src/other.charmi": """\
        import util

        pub fn twice() i32 { util.helper(3) }
        """,
    # A module with a `main` that is not the program's: no T013.
    "src/lib.charmi": """\
        fn main(x: i32) i32 { x }
        """,
    # Not imported by main: completion parses it (phase 2.1 review, D-109).
    "src/bank/vault.charmi": """\
        package bank

        pub const Box = struct { pub v: i32 }
        pub(package) fn audit() i32 { 1 }
        fn hidden() i32 { 2 }
        """,
    # A keyword directory is no package (D-109): never offered.
    "src/match/z.charmi": """\
        pub fn z() i32 { 0 }
        """,
}


def uri_of(path: str) -> str:
    return "file://" + urllib.parse.quote(os.path.abspath(path))


def hover_text(r: object) -> str:
    if not isinstance(r, dict):
        return ""
    c = r.get("contents")
    if isinstance(c, dict):
        return str(c.get("value", ""))
    return str(c)


class PackageFeatureTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="charmi-lsp-pkg-")
        cls.texts: dict[str, str] = {}
        for rel, text in FILES.items():
            path = os.path.join(cls.tmp, rel)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            body = textwrap.dedent(text)
            cls.texts[rel] = body
            with open(path, "w", encoding="utf-8") as f:
                f.write(body)
        cls.c = LspClient()
        cls.c.initialize()
        cls.main = cls.uri("src/main.charmi")
        cls.main_diags = cls.c.open(cls.main, cls.texts["src/main.charmi"])

    @classmethod
    def tearDownClass(cls):
        code = cls.c.shutdown_and_exit()
        shutil.rmtree(cls.tmp, ignore_errors=True)
        assert code == 0, code

    @classmethod
    def uri(cls, rel: str) -> str:
        return uri_of(os.path.join(cls.tmp, rel))

    def at(self, needle: str, nth: int = 0, delta: int = 0, rel: str = "src/main.charmi") -> dict:
        line, ch = find(self.texts[rel], needle, nth, delta)
        return self.c.pos(self.uri(rel), line, ch)

    def range_in(self, rel: str, needle: str, length: int) -> dict:
        line, ch = find(self.texts[rel], needle)
        return {"start": {"line": line, "character": ch}, "end": {"line": line, "character": ch + length}}

    def test_entry_module_is_clean(self):
        self.assertEqual(self.main_diags, [])

    def test_definition_across_modules(self):
        r = self.c.request("textDocument/definition", self.at("helper(p.x"))
        self.assertEqual(r, [{"uri": self.uri("src/util.charmi"),
                              "range": self.range_in("src/util.charmi", "helper(n", 6)}])
        # A single-item import, at a use and in the import itself.
        r = self.c.request("textDocument/definition", self.at("Point { x"))
        self.assertEqual(r[0]["uri"], self.uri("src/util.charmi"))
        self.assertEqual(r[0]["range"], self.range_in("src/util.charmi", "Point = struct", 5))
        r = self.c.request("textDocument/definition", self.at("Point\n"))
        self.assertEqual(r[0]["range"], self.range_in("src/util.charmi", "Point = struct", 5))
        # A module (and an alias of it): the start of its file.
        for needle in ("client.get", "hc.get", "client\n"):
            r = self.c.request("textDocument/definition", self.at(needle))
            self.assertEqual(r[0]["uri"], self.uri("src/net/http/client.charmi"), needle)
            self.assertEqual(r[0]["range"]["start"], {"line": 0, "character": 0})
        # On demand: `area` from `shapes.*`; a field of another module's struct.
        r = self.c.request("textDocument/definition", self.at("area(p"))
        self.assertEqual(r[0]["uri"], self.uri("src/shapes.charmi"))
        r = self.c.request("textDocument/definition", self.at("x)"))
        self.assertEqual(r[0]["range"], self.range_in("src/util.charmi", "x: i32", 1))

    def test_hover_across_modules(self):
        h = hover_text(self.c.request("textDocument/hover", self.at("helper(p.x")))
        self.assertIn("fn helper(n: i32) i32", h)
        self.assertIn("Doubles a number.", h)
        self.assertIn("util.charmi", h)
        h = hover_text(self.c.request("textDocument/hover", self.at("client.get")))
        self.assertIn("module net.http.client", h)
        h = hover_text(self.c.request("textDocument/hover", self.at("Point { x")))
        self.assertIn("struct", h)

    def test_references_across_the_package(self):
        refs = self.c.request("textDocument/references", {**self.at("helper(p.x"),
                                                          "context": {"includeDeclaration": True}})
        got = sorted((r["uri"], r["range"]["start"]["line"]) for r in refs)
        self.assertEqual(got, sorted([(self.uri("src/main.charmi"), 8), (self.uri("src/util.charmi"), 1),
                                      (self.uri("src/other.charmi"), 2)]))
        refs = self.c.request("textDocument/references", {**self.at("helper(p.x"),
                                                          "context": {"includeDeclaration": False}})
        self.assertEqual(len(refs), 2)

    def test_rename_of_another_modules_item_is_refused(self):
        r = self.c.request_async("textDocument/rename", {**self.at("helper(p.x"), "newName": "h2"})
        resp = self.c.wait_response(r)
        self.assertIn("error", resp)
        self.assertIn("another module", resp["error"]["message"])

    def test_completion_after_import(self):
        uri = self.uri("src/scratch.charmi")
        text = "import \nimport net.\nimport util.\nimport net.http.client.\n"
        self.c.open(uri, text)

        def labels(line: int, ch: int) -> dict:
            r = self.c.request("textDocument/completion", self.c.pos(uri, line, ch))
            return {it["label"]: it.get("detail", "") for it in r["items"]}

        top = labels(0, 7)
        for name in ("util", "net", "shapes", "main", "std"):
            self.assertIn(name, top)
        self.assertNotIn("fn", top)  # no keywords in an import path
        self.assertEqual(labels(1, 11).get("http"), "package net.http")
        items = labels(2, 12)
        self.assertEqual(items.get("helper"), "function")
        self.assertEqual(items.get("Point"), "struct")
        self.assertIn("*", items)
        self.assertNotIn("private_thing", items)
        self.assertIn("get", labels(3, 23))
        self.c.notify("textDocument/didClose", {"textDocument": {"uri": uri}})

    def test_completion_offers_only_visible_items_of_unloaded_modules(self):
        def labels(rel: str, text: str, line: int, ch: int) -> list[str]:
            uri = self.uri(rel)
            self.c.open(uri, text)
            r = self.c.request("textDocument/completion", self.c.pos(uri, line, ch))
            self.c.notify("textDocument/didClose", {"textDocument": {"uri": uri}})
            return sorted(it["label"] for it in r["items"])

        # Outside package `bank` its `pub(package)` fn is not offered (N007
        # if chosen); inside the package it is; private items never are.
        self.assertEqual(labels("src/scratch2.charmi", "import bank.vault.\n", 0, 18), ["*", "Box"])
        self.assertEqual(labels("src/bank/scratch3.charmi", "package bank\nimport bank.vault.\n", 1, 18),
                         ["*", "Box", "audit"])
        self.assertNotIn("match", labels("src/scratch4.charmi", "import \n", 0, 7))

    def test_non_entry_module_and_open_dependencies(self):
        lib = self.uri("src/lib.charmi")
        self.assertEqual(self.c.open(lib, self.texts["src/lib.charmi"]), [])  # not the entry: no T013
        # An unsaved edit of util is what main sees, and editing util
        # re-checks main.
        util = self.uri("src/util.charmi")
        self.c.open(util, self.texts["src/util.charmi"])
        self.c.drain()
        broken = self.texts["src/util.charmi"].replace("pub fn helper", "fn helper")
        self.c.notify("textDocument/didChange", {"textDocument": {"uri": util, "version": 2},
                                                 "contentChanges": [{"text": broken}]})
        diags = self.c.diagnostics_for(self.main)
        self.assertEqual([d["code"] for d in diags], ["N007"], diags)
        self.c.notify("textDocument/didChange", {"textDocument": {"uri": util, "version": 3},
                                                 "contentChanges": [{"text": self.texts["src/util.charmi"]}]})
        self.assertEqual(self.c.diagnostics_for(self.main), [])
        for u in (lib, util):
            self.c.notify("textDocument/didClose", {"textDocument": {"uri": u}})

    def test_package_line_is_checked(self):
        uri = self.uri("src/net/http/wrong.charmi")
        diags = self.c.open(uri, "package net\n\npub fn f() i32 { 0 }\n")
        self.assertEqual([(d["code"], d["range"]["start"]["line"]) for d in diags], [("N010", 0)])
        self.c.notify("textDocument/didClose", {"textDocument": {"uri": uri}})


if __name__ == "__main__":
    unittest.main()
