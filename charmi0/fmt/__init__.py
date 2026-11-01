"""``charmi0 fmt``: the Charmi formatter (spec 11 Phase 5.2; docs/style.md;
docs/internals.md "Formatter"; decisions D-296..D-317).

``format_source(text, path)`` is the whole formatter, pure (no I/O), shared
by the command line (``cli.py``), the language server and the tests:

1. input normalization (``normalize``): a leading BOM is dropped and
   ``\\r\\n`` becomes ``\\n``; a lone ``\\r`` refuses the file (D-307);
2. the ``// fmt: ignore-file`` directive (``has_ignore_directive``, D-308);
3. lexing in trivia mode (comments kept) and parsing; a file with any
   error diagnostic is not formatted;
4. the printer (``printer.py``) builds a document through the token
   cursor, printed by ``doc.render`` at width 100;
5. the safety net: the output is lexed and parsed again, and it must parse
   with no error, be ``equiv.equivalent`` to the input and hold the same
   comments; otherwise the result is I001 and nothing changes.

It never runs resolve, sema or the CIR.
"""

from __future__ import annotations

import gc
import sys

from .. import lexer, parser
from ..diagnostics import Diagnostics, SourceFile, Span, TooManyErrors
from . import doc as D
from . import equiv
from .printer import Fmt
from .trivia import Cursor, FmtError

IGNORE_DIRECTIVE = "// fmt: ignore-file"
RECURSION_LIMIT = 100000

# FormatResult.status values.
OK = "ok"  # formatted (``changed`` says whether the text differs)
SKIPPED = "skipped"  # `// fmt: ignore-file`: left untouched
SYNTAX = "syntax"  # the file does not parse: diagnostics in ``diags``
LONE_CR = "lone-cr"  # a `\r` that does not end a line (D-307)
INTERNAL = "internal"  # I001: a formatter bug, nothing written


class FormatResult:
    """``text``: the formatted text (the input itself unless ``status`` is
    ``OK``); ``changed``: it differs from the input; ``diags``: the syntax
    errors, or the I001; ``offset_map``: from each source token's and
    comment's start offset (in the normalized input) to its offset in
    ``text``; ``skipped``: the ignore directive was found."""

    def __init__(self, text: str, changed: bool, diags: Diagnostics, offset_map: dict[int, int], skipped: bool,
                 status: str, message: str = ""):
        self.text = text
        self.changed = changed
        self.diags = diags
        self.offset_map = offset_map
        self.skipped = skipped
        self.status = status
        self.message = message


def normalize(text: str) -> tuple[str, bool]:
    """(the text without a leading BOM and with ``\\r\\n`` as ``\\n``,
    whether a lone ``\\r`` remains)."""
    if text.startswith("﻿"):
        text = text[1:]
    text = text.replace("\r\n", "\n")
    return text, text.find("\r") >= 0


def has_ignore_directive(text: str) -> bool:
    """A whole line ``// fmt: ignore-file`` on line 1, on a line of the
    leading comment block with a blank line right before it, or as the
    last non-empty line (decisions D-308).  A text scan: a file that does
    not lex can carry it too."""
    lines = text.split("\n")
    n = len(lines)
    if n == 0:
        return False
    if lines[0].strip(" \t\r﻿") == IGNORE_DIRECTIVE:
        return True
    last = n - 1
    while last >= 0 and lines[last].strip(" \t\r") == "":
        last -= 1
    if last >= 0 and lines[last].strip(" \t\r") == IGNORE_DIRECTIVE:
        return True
    k = 0
    while k < n:
        s = lines[k].strip(" \t\r")
        if s != "" and not s.startswith("//"):
            break
        if s == IGNORE_DIRECTIVE and k > 0 and lines[k - 1].strip(" \t\r") == "":
            return True
        k += 1
    return False


def internal(text: str, path: str, message: str, offset: int) -> FormatResult:
    diags = Diagnostics()
    src = SourceFile(path, text)
    if offset < 0 or offset > len(text):
        offset = 0
    end = offset
    if end < len(text):
        end += 1
    diags.error("I001", f"formatter bug: {message}", Span(src, offset, end),
                help="the file was left untouched; please report this with the file")
    return FormatResult(text, False, diags, {}, False, INTERNAL, message)


