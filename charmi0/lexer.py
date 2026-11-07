"""Lexer: Charmi source text to tokens (spec 2 "Tokens"; docs/internals.md "Lexer").

``lex(src, diags)`` returns the whole token list, always terminated by one
``eof`` token.  Errors (S002 unterminated literal, S003 bad escape, S004 bad
number, S006 invalid character) are reported to ``diags`` and lexing
continues, so the parser always gets a usable token stream.

Token kinds: ``ident``, ``kw``, ``int``, ``float``, ``str``, ``char``,
``punct``, ``builtin`` (``@name``), ``group`` and ``eof``.

Raw brace groups (spec 6.4 "Brace matching and escaping"; phase 4f,
decisions D-180): a ``{`` in a *candidate argument position*
(``GroupMarker``) opens a group, which ends at the ``}`` that brings its
brace depth back to zero (rule 1; counted iteratively, braces in strings,
chars and comments are not tokens, rule 2; ``\\{`` / ``\\}`` are escaped
punctuation that never count, rule 3).  The group is one ``group`` token
whose ``value`` is its inner token list (nested groups are ``group`` tokens
of their own), ``open_tok`` / ``close_tok`` its braces, ``span`` from ``{``
to ``}``; it keeps the ``{``'s ``nl_before`` and ``doc``.  Inside a group a
mid-line ``\\\\`` is one escaped backslash ``punct`` (rule 4; a ``\\\\``
that is the first non-blank text of its line still starts a D-037 raw
string), and any other ``\\``, a stray ``@``, ``#``, a backquote or a
non-ASCII character is a one-character ``punct`` marked ``invalid`` (rule
6).  S003 / S004 / S006 inside a group are not reported: they are kept on
the token (``deferred``) and reported only when the parser reads the group
as code; S002 is reported at once.  A group the file ends inside is M002 at
its ``{`` (rule 5), with a label at the end of the file.

Token fields beyond docs/internals.md's ``kind/text/span/value/nl_before/doc``:

* ``suffix``  -- literal type suffix of an ``int``/``float`` (``"u8"``, ``"f32"``) or None
* ``is_byte`` -- ``char`` token written ``b'a'`` (value is the byte)
* ``is_raw``  -- ``str`` token written as ``\\\\`` multiline raw lines
* ``escaped`` -- ``punct`` token ``\\{`` or ``\\}`` (spec 6.4 rule 3); its
  ``text`` is the two-character source text, so it never matches ``{``/``}``;
  also the mid-line ``\\\\`` punctuation of a raw group (rule 4).
* ``invalid`` -- a rule-6 character (or mid-line ``\\\\``) inside a raw
  group: a ``punct`` a macro may use, dropped (with its deferred S006) when
  the group is parsed as code.
* ``deferred`` -- the ``LexError`` s of a token inside a raw group, reported
  by the parser when it reads the token as code (phase 4f, D-180).
* ``open_tok`` / ``close_tok`` -- a ``group`` token's braces (``close_tok``
  None for a group the file ends inside, M002).
* ``relex`` -- a ``group`` token with a mid-line ``\\\\`` directly inside:
  read as code it is lexed again as ordinary Charmi (``relex_group``), so
  the ``\\\\`` starts a raw string there (decisions D-190).
* ``invisible`` -- a parenthesis made up by ``parser.parse_fragment``'s
  caller for an invisible group (phase 4e, D-174); never set by ``lex``.

``text`` is always the exact source slice of the token.  ``value`` is the
decoded literal: ``int`` for int tokens, ``float`` for float tokens, ``bytes``
(UTF-8) for strings, an ``int`` code point / byte for char tokens, and the
name without ``@`` for builtin tokens.
"""

from __future__ import annotations

import re
import sys
from dataclasses import dataclass

from .diagnostics import Diagnostics, Label, SourceFile, Span, TooManyErrors

KEYWORDS: set[str] = {
    "fn", "struct", "enum", "union", "type", "const", "let", "var", "mut",
    "if", "else", "while", "for", "in", "loop", "break", "continue", "return",
    "match", "comptime", "pub", "import", "package", "extern", "unsafe", "linear",
    "and", "or", "not", "true", "false", "null", "defer", "try", "as",
    "quote", "interface", "dyn", "errdefer",
}

INT_SUFFIXES: set[str] = {
    "u8", "u16", "u32", "u64", "u128", "usize",
    "i8", "i16", "i32", "i64", "i128", "isize",
}

FLOAT_SUFFIXES: set[str] = {"f32", "f64"}

# Longest match first.
PUNCT3: list[str] = ["..."]
PUNCT2: list[str] = [
    "+%", "-%", "*%", "**", "??", "|>", "..", "=>", "->", "::",
    "+=", "-=", "*=", "&=", "|=", "^=",
    "==", "!=", "<=", ">=", "<<", ">>",
]
PUNCT1: str = "+-*/%=<>&|^~!?(){}[],:;.$"

# Phase 5i (decisions D-285): the punctuation that can start with each
# character, longest first (``lex_token`` tries them in this order, as it
# tried PUNCT3, PUNCT2 then PUNCT1), and compiled patterns matched at a
# position: the rest of an identifier, blanks.
PUNCT_BY_FIRST: dict[str, list[str]] = {}


def build_punct_table() -> None:
    for p in PUNCT3 + PUNCT2:
        if p[0] not in PUNCT_BY_FIRST:
            PUNCT_BY_FIRST[p[0]] = []
        PUNCT_BY_FIRST[p[0]].append(p)
    for c in PUNCT1:
        if c not in PUNCT_BY_FIRST:
            PUNCT_BY_FIRST[c] = []
        PUNCT_BY_FIRST[c].append(c)


