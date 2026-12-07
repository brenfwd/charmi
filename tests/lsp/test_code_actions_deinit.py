"""The generated `deinit`, end to end over JSON-RPC:
the generator recurses into the linear types of the document that have no release
method (one action, one edit per type), releases an array element by element, drains a
`List` of non-disposable values with `drain_into(T.release)`, and writes an
enum's `deinit` as a `match` with one arm per variant (no `_` arm, which would discard a
linear payload).  Each "after" text is opened again and must compile."""

from __future__ import annotations

import unittest

from tests.lsp.lsp_client import LspClient, offset_to_pos, uri_for
from tests.lsp.test_code_actions import apply_edits

PROGRAM = """\
import std.collections.List

const Buf = linear struct {
    n: u32,
    pub fn deinit(self: Self) void { let Buf { n: _ } = self }
}

const Msg = linear struct {
    id: u32,
}

const Shape = linear enum {
    Empty,
    One(Buf),
    Num(u32),
}

const Session = linear struct {
    id: u32,
    inbox: List(Msg),
    shape: Shape,
    pair: [2]Buf,
    last: ?Msg,
}

pub fn main() void {}
"""

SESSION_DEINIT = """\
    last: ?Msg,

    pub fn deinit(self: Self) void {
        let Session { id: _, inbox, shape, pair, last } = self
        if last is Some(v) { v.deinit() }
        for x in pair { x.deinit() }
        shape.deinit()
        inbox.drain_into(Msg.deinit)
    }
}
"""

MSG_DEINIT = """\
    id: u32,

    pub const DISPOSABLE = true

    pub fn deinit(self: Self) void {
        let Msg { id: _ } = self
    }
}
"""

SHAPE_DEINIT = """\
    Num(u32),

    pub fn deinit(self: Self) void {
        match self {
            .Empty => {},
            .One(x) => x.deinit(),
            .Num(_) => {},
        }
    }
}
"""


class GeneratedDeinitTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.c = LspClient()
        cls.c.initialize()
        cls.uri = uri_for("code_actions_deinit.charmi")
        cls.diags = cls.c.open(cls.uri, PROGRAM)
        cls.n = 0

    @classmethod
    def tearDownClass(cls) -> None:
        cls.c.shutdown_and_exit()

    def actions_at(self, needle: str, delta: int = 0) -> list:
        pos = offset_to_pos(PROGRAM, PROGRAM.index(needle) + delta)
        return self.c.request("textDocument/codeAction", {
            "textDocument": {"uri": self.uri},
            "range": {"start": pos, "end": pos},
            "context": {"diagnostics": []},
        })

    def after(self, action: dict) -> tuple[str, list]:
        text = apply_edits(PROGRAM, action["edit"]["changes"][self.uri])
        GeneratedDeinitTest.n += 1
        diags = self.c.open(uri_for(f"code_actions_deinit_after_{self.n}.charmi"), text)
        return text, [d.get("code") for d in diags if d.get("severity") == 1]

    def test_before_compiles(self):
        self.assertEqual(self.diags, [])

    def test_recursive_generation_is_one_action(self):
        acts = self.actions_at("const Session", 6)
        self.assertEqual([a["title"] for a in acts],
                         ["Generate `deinit` for `Session`, `Msg` and `Shape`"])
        text, errors = self.after(acts[0])
        self.assertEqual(errors, [])
        self.assertIn(SESSION_DEINIT, text)
        self.assertIn(MSG_DEINIT, text)
        self.assertIn(SHAPE_DEINIT, text)

    def test_enum_alone(self):
        acts = self.actions_at("const Shape", 6)
        # (the file-wide action is offered beside it: Msg, Shape and Session all lack a release)
        self.assertEqual([a["title"] for a in acts],
                         ["Generate `deinit` for `Shape`", "Generate `deinit` for every linear type in this file"])
        text, errors = self.after(acts[0])
        self.assertEqual(errors, [])
        self.assertIn(SHAPE_DEINIT, text)