def lex_and_parse(text: str, path: str, trivia: lexer.TriviaSink | None) -> tuple[list, object, Diagnostics]:
    src = SourceFile(path, text)
    diags = Diagnostics()
    tokens: list = []
    module = None
    try:
        tokens = lexer.lex(src, diags, trivia)
        p = parser.Parser(src, tokens, diags)
        module = p.parse_module()
    except TooManyErrors:
        module = None
    return tokens, module, diags


def format_source(text: str, path: str) -> FormatResult:
    """Format ``text`` (the contents of ``path``, for messages); pure."""
    old_limit = sys.getrecursionlimit()
    if old_limit < RECURSION_LIMIT:
        sys.setrecursionlimit(RECURSION_LIMIT)
    # The tokens, trees and documents hold no reference cycles worth a
    # collection: the cycle collector only slows a large file down
    # (quadratically, as its generations fill; decisions D-312).
    was_enabled = gc.isenabled()
    gc.disable()
    try:
        return format_inner(text, path)
    except RecursionError:
        return internal(text, path, "the file nests too deeply for the formatter", 0)
    except Exception as exc:  # a formatter bug: reported as I001, never a crash or a write
        return internal(text, path, f"{type(exc).__name__}: {exc}", 0)
    finally:
        if was_enabled:
            gc.enable()
        sys.setrecursionlimit(old_limit)


def format_inner(original: str, path: str) -> FormatResult:
    if has_ignore_directive(original):
        return FormatResult(original, False, Diagnostics(), {}, True, SKIPPED)
    text, lone_cr = normalize(original)
    if lone_cr:
        return FormatResult(original, False, Diagnostics(), {}, False, LONE_CR,
                            "it contains a carriage return that does not end a line")
    sink = lexer.TriviaSink()
    tokens, module, diags = lex_and_parse(text, path, sink)
    if module is None or diags.error_count() > 0:
        return FormatResult(original, False, diags, {}, False, SYNTAX)
    assert isinstance(module, parser.ast.Module)
    flat, _ge, _gt, _d, _u = parser.flatten_groups(tokens, SourceFile(path, text))
    toks: list = []
    for t in flat:
        if t.kind != "eof":
            toks.append(t)
    cursor = Cursor(text, toks, sink.comments, sink.newlines)
    try:
        root = Fmt(cursor).module(module)
        if cursor.pos != len(toks):
            raise FmtError("tokens left after the module", toks[cursor.pos].span.start)
        cursor.check_all_used()
    except FmtError as exc:
        return internal(original, path, exc.message, exc.offset)
    out, offsets = D.render(root)
    out = finish(out)
    # The safety net (decisions D-297).
    sink2 = lexer.TriviaSink()
    _toks2, module2, diags2 = lex_and_parse(out, path, sink2)
    if module2 is None or diags2.error_count() > 0:
        first = ""
        if len(diags2.items) > 0:
            first = f": {diags2.items[0].code} {diags2.items[0].message} at line {diags2.items[0].span.line}"
        return internal(original, path, "output does not parse" + first, 0)
    ok, where = equiv.equivalent(module, module2)
    if not ok:
        return internal(original, path, f"output not equivalent ({where})", 0)
    if not same_comments(sink.comments, sink2.comments):
        return internal(original, path, "output comments differ from the input's", 0)
    return FormatResult(out, out != original, diags, offsets, False, OK)


def finish(out: str) -> str:
    """No leading blank lines, exactly one final newline (none for an
    empty file)."""
    k = 0
    while k < len(out) and out[k] == "\n":
        k += 1
    out = out[k:]
    out = out.rstrip("\n")
    if out == "":
        return ""
    return out + "\n"


def same_comments(a: list, b: list) -> bool:
    """The same comment texts (trailing blanks ignored): in the same order,
    or -- when sorted imports moved some -- as the same multiset."""
    x: list[str] = []
    y: list[str] = []
    for c in a:
        x.append(c.text.rstrip(" \t"))
    for c in b:
        y.append(c.text.rstrip(" \t"))
    if x == y:
        return True
    x.sort()
    y.sort()
    return x == y
