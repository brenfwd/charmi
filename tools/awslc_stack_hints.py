"""Adds `@stack_hint(N)` to the externs of a generated bindings file: bindgen cannot know their stack use, and the
default for an extern is the whole 64 KiB (more than a callback's stack budget, P0202).

    uv run python tools/awslc_stack_hints.py ALLOWLIST FILE

Rewrites FILE in place; run by tools/gen_std_awslc.sh (ALLOWLIST: tools/awslc_stack_hints.txt) and, for the deps with
a `stack_hint` list in third_party/deps.toml, by `deps.py bind` (via `apply`).  An entry is `NAME BYTES`; NAME may use
`*` and the first matching entry wins.  An entry that matches no function is an error."""

import fnmatch
import re
import sys

DECL = re.compile(r"^(\s*)fn (\w+)\(", re.M)


def parse(lines):
    """`NAME BYTES` lines (`#` starts a comment) to [(pattern, bytes)]."""
    entries = []
    for line in lines:
        words = line.split("#", 1)[0].split()
        if words:
            entries.append((words[0], int(words[1])))
    return entries


def apply(entries, path):
    text = open(path).read()
    used = set()

    def add(m):
        for pattern, n in entries:
            if fnmatch.fnmatchcase(m.group(2), pattern):
                used.add(pattern)
                return "%s@stack_hint(%d)\n%sfn %s(" % (m.group(1), n, m.group(1), m.group(2))
        return m.group(0)

    text = DECL.sub(add, text)
    missing = [p for p, _ in entries if p not in used]
    if missing:
        raise SystemExit("stack hints: no such function: " + ", ".join(missing))
    open(path, "w").write(text)


if __name__ == "__main__":
    apply(parse(open(sys.argv[1])), sys.argv[2])
