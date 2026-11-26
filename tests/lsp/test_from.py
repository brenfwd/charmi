"""The language server and `@from`: a program whose error enum lifts two error types
reports no error; hover on a `?` whose error is lifted names the source and the variant ("lifts `IoError` into
`ConnError.Io`"); hover on a `?` over an option whose `None` lifts says "`None` becomes
`ConnError.Closed`"; hover on a `?` over a free hand-back `(IoError, u32)` says it drops the handed-back value
(decisions question-lift); hover on a `?` without a lift explains the operator only; hover on `@from` explains the attribute;
completion after `@` in an enum body offers `from`."""

from __future__ import annotations

import unittest

from tests.lsp.lsp_client import LspClient, find, uri_for

PROGRAM = """\
const IoError = enum { Closed }
const AllocError = enum { OutOfMemory }

const ConnError = enum {
    @from Io(IoError),
    @from(AllocError) OutOfMemory,
    @from(None) Closed,
}

fn read(n: u32) IoError!u32 {
    if n == 0 { return Err(IoError.Closed) }
    Ok(n)
}

fn grow(n: u32) AllocError!u32 { Ok(n) }

fn same(n: u32) ConnError!u32 { Ok(n) }

fn give(n: u32) (IoError, u32)!u32 {
    if n == 0 { return Err((IoError.Closed, n)) }
    Ok(n)
}

fn narrow(n: u64) ConnError!u32 { Ok(u32.try_from(n)?) }

fn step(n: u32) ConnError!u32 {
    let a = read(n)?
    let b = grow(a)?
    let c = same(b)?
    let d = give(c)?
    Ok(d)
}

fn inferred(n: u32) !u32 {
    if n == 1 { return Err(error.Closed) }
    Ok(read(n)?)
}

fn whole(n: u32) ConnError!u32 { Ok(inferred(n)?) }

pub fn main() void {
    let _ = step(1)
}
"""


def hover_text(result) -> str:
    if result is None:
        return ""
    contents = result["contents"]
    if isinstance(contents, dict):
        return contents.get("value", "")
    return str(contents)


class FromFeatureTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.c = LspClient()
        cls.c.initialize()
        cls.uri = uri_for("from_features.charmi")
        cls.diags = cls.c.open(cls.uri, PROGRAM)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.c.shutdown_and_exit()

    def hover(self, needle: str, delta: int = 0) -> str:
        line, ch = find(PROGRAM, needle, 0, delta)
        return hover_text(self.c.request("textDocument/hover", self.c.pos(self.uri, line, ch)))

    def test_no_diagnostics(self):
        self.assertEqual(self.diags, [])

    def test_hover_on_a_lifting_try(self):
        h = self.hover("read(n)?", len("read(n)"))
        self.assertIn("lifts `IoError` into `ConnError.Io`", h)
        h = self.hover("grow(a)?", len("grow(a)"))
        self.assertIn("lifts `AllocError` into `ConnError.OutOfMemory`", h)

    def test_hover_on_an_inferred_set_try(self):
        # `?` lifts an inferred set variant by variant: through a `@from` source, or by name.
        h = self.hover("inferred(n)?", len("inferred(n)"))
        self.assertIn("lifts `inferred.Error", h)
        self.assertIn("into `ConnError`: `Closed` by name", h)

    def test_hover_on_a_free_hand_back_try(self):
        # A free hand-back `(IoError, u32)` propagates `IoError` alone (decisions question-lift).
        h = self.hover("give(c)?", len("give(c)"))
        self.assertIn("drops the value the error hands back and propagates `IoError`", h)
        self.assertIn("lifts `IoError` into `ConnError.Io`", h)

    def test_hover_on_an_option_try(self):
        h = self.hover("try_from(n)?", len("try_from(n)"))
        self.assertIn("`None` becomes `ConnError.Closed` (`@from(None)`)", h)

    def test_hover_on_a_plain_try(self):
        h = self.hover("same(b)?", len("same(b)"))
        self.assertIn("returns early", h)
        self.assertNotIn("lifts", h)
        self.assertNotIn("becomes", h)

    def test_hover_on_the_attribute(self):
        self.assertIn("lift an `E` error into this variant", self.hover("@from Io", 2))

    def test_attribute_completion(self):
        text = PROGRAM.replace("    @from(None) Closed,\n}", "    @\n    @from(None) Closed,\n}")
        self.c.change(self.uri, 2, [{"text": text}])
        try:
            line, ch = find(text, "    @\n", 0, len("    @"))
            r = self.c.request("textDocument/completion", self.c.pos(self.uri, line, ch))
            items = r["items"] if isinstance(r, dict) else r
            self.assertIn("from", [i["label"] for i in items])
        finally:
            self.c.change(self.uri, 3, [{"text": PROGRAM}])
            self.c.diagnostics_for(self.uri, 3)


if __name__ == "__main__":
    unittest.main()
