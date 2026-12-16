"""Thin Python reader for Charmi's lossless syntax tree dump (`charmc dump-syntax`).

Invokes the built `charmc` binary (`build/next/charmc` by default) to parse a `.charmi`
file with the real parser and parses the indented `syntax.dump` text into `Node` objects.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import os
import subprocess
import sys


@dataclass
class Node:
    kind: str
    parts: list[str]
    children: list["Node"] = field(default_factory=list)

    def tokens(self) -> list[str]:
        """Unquoted token texts directly owned by this node."""
        out: list[str] = []
        for p in self.parts:
            q = p.find('"')
            if q != -1 and p.endswith('"'):
                out.append(_unescape(p[q + 1 : -1]))
        return out

    def walk(self):
        yield self
        for child in self.children:
            yield from child.walk()


def _unescape(s: str) -> str:
    out: list[str] = []
    i = 0
    n = len(s)
    while i < n:
        ch = s[i]
        if ch == "\\" and i + 1 < n:
            nxt = s[i + 1]
            if nxt == "n":
                out.append("\n")
                i += 2
            elif nxt == "t":
                out.append("\t")
                i += 2
            elif nxt == "0":
                out.append("\0")
                i += 2
            elif nxt in ('"', "\\"):
                out.append(nxt)
                i += 2
            elif nxt == "x" and i + 3 < n:
                out.append(chr(int(s[i + 2 : i + 4], 16)))
                i += 4
            else:
                out.append(nxt)
                i += 2
        else:
            out.append(ch)
            i += 1
    return "".join(out)


def _split_parts(rest: str) -> list[str]:
    parts: list[str] = []
    i = 0
    n = len(rest)
    while i < n:
        while i < n and rest[i] == " ":
            i += 1
        if i >= n:
            break
        start = i
        in_quote = False
        while i < n:
            ch = rest[i]
            if in_quote:
                if ch == "\\":
                    i += 2
                    continue
                if ch == '"':
                    in_quote = False
            elif ch == '"':
                in_quote = True
            elif ch == " ":
                break
            i += 1
        parts.append(rest[start:i])
    return parts


def parse_dump(text: str) -> list[Node]:
    """Parse `syntax.dump` text into top-level `Node` items."""
    roots: list[Node] = []
    stack: list[tuple[int, Node]] = []
    for raw in text.splitlines():
        if not raw or raw.lstrip().startswith("#"):
            continue
        indent = len(raw) - len(raw.lstrip(" "))
        line = raw[indent:]
        sp = line.find(" ")
        if sp == -1:
            kind, parts = line, []
        else:
            kind, parts = line[:sp], _split_parts(line[sp + 1 :])
        node = Node(kind=kind, parts=parts)
        while stack and stack[-1][0] >= indent:
            stack.pop()
        if stack:
            stack[-1][1].children.append(node)
        else:
            roots.append(node)
        stack.append((indent, node))
    return roots


def dump_file(path: str, charmc: str | None = None) -> list[Node]:
    """Parse `path` via `charmc dump-syntax` and return top-level AST nodes."""
    bin_path = charmc or os.environ.get("CHARMC2") or "build/next/charmc"
    proc = subprocess.run(
        [bin_path, "dump-syntax", path],
        check=True,
        capture_output=True,
        text=True,
    )
    return parse_dump(proc.stdout)


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("usage: python3 tools/charmi_ast.py FILE [CHARMC_BIN]", file=sys.stderr)
        sys.exit(2)
    nodes = dump_file(sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else None)
    print(f"{len(nodes)} top-level items: {[n.kind for n in nodes[:12]]}")
