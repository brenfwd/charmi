"""Magic numbers in the new compiler's sources: `./x next lint` fails on any finding (no baseline, no allowlist).

Run: `python3 tools/magic_numbers.py [DIR]` (default charmc2/src).  Output: `FILE:LINE: NUMBER`, one a line.

A numeric literal (integer or float, in any base, also in a pattern) is a finding unless its value is 0, 1 or 2
(`-1` is the literal 1 after a minus).  A number with a meaning gets a name: a `const` where it belongs, with a doc
line when the name alone does not say it.  These places are exempt, by syntax alone:

- the whole initializer of a `const` (that is where the name is given), except a type's body: in
  `const T = struct { .. }` (or `enum`, `union`, `interface`) the declarations inside are checked one by one;
- an enum variant's discriminant (`Name = 7` directly inside an `enum { .. }`);
- an array length in a type: `[N]` right before a type (a name, `[`, `?`, `*`, `&` or `(`);
- the arguments of an attribute: an `@name(..)` that is the first token of its line;
- a shift by whole bytes (`<< 8`, `>> 48`, `<<= 16`: a multiple of 8 right after a shift operator), which packs or
  unpacks bytes and is clearer than a name;
- test code: a `test`, `bench` or `fuzz` block, a `pub(test)` declaration, and a file whose name ends in
  `_test.charmi`, `suite.charmi` or `kit.charmi` (test suites and their kits).
"""

from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import charmi_tokens as ct  # noqa: E402
import clones  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_DIR = os.path.join(ROOT, "charmc2", "src")

ALLOWED_VALUES = (0, 1, 2)
TEST_FILE_ENDINGS = ("_test.charmi", "suite.charmi", "kit.charmi")
TEST_BLOCKS = ("test", "bench", "fuzz")
TYPE_BODIES = ("struct", "enum", "union", "interface")
TYPE_STARTS = frozenset(("[", "?", "*", "&", "("))
SHIFTS = frozenset(("<<", ">>", "<<=", ">>="))
BITS_PER_BYTE = 8
OPEN = {"(": ")", "[": "]", "{": "}", ".{": "}"}
CLOSE = frozenset(OPEN.values())
INT_SUFFIXES = ("u8", "u16", "u32", "u64", "u128", "usize", "i8", "i16", "i32", "i64", "i128", "isize")
FLOAT_SUFFIXES = ("f32", "f64")


def value(text: str) -> float | None:
    """The value of a numeric literal, or None when it is not one this check can read."""
    digits = text.replace("_", "")
    for suffix in INT_SUFFIXES + FLOAT_SUFFIXES:
        if digits.endswith(suffix) and len(digits) > len(suffix):
            digits = digits[: -len(suffix)]
            break
    try:
        if digits[:2] in ("0x", "0X"):
            return int(digits[2:], 16)
        if digits[:2] in ("0b", "0B"):
            return int(digits[2:], 2)
        if digits[:2] in ("0o", "0O"):
            return int(digits[2:], 8)
        return float(digits) if any(c in digits for c in ".eE") else int(digits)
    except ValueError:
        return None


def closing(tokens: list[ct.Token], i: int) -> int:
    """The index of the bracket that closes the one at `i` (the last token when it is never closed)."""
    depth = 0
    for j in range(i, len(tokens)):
        t = tokens[j].text
        if t in OPEN:
            depth += 1
        elif t in CLOSE:
            depth -= 1
            if depth == 0:
                return j
    return len(tokens) - 1


def statement_end(tokens: list[ct.Token], i: int) -> int:
    """The index after the last token of the expression starting at `i`: it ends at the first line break outside
    brackets, or at a `,`, `;` or closing bracket that is not its own."""
    j = i
    n = len(tokens)
    while j < n:
        t = tokens[j].text
        if t in OPEN:
            j = closing(tokens, j) + 1
            continue
        if t in CLOSE or t in (",", ";"):
            return j
        j += 1
        if j < n and tokens[j].line != tokens[j - 1].line and tokens[j - 1].text not in ct.CONTINUES:
            return j
    return n


