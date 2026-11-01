"""The formatter's document IR and its printer (phase 5.2; docs/internals.md
"Formatter"; decisions D-296, D-297).

A Wadler / Prettier-style document: ``Doc`` nodes of these kinds, built by
the helpers below and printed by ``render`` at a fixed width.

* ``TEXT``     -- literal text.  ``src`` is the source offset of the token
  or comment it prints (-1: made up), for ``offset_map``; ``tok`` marks a
  source token (the merge guard looks at two adjacent ones); ``attach``: a
  ``,`` that may follow a pending trailing comment's code on its line;
  ``verbatim``: text that may hold newlines (a raw group, a ``quote``
  body), printed byte for byte, its inner offsets in ``inner``.
* ``LINE``     -- a space, or a newline when its group breaks.
* ``SOFT``     -- nothing, or a newline when its group breaks.
* ``HARD``     -- always a newline (breaks every enclosing group).
* ``NL``       -- a newline unless the output is already at the start of a
  line (before an own-line comment).
* ``BLANK``    -- an empty line (a kept blank line between statements).
* ``GROUP``    -- ``parts`` printed flat when they fit in the rest of the
  line, else broken; ``brk`` forces the broken layout.  With ``states``
  (a conditional group, the last-argument hug), the first state that fits
  flat is printed, else the last one broken.
* ``INDENT``   -- ``parts`` with the indentation increased by 4.
* ``IFBREAK``  -- ``parts`` when the enclosing group is broken, ``flat``
  otherwise (trailing commas).
* ``SUFFIX``   -- a trailing comment: printed at the end of its line (at its
  source column ``col`` when that is at least two spaces past the code and
  within the width, else two spaces after it), never counted toward the
  width (as Prettier's ``lineSuffix``); a newline follows it.
* ``FORCE_NL`` -- the next text starts a new line (after a ``\\\\`` raw
  string line, which runs to the end of its line, D-037).
* ``BREAK_PARENT`` -- breaks every enclosing group.

The printer is iterative (an explicit command stack), and so is the break
propagation: neither recurses on the depth of the document.
"""

from __future__ import annotations

from .. import lexer
from ..diagnostics import Diagnostics, SourceFile

WIDTH = 100
INDENT_WIDTH = 4

TEXT = 1
LINE = 2
SOFT = 3
HARD = 4
NL = 5
BLANK = 6
GROUP = 7
INDENT = 8
IFBREAK = 9
SUFFIX = 10
FORCE_NL = 11
BREAK_PARENT = 12
CONCAT = 13

MODE_BREAK = 1
MODE_FLAT = 2

# Shared empty lists (never mutated: every builder assigns a new list).
EMPTY_INTS: list[int] = []
EMPTY_DOCS: list = []


class Doc:
    """One document node (see the module docstring for the kinds)."""

    __slots__ = ("kind", "text", "src", "tok", "attach", "verbatim", "raw", "inner", "col", "parts", "flat", "brk",
                 "states")

    def __init__(self, kind: int):
        self.kind = kind
        self.text = ""
        self.src = -1
        self.tok = False
        self.attach = False
        self.verbatim = False
        self.raw = False  # a raw string line: its trailing blanks are content
        self.inner: list[int] = EMPTY_INTS  # verbatim: source offsets of the tokens / comments inside
        self.col = -1
        self.parts: list[Doc] = EMPTY_DOCS
        self.flat: list[Doc] = EMPTY_DOCS
        self.brk = False
        self.states: list[Doc] | None = None


def text(s: str, src: int = -1, tok: bool = False) -> Doc:
    d = Doc(TEXT)
    d.text = s
    d.src = src
    d.tok = tok
    return d


def concat(parts: list[Doc]) -> Doc:
    d = Doc(CONCAT)
    d.parts = parts
    return d


EMPTY = Doc(CONCAT)  # the empty document, shared


def line() -> Doc:
    return Doc(LINE)


def softline() -> Doc:
    return Doc(SOFT)


def hardline() -> Doc:
    return Doc(HARD)


def nl_if_needed() -> Doc:
    return Doc(NL)


def blank() -> Doc:
    return Doc(BLANK)


def group(parts: list[Doc], brk: bool = False) -> Doc:
    d = Doc(GROUP)
    d.parts = parts
    d.brk = brk
    return d


def cond_group(states: list[Doc]) -> Doc:
    """A conditional group: the first of ``states`` that fits flat, else the
    last one broken (the last-argument hug)."""
    d = Doc(GROUP)
    d.states = states
    d.parts = [states[len(states) - 1]]
    return d


