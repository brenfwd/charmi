"""No `_ =>` or `else =>` arm in a `match` over an enum (or union) declared in compiler/src.

A catch-all arm silently takes every variant added later; spelling the other variants makes the compiler list each
`match` to revisit.  A `match` is over an enum of the compiler when the variants its arms name (`.Name`, `E.Name`,
with or without a payload pattern) all belong to one `enum` or `union` declared under compiler/src, and are not only
`Some`, `None`, `Ok` or `Err`.  A match over an integer, a text or a standard-library type may keep its catch-all.

Run: `python3 compiler/tests/no_catch_all.py` ; `--list` prints every finding.  Held to zero only once `CLEAN` is True (see below).
"""

from __future__ import annotations

import sys
import unittest

import srckit
from srckit import Files, ct

# True once no file has a finding (the list is under "Waiting for the sema owner" in src/lint/TODO.md): the real-tree
# test then holds the tree to zero.  Spelling out every variant grows files and repeats long patterns (the clone and
# size lints fail), so each site wants its own helper or split, not a mechanical rewrite.
CLEAN = False

BUILTIN_VARIANTS = frozenset(("Some", "None", "Ok", "Err"))
NOT_VARIANT = frozenset(("fn", "pub", "const", "comptime", "var", "let", "unsafe"))
AFTER_VARIANT = frozenset((",", "}", "=", "(", ":"))


def enum_variants(tokens: list[ct.Token]) -> list[set[str]]:
    """The variant names of each enum or union declared in the file (`const NAME = [linear] enum|union ..{ .. }`)."""
    found: list[set[str]] = []
    for i, tok in enumerate(tokens):
        if tok.text not in ("enum", "union") or i < 2 or tokens[i - 1].text not in ("=", "linear"):
            continue
        start = next((j for j in range(i, len(tokens)) if tokens[j].text == "{"), None)
        if start is None:
            continue
        stop = srckit.closing(tokens, start)
        names: set[str] = set()
        depth = 0
        expect = True
        for j in range(start + 1, stop):
            text = tokens[j].text
            if text in srckit.OPEN:
                depth += 1
            elif text in srckit.CLOSE:
                depth -= 1
            elif depth == 0 and text == ",":
                expect = True
            elif depth == 0 and expect:
                expect = False
                if tokens[j].kind == ct.IDENT and tokens[j].text not in NOT_VARIANT and tokens[j + 1].text in AFTER_VARIANT:
                    names.add(text)
        found.append(names)
    return found


def arms(tokens: list[ct.Token], start: int, stop: int) -> list[tuple[list[ct.Token], int]]:
    """`(pattern tokens, line)` of each arm of the match body `tokens[start+1:stop]` (`start` is its `{`)."""
    found = []
    i = start + 1
    while i < stop:
        j = i
        while j < stop and not (tokens[j].text == "=>" and depth_zero(tokens, i, j)):
            j += 1
        if j >= stop:
            break
        found.append((tokens[i:j], tokens[i].line))
        i = j + 1
        if tokens[i].text == "{":
            i = srckit.closing(tokens, i) + 1
            if i < stop and tokens[i].text == ",":
                i += 1
            continue
        while i < stop and not (tokens[i].text == "," and depth_zero(tokens, j + 1, i)):
            i += 1
        i += 1
    return found


def depth_zero(tokens: list[ct.Token], start: int, at: int) -> bool:
    """Whether `tokens[at]` is outside every bracket opened since `start`."""
    depth = 0
    for t in tokens[start:at]:
        if t.text in srckit.OPEN:
            depth += 1
        elif t.text in srckit.CLOSE:
            depth -= 1
    return depth == 0


def alternatives(pattern: list[ct.Token]) -> list[list[ct.Token]]:
    """The `|` separated alternatives of a pattern; an `if` guard is cut off."""
    out: list[list[ct.Token]] = [[]]
    depth = 0
    for t in pattern:
        if t.text in srckit.OPEN:
            depth += 1
        elif t.text in srckit.CLOSE:
            depth -= 1
        if t.text == "if" and depth == 0:
            break
        if t.text == "|" and depth == 0:
            out.append([])
        else:
            out[-1].append(t)
    return out


def is_catch_all(alt: list[ct.Token]) -> bool:
    return len(alt) == 1 and alt[0].text in ("_", "else")


