"""The language server inside a package (phase 2.1, spec 7.6), end to end:
definition, hover and references across the modules of a package,
completion of module paths and item names after ``import``, diagnostics
of modules that are not the entry module, and open documents seen by the
documents that import them (overlay).  Phase 6e: std.compress's docs on
hover, completion of its five modules after ``import std.compress.`` and
no diagnostics for its files (``CompressFeatureTest``)."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest
import urllib.parse

from tests import compiler as _compiler
from tests import gitrepo
from tests.lsp.lsp_client import Doc, LspClient, charmc_check, find, uri_for

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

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
        self.c.sync()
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



EMBED_FILES = {
    "charmi.toml": '[package]\nname = "embeds"\n',
    "src/data/t.txt": "abc",
    "src/main.charmi": """\
        import lib.m

        const T = @embed_file("data/t.txt")
        comptime {
            comptime if T.len != 3 { @compile_error("t.txt must hold 3 bytes") }
        }

        pub fn main() i32 { (T.len +% m.K).truncate(i32) }
        """,
    "src/lib/m.charmi": """\
        package lib

        pub const K: usize = 1
        pub const ESCAPES = @embed_file("../../../outside.txt")
        """,
    # Reads files (an import) but embeds none.
    "src/other.charmi": """\
        import lib.m

        pub fn k() usize { m.K }
        """,
    # Phase 4i (decisions D-206): `data/` beside `src/` and the manifest,
    # inside the package directory.
    "data/table.txt": "a,1\nb,2\n",
    "src/beside.charmi": """\
        const TABLE = @embed_file("../data/table.txt")
        const MANIFEST = @embed_file("../charmi.toml")
        comptime {
            comptime if TABLE.len != 8 { @compile_error("table.txt must hold 8 bytes") }
        }

        pub fn rows() usize { TABLE.len +% MANIFEST.len }
        """,
}


class EmbedPackageTest(unittest.TestCase):
    """Phase 4d (decisions D-167; phase 4i, D-206): C004 at a path leaving the package (also
    in a module that is not the entry), embedded files watched through
    `client/registerCapability`, and a change on disk re-checking exactly
    the documents that embed the file -- read from disk, never from an
    open document's text."""

    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix="charmi-lsp-embed-pkg-"))
        self.texts: dict[str, str] = {}
        for rel, text in EMBED_FILES.items():
            path = os.path.join(self.tmp, rel)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            body = textwrap.dedent(text)
            self.texts[rel] = body
            with open(path, "w", encoding="utf-8") as f:
                f.write(body)
        self.c = LspClient()
        caps = {"workspace": {"didChangeWatchedFiles": {"dynamicRegistration": True,
                                                        "relativePatternSupport": True}}}
        self.c.initialize(capabilities=caps)

    def tearDown(self):
        code = self.c.shutdown_and_exit()
        shutil.rmtree(self.tmp, ignore_errors=True)
        self.assertEqual(code, 0)

    def uri(self, rel: str) -> str:
        return uri_of(os.path.join(self.tmp, rel))

    def test_c004_in_a_library_module(self):
        diags = self.c.open(self.uri("src/lib/m.charmi"), self.texts["src/lib/m.charmi"])
        self.assertEqual([(d["code"], d["range"]["start"]["line"]) for d in diags], [("C004", 3)], diags)
        self.assertIn("leaves the package", diags[0]["message"])
        # The same (code, span) as `charmc check` of the package's entry.
        cd = charmc_check(os.path.join(self.tmp, "src/main.charmi"), cwd=self.tmp)
        mine = [(code, line - 1, col - 1) for (p, line, col, sev, code, _m) in cd
                if p.endswith("m.charmi") and sev in ("error", "warning")]
        theirs = [(d["code"], d["range"]["start"]["line"], d["range"]["start"]["character"]) for d in diags]
        self.assertEqual(mine, theirs)

    def test_data_beside_src(self):
        # Phase 4i (decisions D-206): a file beside `src/` is embedded, its
        # watcher's base is its own directory, hover and definition reach it,
        # and a change on disk re-checks the document.
        uri = self.uri("src/beside.charmi")
        text = self.texts["src/beside.charmi"]
        self.assertEqual(self.c.open(uri, text), [])
        reg = self.c.wait_notification("client/registerCapability")
        watchers = reg["registrations"][0]["registerOptions"]["watchers"]
        self.assertEqual(watchers, [{"globPattern": {"baseUri": self.uri("data"), "pattern": "table.txt"}},
                                    {"globPattern": {"baseUri": uri_of(self.tmp), "pattern": "charmi.toml"}}])
        line, ch = find(text, "@embed_file(\"../data", 0, 3)
        h = hover_text(self.c.request("textDocument/hover", self.c.pos(uri, line, ch)))
        self.assertIn("&[8]u8", h)
        self.assertIn("table.txt", h)
        line, ch = find(text, "../data/table.txt", 0, 2)
        d = self.c.request("textDocument/definition", self.c.pos(uri, line, ch))
        self.assertEqual(d[0]["uri"], self.uri("data/table.txt"))
        with open(os.path.join(self.tmp, "data/table.txt"), "w") as f:
            f.write("a,1\n")
        self.c.notify("workspace/didChangeWatchedFiles", {"changes": [{"uri": self.uri("data/table.txt"),
                                                                       "type": 2}]})
        self.assertEqual([d["code"] for d in self.c.diagnostics_for(uri)], ["C011"])

    def test_watched_change_rechecks_exactly_the_embedding_documents(self):
        main = self.uri("src/main.charmi")
        other = self.uri("src/other.charmi")
        # main's analysis loads lib/m.charmi, whose C004 it reports too.
        self.assertEqual([d["code"] for d in self.c.open(main, self.texts["src/main.charmi"])], ["C004"])
        reg = self.c.wait_notification("client/registerCapability")
        self.assertEqual(reg["registrations"][0]["method"], "workspace/didChangeWatchedFiles")
        watchers = reg["registrations"][0]["registerOptions"]["watchers"]
        self.assertEqual(watchers, [{"globPattern": {"baseUri": self.uri("src/data"), "pattern": "t.txt"}}])
        self.c.open(other, self.texts["src/other.charmi"])
        # An open document of the embedded file whose text differs from the
        # disk: the embedding is read from disk, as `charmc check` would.
        data_uri = self.uri("src/data/t.txt")
        self.c.notify("textDocument/didOpen", {"textDocument": {"uri": data_uri, "languageId": "plaintext",
                                                                "version": 1, "text": "abcdef"}})
        self.c.change(main, 2, [{"text": self.texts["src/main.charmi"] + "\n"}])
        self.assertEqual([d["code"] for d in self.c.diagnostics_for(main, 2)], ["C004"])
        self.c.notify("textDocument/didClose", {"textDocument": {"uri": data_uri}})
        self.c.sync()
        with open(os.path.join(self.tmp, "src/data/t.txt"), "w") as f:
            f.write("abcd")
        self.c.notify("workspace/didChangeWatchedFiles", {"changes": [{"uri": data_uri, "type": 2}]})
        diags = self.c.diagnostics_for(main)
        self.assertEqual(sorted(d["code"] for d in diags), ["C004", "C011"], diags)
        self.c.sync()
        others = [n for n in self.c.notifications if n.get("method") == "textDocument/publishDiagnostics"
                  and n["params"]["uri"] == other]
        self.assertEqual(others, [])  # other.charmi embeds nothing: not re-checked
        with open(os.path.join(self.tmp, "src/data/t.txt"), "w") as f:
            f.write("xyz")
        self.c.notify("workspace/didChangeWatchedFiles", {"changes": [{"uri": data_uri, "type": 2}]})
        self.assertEqual([d["code"] for d in self.c.diagnostics_for(main)], ["C004"])