if __name__ == "__main__":
    unittest.main()


REVIEW_PROGRAM = """\
const E = enum { Bad }

const F = linear struct {
    fd: i32,
    pub fn close(self: Self) E!void {
        let F { fd: _ } = self
        Ok()
    }
}

const Slot = linear struct {
    n: u32,
}

fn fill(full: bool) u32 {
    let slot = Slot { n: 1 }
    if full { return 0 }
    1
}

fn keep() u32 {
    let f = F { fd: 3 }
    0
}

const T = linear struct {
    n: u32,
    pub fn deinit(self: Self) void { let T { n: _ } = self }
    pub fn send(self: Self) void { let T { n: _ } = self }
}

fn commented() void {
    let t = T { n: 1 } // the ticket
}

fn one_line() void { let u = T { n: 2 } }

pub fn main() void {}
"""


class ReviewFindingsTest(unittest.TestCase):
    """The ergonomics review of unit 1: a fallible release is never bypassed by a
    generated `deinit`, and a value with two exits gets one action, not two."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.c = LspClient()
        cls.c.initialize()
        cls.uri = uri_for("code_actions_review.charmi")
        cls.diags = cls.c.open(cls.uri, REVIEW_PROGRAM)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.c.shutdown_and_exit()

    def titles_at(self, needle: str, delta: int = 0) -> list:
        pos = offset_to_pos(REVIEW_PROGRAM, REVIEW_PROGRAM.index(needle) + delta)
        acts = self.c.request("textDocument/codeAction", {
            "textDocument": {"uri": self.uri},
            "range": {"start": pos, "end": pos},
            "context": {"diagnostics": []},
        })
        return [a["title"] for a in acts]

    def test_no_generated_deinit_beside_a_fallible_release(self):
        self.assertEqual(self.titles_at("const F", 6), [])
        # a fallible close is not deferred (L0206: a defer must not drop an error): no "Add `defer f.close()`" either
        self.assertEqual(self.titles_at("let f = F"), [])

    def test_deinit_only_and_after_the_comment(self):
        pos = offset_to_pos(REVIEW_PROGRAM, REVIEW_PROGRAM.index("let t = T"))
        acts = self.c.request("textDocument/codeAction", {
            "textDocument": {"uri": self.uri}, "range": {"start": pos, "end": pos},
            "context": {"diagnostics": []}})
        self.assertEqual([a["title"] for a in acts], ["Add `defer t.deinit()`"])
        text = apply_edits(REVIEW_PROGRAM, acts[0]["edit"]["changes"][self.uri])
        self.assertIn("    let t = T { n: 1 } // the ticket\n    defer t.deinit()\n}", text)

    def test_no_defer_inside_a_one_line_block(self):
        self.assertEqual(self.titles_at("let u = T"), [])

    def test_one_action_for_a_value_with_two_exits(self):
        self.assertEqual(self.titles_at("let slot"),
                         ["Generate `deinit` for `Slot` and add `defer slot.deinit()`"])

    def test_one_line_linear_struct(self):
        src = "const Tok = linear struct { id: u32 }\n\npub fn main() void {}\n"
        uri = uri_for("code_actions_deinit_oneline.charmi")
        self.c.open(uri, src)
        pos = offset_to_pos(src, src.index("Tok") + 1)
        acts = self.c.request("textDocument/codeAction", {
            "textDocument": {"uri": uri}, "range": {"start": pos, "end": pos},
            "context": {"diagnostics": []}})
        self.assertEqual([a["title"] for a in acts], ["Generate `deinit` for `Tok`"])
        after = apply_edits(src, acts[0]["edit"]["changes"][uri])
        self.assertIn(
            "const Tok = linear struct {\n    id: u32,\n\n    pub fn deinit(self: Self) void {\n        let Tok { id: _ } = self\n    }\n}\n",
            after,
        )
        diags = self.c.open(uri_for("code_actions_deinit_oneline_after.charmi"), after)
        self.assertEqual([d.get("code") for d in diags if d.get("severity") == 1], [])

    def test_one_line_multi_field_linear_struct(self):
        src = (
            "import std.collections.List\n\n"
            "const OneLine = linear struct { raw: List(u8), len: u32 }\n\n"
            "pub fn main() void {}\n"
        )
        uri = uri_for("code_actions_deinit_oneline2.charmi")
        self.c.open(uri, src)
        pos = offset_to_pos(src, src.index("OneLine") + 1)
        acts = self.c.request("textDocument/codeAction", {
            "textDocument": {"uri": uri}, "range": {"start": pos, "end": pos},
            "context": {"diagnostics": []}})
        self.assertEqual([a["title"] for a in acts], ["Generate `deinit` for `OneLine`"])
        after = apply_edits(src, acts[0]["edit"]["changes"][uri])
        self.assertIn(
            "const OneLine = linear struct {\n"
            "    raw: List(u8),\n"
            "    len: u32,\n\n"
            "    pub fn deinit(self: Self) void {\n"
            "        let OneLine { raw, len: _ } = self\n"
            "        raw.deinit()\n"
            "    }\n"
            "}\n",
            after,
        )
        diags = self.c.open(uri_for("code_actions_deinit_oneline2_after.charmi"), after)
        self.assertEqual([d.get("code") for d in diags if d.get("severity") == 1], [])

    def test_generate_deinit_offered_when_c0005_masked_l0001(self):
        src = (
            "import std.collections.List\n"
            "import std.collections.Map\n"
            "import std.heap\n\n"
            "const Buf = linear struct {\n    bytes: List(u8),\n}\n\n"
            "const Entry = linear struct {\n    payload: Buf,\n}\n\n"
            "const Ledger = linear struct {\n    entries: List(Entry),\n    cache: Map(u32, Buf),\n}\n\n"
            "fn work() !void {\n"
            "    let alloc = heap.page()\n"
            "    var ldg = Ledger { entries: List(Entry).init(alloc), cache: Map(u32, Buf).init(alloc) }\n"
            "    let e = Entry { payload: Buf { bytes: List(u8).init(alloc) } }\n"
            "    ldg.entries.push(e)?\n"
            "    let b = Buf { bytes: List(u8).init(alloc) }\n"
            "    if ldg.cache.insert(1, b)? is Some(old) { old.deinit() }\n"
            "    Ok()\n"
            "}\n\n"
            "pub fn main() void {}\n"
        )
        uri = uri_for("code_actions_deinit_unmask.charmi")
        self.c.open(uri, src)
        pos = offset_to_pos(src, src.index("Ledger") + 1)
        acts = self.c.request("textDocument/codeAction", {
            "textDocument": {"uri": uri}, "range": {"start": pos, "end": pos},
            "context": {"diagnostics": []}})
        titles = [a["title"] for a in acts]
        self.assertIn("Generate `deinit` for `Ledger`, `Buf` and `Entry`", titles)
        chosen = [a for a in acts if a["title"] == "Generate `deinit` for `Ledger`, `Buf` and `Entry`"][0]
        after_gen = apply_edits(src, chosen["edit"]["changes"][uri])
        self.assertIn("pub const DISPOSABLE = true", after_gen)
        # Remaining error is now L0001 on `ldg`; applying `Add defer ldg.deinit()` clears all errors.
        u2 = uri_for("code_actions_deinit_unmask_2.charmi")
        self.c.open(u2, after_gen)
        p2 = offset_to_pos(after_gen, after_gen.index("var ldg") + 4)
        acts2 = self.c.request("textDocument/codeAction", {
            "textDocument": {"uri": u2}, "range": {"start": p2, "end": p2},
            "context": {"diagnostics": []}})
        self.assertEqual([a["title"] for a in acts2], ["Add `defer ldg.deinit()`"])
        after_all = apply_edits(after_gen, acts2[0]["edit"]["changes"][u2])
        diags = self.c.open(uri_for("code_actions_deinit_unmask_3.charmi"), after_all)
        self.assertEqual([d.get("code") for d in diags if d.get("severity") == 1], [])

    def test_generate_deinit_with_meta_release_fields(self):
        src = (
            "import std.collections.List\n"
            "import std.meta\n\n"
            "const Pair = linear struct {\n"
            "    pub first: List(u8),\n"
            "    pub second: List(u8),\n"
            "    pub tag: u32,\n"
            "}\n\n"
            "pub fn main() void {}\n"
        )
        uri = uri_for("code_actions_deinit_meta.charmi")
        self.c.open(uri, src)
        pos = offset_to_pos(src, src.index("Pair") + 1)
        acts = self.c.request("textDocument/codeAction", {
            "textDocument": {"uri": uri}, "range": {"start": pos, "end": pos},
            "context": {"diagnostics": []}})
        titles = [a["title"] for a in acts]
        self.assertIn("Generate `deinit` for `Pair`", titles)
        self.assertIn("Generate `deinit` for `Pair` (`std.meta.release_fields`)", titles)
        meta_act = [a for a in acts if "release_fields" in a["title"]][0]
        after = apply_edits(src, meta_act["edit"]["changes"][uri])
        self.assertIn("meta.release_fields(self)", after)
        diags = self.c.open(uri_for("code_actions_deinit_meta_after.charmi"), after)
        self.assertEqual([d.get("code") for d in diags if d.get("severity") == 1], [])

    def test_generate_deinit_enum_tuple_payloads(self):
        src = (
            "import std.collections.List\n\n"
            "const Item = linear enum {\n"
            "    Empty,\n"
            "    Pair(List(u8), List(u8)),\n"
            "    Mixed(u32, List(u8)),\n"
            "}\n\n"
            "pub fn main() void {}\n"
        )
        uri = uri_for("code_actions_deinit_enum_tuple.charmi")
        self.c.open(uri, src)
        pos = offset_to_pos(src, src.index("Item") + 1)
        acts = self.c.request("textDocument/codeAction", {
            "textDocument": {"uri": uri}, "range": {"start": pos, "end": pos},
            "context": {"diagnostics": []}})
        self.assertEqual([a["title"] for a in acts], ["Generate `deinit` for `Item`"])
        after = apply_edits(src, acts[0]["edit"]["changes"][uri])
        self.assertIn(".Pair(x0, x1) => {", after)
        self.assertIn("x1.deinit()", after)
        self.assertIn("x0.deinit()", after)
        self.assertIn(".Mixed(_, x1) => {", after)
        diags = self.c.open(uri_for("code_actions_deinit_enum_tuple_after.charmi"), after)
        self.assertEqual([d.get("code") for d in diags if d.get("severity") == 1], [])

    def test_generate_deinit_fallible_field_and_enum(self):
        src = (
            "import std.collections.List\n\n"
            "const Port = linear struct {\n"
            "    id: u32,\n"
            "    pub fn close(self: Self) !void {\n"
            "        let Port { id: _ } = self\n"
            "        Ok()\n"
            "    }\n"
            "}\n\n"
            "const Session = linear struct {\n"
            "    buf: List(u8),\n"
            "    port: Port,\n"
            "}\n\n"
            "const Handle = linear enum {\n"
            "    Closed,\n"
            "    Open(Port, List(u8)),\n"
            "}\n\n"
            "pub fn main() void {}\n"
        )
        uri = uri_for("code_actions_deinit_fallible.charmi")
        self.c.open(uri, src)
        pos = offset_to_pos(src, src.index("Session") + 1)
        acts = self.c.request("textDocument/codeAction", {
            "textDocument": {"uri": uri}, "range": {"start": pos, "end": pos},
            "context": {"diagnostics": []}})
        self.assertIn("Generate `deinit` for `Session`", [a["title"] for a in acts])
        session_act = [a for a in acts if a["title"] == "Generate `deinit` for `Session`"][0]
        after_s = apply_edits(src, session_act["edit"]["changes"][uri])
        self.assertIn("pub fn deinit(self: Self) !void {", after_s)
        self.assertIn("let _r0 = port.close()", after_s)
        self.assertIn("buf.deinit()", after_s)
        self.assertIn("_r0?", after_s)
        self.assertIn("Ok()", after_s)
        diags_s = self.c.open(uri_for("code_actions_deinit_fallible_s.charmi"), after_s)
        self.assertEqual([d.get("code") for d in diags_s if d.get("severity") == 1], [])

        u2 = uri_for("code_actions_deinit_fallible_enum.charmi")
        self.c.open(u2, after_s)
        pos2 = offset_to_pos(after_s, after_s.index("Handle") + 1)
        acts2 = self.c.request("textDocument/codeAction", {
            "textDocument": {"uri": u2}, "range": {"start": pos2, "end": pos2},
            "context": {"diagnostics": []}})
        self.assertEqual([a["title"] for a in acts2], ["Generate `deinit` for `Handle`"])
        after_e = apply_edits(after_s, acts2[0]["edit"]["changes"][u2])
        self.assertIn(".Open(x0, x1) => {", after_e)
        diags_e = self.c.open(uri_for("code_actions_deinit_fallible_e.charmi"), after_e)
        self.assertEqual([d.get("code") for d in diags_e if d.get("severity") == 1], [])

    def test_n0004_quick_fix_for_non_disposable_containers(self):
        src = (
            "import std.collections.List\n"
            "import std.collections.Map\n"
            "import std.collections.Slab\n"
            "import std.sync\n\n"
            "const Stack = linear struct {\n"
            "    id: u32,\n"
            "    pub fn burn(self: Self) void { let Stack { id: _ } = self }\n"
            "}\n\n"
            "const Inv = struct {\n"
            "    slots: List(Stack),\n"
            "    bag: Map(u32, Stack),\n"
            "    slab: Slab(Stack),\n"
            "    rx: sync.Rx(Stack),\n"
            "    shared: sync.Shared(sync.Channel(Stack)),\n"
            "}\n\n"
            "fn drop_inv(inv: Inv) void {\n"
            "    inv.deinit()\n"
            "}\n\n"
            "pub fn main() void {}\n"
        )
        uri = uri_for("code_actions_n0004_containers.charmi")
        diags = self.c.open(uri, src)
        self.assertEqual([d.get("code") for d in diags if d.get("severity") == 1], ["N0004"])
        pos = offset_to_pos(src, src.index("inv.deinit()") + 5)
        acts = self.c.request("textDocument/codeAction", {
            "textDocument": {"uri": uri}, "range": {"start": pos, "end": pos},
            "context": {"diagnostics": diags}})
        self.assertEqual([a["title"] for a in acts], ["Generate `deinit` for `Inv`"])
        self.assertEqual(acts[0]["kind"], "quickfix")
        after = apply_edits(src, acts[0]["edit"]["changes"][uri])
        self.assertIn("shared.deinit_with(fn (v) { v.drain_into(Stack.burn) })", after)
        self.assertIn("rx.drain_into(Stack.burn)", after)
        self.assertIn("slab.drain_into(Stack.burn)", after)
        self.assertIn("bag.drain_into(fn (_, v) { v.burn() })", after)
        self.assertIn("slots.drain_into(Stack.burn)", after)
        diags_after = self.c.open(uri_for("code_actions_n0004_containers_after.charmi"), after)
        self.assertEqual([d.get("code") for d in diags_after if d.get("severity") == 1], [])
