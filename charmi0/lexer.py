"""Lexer: Charmi source text to tokens (spec 2 "Tokens"; docs/internals.md "Lexer").

``lex(src, diags)`` returns the whole token list, always terminated by one
``eof`` token.  Errors (S002 unterminated literal, S003 bad escape, S004 bad
number, S006 invalid character) are reported to ``diags`` and lexing
continues, so the parser always gets a usable token stream.

Token kinds: ``ident``, ``kw``, ``int``, ``float``, ``str``, ``char``,
``punct``, ``builtin`` (``@name``) and ``eof``.  (Phase 4 adds ``group`` for
raw brace groups in argument position; not produced yet.)

Token fields beyond docs/internals.md's ``kind/text/span/value/nl_before/doc``:

* ``suffix``  -- literal type suffix of an ``int``/``float`` (``"u8"``, ``"f32"``) or None
* ``is_byte`` -- ``char`` token written ``b'a'`` (value is the byte)
* ``is_raw``  -- ``str`` token written as ``\\\\`` multiline raw lines
* ``escaped`` -- ``punct`` token ``\\{`` or ``\\}`` (spec 6.4 rule 3); its
  ``text`` is the two-character source text, so it never matches ``{``/``}``.
* ``invisible`` -- a parenthesis made up by ``parser.parse_fragment``'s
  caller for an invisible group (phase 4e, D-174); never set by ``lex``.

``text`` is always the exact source slice of the token.  ``value`` is the
decoded literal: ``int`` for int tokens, ``float`` for float tokens, ``bytes``
(UTF-8) for strings, an ``int`` code point / byte for char tokens, and the
name without ``@`` for builtin tokens.
"""

from __future__ import annotations

import sys
from dataclasses import dataclass

from .diagnostics import Diagnostics, SourceFile, Span, TooManyErrors

KEYWORDS: set[str] = {
    "fn", "struct", "enum", "union", "type", "const", "let", "var", "mut",
    "if", "else", "while", "for", "in", "loop", "break", "continue", "return",
    "match", "comptime", "pub", "import", "package", "extern", "unsafe", "linear",
    "and", "or", "not", "true", "false", "null", "defer", "try", "as",
    "quote",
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


@dataclass(eq=False)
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


class Lexer:
    def __init__(self, src: SourceFile, diags: Diagnostics):
        self.src = src
        self.text = src.text
        self.n = len(src.text)
        self.i = 0
        self.diags = diags
        self.tokens: list[Token] = []
        self.nl_before = False
        self.doc_lines: list[str] = []

    # -- helpers ---------------------------------------------------------

    def span(self, start: int, end: int) -> Span:
        return Span(self.src, start, end)

    def error(self, code: str, message: str, start: int, end: int, label: str = "") -> None:
        if end <= start:
            end = start + 1
            if end > self.n:
                end = self.n
        self.diags.error(code, message, self.span(start, end), label=label)

    def char_at(self, k: int) -> str:
        if k < self.n:
            return self.text[k]
        return ""

    def push(self, kind: str, start: int, end: int, value: object) -> Token:
        doc = None
        if self.doc_lines:
            doc = "\n".join(self.doc_lines)
        tok = Token(
            kind=kind,
            text=self.text[start:end],
            span=self.span(start, end),
            value=value,
            nl_before=self.nl_before,
            doc=doc,
        )
        self.tokens.append(tok)
        self.nl_before = False
        self.doc_lines = []
        return tok

    # -- driver ----------------------------------------------------------

    def run(self) -> list[Token]:
        if self.text.startswith("﻿"):
            self.i = 1
        while True:
            self.skip_trivia()
            if self.i >= self.n:
                self.push("eof", self.n, self.n, None)
                break
            self.lex_token()
        return self.tokens

    def skip_trivia(self) -> None:
        text = self.text
        while self.i < self.n:
            c = text[self.i]
            if c == "\n":
                self.nl_before = True
                self.i += 1
            elif c == " " or c == "\t" or c == "\r":
                self.i += 1
            elif c == "/" and self.char_at(self.i + 1) == "/":
                end = text.find("\n", self.i)
                if end < 0:
                    end = self.n
                if text.startswith("///", self.i) and not text.startswith("////", self.i):
                    line = text[self.i + 3 : end]
                    if line.endswith("\r"):
                        line = line[: len(line) - 1]
                    if line.startswith(" "):
                        line = line[1:]
                    self.doc_lines.append(line)
                self.i = end
            else:
                break

    def lex_token(self) -> None:
        text = self.text
        start = self.i
        c = text[start]
        if is_ident_start(c):
            if c == "b" and self.char_at(start + 1) == "'":
                self.lex_char(start, True)
                return
            j = start + 1
            while j < self.n and is_ident_char(text[j]):
                j += 1
            word = text[start:j]
            self.i = j
            if word in KEYWORDS:
                self.push("kw", start, j, None)
            else:
                self.push("ident", start, j, None)
            return
        if is_digit(c):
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
            self.i = start + 1
            self.error("S006", "expected a builtin or attribute name after `@`", start, start + 1)
            return
        if c == "\\":
            nxt = self.char_at(start + 1)
            if nxt == "\\":
                self.lex_raw_string()
                return
            if nxt == "{" or nxt == "}":
                self.i = start + 2
                tok = self.push("punct", start, start + 2, None)
                tok.escaped = True
                return
            self.i = start + 1
            self.error("S006", "unexpected `\\`", start, start + 1)
            return
        for p in PUNCT3:
            if text.startswith(p, start):
                self.i = start + len(p)
                self.push("punct", start, self.i, None)
                return
        for p in PUNCT2:
            if text.startswith(p, start):
                self.i = start + len(p)
                self.push("punct", start, self.i, None)
                return
        if PUNCT1.find(c) >= 0:
            self.i = start + 1
            self.push("punct", start, self.i, None)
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
        if self.tokens:
            last = self.tokens[len(self.tokens) - 1]
            if last.kind == "punct" and last.text == "." and last.span.end == start:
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


def lex(src: SourceFile, diags: Diagnostics) -> list[Token]:
    """Tokenize ``src``; the result always ends with an ``eof`` token."""
    return Lexer(src, diags).run()


def format_token(tok: Token) -> str:
    line, col = tok.span.file.line_col(tok.span.start)
    parts = [f"{line}:{col}", tok.kind, repr(tok.text)]
    if tok.value is not None and tok.kind != "builtin":
        parts.append(f"value={tok.value!r}")
    if tok.suffix is not None:
        parts.append(f"suffix={tok.suffix}")
    if tok.is_byte:
        parts.append("byte")
    if tok.is_raw:
        parts.append("raw")
    if tok.escaped:
        parts.append("escaped")
    if tok.nl_before:
        parts.append("nl")
    if tok.doc is not None:
        parts.append(f"doc={tok.doc!r}")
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
        for tok in lex(src, diags):
            print(format_token(tok))
    except TooManyErrors:
        pass
    if diags.items:
        sys.stderr.write(diags.render("human"))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