def exempt_ranges(tokens: list[ct.Token]) -> list[tuple[int, int]]:
    """Token ranges [start, end) whose numbers are not checked (the module doc lists them)."""
    ranges = []
    n = len(tokens)
    for i, tok in enumerate(tokens):
        t = tok.text
        if tok.kind == ct.KEYWORD and t in TEST_BLOCKS and i + 1 < n and tokens[i + 1].kind == ct.STRING:
            body = next((j for j in range(i, n) if tokens[j].text == "{"), n - 1)
            ranges.append((i, closing(tokens, body) + 1))
        elif t == "pub" and tokens[i + 1:i + 4] and [x.text for x in tokens[i + 1:i + 4]] == ["(", "test", ")"]:
            ranges.append((i, declaration_end(tokens, i)))
        elif t == "const" and tok.kind == ct.KEYWORD:
            eq = next((j for j in range(i, n) if tokens[j].text == "=" or tokens[j].line != tok.line), n)
            if eq < n and tokens[eq].text == "=" and not (eq + 1 < n and tokens[eq + 1].text in TYPE_BODIES):
                ranges.append((eq, statement_end(tokens, eq + 1)))
        elif tok.kind == ct.BUILTIN and (i == 0 or tokens[i - 1].line != tok.line):
            if i + 1 < n and tokens[i + 1].text == "(":
                ranges.append((i, closing(tokens, i + 1) + 1))
        elif t == "enum" and tok.kind == ct.KEYWORD:
            ranges += discriminants(tokens, i)
    return ranges


def declaration_end(tokens: list[ct.Token], i: int) -> int:
    """The index after a declaration starting at `i`: its braced body, or its last line (a line break inside
    brackets, as in a signature split over lines, does not end it)."""
    j = i
    n = len(tokens)
    while j < n:
        t = tokens[j].text
        if t == "{":
            return closing(tokens, j) + 1
        if t in OPEN:
            j = closing(tokens, j) + 1
            continue
        j += 1
        if j < n and tokens[j].line != tokens[j - 1].line and tokens[j - 1].text not in ct.CONTINUES:
            return j
    return n


def discriminants(tokens: list[ct.Token], i: int) -> list[tuple[int, int]]:
    """The `= VALUE` ranges of the variants of the enum whose keyword is at `i`."""
    body = next((j for j in range(i, len(tokens)) if tokens[j].text == "{"), None)
    if body is None:
        return []
    end = closing(tokens, body)
    found = []
    j = body + 1
    while j < end:
        t = tokens[j].text
        if t in OPEN:
            j = closing(tokens, j) + 1
            continue
        if t == "=" and tokens[j - 1].kind == ct.IDENT:
            found.append((j, statement_end(tokens, j + 1)))
        j += 1
    return found


def array_length(tokens: list[ct.Token], i: int) -> bool:
    """`[N]T`: the number at `i` is the length of an array type."""
    n = len(tokens)
    if not (0 < i and i + 2 < n and tokens[i].kind == ct.NUMBER and tokens[i - 1].text == "["
            and tokens[i + 1].text == "]"):
        return False
    after = tokens[i + 2]
    before = tokens[i - 2] if i >= 2 else None
    nested = before is not None and before.text == "]" and array_length(tokens, i - 3)  # `[4][3]u32`
    indexing = before is not None and (before.kind in (ct.IDENT, ct.STRING) or before.text in (")", "]"))
    indexing = indexing and not nested
    return not indexing and (after.kind == ct.IDENT or after.text in TYPE_STARTS)


def byte_shift(tokens: list[ct.Token], i: int, number: float) -> bool:
    return i > 0 and tokens[i - 1].text in SHIFTS and number % BITS_PER_BYTE == 0


def test_file(rel: str) -> bool:
    return rel.endswith(TEST_FILE_ENDINGS)


def file_findings(rel: str, text: str) -> list[str]:
    """`FILE:LINE: NUMBER` for each magic number of one file."""
    if test_file(rel):
        return []
    tokens = ct.tokenize(text)
    exempt = bytearray(len(tokens))
    for start, end in exempt_ranges(tokens):
        exempt[start:end] = b"\x01" * (end - start)
    found = []
    for i, tok in enumerate(tokens):
        if tok.kind != ct.NUMBER or exempt[i]:
            continue
        number = value(tok.text)
        if number is None or number in ALLOWED_VALUES or array_length(tokens, i) or byte_shift(tokens, i, number):
            continue
        found.append(f"{rel}:{tok.line}: {tok.text}")
    return found


def find(root: str) -> list[str]:
    found = []
    for folder, dirs, files in os.walk(root):
        dirs.sort()
        for name in sorted(files):
            if name.endswith(".charmi"):
                path = os.path.join(folder, name)
                rel = os.path.relpath(path, root).replace(os.sep, "/")
                with open(path, encoding="utf-8") as f:
                    found += file_findings(rel, f.read())
    return found


def main(argv: list[str]) -> int:
    """`[DIR] [--in PREFIX]...` as for tools/clones.py."""
    root, prefixes = clones.parse_args(argv, DEFAULT_DIR)
    findings = [f for f in find(root) if not prefixes or f.startswith(prefixes)]
    for line in findings:
        print(line)
    print(f"magic numbers: {len(findings)} finding(s)" if findings else "magic numbers: ok")
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