def indent(parts: list[Doc]) -> Doc:
    d = Doc(INDENT)
    d.parts = parts
    return d


def if_break(parts: list[Doc], flat: list[Doc] | None = None) -> Doc:
    d = Doc(IFBREAK)
    d.parts = parts
    if flat is not None:
        d.flat = flat
    return d


def suffix(s: str, col: int, src: int) -> Doc:
    d = Doc(SUFFIX)
    d.text = s
    d.col = col
    d.src = src
    return d


def force_nl() -> Doc:
    return Doc(FORCE_NL)


def break_parent() -> Doc:
    return Doc(BREAK_PARENT)


def children(d: Doc) -> list[Doc]:
    """Every child of ``d`` (all states of a conditional group)."""
    if d.kind == GROUP and d.states is not None:
        return d.states
    if d.kind == IFBREAK:
        out: list[Doc] = []
        for p in d.parts:
            out.append(p)
        for p in d.flat:
            out.append(p)
        return out
    return d.parts


def has_hard_break(root: Doc) -> bool:
    """``root`` holds a forced newline anywhere, conditional groups
    included (a one-line block cannot hold one; iterative)."""
    stack: list[Doc] = [root]
    while len(stack) > 0:
        d = stack.pop()
        if breaks_parent(d):
            return True
        if d.kind == TEXT:
            if d.text.find("\n") >= 0:
                return True
            continue
        for k in children(d):
            stack.append(k)
    return False


def breaks_parent(d: Doc) -> bool:
    return d.kind == HARD or d.kind == NL or d.kind == BLANK or d.kind == BREAK_PARENT or d.kind == SUFFIX \
        or d.kind == FORCE_NL


def propagate_breaks(root: Doc) -> None:
    """Mark every group that contains a hard break (a hardline, a trailing
    comment, ``BREAK_PARENT``) broken, iteratively (post-order).  As in
    Prettier, a conditional group is never marked, and does not pass a
    break on: its states decide.  A subdocument shared by the states of a
    conditional group is walked once (``memo``: does it hold a break that
    reaches its parent group)."""
    memo: dict[int, bool] = {}
    # Frames: (doc, next child index, holds a break so far).
    stack: list[list] = [[root, 0, False]]
    while len(stack) > 0:
        fr = stack[len(stack) - 1]
        d = fr[0]
        kids = children(d)
        k = fr[1]
        if k < len(kids):
            fr[1] = k + 1
            kid = kids[k]
            hit = memo.get(id(kid))
            if hit is not None:
                if hit:
                    fr[2] = True
                continue
            if kid.kind == TEXT or kid.kind == LINE or kid.kind == SOFT:
                continue
            if breaks_parent(kid):
                fr[2] = True
                continue
            stack.append([kid, 0, False])
            continue
        stack.pop()
        holds = fr[2]
        if d.kind == GROUP:
            if d.states is not None:
                holds = False  # a conditional group passes no break on
            elif holds:
                d.brk = True
            elif d.brk:
                holds = True
        memo[id(d)] = holds
        if holds and len(stack) > 0:
            stack[len(stack) - 1][2] = True


# ---------------------------------------------------------------------------
# The merge guard: two adjacent tokens printed without a space between them
# must lex as the same two tokens (`..` then `.Name` is `.. .Name`).

MERGE_CACHE: dict[tuple[str, str], bool] = {}


SAFE_NEIGHBOURS = "(),[]{};"


def would_merge(a: str, b: str) -> bool:
    if a == "" or b == "":
        return False
    x = a[len(a) - 1]
    y = b[0]
    if x in SAFE_NEIGHBOURS or y in SAFE_NEIGHBOURS:
        return False
    key = (a, b)
    hit = MERGE_CACHE.get(key)
    if hit is not None:
        return hit
    src = SourceFile("<merge>", a + b)
    toks = lexer.lex(src, Diagnostics())
    merged = True
    if len(toks) == 3 and toks[0].text == a and toks[1].text == b:
        merged = False
    MERGE_CACHE[key] = merged
    return merged


# ---------------------------------------------------------------------------
# Printing


