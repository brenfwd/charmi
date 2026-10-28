"""Dump charmi0 lexer tokens as JSON for the grammar cross-check (test/crosscheck.ts).

Usage (from the repository root, or with ``uv run --project <repo>``)::

    uv run python editors/vscode/test/lex_json.py FILE...   # JSON on stdout

For each file the output has ``tokens`` (kind, text, 0-based line, UTF-16
start/end columns on that line -- VS Code's coordinates; a token spanning
several lines, i.e. a multiline raw string, is clipped to its first line and
reported with ``lines``), and ``errors`` (lexer diagnostic codes with
1-based lines).  Only the stable stage API ``charmi0.lexer.lex`` is used.
"""

from __future__ import annotations

import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(os.path.dirname(HERE)))
if REPO not in sys.path:
    sys.path.insert(0, REPO)

from charmi0.diagnostics import Diagnostics, SourceFile, TooManyErrors  # noqa: E402
from charmi0.lexer import lex  # noqa: E402


def utf16_len(s: str) -> int:
    return len(s.encode("utf-16-le")) // 2


def dump(name: str, text: str) -> dict:
    src = SourceFile(name, text)
    diags = Diagnostics()
    toks = []
    try:
        toks = lex(src, diags)
    except TooManyErrors:
        pass
    out_toks = []
    for tok in toks:
        if tok.kind == "eof":
            continue
        line, col = src.line_col(tok.span.start)
        end_line, end_col = src.line_col(tok.span.end)
        line_text = src.line_text(line)
        if line_text.endswith("\r"):
            line_text = line_text[: len(line_text) - 1]
        start16 = utf16_len(line_text[: col - 1])
        if end_line == line:
            end16 = utf16_len(line_text[: end_col - 1])
        else:
            end16 = utf16_len(line_text)
        out_toks.append(
            {
                "kind": tok.kind,
                "text": tok.text,
                "line": line - 1,
                "start": start16,
                "end": end16,
                "lines": end_line - line + 1,
                "suffix": tok.suffix,
                "is_byte": tok.is_byte,
                "is_raw": tok.is_raw,
                "escaped": tok.escaped,
            }
        )
    errors = []
    for d in diags.items:
        line = 0
        if d.span is not None:
            line = d.span.line
        errors.append({"code": d.code, "line": line, "message": d.message})
    return {"tokens": out_toks, "errors": errors}


def main(argv: list[str]) -> int:
    result = {}
    for arg in argv:
        with open(arg, "r", encoding="utf-8", newline="") as f:
            text = f.read()
        result[arg] = dump(arg, text)
    sys.stdout.write(json.dumps(result))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
