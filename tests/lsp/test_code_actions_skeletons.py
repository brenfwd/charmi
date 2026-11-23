"""Protocol method skeletons (phase 11aa item 4): C0005 quick fixes and declaration-header
generators for `format` (`Format`), `eq` (`HasEq`), `hash`+`eql` (`Hashable`), and `wire_decode` /
`wire_encode` (`std.wire`), each with placeholder bodies (`placeholders: true`, never applied by
`charmc fix`)."""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest

from tests.lsp.lsp_client import LspClient, offset_to_pos, uri_for
from tests.lsp.test_code_actions import apply_edits

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
import compiler  # noqa: E402

PROGRAM = """\
import std.collections.Hashable
import std.str
import std.testing
import std.wire

const Item = struct {
    id: u32,
}

const Msg = enum {
    Ping,
    Pong(u32),
}

pub fn main() void {}
"""


class SkeletonsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.c = LspClient()
        cls.c.initialize()
        cls.uri = uri_for("code_actions_skeletons.charmi")
        cls.diags = cls.c.open(cls.uri, PROGRAM)
        cls.n = 0

    @classmethod
    def tearDownClass(cls) -> None:
        cls.c.shutdown_and_exit()

    def actions_at(self, src: str, uri: str, needle: str, delta: int = 0) -> list:
        pos = offset_to_pos(src, src.index(needle) + delta)
        return self.c.request("textDocument/codeAction", {
            "textDocument": {"uri": uri}, "range": {"start": pos, "end": pos},
            "context": {"diagnostics": []}})

    def compile_check(self, text: str) -> list:
        SkeletonsTest.n += 1
        diags = self.c.open(uri_for(f"code_actions_skeletons_after_{self.n}.charmi"), text)
        return [d.get("code") for d in diags if d.get("severity") == 1]

    def test_c0005_format_skeleton_with_import(self):
        src = (
            "import std.str\n\n"
            "const Box = struct { x: u32 }\n\n"
            "fn f() usize {\n"
            "    str.fmt(\"{}\", Box { x: 1 }).len()\n"
            "}\n"
            "pub fn main() void {}\n"
        )
        uri = uri_for("skel_format.charmi")
        self.c.open(uri, src)
        acts = self.actions_at(src, uri, "str.fmt", 2)
        titles = [a["title"] for a in acts]
        self.assertEqual(titles, ["Add `format` to `Box` (placeholder body)"])
        self.assertFalse(acts[0].get("isPreferred"))
        after = apply_edits(src, acts[0]["edit"]["changes"][uri])
        self.assertIn("import std.io\n", after)
        self.assertIn("pub fn format(self: &Self, w: dyn io.Writer) io.IoError!void { w.write_all(\"\") }", after)
        self.assertEqual(self.compile_check(after), [])

    def test_c0005_eq_and_hash_skeletons(self):
        src = (
            "import std.collections.Map\n"
            "import std.heap\n"
            "import std.testing\n\n"
            "const Key = struct {\n    k: u32,\n}\n\n"
            "fn f() !void {\n"
            "    let a = Key { k: 1 }\n    let b = Key { k: 1 }\n"
            "    testing.expect_eq(a, b)?\n"
            "    var m = Map(Key, u32).init(heap.page())\n    defer m.deinit()\n"
            "    let _ = m.insert(a, 1)?\n"
            "    Ok()\n"
            "}\n"
            "pub fn main() void {}\n"
        )
        uri = uri_for("skel_eq_hash.charmi")
        self.c.open(uri, src)
        acts_eq = self.actions_at(src, uri, "expect_eq(a", 2)
        self.assertEqual([a["title"] for a in acts_eq], ["Add `eq` to `Key` (placeholder body)"])
        after_eq = apply_edits(src, acts_eq[0]["edit"]["changes"][uri])
        self.assertIn("pub fn eq(self: &Self, other: &Self) bool { false }", after_eq)

        uri2 = uri_for("skel_eq_hash_2.charmi")
        self.c.open(uri2, after_eq)
        acts_hash = self.actions_at(after_eq, uri2, "const Key", 7)
        self.assertEqual([a["title"] for a in acts_hash], ["Add `hash` and `eql` to `Key` (placeholder bodies)"])
        after_all = apply_edits(after_eq, acts_hash[0]["edit"]["changes"][uri2])
        self.assertIn("pub fn hash(self: &Self) u64 { 0 }", after_all)
        self.assertIn("pub fn eql(self: &Self, other: &Self) bool { false }", after_all)
        self.assertEqual(self.compile_check(after_all), [])

    def test_c0005_wire_skeleton_on_payload_enum(self):
        src = (
            "import std.wire\n\n"
            "const Msg = enum {\n    Ping,\n    Data(u32),\n}\n\n"
            "const P: wire.Protocol = wire.Protocol {\n"
            "    endian: wire.Endian.Big,\n"
            "    varint: wire.VarKind.LEB_LENIENT,\n"
            "    bools: wire.Bools.Strict,\n"
            "    prefix: wire.Prefix.Varint,\n"
            "    max_len: 1024,\n"
            "}\n\n"
            "fn f(d: []u8) wire.Error!Msg {\n"
            "    wire.decode(P, Msg, d)\n"
            "}\n"
            "pub fn main() void {}\n"
        )
        uri = uri_for("skel_wire.charmi")
        self.c.open(uri, src)
        acts = self.actions_at(src, uri, "wire.decode(P, Msg", 5)
        self.assertEqual([a["title"] for a in acts],
                         ["Add `wire_decode` and `wire_encode` to `Msg` (placeholder bodies)"])
        after = apply_edits(src, acts[0]["edit"]["changes"][uri])
        self.assertIn(
            "    pub fn wire_decode(\n"
            "        comptime proto: wire.Protocol,\n"
            "        r: &mut wire.In,\n"
            "        data: []u8,\n"
            "        cx: wire.Ctx,\n"
            "    ) wire.Error!Self { loop {} }",
            after,
        )
        self.assertIn(
            "    pub fn wire_encode(\n"
            "        self: &Self,\n"
            "        comptime proto: wire.Protocol,\n"
            "        out: &mut wire.Out,\n"
            "        cx: wire.Ctx,\n"
            "    ) wire.Error!void { Ok() }",
            after,
        )
        self.assertEqual(self.compile_check(after), [])

    def test_header_skeleton_generators_and_charmc_fix_ignores_placeholders(self):
        acts = self.actions_at(PROGRAM, self.uri, "const Item", 7)
        titles = [a["title"] for a in acts]
        self.assertIn("Add `wire_decode` and `wire_encode` to `Item` (placeholder bodies)", titles)
        self.assertIn("Add `format` to `Item` (placeholder body)", titles)
        self.assertIn("Add `eq` to `Item` (placeholder body)", titles)
        self.assertIn("Add `hash` and `eql` to `Item` (placeholder bodies)", titles)
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "skel.charmi")
            with open(path, "w") as f:
                f.write(PROGRAM)
            r = subprocess.run([compiler.charmc_binary(), "fix", "--dry-run", path], capture_output=True, text=True,
                               timeout=300)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn("would apply 0 fixes to", r.stderr)


if __name__ == "__main__":
    unittest.main()