build_punct_table()
IDENT_START_CHARS: frozenset[str] = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ_")
DIGIT_CHARS: frozenset[str] = frozenset("0123456789")
IDENT_REST_RE = re.compile(r"[A-Za-z0-9_]*")
BLANKS_RE = re.compile(r"[ \t\r]*")

SIMPLE_ESCAPES: dict[str, int] = {
    "n": 10,
    "t": 9,
    "r": 13,
    "\\": 92,
    '"': 34,
    "'": 39,
    "0": 0,
    "{": 123,
    "}": 125,
}


class LexError:
    """A lexical error (S003 / S004 / S006) of a token inside a raw brace
    group: kept on the token (``Token.deferred``) and reported only when the
    group is parsed as code (spec 6.4 rule 6; decisions D-180)."""

    def __init__(self, code: str, message: str, span: Span, label: str = ""):
        self.code = code
        self.message = message
        self.span = span
        self.label = label

    def __repr__(self) -> str:
        return f"<LexError {self.code} {self.message!r}>"


@dataclass(eq=False, slots=True)
class Token:
    kind: str
    text: str
    span: Span
    value: object = None
    nl_before: bool = False
    doc: str | None = None
    suffix: str | None = None
    is_byte: bool = False
    is_raw: bool = False
    escaped: bool = False
    # A parenthesis a fragment parse made up for an invisible group (an
    # `Ast(.Expr)` / `Ast(.Type)` splice, phase 4e, decisions D-174): the
    # parser marks the `ast.Paren` it opens, which `Ast(K)` accessors look
    # through.  Never set by `lex`.
    invisible: bool = False
    # Phase 4f (spec 6.4, decisions D-180): a rule-6 character inside a raw
    # group; the lexical errors kept for a token inside one; a ``group``
    # token's braces.
    invalid: bool = False
    deferred: "list[LexError] | None" = None
    open_tok: "Token | None" = None
    close_tok: "Token | None" = None
    relex: bool = False

    def __repr__(self) -> str:
        return f"Token({self.kind}, {self.text!r}, {self.span.line}:{self.span.col})"


def is_ident_start(c: str) -> bool:
    return ("a" <= c <= "z") or ("A" <= c <= "Z") or c == "_"


def is_digit(c: str) -> bool:
    return "0" <= c <= "9"


def is_ident_char(c: str) -> bool:
    return is_ident_start(c) or is_digit(c)


def is_hex_digit(c: str) -> bool:
    return is_digit(c) or ("a" <= c <= "f") or ("A" <= c <= "F")


def is_base_digit(c: str, base: int) -> bool:
    if base == 2:
        return c == "0" or c == "1"
    if base == 8:
        return "0" <= c <= "7"
    if base == 16:
        return is_hex_digit(c)
    return is_digit(c)


def base_name(base: int) -> str:
    if base == 2:
        return "binary"
    if base == 8:
        return "octal"
    if base == 16:
        return "hexadecimal"
    return "decimal"


def is_token_start(c: str) -> bool:
    """True if ``c`` can begin some token (or is whitespace / a comment start)."""
    if is_ident_start(c) or is_digit(c):
        return True
    if c == '"' or c == "'" or c == "@" or c == "\\":
        return True
    if c == " " or c == "\t" or c == "\r" or c == "\n" or c == "/":
        return True
    return PUNCT1.find(c) >= 0


# ---------------------------------------------------------------------------
# Raw brace groups: the candidate rule (spec 6.4 implementation note; D-180)

# Keywords that open a head whose `{` is the body, never a group.
HEAD_KEYWORDS: tuple[str, ...] = ("if", "while", "match", "for")
# Keywords that end an expression (a head ends at a `{` after one).
EXPR_END_KEYWORDS: tuple[str, ...] = ("true", "false", "null", "break", "continue", "return")
# Item keywords: at the start of a line they end a body-less `fn` signature.
ITEM_START_KEYWORDS: tuple[str, ...] = ("pub", "const", "import", "extern", "comptime", "package")


class MarkFrame:
    """An open ``(`` / ``[`` / ``{`` seen by ``GroupMarker``; ``call``: a
    ``(`` that opens a call's argument list."""

    def __init__(self, kind: str, call: bool):
        self.kind = kind
        self.call = call


def ends_expr(t: Token) -> bool:
    """``t`` can end an expression (a head ends at a ``{`` after it)."""
    k = t.kind
    if k == "ident" or k == "int" or k == "float" or k == "str" or k == "char":
        return True
    if k == "kw":
        return t.text in EXPR_END_KEYWORDS
    if k == "punct":
        return t.text == ")" or t.text == "]" or t.text == "}" or t.text == "?"
    return False


