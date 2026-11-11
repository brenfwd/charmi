"""Item-5 refactor (phase 11aa, D-1866): an `errdefer x.deinit()` whose call is also written as a
statement at the exits after it becomes one `defer`, and those statements go.  Not offered with no
such statement (the `defer` would change what runs on success), nor where the checker (D-1862)
rejects the result."""

from __future__ import annotations

import unittest

from tests.lsp.lsp_client import LspClient, offset_to_pos, uri_for
from tests.lsp.test_code_actions import apply_edits

PROGRAM = """\
const Buf = linear struct {
    n: u32,
    pub fn deinit(self: Self) void { let Buf { n: _ } = self }
}

const Oops = enum { Bad }

fn make() Buf { Buf { n: 1 } }

fn step(n: u32) Oops!u32 {
    if n == 0 { Err(Oops.Bad) } else { Ok(n) }
}

fn tidy(n: u32) Oops!u32 {
    let b = make()
    errdefer b.deinit()
    let k = step(n)?
    b.deinit()
    Ok(k)
}

fn commented(n: u32) Oops!u32 {
    let b = make()
    errdefer b.deinit()
    let k = step(n)?
    b.deinit() // release it
    Ok(k)
}

fn moved(n: u32) Oops!Buf {
    let b = make()
    errdefer b.deinit()
    step(n)?
    Ok(b)
}

pub fn main() void {}
"""

TITLE = "Replace `errdefer` and the releases after it with one `defer`"


class ErrdeferTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.c = LspClient()
        cls.c.initialize()
        cls.uri = uri_for("code_actions_errdefer.charmi")
        cls.diags = cls.c.open(cls.uri, PROGRAM)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.c.shutdown_and_exit()

    def actions_at(self, needle: str, anchor: str = "") -> list:
        base = PROGRAM.index(anchor) if anchor else 0
        pos = offset_to_pos(PROGRAM, PROGRAM.index(needle, base) + 2)
        acts = self.c.request("textDocument/codeAction", {
            "textDocument": {"uri": self.uri}, "range": {"start": pos, "end": pos},
            "context": {"diagnostics": []}})
        return [a for a in acts if a["title"] == TITLE]

    def test_clean(self):
        self.assertEqual([d for d in self.diags if d.get("severity") == 1], [])

    def test_tidy(self):
        acts = self.actions_at("errdefer b.deinit()\n    let k")
        self.assertEqual(len(acts), 1)
        text = apply_edits(PROGRAM, acts[0]["edit"]["changes"][self.uri])
        self.assertIn("    defer b.deinit()\n    let k = step(n)?\n    Ok(k)\n}", text)

    def test_a_comment_on_the_cut_line_is_not_lost(self):
        self.assertEqual(self.actions_at("errdefer", "fn commented"), [])

    def test_moved_out_is_not_offered(self):
        self.assertEqual(self.actions_at("errdefer b.deinit()\n    step"), [])


if __name__ == "__main__":
    unittest.main()
