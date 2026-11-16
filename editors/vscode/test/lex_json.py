"""Dump charmc lexer tokens as JSON for the grammar cross-check (test/crosscheck.ts).

Usage (from the repository root)::

    uv run python editors/vscode/test/lex_json.py FILE...   # JSON on stdout

For each file the output has ``tokens`` (kind, text, 0-based line, UTF-16
start/end columns on that line -- VS Code's coordinates; a token spanning
several lines, i.e. a multiline raw string or hex byte string, is clipped to
its first line and reported with ``lines`` and ``last_end``, its end column on
its last line), and ``errors`` (lexer diagnostic codes with
1-based lines).  The tokens are charmc's `check --emit-tokens` dump, errors
its `--error-format=short` lines.  A raw brace group (``group`` token, phase
4f, decisions D-180) is flattened into its braces and inner tokens, so the
cross-check compares those; a rule-6 character inside one is a ``punct`` with
``invalid`` set.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(os.path.dirname(HERE)))
sys.path.insert(0, os.path.join(REPO, "tests"))

import compiler  # noqa: E402

TOKEN = re.compile(r"^\s*(\d+):(\d+) (\w+) (\"(?:[^\"\\]|\\.)*\")((?: [a-z-]+(?:=\S.*?)?)*)$")
GROUP = re.compile(r"^\s*(\d+):(\d+) group (\d+) tokens")
CLOSE = re.compile(r"^\s*(\d+):(\d+) punct (\"(?:[^\"\\]|\\.)*\") end-group$")
ERROR = re.compile(r"^(?:.*?):(\d+):\d+: (?:error|warning)\[(\w+)\]: (.*)$")
SUFFIX = re.compile(r" suffix=(\S+)")
VALUE = re.compile(r' value=(?:"(?:[^"\\]|\\.)*"|\S+)')


def utf16_len(s: str) -> int:
    return len(s.encode("utf-16-le")) // 2


def dump(path: str) -> dict:
    with open(path, "r", encoding="utf-8", newline="") as f:
        text = f.read()
    lines = text.split("\n")
    p = subprocess.run([*compiler.command(), "check", "--emit-tokens", "--error-format=short", path], cwd=REPO,
                       capture_output=True, text=True, errors="replace", stdin=subprocess.DEVNULL, timeout=300)
    toks = []

    def add(line: int, col: int, kind: str, quoted: str, extra: str) -> None:
        tok_text = json.loads(quoted)
        line_text = lines[line - 1] if 0 < line <= len(lines) else ""
        if line_text.endswith("\r"):
            line_text = line_text[:-1]
        start16 = utf16_len(line_text[: col - 1])
        n_lines = tok_text.count("\n") + 1
        end16 = start16 + utf16_len(tok_text) if n_lines == 1 else utf16_len(line_text)
        extra = VALUE.sub("", extra)
        sm = SUFFIX.search(extra)
        words = extra.split()
        toks.append({"kind": kind, "text": tok_text, "line": line - 1, "start": start16, "end": end16,
                     "lines": n_lines, "last_end": utf16_len(tok_text.split("\n")[-1].rstrip("\r")), "suffix": sm.group(1) if sm else None, "is_byte": "byte" in words,
                     "is_raw": "raw" in words, "is_hex": tok_text.startswith('x"'), "escaped": "escaped" in words, "invalid": "invalid" in words})

    for raw in p.stdout.split("\n"):
        m = GROUP.match(raw)
        if m:
            add(int(m.group(1)), int(m.group(2)), "punct", '"{"', "")
            continue
        m = CLOSE.match(raw)
        if m:
            add(int(m.group(1)), int(m.group(2)), "punct", m.group(3), "")
            continue
        m = TOKEN.match(raw)
        if m and m.group(3) != "eof":
            add(int(m.group(1)), int(m.group(2)), m.group(3), m.group(4), m.group(5))
    errors = []
    for raw in p.stderr.split("\n"):
        m = ERROR.match(raw)
        if m:
            errors.append({"code": m.group(2), "line": int(m.group(1)), "message": m.group(3)})
    return {"tokens": toks, "errors": errors}


def main(argv: list[str]) -> int:
    with ThreadPoolExecutor(max_workers=os.cpu_count() or 2) as ex:
        result = dict(zip(argv, ex.map(dump, argv)))
    sys.stdout.write(json.dumps(result))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