class GroupMarker:
    """Decides which ``{`` opens a raw brace group (spec 6.4 implementation
    note, decisions D-180), from the tokens seen so far: the lexer feeds it
    every token it makes, and ``macros.build_fragment`` the tokens of an
    expansion.  A plain ``{`` is a *candidate* when it is

    * the first token after a call's ``(`` -- a ``(`` directly after an
      identifier, ``)``, ``]``, ``?`` or ``@builtin`` (on the same line where
      newlines matter), but not ``fn NAME(`` -- or after a ``,`` directly
      inside such a ``(`` (the ``.{`` of 5e's anonymous tuples was removed
      in phase 5.1c, decisions D-293);
    * on the same line directly after the ``)`` of a call (a trailing
      group, ``html() { ... }``).

    A ``{`` after a name or a path is never a group (spec 6.4's
    implementation note: everywhere else braces are lexed normally): a
    struct literal ``P { x: 1 }`` -- and the paren-less ``packet { ... }``
    the parser finds in its shape (decisions D-181, D-190) -- is ordinary
    code.

    Never a group: the ``{`` that ends an ``if`` / ``while`` / ``match`` /
    ``for`` head (``heads``: any ``{`` at the head's depth while it is open)
    or opens a ``fn`` declaration's or closure's body (``sigs``: any ``{`` at
    the depth of an open ``fn`` signature).  "Same line" is D-002's rule:
    newlines matter only directly inside braces and at the top level."""

    def __init__(self) -> None:
        self.frames: list[MarkFrame] = []
        self.prev: Token | None = None
        self.prev2: Token | None = None
        self.closed_call = False  # ``prev`` is a ``)`` that closed a call's ``(``
        self.heads: list[int] = []  # frame depths of the open heads
        self.sigs: list[int] = []  # frame depths of the open ``fn`` signatures

    def sensitive(self) -> bool:
        """Newlines matter here (D-038): at the top level or directly inside
        braces."""
        n = len(self.frames)
        return n == 0 or self.frames[n - 1].kind == "{"

    def candidate(self, tok: Token) -> bool:
        """Is the plain ``{`` token ``tok`` (not fed yet) a raw group?"""
        d = len(self.frames)
        if len(self.heads) > 0 and self.heads[len(self.heads) - 1] == d:
            return False
        if len(self.sigs) > 0 and self.sigs[len(self.sigs) - 1] == d:
            return False
        p = self.prev
        if p is None:
            return False
        if p.kind == "punct" and (p.text == "(" or p.text == ","):
            return d > 0 and self.frames[d - 1].kind == "(" and self.frames[d - 1].call
        if tok.nl_before and self.sensitive():
            return False
        if p.kind == "punct" and p.text == ")":
            return self.closed_call
        return False

    def is_call_paren(self, tok: Token) -> bool:
        p = self.prev
        if p is None:
            return False
        if tok.nl_before and self.sensitive():
            return False  # D-002: a `(` at the start of a line is no call
        if p.kind == "ident":
            q = self.prev2
            return not (q is not None and q.kind == "kw" and q.text == "fn")
        if p.kind == "builtin":
            return True
        return p.kind == "punct" and (p.text == ")" or p.text == "]" or p.text == "?")

    def trim(self, depth: int) -> None:
        """Forget the heads and signatures opened inside closed frames."""
        while len(self.heads) > 0 and self.heads[len(self.heads) - 1] > depth:
            self.heads.pop()
        while len(self.sigs) > 0 and self.sigs[len(self.sigs) - 1] > depth:
            self.sigs.pop()

    def pop_sigs(self, depth: int) -> None:
        while len(self.sigs) > 0 and self.sigs[len(self.sigs) - 1] == depth:
            self.sigs.pop()

    def feed(self, tok: Token) -> None:
        k = tok.kind
        t = tok.text
        d = len(self.frames)
        closed_call = False
        if tok.nl_before and len(self.sigs) > 0 and self.sigs[len(self.sigs) - 1] == d:
            if (k == "kw" and t in ITEM_START_KEYWORDS) or k == "builtin":
                self.pop_sigs(d)  # the next item after a body-less `fn` (`@intrinsic`)
        if k == "kw":
            if t in HEAD_KEYWORDS:
                self.heads.append(d)
            elif t == "fn":
                self.sigs.append(d)
        elif k == "punct":
            if t == "(":
                self.frames.append(MarkFrame("(", self.is_call_paren(tok)))
            elif t == "[":
                self.frames.append(MarkFrame("[", False))
            elif t == "{":
                if len(self.sigs) > 0 and self.sigs[len(self.sigs) - 1] == d:
                    self.pop_sigs(d)  # a `fn`'s body
                elif (len(self.heads) > 0 and self.heads[len(self.heads) - 1] == d and self.prev is not None
                      and ends_expr(self.prev)):
                    self.heads.pop()  # a head's body
                self.frames.append(MarkFrame("{", False))
            elif t == ")" or t == "]":
                want = "("
                if t == "]":
                    want = "["
                j = d - 1
                while j >= 0 and self.frames[j].kind != want and self.frames[j].kind != "{":
                    j -= 1
                if j >= 0 and self.frames[j].kind == want:
                    closed_call = self.frames[j].call
                    del self.frames[j:]
                    self.trim(j)
            elif t == "}":
                j = d - 1
                while j >= 0 and self.frames[j].kind != "{":
                    j -= 1
                if j >= 0:
                    del self.frames[j:]
                    self.trim(j)
            elif t == "," or t == "=" or t == ";":
                self.pop_sigs(d)  # a `fn` type ends: `cb: fn(i32) i32,`
        self.prev2 = self.prev
        self.prev = tok
        self.closed_call = closed_call


class GroupFrame:
    """A raw group being lexed: its ``{``, the list it goes into, its inner
    tokens, and the plain braces open inside it."""

    def __init__(self, open_tok: Token, parent: list[Token]):
        self.open_tok = open_tok
        self.parent = parent
        self.inner: list[Token] = []
        self.depth = 0
        self.relex = False  # a mid-line `\\` directly inside (D-190)


def is_plain_brace(tok: Token, text: str) -> bool:
    return tok.kind == "punct" and tok.text == text


def group_token(src: SourceFile, open_tok: Token, inner: list[Token], close_tok: Token | None) -> Token:
    """The ``group`` token of ``{`` ``inner`` ``}`` (decisions D-180)."""
    end = len(src.text)
    if close_tok is not None:
        end = close_tok.span.end
    g = Token(kind="group", text=src.text[open_tok.span.start:end], span=Span(src, open_tok.span.start, end),
              value=inner, nl_before=open_tok.nl_before, doc=open_tok.doc)
    g.open_tok = open_tok
    g.close_tok = close_tok
    return g


