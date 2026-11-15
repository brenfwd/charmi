"""The language server and user annotations (phase 11q, D-1760): the program
checks clean, the name of `@json` is a reference to its struct type (hover
shows it, go-to-definition reaches it), names in an annotation's arguments are
indexed, and the formatter keeps a field's annotations on its line.  Unit 2:
completion inside `@A(` offers `A`'s fields, and after `.` the variants of the
field's enum type.  Dotted names (`@json.field(..)`, D-1760): each part is a
reference (the module, then its struct type), and completion works inside
`@json.field(` and after `@json.`.  Annotations on enum variants (D-3311): hover
and completion as on a field.  Annotation types (D-3016): hover on
`@annotation` explains the marker, and completion after `@` offers the
module's marked structs (not its other types)."""

from __future__ import annotations

import unittest

from tests.lsp.lsp_client import LspClient, find, uri_for
from tests.lsp.test_features import hover_text

PROGRAM = """\
import std.meta.annotation

/// The JSON key of a field.
@annotation
pub const json = struct { name: ?[]u8, skip: bool }

const KEY: []u8 = "enforcesSecureChat"

pub const Kind = enum { Varint, Fixed }

/// How a field is encoded.
@annotation
pub const wire = struct { kind: Kind, max: ?u32 }

@json(name = "status")
pub const Status = struct {
    @json(name = KEY) pub enforces_secure_chat: bool,
    pub max_players: u32,
    @wire(.Varint, max = 5) pub protocol: u32,
}

pub const Mode = enum {
    @json(name = "fast") Fast,
    Slow,
}

pub fn main() i32 {
    let j = comptime annotation.of_field(Status, "enforces_secure_chat", json)
    if j.is_some() { 0 } else { 1 }
}

pub const tag = json
"""


class AnnotationsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.c = LspClient()
        cls.c.initialize()
        cls.uri = uri_for("annotations.charmi")
        cls.diags = cls.c.open(cls.uri, PROGRAM)

    @classmethod
    def tearDownClass(cls):
        assert cls.c.shutdown_and_exit() == 0

    def at(self, needle: str, nth: int = 0, delta: int = 0):
        line, ch = find(PROGRAM, needle, nth, delta)
        return self.c.pos(self.uri, line, ch)

    def test_clean(self):
        self.assertEqual(self.diags, [])

    def test_hover_on_annotation_name(self):
        h = hover_text(self.c.request("textDocument/hover", self.at("@json(name = KEY)", 0, 2)))
        self.assertIn("json", h)
        self.assertIn("The JSON key of a field.", h)

    def test_definition_of_annotation_name(self):
        r = self.c.request("textDocument/definition", self.at("@json(name = \"status\")", 0, 2))
        loc = r[0] if isinstance(r, list) else r
        line, _ = find(PROGRAM, "pub const json")
        self.assertEqual(loc["range"]["start"]["line"], line)

    def test_definition_in_annotation_argument(self):
        r = self.c.request("textDocument/definition", self.at("= KEY)", 0, 3))
        loc = r[0] if isinstance(r, list) else r
        line, _ = find(PROGRAM, "const KEY")
        self.assertEqual(loc["range"]["start"]["line"], line)

    def completion_labels(self, needle: str, delta: int) -> list[str]:
        r = self.c.request("textDocument/completion", self.at(needle, 0, delta))
        items = r["items"] if isinstance(r, dict) else r
        return [i["label"] for i in items]

    def test_completion_of_annotation_fields(self):
        labels = self.completion_labels("@json(name = KEY)", len("@json("))
        self.assertEqual(labels[:2], ["name", "skip"])

    def test_hover_on_variant_annotation(self):
        h = hover_text(self.c.request("textDocument/hover", self.at("@json(name = \"fast\")", 0, 2)))
        self.assertIn("The JSON key of a field.", h)

    def test_completion_in_variant_annotation(self):
        labels = self.completion_labels("@json(name = \"fast\")", len("@json("))
        self.assertEqual(labels[:2], ["name", "skip"])

    def test_hover_on_annotation_marker(self):
        h = hover_text(self.c.request("textDocument/hover", self.at("@annotation\npub const json", 0, 2)))
        self.assertIn("marks a struct as an annotation type", h)

    def test_completion_offers_annotation_types(self):
        labels = self.completion_labels("@json(name = KEY)", 1)
        self.assertIn("json", labels)
        self.assertIn("wire", labels)
        self.assertIn("annotation", labels)
        self.assertIn("tag", labels)  # a constant aliasing an annotation type
        self.assertNotIn("Status", labels)
        self.assertNotIn("Mode", labels)

    def test_completion_of_positional_enum_argument(self):
        labels = self.completion_labels("@wire(.Varint", len("@wire(."))
        self.assertIn("Varint", labels)
        self.assertIn("Fixed", labels)


DOTTED = """\
import std.json

pub const Status = struct {
    @json.field(name = "enforcesSecureChat") pub enforces_secure_chat: bool,
    @json.field(skip = true) pub cached: ?u64,
}

pub fn main() i32 {
    let s = Status { enforces_secure_chat: false, cached: None }
    if s.enforces_secure_chat { 1 } else { 0 }
}
"""


class DottedAnnotationsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.c = LspClient()
        cls.c.initialize()
        cls.uri = uri_for("dotted_annotations.charmi")
        cls.diags = cls.c.open(cls.uri, DOTTED)

    @classmethod
    def tearDownClass(cls):
        assert cls.c.shutdown_and_exit() == 0

    def at(self, needle: str, nth: int = 0, delta: int = 0):
        line, ch = find(DOTTED, needle, nth, delta)
        return self.c.pos(self.uri, line, ch)

    def definition(self, needle: str, delta: int):
        r = self.c.request("textDocument/definition", self.at(needle, 0, delta))
        return r[0] if isinstance(r, list) else r

    def test_clean(self):
        self.assertEqual(self.diags, [])

    def test_hover_on_type_part(self):
        h = hover_text(self.c.request("textDocument/hover", self.at("@json.field(name", 0, len("@json.f"))))
        self.assertIn("field", h)
        self.assertIn("The annotation on a struct field", h)

    def test_definition_of_type_part(self):
        loc = self.definition("@json.field(skip", len("@json.f"))
        self.assertTrue(loc["uri"].endswith("std/json.charmi"), loc["uri"])

    def test_definition_of_module_part(self):
        loc = self.definition("@json.field(skip", len("@js"))
        self.assertTrue(loc["uri"].endswith("std/json.charmi"), loc["uri"])

    def test_completion_of_fields(self):
        r = self.c.request("textDocument/completion", self.at("@json.field(name", 0, len("@json.field(")))
        items = r["items"] if isinstance(r, dict) else r
        self.assertEqual([i["label"] for i in items][:2], ["name", "skip"])

    def test_completion_after_module(self):
        r = self.c.request("textDocument/completion", self.at("@json.field(skip", 0, len("@json.")))
        items = r["items"] if isinstance(r, dict) else r
        self.assertIn("field", [i["label"] for i in items])


if __name__ == "__main__":
    unittest.main()
