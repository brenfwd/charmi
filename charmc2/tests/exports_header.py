"""Each module's `// Exports` header lists exactly the module's `pub` items.

The header is the first comment block of the file.  Its first paragraph is `Exports, each imported by name (..):
` then the names in backticks, ending at the sentence's period, or `Exports: nothing; ..` for a module with no
`pub` item.  A name the header lists that is not a `pub` item, a `pub` item it does not list, a file with `pub`
items and no header, and a header on a file with none are findings.  `pub(test)` and `pub(package)` items are not
exports.  Test modules (`*_test.charmi`) export nothing: their header says so.

Run: `python3 charmc2/tests/exports_header.py` (or `./x next lint`).
"""

from __future__ import annotations

import re
import sys
import unittest

import srckit
from srckit import Files, ct

WIDTH = 110
# True once sema/ has no finding (its list is under "Waiting for the sema owner" in src/lint/TODO.md): the real-tree
# test then covers sema/ too.  `--list` always scans everything.
SEMA_CLEAN = False
HEADER = re.compile(r"^// Exports\b")
NAME = re.compile(r"`([A-Za-z_][A-Za-z0-9_]*)`")
SENTENCE_END = re.compile(r"(?<!\.)\.(?:\s|$)")
NOTHING =re.compile(r"^Exports: nothing\b")


def header_paragraph(text: str) -> tuple[int, str] | None:
    """`(line, paragraph)` of the `// Exports` comment (lines joined, `// ` removed), or None."""
    lines = text.split("\n")
    for n, line in enumerate(lines):
        if HEADER.match(line):
            words = []
            for rest in lines[n:]:
                if not rest.startswith("//") or rest.strip() == "//":
                    break
                words.append(rest[2:].strip())
            return n + 1, " ".join(words)
        if line.strip() and not line.startswith("//"):
            return None
    return None


def listed_names(paragraph: str) -> list[str]:
    """The names the header lists: the backticked ones after the `):` (or `:`) that opens the list, up to the
    sentence's period."""
    body = paragraph.split("):", 1)[1] if "):" in paragraph else paragraph.split(":", 1)[-1]
    return NAME.findall(first_sentence(body))


def first_sentence(text: str) -> str:
    """`text` up to the first sentence's period (a period after a space-less word, not `..`)."""
    return SENTENCE_END.split(text, maxsplit=1)[0]


def findings(files: Files) -> list[str]:
    found = []
    for rel, text in files.items():
        exported = [item.name for item in srckit.pub_items(ct.tokenize(text))]
        header = header_paragraph(text)
        if header is None:
            if exported:
                found.append(f"{rel}:1: no `// Exports` header, but it exports {', '.join(exported)}")
            continue
        line, paragraph = header
        listed = [] if NOTHING.match(paragraph) else listed_names(paragraph)
        for name in exported:
            if name not in listed:
                found.append(f"{rel}:{line}: `{name}` is `pub` but the Exports header does not list it")
        for name in listed:
            if name not in exported:
                found.append(f"{rel}:{line}: the Exports header lists `{name}`, which is not a `pub` item")
    return found


def wrapped(words: list[str], first_prefix: str) -> list[str]:
    """`words` as `//` comment lines of at most WIDTH columns; the first line starts with `first_prefix`."""
    lines, current = [], first_prefix
    for word in words:
        if len(current) + len(word) + 1 > WIDTH and current.strip("/ "):
            lines.append(current)
            current = "//"
        current += " " + word
    return lines + [current]