class EmbedGlobTest(unittest.TestCase):
    """Review 4d #11 (D-169): LSP glob patterns have no escape, so an
    embedded file whose name holds a glob metacharacter is watched through
    a wider pattern (`*` in its directory, or `DIR/**` without
    `relativePatternSupport`), and a change of it still re-checks the
    document; other files there do not."""

    TEXT = 'const A = @embed_file("t[1].txt")\nconst B = @embed_file("plain.txt")\n\n' \
           'pub fn main() i32 { (A.len +% B.len).truncate(i32) }\n'

    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix="charmi-lsp-embed-glob-"))
        for name, data in (("t[1].txt", "abc"), ("t1.txt", "decoy"), ("plain.txt", "p")):
            with open(os.path.join(self.tmp, name), "w") as f:
                f.write(data)
        self.path = os.path.join(self.tmp, "main.charmi")
        with open(self.path, "w") as f:
            f.write(self.TEXT)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def start(self, relative: bool) -> LspClient:
        c = LspClient()
        caps = {"workspace": {"didChangeWatchedFiles": {"dynamicRegistration": True,
                                                        "relativePatternSupport": relative}}}
        c.initialize(capabilities=caps)
        return c

    def test_relative_patterns(self):
        c = self.start(True)
        uri = uri_of(self.path)
        self.assertEqual(c.open(uri, self.TEXT), [])
        reg = c.wait_notification("client/registerCapability")
        watchers = reg["registrations"][0]["registerOptions"]["watchers"]
        base = uri_of(self.tmp)
        self.assertEqual(watchers, [{"globPattern": {"baseUri": base, "pattern": "*"}},
                                    {"globPattern": {"baseUri": base, "pattern": "plain.txt"}}])
        # Another file of the directory: nothing to re-check.
        c.sync()

        def published() -> int:
            return len([n for n in c.notifications if n.get("method") == "textDocument/publishDiagnostics"
                        and n["params"]["uri"] == uri])

        before = published()
        c.notify("workspace/didChangeWatchedFiles", {"changes": [{"uri": uri_of(os.path.join(self.tmp, "t1.txt")),
                                                                  "type": 2}]})
        c.sync()
        self.assertEqual(published(), before)
        with open(os.path.join(self.tmp, "t[1].txt"), "w") as f:
            f.write("much longer now")
        c.notify("workspace/didChangeWatchedFiles", {"changes": [{"uri": uri_of(os.path.join(self.tmp, "t[1].txt")),
                                                                  "type": 2}]})
        self.assertEqual(c.diagnostics_for(uri), [])
        h = c.request("textDocument/hover", c.pos(uri, 0, 12))
        self.assertIn("&[15]u8", hover_text(h))
        self.assertEqual(c.shutdown_and_exit(), 0)

    def test_absolute_patterns(self):
        c = self.start(False)
        self.assertEqual(c.open(uri_of(self.path), self.TEXT), [])
        reg = c.wait_notification("client/registerCapability")
        watchers = reg["registrations"][0]["registerOptions"]["watchers"]
        self.assertEqual(watchers, [{"globPattern": self.tmp + "/**"},
                                    {"globPattern": os.path.join(self.tmp, "plain.txt")}])
        self.assertEqual(c.shutdown_and_exit(), 0)


