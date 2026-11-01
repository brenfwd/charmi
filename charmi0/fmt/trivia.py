"""Comments and the token cursor of the formatter (phase 5.2; decisions
D-296, D-301).

The lexer's trivia mode (``lexer.lex(src, diags, trivia=lexer.TriviaSink())``)
keeps every comment as a ``lexer.Trivia`` and the newline count before
each token.  ``Cursor`` consumes the source tokens and comments in order
and attaches each comment: an own-line comment is *leading* trivia of the
next token (``leading``), a comment after code on its line the *trailing*
comment of the previous token (kept pending and placed at the next
separator, ``trailing``, as a line suffix), and an own-line comment before
a closer is *dangling* (``leading(.., dangling=True)``, printed at the inner
indentation).  ``tok`` / ``tok_if_break`` / ``skip`` / ``verbatim`` /
``raw_string`` are the only ways tokens leave it, and ``check_all_used``
proves each token and comment was emitted exactly once.
"""

from __future__ import annotations

from ..lexer import Token, Trivia
from . import doc as D

class FmtError(Exception):
    """A printer bug: the cursor met a token the printer did not expect, or
    a token or comment was not emitted exactly once."""

    def __init__(self, message: str, offset: int = -1):
        Exception.__init__(self, message)
        self.message = message
        self.offset = offset


def strip_comment(text: str) -> str:
    """A comment as printed: trailing blanks dropped (decisions D-301)."""
    return text.rstrip(" \t")