def nest_groups(src: SourceFile, flat: list[Token]) -> list[Token]:
    """The token list ``flat`` (no ``group`` tokens, ending in ``eof``)
    with each candidate brace group (``GroupMarker``) made one ``group``
    token, as ``lex`` would (the tokens of a macro expansion, phase 4f).
    Braces match by depth; nothing is re-lexed."""
    marker = GroupMarker()
    out: list[Token] = []
    stack: list[GroupFrame] = []
    for tok in flat:
        if tok.kind == "eof":
            break
        if is_plain_brace(tok, "{"):
            if marker.candidate(tok):
                marker.feed(tok)
                f = GroupFrame(tok, out)
                stack.append(f)
                out = f.inner
                continue
            marker.feed(tok)
            if len(stack) > 0:
                stack[len(stack) - 1].depth += 1
            out.append(tok)
            continue
        if is_plain_brace(tok, "}"):
            marker.feed(tok)
            if len(stack) > 0:
                top = stack[len(stack) - 1]
                if top.depth == 0:
                    stack.pop()
                    out = top.parent
                    out.append(group_token(src, top.open_tok, top.inner, tok))
                    continue
                top.depth -= 1
            out.append(tok)
            continue
        marker.feed(tok)
        out.append(tok)
    while len(stack) > 0:
        top = stack.pop()
        out = top.parent
        out.append(group_token(src, top.open_tok, top.inner, None))
    out.append(flat[len(flat) - 1])
    return out


class Trivia:
    """One ``//`` or ``///`` comment of a file lexed in trivia mode (phase
    5.2, the formatter; decisions D-296): ``kind`` "line" or "doc"
    (``///`` but not ``////``), ``text`` the exact source text from the
    first ``/`` to the end of its line (without the newline), ``span`` its
    span, ``own_line``: only blanks precede it on its line, and
    ``blank_lines_before``: the number of empty lines between it and the
    previous token or comment."""

    def __init__(self, kind: str, text: str, span: Span, own_line: bool, blank_lines_before: int):
        self.kind = kind
        self.text = text
        self.span = span
        self.own_line = own_line
        self.blank_lines_before = blank_lines_before

    def __repr__(self) -> str:
        return f"Trivia({self.kind}, {self.text!r}, {self.span.line}:{self.span.col})"


class TriviaSink:
    """What ``lex(src, diags, trivia=sink)`` keeps beyond the tokens (phase
    5.2, decisions D-296): every comment in source order (also those inside
    raw groups and ``quote`` bodies), and for each token's start offset the
    number of newlines between it and the previous token or comment."""

    def __init__(self) -> None:
        self.comments: list[Trivia] = []
        self.newlines: dict[int, int] = {}