COMPRESS_PROGRAM = """\
import std.collections.List
import std.compress.zlib
import std.heap

pub fn main() i32 {
    var out = List(u8).init(heap.page())
    let r = zlib.decompress("", &mut out, 10)
    out.deinit()
    match r {
        Ok(_) => 0,
        Err(_) => 1,
    }
}
"""


def hover_text(result) -> str:
    if result is None:
        return ""
    contents = result["contents"]
    if isinstance(contents, dict):
        return contents.get("value", "")
    return str(contents)


class CompressFeatureTest(unittest.TestCase):
    """Phase 6e (decisions D-361..D-366): hover on `zlib.decompress` shows its
    `///` docs, completion after `import std.compress.` lists the five
    modules, and opening any std/compress file publishes no diagnostics."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.c = LspClient()
        cls.c.initialize()
        cls.uri = uri_for("compress_demo.charmi")
        cls.diags = cls.c.open(cls.uri, COMPRESS_PROGRAM)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.c.shutdown_and_exit()

    def test_no_diagnostics(self):
        self.assertEqual(self.diags, [])

    def test_hover_shows_docs(self):
        line, ch = find(COMPRESS_PROGRAM, "zlib.decompress", 0, 6)
        h = hover_text(self.c.request("textDocument/hover", self.c.pos(self.uri, line, ch)))
        self.assertIn("decompress", h)
        self.assertIn("Decodes the zlib stream", h)
        line, ch = find(COMPRESS_PROGRAM, "zlib.decompress", 0, 6)
        r = self.c.request("textDocument/definition", self.c.pos(self.uri, line, ch))
        self.assertEqual(len(r), 1, r)
        self.assertTrue(r[0]["uri"].endswith("/std/compress/zlib.charmi"), r)

    def test_completion_lists_the_five_modules(self):
        text = COMPRESS_PROGRAM.replace("import std.compress.zlib\n", "import std.compress.\n")
        self.c.change(self.uri, 10, [{"text": text}])
        self.c.diagnostics_for(self.uri, 10)
        try:
            line, ch = find(text, "import std.compress.", 0, len("import std.compress."))
            r = self.c.request("textDocument/completion", self.c.pos(self.uri, line, ch))
            labels = sorted(i["label"] for i in r["items"] if i["label"] != "*")
            for m in ("adler32", "deflate", "gzip", "inflate", "zlib"):
                self.assertIn(m, labels)
        finally:
            self.c.change(self.uri, 11, [{"text": COMPRESS_PROGRAM}])
            self.c.diagnostics_for(self.uri, 11)

    def test_opening_std_compress_files(self):
        for rel in ("std/compress.charmi", "std/compress/inflate.charmi", "std/compress/deflate.charmi",
                    "std/compress/zlib.charmi", "std/compress/gzip.charmi", "std/compress/adler32.charmi"):
            path = os.path.join(ROOT, rel)
            with open(path, encoding="utf-8") as f:
                text = f.read()
            self.assertEqual(self.c.open("file://" + path, text), [], rel)


DEP_FILES = {
    "ws/app/charmi.toml": '''[package]
name = "app"
version = "0.1.0"

[dependencies]
util = { path = "../deps/util" }
''',
    "ws/app/src/main.charmi": """\
        import util.math

        pub fn main() i32 { math.dbl(4) }
        """,
    "ws/deps/util/charmi.toml": '''[package]
name = "util"
version = "1.0.0"
''',
    "ws/deps/util/src/math.charmi": """\
        import helper

        /// Doubles.
        pub fn dbl(x: i32) i32 { helper.twice(x) }
        """,
    "ws/deps/util/src/helper.charmi": """\
        pub fn twice(x: i32) i32 { x *% 2 }
        """,
    # A dev-dependency imported by a file of tests/ (D-429).
    "devapp/charmi.toml": '''[package]
name = "devapp"
version = "0.1.0"

[dev-dependencies]
checks = { path = "checks" }
''',
    "devapp/src/main.charmi": "pub fn main() i32 { 0 }\n",
    "devapp/tests/t1.charmi": """\
        import checks.eq

        test "t1" { eq.same(1, 1) }
        """,
    "devapp/checks/charmi.toml": '''[package]
name = "checks"
version = "1.0.0"
''',
    "devapp/checks/src/eq.charmi": """\
        pub fn same(a: i32, b: i32) void { if a != b { } }
        """,
    # A package of the cache: no lock of its own, a git dependency.
    "cached/gl-0123456789ab/charmi.toml": '''[package]
name = "gl"
version = "0.1.0"

[dependencies]
other = { git = "file:///nowhere.git", tag = "v1" }
''',
    "cached/gl-0123456789ab/.charmi-pkg": "charmi-pkg 1\nurl file:///x\ncommit " + "0" * 40 + "\nhash sha256:0\n",
    "cached/gl-0123456789ab/src/g.charmi": """\
        pub fn f() i32 { 1 }
        """,
    # An app with a git dependency and no lock.
    "unlocked/charmi.toml": '''[package]
name = "unlocked"
version = "0.1.0"

[dependencies]
gl = { git = "file:///nowhere.git", tag = "v1" }
''',
    "unlocked/src/main.charmi": "pub fn main() i32 { 0 }\n",
    # A name collision.
    "clash/charmi.toml": '''[package]
name = "clash"
version = "0.1.0"

[dependencies]
util = { path = "../ws/deps/util" }
''',
    "clash/src/main.charmi": "pub fn main() i32 { 0 }\n",
    "clash/src/util.charmi": "pub fn x() i32 { 0 }\n",
}


class DependencyPackageTest(unittest.TestCase):
    """Phase 7a (decisions D-424): dependencies in the language server.
    Documents are analyzed with the package's dependencies, offline and
    read-only; D008 / D009 are published on the document; a document of a
    path dependency is analyzed in the enclosing package's graph, in the
    dependency's view; a package of the cache is analyzed alone with D009
    suppressed; the manifests, the lock and the dependencies' modules are
    watched, and a change re-checks the open documents."""

    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix="charmi-lsp-deps-"))
        self.texts: dict[str, str] = {}
        for rel, text in DEP_FILES.items():
            path = os.path.join(self.tmp, rel)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            body = textwrap.dedent(text)
            self.texts[rel] = body
            with open(path, "w", encoding="utf-8") as f:
                f.write(body)
        self.c = LspClient()
        caps = {"workspace": {"didChangeWatchedFiles": {"dynamicRegistration": True,
                                                        "relativePatternSupport": True}}}
        self.c.initialize(capabilities=caps)

    def tearDown(self):
        code = self.c.shutdown_and_exit()
        shutil.rmtree(self.tmp, ignore_errors=True)
        self.assertEqual(code, 0)

    def uri(self, rel: str) -> str:
        return uri_of(os.path.join(self.tmp, rel))

    def test_a_root_document_sees_its_dependencies(self):
        uri = self.uri("ws/app/src/main.charmi")
        text = self.texts["ws/app/src/main.charmi"]
        self.assertEqual(self.c.open(uri, text), [])
        line, ch = find(text, "dbl(4", 0, 1)
        r = self.c.request("textDocument/definition", self.c.pos(uri, line, ch))
        self.assertEqual(r[0]["uri"], self.uri("ws/deps/util/src/math.charmi"))
        h = hover_text(self.c.request("textDocument/hover", self.c.pos(uri, line, ch)))
        self.assertIn("fn dbl(x: i32) i32", h)
        # Completion after `import ` offers the dependency's name, not its modules.
        self.c.change(uri, 2, [{"text": "import \nimport util.\n"}])
        self.c.diagnostics_for(uri, 2)
        r = self.c.request("textDocument/completion", self.c.pos(uri, 0, 7))
        labels = [i["label"] for i in r["items"]]
        self.assertIn("util", labels)
        self.assertIn("std", labels)
        self.assertNotIn("math", labels)
        r = self.c.request("textDocument/completion", self.c.pos(uri, 1, 12))
        labels = [i["label"] for i in r["items"]]
        self.assertEqual(sorted(labels), ["*", "helper", "math"])

    def test_a_dependency_document_is_analyzed_in_the_workspace_graph(self):
        uri = self.uri("ws/deps/util/src/math.charmi")
        text = self.texts["ws/deps/util/src/math.charmi"]
        diags = self.c.open(uri, text)
        self.assertEqual(diags, [])  # `import helper` resolves in the dependency's own view
        # A dependency module that imports a module of the root package is an error.
        self.c.change(uri, 2, [{"text": "import main\n" + text}])
        diags = self.c.diagnostics_for(uri, 2)
        self.assertEqual([d["code"] for d in diags], ["N009"])

    def test_a_tests_document_sees_the_dev_dependencies(self):
        uri = self.uri("devapp/tests/t1.charmi")
        self.assertEqual(self.c.open(uri, self.texts["devapp/tests/t1.charmi"]), [])

    def test_a_dependency_document_reports_recursion_in_its_pub_functions(self):
        # The open document is analyzed as a library: its `pub` functions
        # are run-time roots even in a dependency (D-429).
        uri = self.uri("devapp/checks/src/eq.charmi")
        text = self.texts["devapp/checks/src/eq.charmi"]
        self.assertEqual(self.c.open(uri, text), [])
        self.c.change(uri, 2, [{"text": text + "pub fn spin(x: i32) i32 { spin(x) }\n"}])
        diags = self.c.diagnostics_for(uri, 2)
        self.assertEqual([d["code"] for d in diags], ["P006"], diags)

    def test_d008_and_d009_are_published_on_the_document(self):
        uri = self.uri("clash/src/main.charmi")
        diags = self.c.open(uri, self.texts["clash/src/main.charmi"])
        self.assertEqual([d["code"] for d in diags], ["D008"], diags)
        self.assertIn("util", diags[0]["message"])
        uri = self.uri("unlocked/src/main.charmi")
        diags = self.c.open(uri, self.texts["unlocked/src/main.charmi"])
        self.assertEqual([d["code"] for d in diags], ["D009"], diags)

    def test_a_cached_package_is_analyzed_alone_without_d009(self):
        uri = self.uri("cached/gl-0123456789ab/src/g.charmi")
        diags = self.c.open(uri, self.texts["cached/gl-0123456789ab/src/g.charmi"])
        self.assertEqual(diags, [])

    def test_package_files_are_watched_and_a_change_rechecks(self):
        main = self.uri("ws/app/src/main.charmi")
        self.assertEqual(self.c.open(main, self.texts["ws/app/src/main.charmi"]), [])
        reg = self.c.wait_notification("client/registerCapability")
        watchers = reg["registrations"][0]["registerOptions"]["watchers"]
        patterns = sorted((w["globPattern"]["baseUri"], w["globPattern"]["pattern"]) for w in watchers)
        for rel, name in (("ws/app", "charmi.toml"), ("ws/app", "charmi.lock"), ("ws/deps/util", "charmi.toml"),
                          ("ws/deps/util/src", "math.charmi"), ("ws/deps/util/src", "helper.charmi")):
            self.assertIn((self.uri(rel), name), patterns)
        # Edit a dependency's module on disk and report the change: the open document is re-checked.
        with open(os.path.join(self.tmp, "ws/deps/util/src/math.charmi"), "w", encoding="utf-8") as f:
            f.write("import helper\n\npub fn other(x: i32) i32 { helper.twice(x) }\n")
        self.c.notify("workspace/didChangeWatchedFiles",
                      {"changes": [{"uri": self.uri("ws/deps/util/src/math.charmi"), "type": 2}]})
        diags = self.c.diagnostics_for(main)
        self.assertEqual([d["code"] for d in diags], ["N001"], diags)
        # A change of the dependency manifest too.
        with open(os.path.join(self.tmp, "ws/deps/util/src/math.charmi"), "w", encoding="utf-8") as f:
            f.write(self.texts["ws/deps/util/src/math.charmi"])
        self.c.notify("workspace/didChangeWatchedFiles",
                      {"changes": [{"uri": self.uri("ws/deps/util/src/math.charmi"), "type": 2}]})
        self.assertEqual(self.c.diagnostics_for(main), [])
        with open(os.path.join(self.tmp, "ws/deps/util/charmi.toml"), "w", encoding="utf-8") as f:
            # (a missing version is 0.0.0 since D-2020; a package that depends on itself is D008)
            f.write('[package]\nname = "util"\nversion = "1.0.0"\n\n[dependencies]\nutil = { path = "." }\n')
        self.c.notify("workspace/didChangeWatchedFiles",
                      {"changes": [{"uri": self.uri("ws/deps/util/charmi.toml"), "type": 2}]})
        diags = self.c.diagnostics_for(main)
        self.assertEqual([d["code"] for d in diags], ["D008"], diags)


if __name__ == "__main__":
    unittest.main()


STATIC_CRYPTO_FILES = {
    "charmi.toml": '[package]\nname = "staticcrypto"\n\n[build]\nstatic = true\n\n[dependencies]\n'
                   'crypto = { path = "' + os.path.join(ROOT, "packages", "crypto") + '" }\n',
    "src/main.charmi": """\
        import std.crypto.aead
        import crypto.rsa.RsaPublicKey
        import wrapper

        pub fn main() i32 { wrapper.f() }
        """,
    "src/wrapper.charmi": """\
        import std.crypto.aead

        pub fn f() i32 {
            match aead.Key(aead.Algo.Aes256Gcm).from_bytes(&([7u8] ** 32)) {
                Ok(g) => {
                    g.deinit()
                    0
                },
                Err(_) => 1,
            }
        }
        """,
}


@unittest.skipUnless(sys.platform.startswith("linux"), "static executables are Linux-only (decisions D-447)")
class StaticCryptoTest(unittest.TestCase):
    """Phase 7e (decisions D-459): `std.crypto.aead` and the package `crypto`'s `rsa` are available in
    static builds, so a package with `[build] static = true` that imports them
    -- in the entry module, as an item import, in another module -- shows no
    diagnostic (phase 7d reported D012 at each import)."""

    def test_no_diagnostic_for_crypto_imports_in_a_static_package(self):
        tmp = os.path.realpath(tempfile.mkdtemp(prefix="charmi-lsp-static-crypto-"))
        c = LspClient()
        try:
            texts = {}
            for rel, text in STATIC_CRYPTO_FILES.items():
                path = os.path.join(tmp, rel)
                os.makedirs(os.path.dirname(path), exist_ok=True)
                texts[rel] = textwrap.dedent(text)
                with open(path, "w", encoding="utf-8") as f:
                    f.write(texts[rel])
            c.initialize()
            for rel in ("src/main.charmi", "src/wrapper.charmi"):
                diags = c.open(uri_of(os.path.join(tmp, rel)), texts[rel])
                self.assertEqual(diags, [], (rel, diags))
        finally:
            c.shutdown_and_exit()
            shutil.rmtree(tmp, ignore_errors=True)


@unittest.skipUnless(gitrepo.HAVE_GIT, "git is not installed")
class LockedGitDepNavigationTest(unittest.TestCase):
    """Phase 12g item 16: go-to-definition, hover, and import completion across
    locked git dependencies (package cache and `vendor/`), including reverse-DNS
    package id imports."""

    def test_definition_hover_and_completion_through_lock_cache_and_vendor(self):
        tmp = os.path.realpath(tempfile.mkdtemp(prefix="charmi-lsp-gitdep-"))
        home = os.path.join(tmp, "home")
        cache = os.path.join(home, ".cache")
        repos = os.path.join(tmp, "repos")
        app = os.path.join(tmp, "app")
        bin_dir = os.path.join(tmp, "bin")
        os.makedirs(home)
        os.makedirs(repos)
        os.makedirs(os.path.join(app, "src"))
        os.makedirs(bin_dir)
        try:
            repo = gitrepo.Repo(repos, "foo_http")
            repo.commit(
                {
                    "charmi.toml": '[package]\nname = "http"\nversion = "1.0.0"\nid = "com.github.foo.http"\n',
                    "src/client.charmi": (
                        "/// Sends an HTTP probe.\n"
                        "pub fn probe() i32 { 7 }\n"
                    ),
                },
                "v1.0.0",
                "v1.0.0",
            )
            repo.push()

            gh_url = "https://github.com/foo/http"
            real_git = shutil.which("git")
            assert real_git is not None
            git_wrap = os.path.join(bin_dir, "git")
            with open(git_wrap, "w", encoding="utf-8") as f:
                f.write(
                    f"#!{sys.executable}\n"
                    "import os, sys\n"
                    f"REAL = {real_git!r}\n"
                    f"URL = {gh_url!r}\n"
                    f"TARGET = {repo.url!r}\n"
                    "argv = [REAL]\n"
                    "for a in sys.argv[1:]:\n"
                    "    if a in (URL, URL + '.git', URL + '/', URL + '.git/'):\n"
                    "        argv.append(TARGET)\n"
                    "    else:\n"
                    "        argv.append(a)\n"
                    "os.execv(REAL, argv)\n"
                )
            os.chmod(git_wrap, 0o755)

            with open(os.path.join(app, "charmi.toml"), "w", encoding="utf-8") as f:
                f.write(f'[package]\nname = "app"\n\n[dependencies]\nhttp = "{gh_url}@v1.0.0"\n')
            main_src = textwrap.dedent("""\
                import http.client
                import com.github.foo.http.client as rclient

                pub fn main() i32 {
                    client.probe() +% rclient.probe()
                }
                """)
            main_path = os.path.join(app, "src", "main.charmi")
            with open(main_path, "w", encoding="utf-8") as f:
                f.write(main_src)

            env = dict(os.environ)
            env["HOME"] = home
            env["XDG_CACHE_HOME"] = cache
            env["CHARMI_ALLOW_HOSTS"] = "github.com,file"
            env["PATH"] = bin_dir + os.pathsep + env.get("PATH", "")

            r = subprocess.run(
                [*_compiler.command(), "fetch"],
                cwd=app,
                env=env,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=120,
            )
            self.assertEqual(r.returncode, 0, r.stderr)

            # 1. LSP navigation through charmi.lock + package cache (no git needed).
            lsp_env = dict(os.environ)
            lsp_env["HOME"] = home
            lsp_env["XDG_CACHE_HOME"] = cache
            c = LspClient(env=lsp_env, cwd=app)
            try:
                c.initialize()
                d = Doc(c, "src/main.charmi", main_src, uri=uri_of(main_path))
                self.assertEqual(d.diagnostics, [], d.diagnostics)

                # Definition on `probe()` from local key AND from reverse-DNS import.
                locs1 = d.definition(d.at("probe() +%"))
                locs2 = d.definition(d.at("probe()", nth=1))
                self.assertTrue(locs1 and locs1[0][0].endswith("/src/client.charmi"), locs1)
                self.assertEqual(locs1[0][1], 1)
                self.assertEqual(locs1, locs2)

                # Definition on `client` module in `import com.github.foo.http.client`.
                mod_locs = d.definition(d.at("client as rclient"))
                self.assertTrue(mod_locs and mod_locs[0][0].endswith("/src/client.charmi"), mod_locs)

                # Hover on `rclient.probe` includes doc comment from cached dep.
                hv = d.hover(d.at("probe()", nth=1))
                self.assertIsNotNone(hv)
                self.assertIn("Sends an HTTP probe.", hv[0])

                # Completion of reverse-DNS import prefix segments (`com.` -> `github`).
                c.change(d.uri, 2, [{"text": "import com.\n" + main_src}])
                d.text = "import com.\n" + main_src
                labels = {item["label"] for item in d.completion(len("import com."))}
                self.assertIn("github", labels)
            finally:
                c.shutdown_and_exit()

            # 2. Vendor + delete package cache: LSP resolves into `vendor/http/src/client.charmi`.
            rv = subprocess.run(
                [*_compiler.command(), "vendor"],
                cwd=app,
                env=env,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=120,
            )
            self.assertEqual(rv.returncode, 0, rv.stderr)
            gitrepo.rmtree_force(cache)

            c2 = LspClient(env=lsp_env, cwd=app)
            try:
                c2.initialize()
                d2 = Doc(c2, "src/main.charmi", main_src, uri=uri_of(main_path))
                self.assertEqual(d2.diagnostics, [], d2.diagnostics)
                vlocs = d2.definition(d2.at("probe()", nth=1))
                expected_vendor = uri_of(os.path.join(app, "vendor", "http", "src", "client.charmi"))
                self.assertEqual(vlocs[0][0], expected_vendor, vlocs)
                vhv = d2.hover(d2.at("probe()", nth=1))
                self.assertIsNotNone(vhv)
                self.assertIn("Sends an HTTP probe.", vhv[0])
            finally:
                c2.shutdown_and_exit()
        finally:
            gitrepo.rmtree_force(tmp)
