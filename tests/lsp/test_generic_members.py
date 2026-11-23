"""The language server and members of a generic type's instance (`xs.as_slice()` on a `List(u16)`): definition,
references and completion resolve them to the declaration in the type constructor's source, std's (`List`, `Map`,
`Deque`, whose bodies end with `return linear struct { .. }`) or the document's own.

    uv run python -m unittest tests.lsp.test_generic_members
"""

from __future__ import annotations

import os
import unittest

from tests.lsp.lsp_client import LspClient, find, uri_for

PROGRAM = """\
import std.collections.Deque
import std.collections.List
import std.collections.Map

fn Pair(comptime T: type) type {
    comptime if not T.copyable { @compile_error("Pair(T) copies T") }
    return struct {
        a: T,
        b: T,
        pub fn sum(self: &Self) T { self.a +% self.b }
        pub fn of(x: T) Self { Self { a: x, b: x } }
    }
}

fn twin(comptime T: type, x: T) Pair(T) { Pair(T).of(x) }

fn total(xs: &List(u16), m: &Map(u32, u8), d: &Deque(u8), p: Pair(u8)) usize {
    let s = xs.as_slice()
    var t: usize = s.len +% xs.len() +% m.len() +% d.len()
    if m.contains(&1) { t = t +% 1 }
    for w in xs { t = t +% (w as usize) }
    t = t +% (twin(u8, 2).sum() as usize) +% (Pair(u8).of(3).sum() as usize)
    t +% (p.sum() as usize) +% (p.a as usize)
}

pub fn main() i32 { 0 }
"""

# `List` is declared in std/collections.charmi; `Deque` and `Map` in its parts (the std split).
COLLECTIONS = os.path.join("std", "collections.charmi")
SEQ = os.path.join("std", "collections", "seq.charmi")
MAP = os.path.join("std", "collections", "map.charmi")


def read(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


class GenericMembersTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.c = LspClient()
        cls.c.initialize()
        cls.uri = uri_for("generic_members.charmi")
        cls.diags = cls.c.open(cls.uri, PROGRAM)

    @classmethod
    def tearDownClass(cls):
        code = cls.c.shutdown_and_exit()
        assert code == 0, code

    def definition(self, needle, delta=0):
        line, ch = find(PROGRAM, needle, 0, delta)
        return self.c.request("textDocument/definition", self.c.pos(self.uri, line, ch))

    def assert_std(self, needle, delta, target, nth=0, path=COLLECTIONS):
        """Definition on needle+delta opens std file `path` at the nth `target`."""
        r = self.definition(needle, delta)
        self.assertEqual(len(r or []), 1, r)
        self.assertTrue(r[0]["uri"].endswith("/" + path.replace(os.sep, "/")), r)
        line, _ = find(read(path), target, nth)
        self.assertEqual(r[0]["range"]["start"]["line"], line, r)

    def assert_local(self, needle, delta, target):
        r = self.definition(needle, delta)
        self.assertEqual(len(r or []), 1, r)
        self.assertEqual(r[0]["uri"], self.uri)
        line, ch = find(PROGRAM, target)
        self.assertEqual(r[0]["range"]["start"], {"line": line, "character": ch})

    def test_clean(self):
        self.assertEqual(self.diags, [])

    def test_list_method(self):
        self.assert_std("xs.as_slice", 3, "pub fn as_slice(self: &Self) []T {")

    def test_list_map_deque_len(self):
        # Each receiver's `len` is the first one in the file that declares its type constructor.
        for recv, path in (("xs", COLLECTIONS), ("d", SEQ), ("m", MAP)):
            with self.subTest(recv):
                self.assert_std(f"{recv}.len()", len(recv) + 1, "pub fn len(self: &Self) usize", path=path)

    def test_map_method(self):
        self.assert_std("m.contains", 2, "pub fn contains(self: &Self, k: &K) bool", path=MAP)

    def test_for_on_list(self):
        self.assert_std("for w in", 0, "pub fn as_slice(self: &Self) []T {")

    def test_own_generic_with_return(self):
        self.assert_local("p.sum()", 2, "sum(self")
        self.assert_local("p.a as", 2, "a: T")

    def test_references_to_own_generic_member(self):
        line, ch = find(PROGRAM, "sum(self")
        refs = self.c.request("textDocument/references", {**self.c.pos(self.uri, line, ch),
                                                          "context": {"includeDeclaration": True}})
        self.assertEqual(len(refs), 4, refs)

    def test_references_through_a_generic_result(self):
        # `of`, a member of the type `Pair` makes, named on its instances (`Pair(T).of`, `Pair(u8).of`); the
        # test above counts `sum` on a generic function's result (`twin(u8, 2).sum()`) too.
        line, ch = find(PROGRAM, "of(x: T)")
        refs = self.c.request("textDocument/references", {**self.c.pos(self.uri, line, ch),
                                                          "context": {"includeDeclaration": True}})
        self.assertEqual(len(refs), 3, refs)

    def test_completion_on_instance(self):
        line, ch = find(PROGRAM, "xs.as_slice", 0, 3)
        r = self.c.request("textDocument/completion", self.c.pos(self.uri, line, ch))
        labels = [i["label"] for i in (r["items"] if isinstance(r, dict) else r)]
        for want in ("as_slice", "len", "push"):
            self.assertIn(want, labels)


if __name__ == "__main__":
    unittest.main()