class Lexer:
    def __init__(self, src: SourceFile, diags: Diagnostics, trivia: TriviaSink | None = None):
        self.src = src
        # Phase 5.2 (decisions D-296): only the top-level ``lex`` fills a
        # sink; ``relex_group``, ``nest_groups`` and macro lexing never do.
        self.trivia = trivia
        self.nl_count = 0
        self.text = src.text
        self.n = len(src.text)
        self.i = 0
        self.diags = diags
        self.tokens: list[Token] = []
        self.nl_before = False
        self.doc_lines: list[str] = []
        # Raw brace groups (phase 4f, D-180): the list tokens go into (the
        # innermost open group's), the open groups, the candidate rule, the
        # errors kept for the next token, and the last token made.
        self.out: list[Token] = self.tokens
        self.gframes: list[GroupFrame] = []
        self.marker = GroupMarker()
        self.pending: list[LexError] = []
        self.last: Token | None = None
        # ``relex_group``: lexing a group's text again as code -- every
        # error is kept on its token, and an S002 means the ordinary
        # reading does not fit the group (D-190).
        self.relexing = False
        self.relex_failed = False

    # -- helpers ---------------------------------------------------------

    def span(self, start: int, end: int) -> Span:
        return Span(self.src, start, end)

    def error(self, code: str, message: str, start: int, end: int, label: str = "") -> None:
        if end <= start:
            end = start + 1
            if end > self.n:
                end = self.n
        if self.relexing and code == "S002":
            self.relex_failed = True
            return
        if (len(self.gframes) > 0 or self.relexing) and code != "S002":
            # Inside a raw group: kept on the next token, reported only if
            # the group is parsed as code (spec 6.4 rule 6, D-180).
            self.pending.append(LexError(code, message, self.span(start, end), label))
            return
        self.diags.error(code, message, self.span(start, end), label=label)

    def char_at(self, k: int) -> str:
        if k < self.n:
            return self.text[k]
        return ""

    def push(self, kind: str, start: int, end: int, value: object) -> Token:
        tok = Token(kind, self.text[start:end], Span(self.src, start, end), value, self.nl_before)
        if self.trivia is not None:
            self.trivia.newlines[start] = self.nl_count
            self.nl_count = 0
        if len(self.doc_lines) > 0:
            tok.doc = "\n".join(self.doc_lines)
            self.doc_lines = []
        if len(self.pending) > 0:
            tok.deferred = self.pending
            self.pending = []
        self.nl_before = False
        self.emit(tok)
        return tok

    def emit(self, tok: Token) -> None:
        """Add ``tok`` to the current list, opening a raw group at a
        candidate ``{`` (``GroupMarker``) and closing one at the ``}`` that
        brings its depth back to zero (spec 6.4 rule 1, D-180)."""
        self.last = tok
        if tok.kind == "punct" and tok.text == "{":
            if self.marker.candidate(tok):
                self.marker.feed(tok)
                f = GroupFrame(tok, self.out)
                self.gframes.append(f)
                self.out = f.inner
                return
            self.marker.feed(tok)
            if len(self.gframes) > 0:
                self.gframes[len(self.gframes) - 1].depth += 1
            self.out.append(tok)
            return
        if tok.kind == "punct" and tok.text == "}":
            self.marker.feed(tok)
            if len(self.gframes) > 0:
                top = self.gframes[len(self.gframes) - 1]
                if top.depth == 0:
                    self.gframes.pop()
                    self.out = top.parent
                    g = group_token(self.src, top.open_tok, top.inner, tok)
                    g.relex = top.relex
                    self.out.append(g)
                    return
                top.depth -= 1
            self.out.append(tok)
            return
        if tok.kind != "eof":
            self.marker.feed(tok)
        self.out.append(tok)

    def close_unterminated(self) -> None:
        """At the end of the file: every open raw group is M002, once, at
        the outermost one's ``{`` (spec 6.4 rule 5; no S005 follows, D-180)."""
        if len(self.gframes) == 0:
            return
        outer = self.gframes[0].open_tok
        eof_span = self.span(self.n, self.n)
        self.pending = []
        self.diags.error("M002", "unterminated brace group: the file ends before its closing `}`", outer.span,
                         label="this `{` is never closed",
                         secondary=[Label(eof_span, "end of file reached here")],
                         help="close the group with `}`; a literal brace inside it is written `\\{` or `\\}` "
                              "(spec 6.4 rules 1, 3, 5)")
        while len(self.gframes) > 0:
            top = self.gframes.pop()
            self.out = top.parent
            self.out.append(group_token(self.src, top.open_tok, top.inner, None))

    # -- driver ----------------------------------------------------------

    def run(self) -> list[Token]:
        if self.text.startswith("﻿"):
            self.i = 1
        while True:
            self.skip_trivia()
            if self.i >= self.n:
                self.close_unterminated()
                self.push("eof", self.n, self.n, None)
                break
            self.lex_token()
        return self.tokens

    def skip_trivia(self) -> None:
        text = self.text
        n = self.n
        i = self.i
        while i < n:
            c = text[i]
            if c == "\n":
                self.nl_before = True
                self.nl_count += 1
                i += 1
            elif c == " " or c == "\t" or c == "\r":
                i = BLANKS_RE.match(text, i).end()
            elif c == "/" and i + 1 < n and text[i + 1] == "/":
                end = text.find("\n", i)
                if end < 0:
                    end = n
                if self.trivia is not None:
                    self.record_comment(i, end)
                if text.startswith("///", i) and not text.startswith("////", i):
                    line = text[i + 3 : end]
                    if line.endswith("\r"):
                        line = line[: len(line) - 1]
                    if line.startswith(" "):
                        line = line[1:]
                    self.doc_lines.append(line)
                i = end
            else:
                break
        self.i = i

    def record_comment(self, start: int, end: int) -> None:
        """Trivia mode (phase 5.2): keep the comment ``text[start:end]``."""
        text = self.text
        kind = "line"
        if text.startswith("///", start) and not text.startswith("////", start):
            kind = "doc"
        stop = end
        if stop > start and text[stop - 1] == "\r":
            stop -= 1
        own = self.line_start(start)
        blanks = 0
        if self.nl_count > 1:
            blanks = self.nl_count - 1
        assert self.trivia is not None
        self.trivia.comments.append(Trivia(kind, text[start:stop], Span(self.src, start, stop), own, blanks))
        self.nl_count = 0

    def lex_token(self) -> None:
        text = self.text
        start = self.i
        c = text[start]
        if c in IDENT_START_CHARS:
            if c == "b" and self.char_at(start + 1) == "'":
                self.lex_char(start, True)
                return
            j = IDENT_REST_RE.match(text, start + 1).end()
            word = text[start:j]
            self.i = j
            if word in KEYWORDS:
                self.push("kw", start, j, None)
            else:
                self.push("ident", start, j, None)
            return
        cands = PUNCT_BY_FIRST.get(c)
        if cands is not None:
            for p in cands:
                if len(p) == 1 or text.startswith(p, start):
                    self.i = start + len(p)
                    self.push("punct", start, self.i, None)
                    return
        if c in DIGIT_CHARS:
            self.lex_number()
            return
        if c == '"':
            self.lex_string()
            return
        if c == "'":
            self.lex_char(start, False)
            return
        if c == "@":
            j = start + 1
            if j < self.n and is_ident_start(text[j]):
                while j < self.n and is_ident_char(text[j]):
                    j += 1
                self.i = j
                self.push("builtin", start, j, text[start + 1 : j])
                return
            if len(self.gframes) > 0:
                self.invalid_punct(start, start + 1, "expected a builtin or attribute name after `@`")
                return
            self.i = start + 1
            self.error("S006", "expected a builtin or attribute name after `@`", start, start + 1)
            return
        if c == "\\":
            nxt = self.char_at(start + 1)
            if nxt == "\\":
                if len(self.gframes) > 0 and not self.line_start(start):
                    # Rule 4: inside a raw group a mid-line `\\\\` is one
                    # backslash token; a raw string must start its line (D-180).
                    tok = self.invalid_punct(start, start + 2, "`\\\\` inside a `{ ... }` argument is a backslash "
                                             "token here; a multiline raw string must start its line")
                    tok.escaped = True
                    self.gframes[len(self.gframes) - 1].relex = True  # its code reading lexes it again (D-190)
                    return
                self.lex_raw_string()
                return
            if nxt == "{" or nxt == "}":
                self.i = start + 2
                tok = self.push("punct", start, start + 2, None)
                tok.escaped = True
                return
            if len(self.gframes) > 0:
                self.invalid_punct(start, start + 1, "unexpected `\\`")
                return
            self.i = start + 1
            self.error("S006", "unexpected `\\`", start, start + 1)
            return
        if len(self.gframes) > 0:
            # Rule 6: a one-character `Token.Punct` a DSL may use (D-180).
            self.invalid_punct(start, start + 1, f"invalid character `{c}` in source")
            return
        # Invalid character(s): report one error per run and skip them.
        j = start + 1
        while j < self.n and not is_token_start(text[j]):
            j += 1
        self.i = j
        if j - start == 1:
            self.error("S006", f"invalid character `{c}` in source", start, j)
        else:
            self.error("S006", f"invalid characters `{text[start:j]}` in source", start, j)

    # -- numbers ---------------------------------------------------------

    def lex_number(self) -> None:
        text = self.text
        start = self.i
        # After a `.` (tuple field access `t.0.1`) a number is never a float.
        int_only = False
        last = self.last
        if last is not None and last.kind == "punct" and last.text == "." and last.span.end == start:
            int_only = True
        base = 10
        i = start
        prefix = text[start : start + 2]
        if prefix == "0x" or prefix == "0b" or prefix == "0o":
            if prefix == "0x":
                base = 16
            elif prefix == "0b":
                base = 2
            else:
                base = 8
            i = start + 2
        digits_start = i
        while i < self.n and (is_base_digit(text[i], base) or text[i] == "_"):
            i += 1
        digits_end = i
        is_float = False
        if base == 10 and not int_only:
            if i + 1 < self.n and text[i] == "." and is_digit(text[i + 1]):
                is_float = True
                i += 1
                while i < self.n and (is_digit(text[i]) or text[i] == "_"):
                    i += 1
            if i < self.n and (text[i] == "e" or text[i] == "E"):
                j = i + 1
                if j < self.n and (text[j] == "+" or text[j] == "-"):
                    j += 1
                if j < self.n and is_digit(text[j]):
                    is_float = True
                    i = j
                    while i < self.n and (is_digit(text[i]) or text[i] == "_"):
                        i += 1
        num_end = i
        while i < self.n and is_ident_char(text[i]):
            i += 1
        suffix = text[num_end:i]
        self.i = i
        digits = text[digits_start:digits_end].replace("_", "")
        if digits == "":
            if suffix != "" and is_digit(suffix[0]):
                # `0o8`, `0b2`: a digit outside the base, as for `0o18`.
                self.error("S004", f"invalid digit `{suffix[0]}` in {base_name(base)} literal", start, i)
            else:
                self.error("S004", f"{base_name(base)} literal has no digits", start, i)
            tok = self.push("int", start, i, 0)
            return
        if suffix != "" and not is_float and suffix in FLOAT_SUFFIXES and base == 10:
            is_float = True
        if suffix != "":
            ok = False
            if is_float:
                ok = suffix in FLOAT_SUFFIXES
            else:
                ok = suffix in INT_SUFFIXES
            if not ok:
                if is_digit(suffix[0]):
                    msg = f"invalid digit `{suffix[0]}` in {base_name(base)} literal"
                else:
                    msg = f"invalid suffix `{suffix}` on number literal"
                self.error("S004", msg, start, i)
                suffix = ""
        if is_float:
            value = float(text[start:num_end].replace("_", ""))
            tok = self.push("float", start, i, value)
        else:
            value = int(digits, base)
            tok = self.push("int", start, i, value)
        if suffix != "":
            tok.suffix = suffix

    def invalid_punct(self, start: int, end: int, message: str) -> Token:
        """A rule-6 punctuation token inside a raw group (spec 6.4): its S006
        is kept, reported only if the group is parsed as code (D-180)."""
        self.pending.append(LexError("S006", message, self.span(start, end)))
        self.i = end
        tok = self.push("punct", start, end, None)
        tok.invalid = True
        return tok

    def line_start(self, start: int) -> bool:
        """Only spaces and tabs precede ``start`` on its line."""
        k = start - 1
        while k >= 0:
            c = self.text[k]
            if c == "\n":
                return True
            if c != " " and c != "\t" and c != "\r" and c != "\ufeff":
                return False
            k -= 1
        return True

    # -- strings and chars -----------------------------------------------

    def read_escape(self, i: int, mode: str) -> tuple[int, int]:
        """Decode the escape starting at the backslash ``text[i]``.

        ``mode`` is ``"str"``, ``"char"`` or ``"byte"``.  Returns
        ``(value, next_index)``; value is -1 after a reported error.
        """
        text = self.text
        j = i + 1
        if j >= self.n or text[j] == "\n":
            return -1, j
        e = text[j]
        if e in SIMPLE_ESCAPES:
            return SIMPLE_ESCAPES[e], j + 1
        if e == "x":
            k = j + 1
            while k < self.n and k < j + 3 and is_hex_digit(text[k]):
                k += 1
            if k - (j + 1) != 2:
                self.error("S003", "`\\x` escape needs exactly two hex digits", i, k)
                return -1, k
            v = int(text[j + 1 : k], 16)
            if mode != "byte" and v > 0x7F:
                self.error(
                    "S003",
                    "`\\x` escape above `\\x7f` is only allowed in byte literals; use `\\u{...}`",
                    i,
                    k,
                )
                return -1, k
            return v, k
        if e == "u":
            if self.char_at(j + 1) != "{":
                self.error("S003", "`\\u` escape must be written `\\u{XXXX}`", i, j + 1)
                return -1, j + 1
            k = j + 2
            while k < self.n and is_hex_digit(text[k]):
                k += 1
            ndigits = k - (j + 2)
            if self.char_at(k) != "}" or ndigits == 0 or ndigits > 6:
                self.error("S003", "`\\u{...}` escape needs 1 to 6 hex digits and a closing `}`", i, k)
                return -1, k
            v = int(text[j + 2 : k], 16)
            if v > 0x10FFFF or (v >= 0xD800 and v <= 0xDFFF):
                self.error("S003", "`\\u{...}` escape is not a Unicode scalar value", i, k + 1)
                return -1, k + 1
            if mode == "byte":
                self.error("S003", "`\\u{...}` escape is not allowed in a byte literal; use `\\xNN`", i, k + 1)
                return -1, k + 1
            return v, k + 1
        self.error("S003", f"unknown escape sequence `\\{e}`", i, j + 1)
        return -1, j + 1

    def lex_string(self) -> None:
        text = self.text
        start = self.i
        i = start + 1
        buf = bytearray()
        while True:
            if i >= self.n or text[i] == "\n":
                self.error("S002", "unterminated string literal", start, i, label="string starts here")
                break
            c = text[i]
            if c == '"':
                i += 1
                break
            if c == "\\":
                v, i = self.read_escape(i, "str")
                if v >= 0:
                    buf.extend(chr(v).encode("utf-8"))
                continue
            buf.extend(c.encode("utf-8"))
            i += 1
        self.i = i
        self.push("str", start, i, bytes(buf))

    def lex_raw_string(self) -> None:
        """Multiline raw string: consecutive lines starting with ``\\\\``."""
        text = self.text
        start = self.i
        i = start
        parts: list[str] = []
        end = start
        while True:
            content_start = i + 2
            eol = text.find("\n", content_start)
            if eol < 0:
                eol = self.n
            line_end = eol
            if line_end > content_start and text[line_end - 1] == "\r":
                line_end -= 1
            parts.append(text[content_start:line_end])
            end = line_end
            if eol >= self.n:
                break
            k = eol + 1
            while k < self.n and (text[k] == " " or text[k] == "\t"):
                k += 1
            if text.startswith("\\\\", k):
                i = k
                continue
            break
        self.i = end
        tok = self.push("str", start, end, "\n".join(parts).encode("utf-8"))
        tok.is_raw = True

    def lex_char(self, start: int, is_byte: bool) -> None:
        text = self.text
        i = start + 1
        if is_byte:
            i = start + 2
        mode = "char"
        if is_byte:
            mode = "byte"
        v = 0
        if i >= self.n or text[i] == "\n":
            self.error("S002", "unterminated character literal", start, i)
            self.i = i
            self.finish_char(start, i, 0, is_byte)
            return
        if text[i] == "'":
            self.error("S002", "empty character literal", start, i + 1)
            self.i = i + 1
            self.finish_char(start, i + 1, 0, is_byte)
            return
        if text[i] == "\\":
            v, i = self.read_escape(i, mode)
        else:
            v = ord(text[i])
            if is_byte and v > 0x7F:
                self.error("S003", "non-ASCII character in byte literal; use `\\xNN`", i, i + 1)
                v = -1
            i += 1
        if i < self.n and text[i] == "'":
            i += 1
        else:
            k = i
            while k < self.n and text[k] != "\n" and text[k] != "'":
                k += 1
            if k < self.n and text[k] == "'":
                self.error("S002", "character literal must contain exactly one character", start, k + 1)
                i = k + 1
            else:
                self.error("S002", "unterminated character literal", start, i)
        if v < 0:
            v = 0
        self.i = i
        self.finish_char(start, i, v, is_byte)

    def finish_char(self, start: int, end: int, value: int, is_byte: bool) -> None:
        tok = self.push("char", start, end, value)
        tok.is_byte = is_byte


