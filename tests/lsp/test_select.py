"""The language server and the `select` statement (decision select-syntax-a): `select` and `biased` are `keyword`
semantic tokens (contextual: a variable named `select` is not), hover on a receive arm's binding shows the
channel's element type, definition on its use goes to the binding, and a missing `closed()` arm is the T0807
`charmc check` reports."""

from __future__ import annotations

import unittest

from tests.lsp.lsp_client import LspClient, find, uri_for

PROGRAM = """\
import std.sync.Channel

pub fn main(env: Env) !void {
    defer env.finish()
    var ch = Channel(u64).init(env.allocator(), 2)?
    defer ch.deinit()
    let (tx, rx) = ch.split()
    var r = rx
    defer r.close()
    tx.seal()
    var total: u64 = 0
    loop {
        select biased {
            let got = r.recv() => { total +%= got },
            r.closed() => break,
        }
    }
    let select: u64 = total
    _ = select
    Ok({})
}
"""

BAD = """\
import std.sync.Receiver

fn f(r: &mut Receiver(u8)) void {
    select {
        let _ = r.recv() => {},
        else => {},
    }
}

pub fn main() void {}
"""

KEYWORD = 13  # the index of "keyword" in the server's token legend


def hover_text(result) -> str:
    if result is None:
        return ""
    c = result["contents"]
    return c["value"] if isinstance(c, dict) else str(c)


class SelectTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.c = LspClient()
        cls.c.initialize()
        cls.uri = uri_for("sel.charmi")
        cls.diags = cls.c.open(cls.uri, PROGRAM)

    @classmethod
    def tearDownClass(cls):
        code = cls.c.shutdown_and_exit()
        assert code == 0, code

    def keywords(self) -> list[tuple[int, int, int]]:
        data = self.c.request("textDocument/semanticTokens/full", {"textDocument": {"uri": self.uri}})["data"]
        out = []
        line = ch = 0
        for i in range(0, len(data), 5):
            dl, dc, n, t, _m = data[i:i + 5]
            line += dl
            ch = dc if dl else ch + dc
            if t == KEYWORD:
                out.append((line, ch, n))
        return out

    def test_clean(self):
        self.assertEqual(self.diags, [])

    def test_keywords(self):
        kws = self.keywords()
        sl, sc = find(PROGRAM, "select biased")
        self.assertIn((sl, sc, 6), kws)
        self.assertIn((sl, sc + 7, 6), kws)
        vl, vc = find(PROGRAM, "select: u64")
        self.assertNotIn((vl, vc, 6), kws)

    def test_hover_and_definition_of_binding(self):
        line, ch = find(PROGRAM, "got =")
        self.assertIn("u64", hover_text(self.c.request("textDocument/hover", self.c.pos(self.uri, line, ch))))
        ul, uc = find(PROGRAM, "got }")
        r = self.c.request("textDocument/definition", self.c.pos(self.uri, ul, uc))
        self.assertEqual(len(r), 1, r)
        self.assertEqual(r[0]["range"]["start"], {"line": line, "character": ch})

    def test_missing_closed_arm_is_t0807(self):
        diags = self.c.open(uri_for("bad.charmi"), BAD)
        self.assertIn("T0807", [d.get("code") for d in diags])


if __name__ == "__main__":
    unittest.main()