def fixed(text: str) -> str:
    """The text with its header's list of names replaced by the module's `pub` items in order, an `Exports:
    nothing;` header kept when there is none.  The text after the list's sentence is kept."""
    header = header_paragraph(text)
    exported = [item.name for item in srckit.pub_items(ct.tokenize(text))]
    if header is None or NOTHING.match(header[1]) and not exported:
        return text
    line, paragraph = header
    lines = text.split("\n")
    end = line - 1
    while end < len(lines) and lines[end].startswith("//") and lines[end].strip() != "//":
        end += 1
    if not exported:
        lines[line - 1 : end] = ["// Exports: nothing; the module is its tests."]
        return "\n".join(lines)
    split = paragraph.index("):") + 2 if "):" in paragraph else paragraph.index(":") + 1
    opening, body = paragraph[:split], paragraph[split:]
    if NOTHING.match(paragraph):
        opening, body = "Exports, each imported by name:", "."
    rest = body[len(first_sentence(body)) :]
    kept = [name for name in listed_names(paragraph) if name in exported]
    ordered = kept + [name for name in exported if name not in kept]
    opening = re.sub(r"\(`import ([\w.]*)\.\w+`\)", lambda m: f"(`import {m.group(1)}.{ordered[0]}`)", opening)
    names = [f"`{name}`," for name in ordered]
    names[-1] = names[-1][:-1] + rest[:1]
    lines[line - 1 : end] = wrapped(opening.split() + names + rest[1:].split(), "//")
    return "\n".join(lines)


def main() -> int:
    if "--fix" in sys.argv:
        for rel, text in srckit.load().items():
            new = fixed(text)
            if new != text and not srckit.is_sema(rel):
                with open(f"{srckit.SRC}/{rel}", "w", encoding="utf-8") as f:
                    f.write(new)
    found = findings(srckit.load())
    for line in found:
        print(line)
    print(f"exports header: {len(found)} finding(s)" if found else "exports header: ok")
    return 1 if found else 0


class RealTree(unittest.TestCase):
    def test_every_header_lists_the_pub_items(self) -> None:
        self.assertEqual(findings(srckit.in_scope(srckit.load(), SEMA_CLEAN)), [])


class Detection(unittest.TestCase):
    def test_a_matching_header_passes(self) -> None:
        text = "// m: x.\n//\n// Exports, each imported by name (`import m.A`): `A`, `f`.\n\npub const A = 1\npub fn f() void {}\n"
        self.assertEqual(findings({"m.charmi": text}), [])

    def test_a_missing_item_and_an_extra_name_are_found(self) -> None:
        text = "// Exports (`import m.A`): `A`, `Gone`.\n\npub const A = 1\npub fn f() void {}\n"
        got = findings({"m.charmi": text})
        self.assertEqual(len(got), 2)
        self.assertIn("`f` is `pub`", got[0])
        self.assertIn("lists `Gone`", got[1])

    def test_a_header_wraps_over_lines(self) -> None:
        text = "// Exports, each imported by name (`import m.A`): `A`,\n// `B`.\n\npub const A = 1\npub const B = 2\n"
        self.assertEqual(findings({"m.charmi": text}), [])

    def test_names_after_the_first_sentence_do_not_count(self) -> None:
        text = "// Exports (`import m.A`): `A`.  `Other` is m2's.\n\npub const A = 1\n"
        self.assertEqual(findings({"m.charmi": text}), [])

    def test_no_header_with_pub_items_is_found(self) -> None:
        self.assertEqual(len(findings({"m.charmi": "pub fn f() void {}\n"})), 1)

    def test_restricted_pub_is_not_an_export(self) -> None:
        text = "// Exports: nothing; the module is its tests.\n\npub(test) fn k() void {}\ntest \"t\" { }\n"
        self.assertEqual(findings({"m_test.charmi": text}), [])

    def test_nothing_with_a_pub_item_is_found(self) -> None:
        text = "// Exports: nothing.\n\npub fn f() void {}\n"
        self.assertEqual(len(findings({"m.charmi": text})), 1)

    def test_methods_inside_a_type_are_not_exports(self) -> None:
        text = "// Exports (`import m.A`): `A`.\n\npub const A = struct {\n    pub fn m(self: &A) void {}\n}\n"
        self.assertEqual(findings({"m.charmi": text}), [])


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] in ("--list", "--fix"):
        sys.exit(main())
    unittest.main()