def lex(src: SourceFile, diags: Diagnostics, trivia: TriviaSink | None = None) -> list[Token]:
    """Tokenize ``src``; the result always ends with an ``eof`` token.  With
    ``trivia`` (the formatter, phase 5.2; decisions D-296) the comments and
    the newline counts are kept in it too; the tokens are the same."""
    return Lexer(src, diags, trivia).run()


def relex_group(src: SourceFile, g: Token) -> list[Token] | None:
    """The inner tokens of the raw group ``g`` lexed again as ordinary
    Charmi, for reading it as code -- a block, a struct-literal body (spec
    6.4's table: "exactly as if no macro feature existed"; decisions
    D-190): a mid-line ``\\\\`` starts a raw string again.  Lexical errors
    are kept on the tokens (``deferred``); nested groups are groups again.
    None if the ordinary reading does not end at the group's ``}`` (a raw
    string swallowing it, an unterminated literal): the group's own tokens
    stay, as rule 4 lexes them."""
    if g.open_tok is None or g.close_tok is None:
        return None
    lx = Lexer(src, Diagnostics())
    lx.relexing = True
    lx.i = g.open_tok.span.start
    lx.n = g.close_tok.span.end
    while True:
        lx.skip_trivia()
        if lx.i >= lx.n:
            break
        lx.lex_token()
    toks = lx.tokens
    if lx.relex_failed or len(lx.gframes) > 0 or len(toks) < 2:
        return None
    first = toks[0]
    last = toks[len(toks) - 1]
    if not is_plain_brace(first, "{") or not is_plain_brace(last, "}") or last.span.end != g.close_tok.span.end:
        return None
    depth = 0
    k = 0
    while k < len(toks):
        t = toks[k]
        if is_plain_brace(t, "{"):
            depth += 1
        elif is_plain_brace(t, "}"):
            depth -= 1
            if depth == 0 and k != len(toks) - 1:
                return None
        k += 1
    if depth != 0 or len(lx.pending) > 0:
        return None
    return toks[1:len(toks) - 1]