class Printer:
    """Prints a document (``render``); keeps the output, the current column
    and the source-offset map.  Newlines are lazy: a break only records
    how many newlines (1, or 2 for a kept blank line) and which
    indentation the next text gets, so no line ends in blanks and blank
    lines never pile up."""

    def __init__(self, width: int):
        self.width = width
        self.out: list[str] = []
        self.col = 0
        self.nl_pending = 0  # newlines to emit before the next text
        self.nl_indent = 0  # the indentation after them
        self.pending_suffix: list[tuple[int, int, Doc]] = []
        self.need_nl = False
        self.last_tok = ""  # the text of the token printed last, "" after a space or newline
        self.offsets: dict[int, int] = {}
        self.length = 0  # characters output so far
        self.protect = 0  # output up to here is never trimmed
        self.remeasure = False

    def at_line_start(self) -> bool:
        return self.nl_pending > 0 or self.length == 0

    def cur_col(self) -> int:
        if self.nl_pending > 0:
            return self.nl_indent
        return self.col

    def emit(self, s: str) -> None:
        self.out.append(s)
        self.length += len(s)
        k = s.rfind("\n")
        if k >= 0:
            self.col = len(s) - k - 1
        else:
            self.col += len(s)

    def trim(self) -> None:
        """Drop the trailing blanks of the current line (never those of a
        raw string line, which are its content, ``protect``)."""
        while len(self.out) > 0 and self.length > self.protect:
            last = self.out[len(self.out) - 1]
            stripped = last.rstrip(" ")
            if len(stripped) == len(last):
                return
            self.length -= len(last) - len(stripped)
            self.col -= len(last) - len(stripped)
            if stripped == "":
                self.out.pop()
            else:
                self.out[len(self.out) - 1] = stripped
                return

    def flush_suffix(self) -> None:
        for _ind, _mode, d in self.pending_suffix:
            want = d.col
            pad = 2
            if want >= self.col + 2 and want + len(d.text) <= self.width:
                pad = want - self.col
            self.emit(" " * pad)
            if d.src >= 0:
                self.offsets[d.src] = self.length
            self.emit(d.text)
        self.pending_suffix = []

    def newline(self, ind: int, count: int = 1) -> None:
        """Request a line break (``count`` 2: with an empty line before
        the next line)."""
        if len(self.pending_suffix) > 0:
            self.flush_suffix()
        if self.length == 0:
            return  # no leading blank lines
        if count > self.nl_pending:
            self.nl_pending = count
        self.nl_indent = ind
        self.need_nl = False
        self.last_tok = ""

    def materialize(self) -> None:
        if self.nl_pending > 0:
            self.trim()
            self.emit("\n" * self.nl_pending + " " * self.nl_indent)
            self.nl_pending = 0

    def print_text(self, ind: int, d: Doc) -> None:
        if (len(self.pending_suffix) > 0 and not d.attach) or self.need_nl:
            if not d.tok and d.text.strip(" ") == "":
                return  # a space before the forced newline
            if not self.at_line_start():
                self.newline(ind)
            self.need_nl = False
        if d.text == "":
            return
        self.materialize()
        if d.tok and self.last_tok != "" and would_merge(self.last_tok, first_token_text(d)):
            self.emit(" ")
        if d.src >= 0:
            self.offsets[d.src] = self.length
        if d.verbatim:
            base = self.length
            for off in d.inner:
                self.offsets[off] = base + (off - d.src)
        self.emit(d.text)
        if d.verbatim or d.raw:
            self.protect = self.length
        if d.tok:
            self.last_tok = last_token_text(d)
        else:
            self.last_tok = ""

    def fits(self, nxt: tuple[int, int, Doc], rest: list[tuple[int, int, Doc]], width: int,
             must_be_flat: bool) -> bool:
        """Does ``nxt`` fit in ``width`` columns, up to the first newline
        (the rest commands, in their own modes, after it)?"""
        rest_idx = len(rest)
        cmds: list[tuple[int, int, Doc]] = [nxt]
        while width >= 0:
            if len(cmds) == 0:
                if rest_idx == 0:
                    return True
                cmds.append(rest[rest_idx - 1])
                rest_idx -= 1
                continue
            ind, mode, d = cmds.pop()
            k = d.kind
            if k == TEXT:
                s = d.text
                nl = s.find("\n")
                if nl >= 0:
                    return width - nl >= 0
                width -= len(s)
            elif k == CONCAT or k == INDENT:
                j = len(d.parts) - 1
                while j >= 0:
                    cmds.append((ind, mode, d.parts[j]))
                    j -= 1
            elif k == GROUP:
                if must_be_flat and d.brk:
                    return False
                m = mode
                if d.brk:
                    m = MODE_BREAK
                parts = d.parts
                if d.states is not None and m == MODE_FLAT:
                    parts = [d.states[0]]
                j = len(parts) - 1
                while j >= 0:
                    cmds.append((ind, m, parts[j]))
                    j -= 1
            elif k == IFBREAK:
                parts = d.flat
                if mode == MODE_BREAK:
                    parts = d.parts
                j = len(parts) - 1
                while j >= 0:
                    cmds.append((ind, mode, parts[j]))
                    j -= 1
            elif k == LINE:
                if mode == MODE_BREAK:
                    return True
                width -= 1
            elif k == SOFT:
                if mode == MODE_BREAK:
                    return True
            elif k == HARD or k == NL or k == BLANK or k == FORCE_NL:
                return True
        return False

    def render(self, root: Doc) -> str:
        cmds: list[tuple[int, int, Doc]] = [(0, MODE_BREAK, root)]
        while len(cmds) > 0:
            ind, mode, d = cmds.pop()
            k = d.kind
            if k == TEXT:
                self.print_text(ind, d)
            elif k == CONCAT:
                j = len(d.parts) - 1
                while j >= 0:
                    cmds.append((ind, mode, d.parts[j]))
                    j -= 1
            elif k == INDENT:
                j = len(d.parts) - 1
                while j >= 0:
                    cmds.append((ind + INDENT_WIDTH, mode, d.parts[j]))
                    j -= 1
            elif k == GROUP:
                if mode == MODE_FLAT and not self.remeasure:
                    m = MODE_FLAT
                    if d.brk:
                        m = MODE_BREAK
                    parts = d.parts
                    if d.states is not None:
                        parts = [d.states[0]]
                        if d.brk:
                            parts = [d.states[len(d.states) - 1]]
                    j = len(parts) - 1
                    while j >= 0:
                        cmds.append((ind, m, parts[j]))
                        j -= 1
                    continue
                self.remeasure = False
                rem = self.width - self.cur_col()
                if d.states is None:
                    flat_cmd = (ind, MODE_FLAT, group_body(d))
                    if not d.brk and self.fits(flat_cmd, cmds, rem, False):
                        cmds.append(flat_cmd)
                    else:
                        cmds.append((ind, MODE_BREAK, group_body(d)))
                    continue
                states = d.states
                chosen = False
                if not d.brk:
                    first = (ind, MODE_FLAT, states[0])
                    if self.fits(first, cmds, rem, False):
                        cmds.append(first)
                        chosen = True
                if not chosen:
                    i = 1
                    while i < len(states) - 1:
                        cand = (ind, MODE_FLAT, states[i])
                        if self.fits(cand, cmds, rem, False):
                            cmds.append(cand)
                            chosen = True
                            break
                        i += 1
                if not chosen:
                    cmds.append((ind, MODE_BREAK, states[len(states) - 1]))
            elif k == IFBREAK:
                parts = d.flat
                if mode == MODE_BREAK:
                    parts = d.parts
                j = len(parts) - 1
                while j >= 0:
                    cmds.append((ind, mode, parts[j]))
                    j -= 1
            elif k == LINE or k == SOFT:
                if mode == MODE_FLAT and len(self.pending_suffix) == 0 and not self.need_nl:
                    if k == LINE:
                        self.emit(" ")
                        self.last_tok = ""
                    continue
                self.newline(ind)
            elif k == HARD:
                if mode == MODE_FLAT:
                    self.remeasure = True
                self.newline(ind)
            elif k == NL:
                if not self.at_line_start():
                    if mode == MODE_FLAT:
                        self.remeasure = True
                    self.newline(ind)
            elif k == BLANK:
                self.newline(ind, 2)
            elif k == SUFFIX:
                self.pending_suffix.append((ind, mode, d))
            elif k == FORCE_NL:
                self.need_nl = True
        if len(self.pending_suffix) > 0:
            self.flush_suffix()
        self.trim()
        return "".join(self.out)


def first_token_text(d: Doc) -> str:
    if d.verbatim and len(d.text) > 0:
        return d.text[0]
    return d.text


def last_token_text(d: Doc) -> str:
    if d.verbatim and len(d.text) > 0:
        return d.text[len(d.text) - 1]
    return d.text


def group_body(d: Doc) -> Doc:
    if len(d.parts) == 1:
        return d.parts[0]
    return concat(d.parts)


def render(root: Doc, width: int = WIDTH) -> tuple[str, dict[int, int]]:
    """Print ``root`` (its breaks propagated first); the text and the map
    from source offsets to output offsets."""
    propagate_breaks(root)
    p = Printer(width)
    s = p.render(root)
    return s, p.offsets
