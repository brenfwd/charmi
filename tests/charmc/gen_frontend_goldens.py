"""Writes the goldens of phase 8f's charmc test blocks from charmi0's
Python (decisions D-668): charmc/testdata/toml/cases.txt, the tomllib
differential cases (mutations of every charmi.toml of the repository plus
CRLF, lone-CR and BOM cases, seed 8, one line each: the escaped input, a
tab, the escaped canonical dump or ``error: MESSAGE``).

    uv run python tests/charmc/gen_frontend_goldens.py [--check]

``--check`` fails (exit 1) when a written file is stale.
"""

from __future__ import annotations

import os
import random
import sys
import tomllib
from tomllib import _parser

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
OUT = os.path.join(ROOT, "charmc", "testdata")
SEED = 8
LIMIT = 2**127 - 1


class Text:
    def __init__(self, kind: str, text: str):
        self.kind = kind
        self.text = text


_dt = _parser.match_to_datetime
_lt = _parser.match_to_localtime


def _match_dt(m):  # type: ignore[no-untyped-def]
    _dt(m)  # its ValueError is tomllib's "Invalid date or datetime"
    return Text("datetime" if m.group(4) is not None else "date", m.group())


def _match_lt(m):  # type: ignore[no-untyped-def]
    _lt(m)
    return Text("time", m.group())


def repr_str(s: str) -> str:
    return repr(s)


def dump(v: object) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, str):
        return repr_str(v)
    if isinstance(v, int):
        return "int(big)" if abs(v) > LIMIT else f"int({v})"
    if isinstance(v, Text):
        return f"{v.kind}({v.text})"
    if isinstance(v, list):
        return "[" + ", ".join(dump(x) for x in v) + "]"
    if isinstance(v, dict):
        return "{" + ", ".join(repr_str(k) + ": " + dump(x) for k, x in v.items()) + "}"
    raise TypeError(type(v))


def outcome(text: str) -> str:
    _parser.match_to_datetime = _match_dt
    _parser.match_to_localtime = _match_lt
    try:
        return dump(tomllib.loads(text, parse_float=lambda s: Text("float", s)))
    except tomllib.TOMLDecodeError as e:
        return "error: " + str(e)
    finally:
        _parser.match_to_datetime = _dt
        _parser.match_to_localtime = _lt


def esc(s: str) -> str:
    return s.replace("\\", "\\\\").replace("\n", "\\n").replace("\r", "\\r").replace("\t", "\\t")


def manifests() -> list[str]:
    out: list[str] = []
    for top in ("tests", "examples", "charmc"):
        for dirpath, dirnames, filenames in os.walk(os.path.join(ROOT, top)):
            dirnames.sort()
            if "charmi.toml" in filenames:
                out.append(os.path.join(dirpath, "charmi.toml"))
    return sorted(out)


INSERTS = ["=", "[", "]", '"', "'", "#", ".", ",", "{", "}", "\n", " ", "\t", "\x00", "\x7f", "é", "\\",
           "1", "_", "-", "+", "e", "x", "\r", "\ufeff", "T", ":", "\"\"\"", "'''", "\\u12", "\\U0001F600"]

EXTRA = [
    "a = 1\r\nb = 2\r\n", "a = 1\rb = 2\n", "\ufeff[package]\nname = \"x\"\n",
    "d = 1979-05-27T07:32:00Z\nt = 07:32:00.999\nx = 2024-02-30\n", "d = 2024-02-29\n",
    "f = [1.5, -inf, nan, 6e-3, 1_000.0]\n", "h = 0xdead_beef\nb = 0b101\no = 0o17\n",
    "s = \"\"\"\nline\\\n  more\"\"\"\"\n", "l = '''x'''''\n", "[a]\n[a]\n", "[[a]]\n[a.b]\nc=1\n[[a]]\n",
    "a = {b = 1, b = 2}\n", "a.b = 1\n[a]\n", "x = \"\\uD800\"\n", "x = 99999999999999999999999999999999999999999\n",
    "k = \"é\" é\n", "[package]\nmain-stack = \"8M\"\n",
]


def toml_cases() -> list[str]:
    rnd = random.Random(SEED)
    inputs: list[str] = list(EXTRA)
    for path in manifests():
        with open(path, encoding="utf-8", newline="") as f:
            text = f.read()
        inputs.append(text)
        for _ in range(3):
            t = text
            for _k in range(rnd.randint(1, 3)):
                op = rnd.randrange(4)
                i = rnd.randrange(len(t) + 1)
                if op == 0 and len(t) > 0:
                    t = t[:i] + t[i + 1:]
                elif op == 1:
                    t = t[:i] + rnd.choice(INSERTS) + t[i:]
                elif op == 2:
                    lines = t.split("\n")
                    j = rnd.randrange(len(lines))
                    lines.insert(j, lines[rnd.randrange(len(lines))])
                    t = "\n".join(lines)
                else:
                    t = t.replace("\n", "\r\n", 1)
            inputs.append(t)
    lines: list[str] = []
    seen: set[str] = set()
    for t in inputs:
        if t in seen:
            continue
        seen.add(t)
        lines.append(esc(t) + "\t" + esc(outcome(t)) + "\n")
    return lines


def main(argv: list[str]) -> int:
    check = "--check" in argv
    files = {os.path.join(OUT, "toml", "cases.txt"): "".join(toml_cases())}
    stale = 0
    for path, text in files.items():
        old = None
        if os.path.isfile(path):
            with open(path, encoding="utf-8", newline="") as f:
                old = f.read()
        if old == text:
            continue
        if check:
            print(f"gen_frontend_goldens: stale: {os.path.relpath(path, ROOT)}")
            stale += 1
            continue
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8", newline="") as f:
            f.write(text)
        print(f"gen_frontend_goldens: wrote {os.path.relpath(path, ROOT)}")
    return 1 if stale else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