def tok_list(tok: Token) -> list[Token]:
    """The inner tokens of a ``group`` token."""
    v = tok.value
    if isinstance(v, list):
        return v
    return []


def format_tokens(tokens: list[Token]) -> list[str]:
    """One line per token, a group's inner tokens indented under it and
    followed by its closing brace (iterative: groups nest arbitrarily
    deep)."""
    out: list[str] = []
    stack: list[tuple[list[Token], int, Token | None]] = [(tokens, 0, None)]
    while len(stack) > 0:
        toks, k, owner = stack.pop()
        pad = "  " * len(stack)
        if k >= len(toks):
            if owner is not None and owner.close_tok is not None:
                out.append("  " * (len(stack)) + format_token(owner.close_tok) + " end-group")
            continue
        tok = toks[k]
        stack.append((toks, k + 1, owner))
        out.append(pad + format_token(tok))
        if tok.kind == "group":
            stack.append((tok_list(tok), 0, tok))
    return out


# -- dump scalars (phase 8b, decisions D-482): the stable spellings both
# compilers print; never Python's `repr`.

JSON_ESCAPES = {'"': '\\"', "\\": "\\\\", "\n": "\\n", "\r": "\\r", "\t": "\\t", "\b": "\\b",
                "\f": "\\f"}
HEX_DIGITS = "0123456789abcdef"


