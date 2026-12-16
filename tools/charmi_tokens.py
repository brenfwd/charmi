"""A small lexer for Charmi source, shared by the source checks of the new compiler (`tools/clones.py`,
`tools/magic_numbers.py`).

It knows what those checks need and no more: identifiers, keywords, `@name` builtins and attributes, number,
string, character and byte-string literals (a string's `{..}` interpolation, with simple strings nested inside it,
stays part of the one literal), and punctuation, the longest operator first.  Comments and whitespace are dropped.
A digit run right after a `.` is a tuple index (`t.1.0`), not a number.  Each token carries its 1-based line.
"""

from __future__ import annotations

import re
from typing import NamedTuple

KEYWORDS = frozenset(
    "fn struct enum union interface type const let var mut if else while for in loop break continue return match "
    "comptime pub import package extern unsafe linear dyn and or not true false null defer errdefer try as quote "
    "test bench fuzz expect is impl".split()
)

# Token kinds.
IDENT, KEYWORD, BUILTIN, NUMBER, STRING, CHAR, PUNCT, INDEX = (
    "ident", "keyword", "builtin", "number", "string", "char", "punct", "index")

OPERATORS = sorted(
    "<<= >>= ..= ... => == != <= >= << >> += -= *= /= %= |= &= ^= .. -> |> :: ?? && || .{ .? .*".split(),
    key=len, reverse=True,
)
# A token that, ending a line, continues its expression on the next one.
CONTINUES = frozenset(
    "+ - * / % & | ^ << >> == != < > <= >= = => |> ?? .. ..= += -= *= /= %= |= &= ^= <<= >>= and or not as".split()
)
# One interpolation `{..}` inside a string, which may itself hold simple strings.
INTERPOLATION = r'\{(?:[^{}"\n]|"(?:[^"\\\n]|\\.)*")*\}'
# Every token, a comment or a newline; `findall` keeps the scan in C and the lines are counted from the newlines.
TOKEN = re.compile(
    r"\n|//[^\n]*"
    r"|\\\\[^\n]*(?:\n[ \t]*\\\\[^\n]*)*"
    r'|x"[^"]*"'
    r'|"(?:[^"\\\n{]|\\.|' + INTERPOLATION + r'|\{)*"'
    r"|b?'(?:\\[^'\n]*|[^'\\\n])'"
    r"|[0-9](?:[eE][+-][0-9]|[0-9A-Za-z_]|\.[0-9])*"
    r"|@[A-Za-z_][A-Za-z0-9_]*"
    r"|[A-Za-z_][A-Za-z0-9_]*"
    r"|" + "|".join(re.escape(op) for op in OPERATORS) + r"|[^\s]"
)
DIGIT_CHARS = frozenset("0123456789")
WORD_CHARS = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ_")


class Token(NamedTuple):
    kind: str
    text: str
    line: int


def kind_of(word: str) -> str:
    """The kind of a token that is not a number, a comment or a newline."""
    c = word[0]
    if c in WORD_CHARS:
        if len(word) > 1 and word[1] in "\"'" and c in "xb":
            return STRING if c == "x" else CHAR
        return KEYWORD if word in KEYWORDS else IDENT
    if c == '"' or c == "\\":
        return STRING
    if c == "'":
        return CHAR
    if c == "@" and len(word) > 1:
        return BUILTIN
    return PUNCT


def tokenize(text: str) -> list[Token]:
    """The tokens of `text`, comments and whitespace dropped."""
    tokens: list[Token] = []
    append = tokens.append
    new = tuple.__new__  # builds a Token without the Python-level constructor: the hot loop of every check
    line = 1
    previous = ""
    for word in TOKEN.findall(text):
        c = word[0]
        if c == "\n":
            line += 1
            previous = ""
            continue
        if c in DIGIT_CHARS:
            if previous == ".":
                # `t.1.0`: tuple indexes, one token each, with the dots between them.
                for j, part in enumerate(word.split(".")):
                    if j:
                        append(new(Token, (PUNCT, ".", line)))
                    append(new(Token, (INDEX, part, line)))
            else:
                append(new(Token, (NUMBER, word, line)))
        elif c == "/" and word.startswith("//"):
            continue
        else:
            kind = kind_of(word)
            append(new(Token, (kind, word, line)))
            if kind == STRING:
                line += word.count("\n")
        previous = word
    return tokens