def named_variant(alt: list[ct.Token]) -> str | None:
    """`V` for the alternative `.V`, `.V(..)` or `E.V`, else None."""
    if len(alt) >= 2 and alt[0].text == "." and alt[1].kind == ct.IDENT:
        return alt[1].text
    if len(alt) >= 3 and alt[0].kind == ct.IDENT and alt[1].text == "." and alt[2].kind == ct.IDENT:
        return alt[2].text
    return None


def catch_alls(tokens: list[ct.Token], enums: list[set[str]]) -> list[int]:
    """The lines of the catch-all arms of matches over a declared enum."""
    found = []
    for i, tok in enumerate(tokens):
        if tok.text != "match":
            continue
        start = next((j for j in range(i, len(tokens)) if tokens[j].text == "{" and depth_zero(tokens, i, j)), None)
        if start is None:
            continue
        named: set[str] = set()
        lines = []
        for pattern, line in arms(tokens, start, srckit.closing(tokens, start)):
            for alt in alternatives(pattern):
                if is_catch_all(alt):
                    lines.append(line)
                elif (variant := named_variant(alt)) is not None:
                    named.add(variant)
        if lines and named and not named <= BUILTIN_VARIANTS and any(named <= names for names in enums):
            found += lines
    return found


def findings(files: Files) -> list[str]:
    parsed = {rel: ct.tokenize(text) for rel, text in files.items()}
    enums = [names for tokens in parsed.values() for names in enum_variants(tokens)]
    return [f"{rel}:{line}: catch-all arm in a match over an enum of the compiler"
            for rel, tokens in parsed.items() for line in catch_alls(tokens, enums)]


def main() -> int:
    found = findings(srckit.load())
    for line in found:
        print(line)
    print(f"no catch-all: {len(found)} finding(s)" if found else "no catch-all: ok")
    return 1 if found else 0


class RealTree(unittest.TestCase):
    @unittest.skipUnless(CLEAN, "the findings wait on a per-site redesign: see lint/TODO.md")
    def test_no_catch_all_arm_over_a_compiler_enum(self) -> None:
        self.assertEqual(findings(srckit.load()), [])


class Detection(unittest.TestCase):
    ENUM = "const Color = enum { Red, Green, Blue = 7 }\n"

    def found(self, body: str) -> list[str]:
        return findings({"a.charmi": self.ENUM + "fn f(c: Color) u32 {\n" + body + "}\n"})

    def test_a_wildcard_over_a_declared_enum_is_found(self) -> None:
        self.assertEqual(len(self.found("match c {\n .Red => 1,\n _ => 0,\n}\n")), 1)

    def test_else_and_or_patterns_are_found(self) -> None:
        self.assertEqual(len(self.found("match c {\n .Red | .Green => 1,\n else => { 0 },\n}\n")), 1)

    def test_every_variant_spelled_passes(self) -> None:
        self.assertEqual(self.found("match c {\n .Red => 1,\n .Green => 2,\n .Blue => 3,\n}\n"), [])

    def test_a_match_over_an_integer_may_keep_it(self) -> None:
        self.assertEqual(self.found("match 3 {\n 1 => 1,\n _ => 0,\n}\n"), [])

    def test_a_match_over_an_option_may_keep_it(self) -> None:
        self.assertEqual(self.found("match x {\n .Some(v) => v,\n _ => 0,\n}\n"), [])

    def test_variants_of_no_declared_enum_may_keep_it(self) -> None:
        self.assertEqual(self.found("match x {\n .Purple => 1,\n _ => 0,\n}\n"), [])

    def test_a_nested_match_in_an_arm_body_is_judged_alone(self) -> None:
        body = "match c {\n .Red => match 3 {\n 1 => 1,\n _ => 0,\n },\n .Green => 2,\n .Blue => 3,\n}\n"
        self.assertEqual(self.found(body), [])

    def test_a_union_with_payload_variants_counts(self) -> None:
        text = "const Shape = union {\n    Dot,\n    Line(u32),\n    Box: u32,\n}\nfn g(s: Shape) u32 {\n    match s {\n        .Dot => 0,\n        _ => 1,\n    }\n}\n"
        self.assertEqual(len(findings({"a.charmi": text})), 1)


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--list":
        sys.exit(main())
    unittest.main()
