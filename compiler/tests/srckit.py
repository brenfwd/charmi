"""Shared reading of the new compiler's sources for the checks of `compiler/tests/` (not a check itself).

A check works on `Files` (path below compiler/src, `/`-separated, to text) so that its tests need no directory.
The structure comes from `tools/charmi_tokens.py` and bracket matching, never from a regex over nesting.
"""

from __future__ import annotations

import os
import sys
from typing import NamedTuple

HERE = os.path.dirname(os.path.abspath(__file__))
PACKAGE = os.path.dirname(HERE)
SRC = os.path.join(PACKAGE, "src")
ROOT = os.path.dirname(PACKAGE)
sys.path.insert(0, os.path.join(ROOT, "tools"))

import charmi_tokens as ct  # noqa: E402

Files = dict[str, str]

SEMA_DIR = "sema/"
OPEN = frozenset(("(", "[", "{", ".{"))
CLOSE = frozenset((")", "]", "}"))
# What may precede the keyword of a declaration.
MODIFIERS = frozenset(("pub", "extern", "unsafe", "comptime", "linear", "async"))
DECLARING = frozenset(("fn", "const", "var", "let"))
TYPE_BODIES = frozenset(("struct", "enum", "union", "interface"))
TEST_BLOCKS = frozenset(("test", "bench", "fuzz"))
STARTS = MODIFIERS | DECLARING | TEST_BLOCKS | frozenset(("import",))


class Item(NamedTuple):
    """A top-level declaration: its name, the keyword (`fn`, `const`, `var`), line, and visibility word."""

    name: str
    keyword: str
    line: int
    pub: str  # "" (private), "pub", or the parenthesised form "pub(test)", "pub(package)"
    first: int  # index of the declaration's first token (an attribute or `pub`)


def load(root: str = SRC) -> Files:
    """Every `.charmi` file under `root`, keyed by its `/`-separated path below it."""
    files: Files = {}
    for folder, dirs, names in os.walk(root):
        dirs.sort()
        for name in sorted(names):
            if name.endswith(".charmi"):
                path = os.path.join(folder, name)
                with open(path, encoding="utf-8") as f:
                    files[os.path.relpath(path, root).replace(os.sep, "/")] = f.read()
    return files


def is_sema(rel: str) -> bool:
    """Whether the file is in the directory owned by the selfhost lane (staged checks list their findings there)."""
    return rel.startswith(SEMA_DIR)


def in_scope(files: Files, sema_clean: bool) -> Files:
    """The files a check's real-tree test holds to zero findings: all of them once the sema owner has cleared the
    check's list (`SEMA_CLEAN` in the check), otherwise those outside sema/ (the list is in lint/TODO.md)."""
    return files if sema_clean else {rel: text for rel, text in files.items() if not is_sema(rel)}


def is_test_file(rel: str) -> bool:
    return rel.endswith("_test.charmi")


def closing(tokens: list[ct.Token], i: int) -> int:
    """The index of the bracket that closes the one at `i` (the last index when it never closes)."""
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


def split_top(tokens: list[ct.Token]) -> list[tuple[int, int]]:
    """`(start, end)` token ranges of the top-level declarations: one starts at a token at bracket depth 0 that
    begins its line with a declaring word or an attribute."""
    starts: list[int] = []
    depth = 0
    for i, tok in enumerate(tokens):
        if depth == 0 and (i == 0 or tokens[i - 1].line < tok.line) and (tok.text in STARTS or tok.kind == ct.BUILTIN):
            starts.append(i)
        if tok.text in OPEN:
            depth += 1
        elif tok.text in CLOSE:
            depth -= 1
    return list(zip(starts, starts[1:] + [len(tokens)]))


def top_items(tokens: list[ct.Token]) -> list[Item]:
    """The top-level declarations of a module, in order."""
    items: list[Item] = []
    for start, end in split_top(tokens):
        item = declaration(tokens, start, end)
        if item is not None:
            items.append(item)
    return items


def declaration(tokens: list[ct.Token], start: int, end: int) -> Item | None:
    """The declaration in `tokens[start:end]`, or None for an import, a test block or anything else."""
    i = start
    while i < end and tokens[i].kind == ct.BUILTIN:  # attributes: `@name` or `@name(args)`
        i += 1
        if i < end and tokens[i].text == "(":
            i = closing(tokens, i) + 1
    first = i
    vis = ""
    while i < end and tokens[i].text in MODIFIERS:
        if tokens[i].text == "pub":
            vis = "pub"
            if i + 1 < end and tokens[i + 1].text == "(":
                close = closing(tokens, i + 1)
                vis = "pub(" + "".join(t.text for t in tokens[i + 2 : close]) + ")"
                i = close
        i += 1
        if i < end and tokens[i].kind == ct.STRING:  # `extern "C"`
            i += 1
    if i + 1 < end and tokens[i].text in DECLARING and tokens[i + 1].kind in (ct.IDENT, ct.KEYWORD):
        return Item(tokens[i + 1].text, tokens[i].text, tokens[i].line, vis, first)
    return None


def pub_items(tokens: list[ct.Token]) -> list[Item]:
    """The items the module exports to other modules: `pub` without a restriction."""
    return [item for item in top_items(tokens) if item.pub == "pub"]


def comment_lines(text: str) -> list[str]:
    return text.split("\n")


def enum_variant_names(text: str, enum: str) -> list[str]:
    """The variants, in order, of `const NAME = enum(..) { A, B, .. }` in `text` (those before its first member fn)."""
    tokens = ct.tokenize(text)
    for i, tok in enumerate(tokens):
        if tok.text == enum and tokens[i - 1].text == "const" and tokens[i + 2].text == "enum":
            names: list[str] = []
            j = next(j for j in range(i, len(tokens)) if tokens[j].text == "{") + 1
            while tokens[j].kind == ct.IDENT:
                names.append(tokens[j].text)
                j += 2 if tokens[j + 1].text == "," else 1
            return names
    return []
