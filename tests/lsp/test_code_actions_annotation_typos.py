"""Misspelt annotations and annotation arguments: each error carries a "did you mean" help, and
the quick fix "Change to `..`" rewrites the token (not its `@`) of an unknown argument or annotation type.  (A misplaced `@relese` gets the help only: its fix would not remove the error.)"""

from __future__ import annotations

import unittest

from tests.lsp.lsp_client import LspClient, offset_to_pos, uri_for
from tests.lsp.test_code_actions import apply_edits

PROGRAM = """\
import std.meta.annotation

@annotation
pub const tag = struct { name: ?[]u8 }

const S = struct {
    @tag(nme = "a") pub a: u32,
    @tga(name = "b") pub b: u32,
}

@relese
fn f() void {}

pub fn main() void {}
"""


class AnnotationTypoFixTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.c = LspClient()
        cls.c.initialize()
        cls.uri = uri_for("annotation_typos.charmi")
        cls.diags = cls.c.open(cls.uri, PROGRAM)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.c.shutdown_and_exit()

    def fix(self, needle: str, delta: int) -> tuple[list, str]:
        pos = offset_to_pos(PROGRAM, PROGRAM.index(needle) + delta)
        acts = self.c.request("textDocument/codeAction", {
            "textDocument": {"uri": self.uri},
            "range": {"start": pos, "end": pos},
            "context": {"diagnostics": []},
        })
        acts = [a for a in acts if a["title"].startswith("Change to")]
        text = apply_edits(PROGRAM, acts[0]["edit"]["changes"][self.uri]) if acts else ""
        return [a["title"] for a in acts], text

    def test_unknown_argument(self):
        titles, text = self.fix("nme", 1)
        self.assertEqual(titles, ["Change to `name`"])
        self.assertIn('@tag(name = "a")', text)

    def test_unknown_annotation_type(self):
        titles, text = self.fix("tga", 1)
        self.assertEqual(titles, ["Change to `@tag`"])
        self.assertIn('@tag(name = "b")', text)

    def test_helps(self):
        helps = [d.get("message", "") for d in self.diags]
        self.assertEqual(len([m for m in helps if "relese" in m or "tga" in m or "nme" in m]), 3)


if __name__ == "__main__":
    unittest.main()
