"""Generated `deinit` for a `Map` of linear values (phase 11aa item 7, D-2276): the values
are released by draining the map (`for (_, v) in m.drain() { v.deinit() } |> _.free_empty()`),
and a struct holding a type whose only release is fallible (`close() E!void`) gets no
generated `deinit` (D-2277: a body that propagates the first error would leak the other
fields, and one that collects errors needs an error union the editor cannot name).  The
"after" text is opened again and must compile."""

from __future__ import annotations

import unittest

from tests.lsp.lsp_client import LspClient, offset_to_pos, uri_for
from tests.lsp.test_code_actions import apply_edits

PROGRAM = """\
import std.collections.Map

const E = enum { Bad }

const Conn = linear struct {
    fd: i32,
    pub fn close(self: Self) E!void {
        let Conn { fd: _ } = self
        Ok()
    }
}

const Msg = linear struct {
    id: u32,
}

const Hub = linear struct {
    name: u32,
    by_id: Map(u32, Msg),
}

const Holder = linear struct {
    conn: Conn,
    n: u32,
}

const Key = linear struct {
    n: u32,
    pub fn close(self: Self) void { let Key { n: _ } = self }
}

const Bad = linear struct {
    name: u32,
    m: Map(Key, Msg),
}

pub fn main() void {}
"""

HUB_DEINIT = """\
    by_id: Map(u32, Msg),

    pub fn deinit(self: Self) void {
        let Hub { name: _, by_id } = self
        for (_, v) in by_id.drain() { v.deinit() } |> _.free_empty()
    }
}
"""


class MapDrainTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.c = LspClient()
        cls.c.initialize()
        cls.uri = uri_for("code_actions_deinit_map.charmi")
        cls.diags = cls.c.open(cls.uri, PROGRAM)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.c.shutdown_and_exit()

    def actions_at(self, needle: str, delta: int = 0) -> list:
        pos = offset_to_pos(PROGRAM, PROGRAM.index(needle) + delta)
        return self.c.request("textDocument/codeAction", {
            "textDocument": {"uri": self.uri}, "range": {"start": pos, "end": pos},
            "context": {"diagnostics": []}})

    def test_before_compiles_but_for_the_linear_key(self):
        self.assertEqual([d.get("code") for d in self.diags if d.get("severity") == 1], ["C0005"])

    def test_map_keyed_by_a_linear_type_gets_no_deinit(self):
        self.assertEqual(self.actions_at("const Bad", 6), [])

    def test_element_of_a_container_is_declared_disposable(self):
        # `Msg` is a map value: `insert` / `push` need `DISPOSABLE` (else C0005 after the fix).
        acts = self.actions_at("const Hub", 6)
        text = apply_edits(PROGRAM, acts[0]["edit"]["changes"][self.uri])
        self.assertIn("    id: u32,\n\n    pub const DISPOSABLE = true\n\n    pub fn deinit", text)

    def test_map_of_linear_values_is_drained(self):
        acts = self.actions_at("const Hub", 6)
        self.assertEqual(acts[0]["title"], "Generate `deinit` for `Hub` and `Msg`")
        text = apply_edits(PROGRAM, acts[0]["edit"]["changes"][self.uri])
        self.assertIn(HUB_DEINIT, text)
        diags = self.c.open(uri_for("code_actions_deinit_map_after.charmi"), text)
        self.assertEqual([d.get("code") for d in diags if d.get("severity") == 1], ["C0005"])  # `Bad`'s key stays

    def test_fallible_release_gets_fallible_generated_deinit(self):
        acts = self.actions_at("const Holder", 6)
        self.assertIn("Generate `deinit` for `Holder`", [a["title"] for a in acts])
        act = [a for a in acts if a["title"] == "Generate `deinit` for `Holder`"][0]
        text = apply_edits(PROGRAM, act["edit"]["changes"][self.uri])
        self.assertIn(
            "    pub fn deinit(self: Self) !void {\n"
            "        let Holder { conn, n: _ } = self\n"
            "        let _r0 = conn.close()\n"
            "        _r0?\n"
            "        Ok()\n"
            "    }\n",
            text,
        )


if __name__ == "__main__":
    unittest.main()
