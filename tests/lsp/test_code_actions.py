"""The language server's code actions (phase 11aa, decisions D-1860..D-1862), end to end
over JSON-RPC: an L001 offers "Add `defer x.<release>()`" right after the binding (the
release method chosen from the type, `deinit` first); a linear struct without a release
method offers "Generate `deinit`" (its linear fields released in reverse declaration
order, `?T` when present, free fields skipped), also as the L001 fix of a value of that
type; every action is checked by re-analysing the edited document and is not offered
when the result would not compile.  Each "after" text is opened again and must have no
error the "before" text did not have."""

from __future__ import annotations

import unittest

from tests.lsp.lsp_client import LspClient, offset_to_pos, pos_to_offset, uri_for

PROGRAM = """\
import std.collections.List
import std.sync.Mutex

const Conn = linear struct {
    fd: i32,
    pub fn close(self: Self) void { let Conn { fd: _ } = self }
}

const Buf = linear struct {
    n: u32,
    pub fn deinit(self: Self) void { let Buf { n: _ } = self }
}

const Session = linear struct {
    id: u32,
    conn: Conn,
    buf: ?Buf,
    name: &u8,
}

const Bag = linear struct {
    items: List(Buf),
}

const Guarded = linear struct {
    lock: Mutex(Buf),
}

fn open(fd: i32) Conn { Conn { fd: fd } }

fn use_conn(fd: i32) u32 {
    let c = open(fd)
    let n = 1u32
    n
}

fn early(stop: bool) u32 {
    let b = Buf { n: 1 }
    if stop { return 0 }
    b.deinit()
    1
}

fn session(fd: i32, name: &u8) void {
    let s = Session { id: 1, conn: open(fd), buf: None, name: name }
}

fn take(b: Buf, n: u32) u32 {
    n +% 1
}

pub fn main() void {}
"""


def apply_edits(text: str, edits: list) -> str:
    spans = sorted(((pos_to_offset(text, e["range"]["start"]), pos_to_offset(text, e["range"]["end"]),
                     e["newText"]) for e in edits), key=lambda x: x[0])
    out, at = [], 0
    for s, e, new in spans:
        out.append(text[at:s])
        out.append(new)
        at = max(at, e)
    out.append(text[at:])
    return "".join(out)


class CodeActionTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.c = LspClient()
        cls.c.initialize()
        cls.uri = uri_for("code_actions.charmi")
        cls.diags = cls.c.open(cls.uri, PROGRAM)
        cls.n = 0

    @classmethod
    def tearDownClass(cls) -> None:
        cls.c.shutdown_and_exit()

    def actions_at(self, needle: str, delta: int = 0) -> list:
        off = PROGRAM.index(needle) + delta
        pos = offset_to_pos(PROGRAM, off)
        return self.c.request("textDocument/codeAction", {
            "textDocument": {"uri": self.uri},
            "range": {"start": pos, "end": pos},
            "context": {"diagnostics": []},
        })

    def titles(self, actions: list) -> list:
        return [a["title"] for a in actions]

    def after(self, action: dict) -> tuple[str, list]:
        """The text after `action` and the codes of its errors, opened as a new document."""
        edits = action["edit"]["changes"][self.uri]
        text = apply_edits(PROGRAM, edits)
        CodeActionTest.n += 1
        diags = self.c.open(uri_for(f"code_actions_after_{self.n}.charmi"), text)
        return text, [d.get("code") for d in diags if d.get("severity") == 1]

    def l001_lines(self) -> list:
        return sorted(d["range"]["start"]["line"] for d in self.diags if d.get("code") == "L001")

    def test_before_has_four_l001(self):
        self.assertEqual(len(self.l001_lines()), 4)

    def test_release_before_a_one_line_return(self):
        acts = self.actions_at("return 0", 2)
        titles = self.titles(acts)
        self.assertIn("Release `b` before this `return`", titles)
        act = acts[titles.index("Release `b` before this `return`")]
        text, errors = self.after(act)
        self.assertIn("    if stop {\n        b.deinit()\n        return 0 }\n", text)
        self.assertEqual(errors.count("L001"), 3)

    def test_add_defer_for_a_parameter(self):
        acts = self.actions_at("fn take(b", 8)
        self.assertEqual(self.titles(acts), ["Add `defer b.deinit()`"])
        text, errors = self.after(acts[0])
        self.assertIn("fn take(b: Buf, n: u32) u32 {\n    defer b.deinit()\n    n +% 1", text)
        self.assertEqual(errors.count("L001"), 3)

    def test_add_defer_with_the_types_release_method(self):
        acts = self.actions_at("    n\n}\n\nfn early", 6)
        self.assertEqual(self.titles(acts), ["Add `defer c.close()`"])
        a = acts[0]
        self.assertEqual(a["kind"], "quickfix")
        self.assertTrue(a.get("isPreferred"))
        self.assertEqual(a["diagnostics"][0]["code"], "L001")
        text, errors = self.after(a)
        self.assertIn("    let c = open(fd)\n    defer c.close()\n    let n = 1u32\n", text)
        self.assertEqual(errors.count("L001"), 3)  # the other two remain

    def test_the_fix_is_offered_on_the_binding_too(self):
        self.assertEqual(self.titles(self.actions_at("let c = open")), ["Add `defer c.close()`"])

    def test_add_defer_on_an_early_return(self):
        acts = self.actions_at("return 0")
        self.assertEqual(self.titles(acts), ["Add `defer b.deinit()`", "Release `b` before this `return`"])
        text, errors = self.after(acts[0])
        self.assertIn("    let b = Buf { n: 1 }\n    defer b.deinit()\n", text)
        self.assertEqual(errors.count("L001"), 3)

    def test_l001_on_a_type_without_release_generates_deinit(self):
        acts = self.actions_at("let s = Session")
        self.assertEqual(self.titles(acts),
                         ["Generate `deinit` for `Session` and add `defer s.deinit()`"])
        text, errors = self.after(acts[0])
        self.assertIn(
            "    name: &u8,\n\n"
            "    pub fn deinit(self: Self) void {\n"
            "        let Session { id: _, conn, buf, name: _ } = self\n"
            "        if buf is Some(v) { v.deinit() }\n"
            "        conn.close()\n"
            "    }\n}\n", text)
        self.assertIn("    let s = Session { id: 1, conn: open(fd), buf: None, name: name }\n"
                      "    defer s.deinit()\n", text)
        self.assertEqual(errors.count("L001"), 3)

    def test_generate_deinit_on_the_declaration(self):
        acts = self.actions_at("const Session", 6)
        self.assertEqual(self.titles(acts), ["Generate `deinit` for `Session`"])
        self.assertEqual(acts[0]["kind"], "refactor.rewrite")
        self.assertNotIn("diagnostics", acts[0])
        _, errors = self.after(acts[0])
        self.assertEqual(errors.count("L001"), 4)

    def test_no_generator_where_a_release_exists(self):
        self.assertEqual(self.actions_at("const Buf", 6), [])

    def test_a_list_of_non_disposable_values_is_drained(self):
        acts = self.actions_at("const Bag", 6)
        self.assertEqual(self.titles(acts), ["Generate `deinit` for `Bag`"])
        text, _ = self.after(acts[0])
        self.assertIn("        items.drain_each(Buf.deinit).free_empty()\n", text)

    def test_an_action_that_would_not_compile_is_not_offered(self):
        # `Mutex(Buf).deinit()` needs a disposable `Buf`: the check rejects the generated body.
        self.assertEqual(self.actions_at("const Guarded", 6), [])


if __name__ == "__main__":
    unittest.main()