def dump_str(text: str) -> str:
    """``text`` as a JSON string (what ``json.dumps(text, ensure_ascii=False)``
    gives): ``"``, ``\\`` and the control characters escaped, everything
    else as is."""
    out: list[str] = ['"']
    for c in text:
        esc = JSON_ESCAPES.get(c)
        if esc is not None:
            out.append(esc)
        elif ord(c) < 0x20:
            out.append("\\u00" + HEX_DIGITS[ord(c) >> 4] + HEX_DIGITS[ord(c) & 15])
        else:
            out.append(c)
    out.append('"')
    return "".join(out)


def dump_bytes(data: bytes) -> str:
    """A byte string: ``dump_str`` of its text if it is valid UTF-8, else
    ``b"..."`` with printable ASCII as is (``"`` and ``\\`` escaped),
    ``\\n`` / ``\\r`` / ``\\t`` and ``\\xHH`` for every other byte."""
    try:
        return dump_str(data.decode("utf-8"))
    except UnicodeDecodeError:
        pass
    out: list[str] = ['b"']
    for b in data:
        if b == 0x22:
            out.append('\\"')
        elif b == 0x5C:
            out.append("\\\\")
        elif b == 0x0A:
            out.append("\\n")
        elif b == 0x0D:
            out.append("\\r")
        elif b == 0x09:
            out.append("\\t")
        elif 0x20 <= b < 0x7F:
            out.append(chr(b))
        else:
            out.append("\\x" + HEX_DIGITS[b >> 4] + HEX_DIGITS[b & 15])
    out.append('"')
    return "".join(out)


def dump_value(v: object) -> str:
    """A token's or literal's value: ints in decimal, floats as
    ``float.__repr__``, byte strings ``dump_bytes``, text ``dump_str``."""
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, int):
        return str(v)
    if isinstance(v, float):
        return float.__repr__(v)
    if isinstance(v, bytes):
        return dump_bytes(v)
    if isinstance(v, str):
        return dump_str(v)
    return "?"


def format_token(tok: Token) -> str:
    line, col = tok.span.file.line_col(tok.span.start)
    if tok.kind == "group":
        parts = [f"{line}:{col}", "group", f"{len(tok_list(tok))} tokens"]
        if tok.close_tok is None:
            parts.append("unterminated")
        if tok.nl_before:
            parts.append("nl")
        return " ".join(parts)
    parts = [f"{line}:{col}", tok.kind, dump_str(tok.text)]
    if tok.value is not None and tok.kind != "builtin":
        parts.append("value=" + dump_value(tok.value))
    if tok.suffix is not None:
        parts.append(f"suffix={tok.suffix}")
    if tok.is_byte:
        parts.append("byte")
    if tok.is_raw:
        parts.append("raw")
    if tok.escaped:
        parts.append("escaped")
    if tok.invalid:
        parts.append("invalid")
    if tok.deferred is not None:
        for le in tok.deferred:
            parts.append(f"deferred={le.code}")
    if tok.nl_before:
        parts.append("nl")
    if tok.doc is not None:
        parts.append("doc=" + dump_str(tok.doc))
    return " ".join(parts)


def main(argv: list[str]) -> int:
    if len(argv) != 1:
        sys.stderr.write("usage: python -m charmi0.lexer FILE\n")
        return 2
    path = argv[0]
    try:
        with open(path, "r", encoding="utf-8", newline="") as f:
            text = f.read()
    except (OSError, UnicodeDecodeError) as exc:
        sys.stderr.write(f"error: cannot read `{path}`: {exc}\n")
        return 2
    src = SourceFile(path, text)
    diags = Diagnostics()
    try:
        for line in format_tokens(lex(src, diags)):
            print(line)
    except TooManyErrors:
        pass
    if diags.items:
        sys.stderr.write(diags.render("human"))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