class Cursor:
    """The source tokens (flattened raw groups, no ``eof``) and comments,
    consumed in order (``emit_range`` jumps for sorted imports)."""

    def __init__(self, text: str, toks: list[Token], comments: list[Trivia], newlines: dict[int, int]):
        self.text = text
        self.toks = toks
        self.comments = comments
        self.newlines = newlines
        self.pos = 0
        self.cpos = 0
        self.tok_limit = len(toks)
        self.com_limit = len(comments)
        self.used_tok = [0] * len(toks)
        self.used_com = [0] * len(comments)
        # The trailing comment of the last token, not emitted yet: the
        # printer places it at the next separator (``trailing``) or before
        # the next token.
        self.pending: list[int] = []
        self.comments_out = 0  # comments emitted so far (a list with one breaks)

    # -- looking ahead ---------------------------------------------------

    def peek(self, k: int = 0) -> Token | None:
        j = self.pos + k
        if j < self.tok_limit:
            return self.toks[j]
        return None

    def peek_text(self, k: int = 0) -> str:
        t = self.peek(k)
        if t is None:
            return ""
        return t.text

    def at(self, s: str) -> bool:
        t = self.peek(0)
        return t is not None and (t.kind == "punct" or t.kind == "kw") and t.text == s

    def next_offset(self) -> int:
        t = self.peek(0)
        if t is None:
            return len(self.text)
        return t.span.start

    def blank_before_next(self) -> bool:
        """The source has an empty line right before the next comment or
        token."""
        if len(self.pending) == 0 and self.cpos < self.com_limit:
            c = self.comments[self.cpos]
            if c.own_line and c.span.start < self.next_offset():
                return c.blank_lines_before > 0
        t = self.peek(0)
        if t is None:
            return False
        if self.cpos < self.com_limit and self.comments[self.cpos].span.start < t.span.start:
            return False
        n = self.newlines.get(t.span.start, 0)
        return n >= 2

    def newline_before_next(self) -> bool:
        """A newline precedes the next token in the source (directly or
        after comments)."""
        t = self.peek(0)
        if t is None:
            return False
        if self.cpos < self.com_limit and self.comments[self.cpos].span.start < t.span.start:
            return True
        return self.newlines.get(t.span.start, 0) > 0

    def has_comment_before(self, offset: int) -> bool:
        if len(self.pending) > 0:
            return True
        return self.cpos < self.com_limit and self.comments[self.cpos].span.start < offset

    def comments_between(self, start: int, end: int) -> bool:
        """Some comment starts in ``[start, end)``."""
        k = self.cpos
        while k < len(self.comments):
            s = self.comments[k].span.start
            if s >= end:
                return False
            if s >= start:
                return True
            k += 1
        return False

    # -- comments ----------------------------------------------------------

    def comment_doc(self, k: int) -> D.Doc:
        c = self.comments[k]
        self.used_com[k] += 1
        self.comments_out += 1
        return D.text(strip_comment(c.text), c.span.start)

    def trailing(self) -> D.Doc:
        """The pending trailing comment (and one that directly follows the
        last token on its line), as a line suffix."""
        self.take_trailing()
        if len(self.pending) == 0:
            return D.EMPTY
        parts: list[D.Doc] = []
        for k in self.pending:
            c = self.comments[k]
            self.used_com[k] += 1
            self.comments_out += 1
            col = c.span.col - 1
            parts.append(D.suffix(strip_comment(c.text), col, c.span.start))
        self.pending = []
        return D.concat(parts)

    def take_trailing(self) -> None:
        if self.cpos < self.com_limit:
            c = self.comments[self.cpos]
            if not c.own_line and c.span.start < self.next_offset():
                self.pending.append(self.cpos)
                self.cpos += 1

    def leading(self, allow_blank: bool, dangling: bool = False) -> D.Doc:
        """The own-line comments before the next token (each on its own
        line), then -- unless ``dangling`` -- a newline before the token.
        ``allow_blank``: keep one empty line where the source had any."""
        tr = self.trailing()
        limit = self.next_offset()
        if self.cpos >= self.com_limit or self.comments[self.cpos].span.start >= limit:
            return tr
        parts: list[D.Doc] = [tr]
        n = 0
        while self.cpos < self.com_limit and self.comments[self.cpos].span.start < limit:
            c = self.comments[self.cpos]
            if not c.own_line:
                # A comment after a token that was emitted as part of a
                # verbatim region's line: still a trailing one.
                self.pending.append(self.cpos)
                self.cpos += 1
                parts.append(self.trailing())
                continue
            if allow_blank and c.blank_lines_before > 0:
                parts.append(D.blank())
            parts.append(D.nl_if_needed())
            parts.append(self.comment_doc(self.cpos))
            self.cpos += 1
            n += 1
        if n > 0 and not dangling:
            parts.append(D.hardline())
            t = self.peek(0)
            if allow_blank and t is not None and self.newlines.get(t.span.start, 0) >= 2:
                parts.append(D.blank())
        return D.concat(parts)

    # -- tokens --------------------------------------------------------------

    def fail(self, want: str) -> FmtError:
        t = self.peek(0)
        if t is None:
            return FmtError(f"cursor mismatch: expected `{want}`, found the end of the input")
        return FmtError(f"cursor mismatch: expected `{want}`, found `{t.text}`", t.span.start)

    def take(self, want: str) -> Token:
        t = self.peek(0)
        if t is None or t.text != want:
            raise self.fail(want)
        self.used_tok[self.pos] += 1
        self.pos += 1
        return t

    def tok(self, want: str) -> D.Doc:
        """The next source token, which must be ``want``, with the comments
        before it."""
        lead = self.leading(False)
        t = self.take(want)
        d = D.text(t.text, t.span.start, True)
        if want == ",":
            d.attach = True
        self.take_trailing()
        if lead is D.EMPTY:
            return d
        return D.concat([lead, d])

    def tok_any(self) -> D.Doc:
        t = self.peek(0)
        if t is None:
            raise self.fail("a token")
        return self.tok(t.text)

    def tok_if_break(self, want: str) -> D.Doc:
        """A source token (a trailing comma) printed only in the broken
        layout of its group."""
        lead = self.leading(False)
        t = self.take(want)
        d = D.text(t.text, t.span.start, True)
        d.attach = True
        self.take_trailing()
        return D.concat([lead, D.if_break([d])])

    def skip(self, want: str) -> D.Doc:
        """A source token that is not printed (a removed separator comma);
        its comments still are."""
        lead = self.leading(False)
        self.take(want)
        self.take_trailing()
        return lead

    def verbatim(self, start: int, end: int) -> D.Doc:
        """The source slice ``[start, end)`` (a raw group or a ``quote``
        body) byte for byte, with every token and comment inside it."""
        lead = self.leading(False)
        t = self.peek(0)
        if t is None or t.span.start != start:
            raise self.fail(self.text[start:start + 1])
        inner: list[int] = []
        while self.pos < self.tok_limit and self.toks[self.pos].span.start < end:
            inner.append(self.toks[self.pos].span.start)
            self.used_tok[self.pos] += 1
            self.pos += 1
        while self.cpos < self.com_limit and self.comments[self.cpos].span.start < end:
            inner.append(self.comments[self.cpos].span.start)
            self.used_com[self.cpos] += 1
            self.cpos += 1
        d = D.text(self.text[start:end], start, True)
        d.verbatim = True
        d.inner = inner
        self.take_trailing()
        return D.concat([lead, d])

    def raw_string(self) -> D.Doc:
        """A D-037 ``\\\\`` raw string: each line re-indented to the
        current indentation, its content unchanged; it ends its line."""
        lead = self.leading(False)
        t = self.peek(0)
        if t is None or t.kind != "str" or not t.is_raw:
            raise self.fail("\\\\")
        self.take(t.text)
        lines = t.text.split("\n")
        first = D.text(lines[0], t.span.start, True)
        first.raw = True
        parts: list[D.Doc] = [lead, first]
        k = 1
        while k < len(lines):
            parts.append(D.hardline())
            ln = D.text(lines[k].lstrip(" \t"))
            ln.raw = True
            parts.append(ln)
            k += 1
        self.take_trailing()
        parts.append(self.trailing())
        parts.append(D.force_nl())
        return D.concat(parts)

    # -- out-of-order emission (sorted imports) ------------------------------

    def save(self) -> tuple[int, int, int, int]:
        return (self.pos, self.cpos, self.tok_limit, self.com_limit)

    def restore(self, st: tuple[int, int, int, int]) -> None:
        self.pos, self.cpos, self.tok_limit, self.com_limit = st

    def check_all_used(self) -> None:
        k = 0
        while k < len(self.toks):
            if self.used_tok[k] != 1:
                t = self.toks[k]
                raise FmtError(f"token `{t.text}` emitted {self.used_tok[k]} times", t.span.start)
            k += 1
        k = 0
        while k < len(self.comments):
            if self.used_com[k] != 1:
                c = self.comments[k]
                raise FmtError(f"comment `{c.text}` emitted {self.used_com[k]} times", c.span.start)
            k += 1
