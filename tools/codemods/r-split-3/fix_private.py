#!/usr/bin/env python3
"""Make `pub` the items, fields and methods that code moved by `charmc move` now reaches from another module
(`pub(package)` too: charmc/src spells it `pub`, as the wasm seed and tools/style_lint.py's declaration reader expect).  Each error's definition is its first `:::` location (the human format of `charmc check`).

  ./x run -- python3 tools/codemods/r-split-3/fix_private.py LOG     LOG: the log of `./x q check`
Prints what it changed; run `./x q check` again until it changes nothing (each pass shows the next layer of errors)."""
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
HEAD = re.compile(r"^error\[[A-Z]\d+\]: .*(is private|visible only in package|outside its module)")
WHERE = re.compile(r"^\s*:::\s+(\S+?):(\d+):(\d+)")
# Keywords between a visibility and the name it widens.
KEYWORDS = ("mut ", "fn ", "const ", "var ", "macro ")


def definitions(log):
    lines = open(log).read().split("\n")
    todo = set()
    for i, line in enumerate(lines):
        if HEAD.match(line):
            for nxt in lines[i + 1:i + 14]:
                if nxt.startswith("error"):
                    break
                m = WHERE.match(nxt)
                if m:
                    todo.add((m.group(1), int(m.group(2)), int(m.group(3))))
                    break
    return todo


def widen(text, col):
    """`text` with the declaration whose name is at column `col` (1-based) one step more visible, or None."""
    at = col - 1
    stripped = True
    while stripped:
        stripped = False
        for kw in KEYWORDS:
            if text[:at].endswith(kw):
                at -= len(kw)
                stripped = True
    if text[:at].endswith("pub(package) "):
        return text[:at - len("pub(package) ")] + "pub " + text[at:]
    if text[:at].endswith("pub "):
        return None
    return text[:at] + "pub " + text[at:]


CONSTRUCT = re.compile(r"^error\[N0102\]: cannot construct `([A-Za-z_0-9.]+)` outside its module: fields? (.*) (?:is|are) private")


def constructed(log):
    """(type path, field) of each "cannot construct T outside its module: fields `a`, `b` are private"."""
    out = set()
    for line in open(log).read().split("\n"):
        m = CONSTRUCT.match(line)
        if m:
            for f in re.findall(r"`([A-Za-z_0-9]+)`", m.group(2)):
                out.add((m.group(1), f))
    return out


def field_line(type_path, field):
    """(path relative to charmc/, 1-based line, column) of `field` in the struct `type_path` names, or None."""
    parts = type_path.split(".")
    rel = os.path.join("src", *parts[:-1]) + ".charmi"
    full = os.path.join(ROOT, "charmc", rel)
    if not os.path.exists(full):
        return None
    lines = open(full).read().split("\n")
    start = next((i for i, l in enumerate(lines) if re.match(rf"^(pub )?const {parts[-1]} = .*struct\b", l)), None)
    if start is None:
        return None
    for i in range(start + 1, len(lines)):
        if lines[i].startswith("}"):
            return None
        m = re.match(rf"^(\s+)(pub )?{field}\s*:", lines[i])
        if m:
            return rel, i + 1, len(m.group(0)) - len(m.group(0).lstrip()) + (4 if m.group(2) else 0) + 1
    return None


def main(log):
    by_file = {}
    for type_path, field in constructed(log):
        spot = field_line(type_path, field)
        if spot:
            by_file.setdefault(spot[0], []).append(spot[1:])
    for path, ln, col in definitions(log):
        by_file.setdefault(path, []).append((ln, col))
    for path, spots in by_file.items():
        full = os.path.join(ROOT, "charmc", path)
        src = open(full).read().split("\n")
        done = set()
        for ln, col in sorted(spots, reverse=True):
            if ln in done:
                continue
            done.add(ln)
            new = widen(src[ln - 1], col)
            if new is not None:
                src[ln - 1] = new
                print(f"{path}:{ln}: {new.strip()[:60]}")
        open(full, "w").write("\n".join(src))


if __name__ == "__main__":
    main(sys.argv[1])
