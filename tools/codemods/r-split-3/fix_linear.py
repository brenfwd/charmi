#!/usr/bin/env python3
"""Make `pub mut` (write access from other modules) the fields of a linear type that code moved by `charmc move` now changes from another
module (T0601 "cannot assign to `x.f`", T0602 "cannot borrow `x.f` as mutable": "a field of the linear type `M.T`,
read-only outside its module").

  python3 tools/codemods/r-split-3/fix_linear.py LOG      LOG: the log of `./x q check`
Prints what it changed; run `./x q check` again until it changes nothing."""
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
HEAD = re.compile(r"^error\[(?:T0601|T0602)\]: cannot (?:assign to|borrow) `([^`]+)`")
LINEAR = re.compile(r"linear type `([A-Za-z_0-9.]+)`")
# The help names the field to widen when it is not the place's last one (`r.graph.ok`: `graph`).
HELP = re.compile(r"declare it `pub mut ([A-Za-z_0-9]+)`")


def field_of(place):
    """The field a place names: `self.log.counts[_]` -> `counts`."""
    return re.sub(r"\[.*\]$", "", place).split(".")[-1]


def widen(type_path, field):
    parts = type_path.split(".")
    path = os.path.join(ROOT, "charmc/src", *parts[:-1]) + ".charmi"
    if not os.path.exists(path):
        return None
    lines = open(path).read().split("\n")
    start = next((i for i, l in enumerate(lines) if re.match(rf"^(pub )?const {parts[-1]} = .*struct\b", l)), None)
    if start is None:
        return None
    pat = re.compile(rf"^(\s+)(pub )?({field}\s*:)")
    for i in range(start + 1, len(lines)):
        if lines[i].startswith("}"):
            return None
        m = pat.match(lines[i])
        if m:
            lines[i] = m.group(1) + "pub mut " + lines[i][m.end(2) if m.group(2) else len(m.group(1)):]
            open(path, "w").write("\n".join(lines))
            return f"{os.path.relpath(path, ROOT)}:{i + 1}: {lines[i].strip()[:60]}"
    return None


def main(log):
    lines = open(log).read().split("\n")
    todo = set()
    for i, line in enumerate(lines):
        m = HEAD.match(line)
        if not m:
            continue
        ty = next((LINEAR.search(x) for x in lines[i + 1:i + 8] if LINEAR.search(x)), None)
        named = next((HELP.search(x) for x in lines[i + 1:i + 8] if HELP.search(x)), None)
        if ty:
            todo.add((ty.group(1), named.group(1) if named else field_of(m.group(1))))
    for type_path, field in sorted(todo):
        done = widen(type_path, field)
        if done:
            print(done)


if __name__ == "__main__":
    main(sys.argv[1])
