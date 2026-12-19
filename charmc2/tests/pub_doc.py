"""Every `pub` function, constant and variable (top level or a member of a type) has a `///` doc line.

The doc is the comment line right above the declaration, with only attribute lines (`@name(..)`) and
`// fmt-allow` lines between.  A `pub`
field is described by its type's doc and is not an item here.  `pub(test)` and `pub(package)` are not public.

Run: `python3 charmc2/tests/pub_doc.py` (or `./x next lint`); `--list` prints every finding, sema/ included.
"""

from __future__ import annotations

import sys
import unittest

import srckit
from srckit import Files, ct

# True once sema/ has no finding (its list is under "Waiting for the sema owner" in src/lint/TODO.md): the real-tree
# test then covers sema/ too.  `--list` always scans everything.
SEMA_CLEAN = False
# `pub extern "C" unsafe comptime fn NAME`: the tokens from `pub` to the name, at most.
MODIFIER_REACH = 8


def attributes_above(lines: list[str], above: int) -> int:
    """The index of the first line above `above` that is not an attribute or a `// fmt-allow` line.

    An attribute the formatter wrapped (`@cli.arg(` ... `)`) is skipped whole, from its `)` line up to its `@`."""
    while above >= 0:
        line = lines[above].lstrip()
        if line.startswith(("@", "// fmt-allow")):
            above -= 1
        elif line.startswith(")"):
            while above >= 0 and not lines[above].lstrip().startswith("@"):
                above -= 1
            above -= 1
        else:
            break
    return above


def undocumented(rel: str, text: str) -> list[str]:
    """`FILE:LINE: pub fn NAME` for each public declaration with no doc line."""
    lines = text.split("\n")
    tokens = ct.tokenize(text)
    found = []
    for i, tok in enumerate(tokens):
        if tok.text != "pub" or tokens[i + 1].text == "(" or (i and tokens[i - 1].line == tok.line):
            continue
        item = srckit.declaration(tokens, i, min(i + MODIFIER_REACH, len(tokens)))
        if item is None or item.keyword == "let":
            continue
        above = attributes_above(lines, tok.line - 2)
        if above < 0 or not lines[above].lstrip().startswith("///"):
            found.append(f"{rel}:{tok.line}: pub {item.keyword} {item.name}")
    return found


def findings(files: Files) -> list[str]:
    return [line for rel, text in files.items() for line in undocumented(rel, text)]


def main() -> int:
    found = findings(srckit.load())
    for line in found:
        print(line)
    print(f"pub doc: {len(found)} finding(s)" if found else "pub doc: ok")
    return 1 if found else 0


class RealTree(unittest.TestCase):
    def test_every_pub_item_has_a_doc_line(self) -> None:
        self.assertEqual(findings(srckit.in_scope(srckit.load(), SEMA_CLEAN)), [])


class Detection(unittest.TestCase):
    def test_documented_items_pass(self) -> None:
        text = "/// f.\npub fn f() void {}\n/// C.\n@derive(Eq)\npub const C = struct {\n    /// m.\n    pub fn m(self: &C) void {}\n}\n"
        self.assertEqual(findings({"a.charmi": text}), [])

    def test_a_bare_fn_const_var_and_method_are_found(self) -> None:
        text = "pub fn f() void {}\npub const C = struct {\n    pub fn m(self: &C) void {}\n}\npub var v: u32 = 0\n"
        self.assertEqual(
            findings({"a.charmi": text}),
            ["a.charmi:1: pub fn f", "a.charmi:2: pub const C", "a.charmi:3: pub fn m", "a.charmi:5: pub var v"],
        )

    def test_a_wrapped_attribute_sits_between_the_doc_and_the_item(self) -> None:
        text = '/// A.\n@cli.arg(\n    "A long description",\n)\npub const A = struct {}\n'
        self.assertEqual(findings({"a.charmi": text}), [])
        self.assertEqual(len(findings({"a.charmi": text.removeprefix("/// A.\n")})), 1)

    def test_a_plain_comment_is_not_a_doc(self) -> None:
        self.assertEqual(len(findings({"a.charmi": "// f.\npub fn f() void {}\n"})), 1)

    def test_restricted_pub_and_fields_are_not_items(self) -> None:
        text = "/// S.\npub const S = struct {\n    pub x: u32,\n}\npub(test) fn t() void {}\n"
        self.assertEqual(findings({"a.charmi": text}), [])

    def test_a_pub_inside_a_one_line_type_is_found_on_its_own_line_only(self) -> None:
        self.assertEqual(findings({"a.charmi": "/// E.\npub const E = enum { A, B }\n"}), [])


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--list":
        sys.exit(main())
    unittest.main()
