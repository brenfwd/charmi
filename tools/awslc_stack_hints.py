"""Adds `@stack_hint(N)` to the aws-lc externs listed in tools/awslc_stack_hints.txt: bindgen cannot know their
stack use, and the default for an extern is the whole 64 KiB (the ones Charmi's own C callbacks call get 8 KiB).

    uv run python tools/awslc_stack_hints.py ALLOWLIST FILE

Rewrites FILE in place; run by tools/gen_std_awslc.sh on its output.  An entry that matches no function is an error."""

import re
import sys


def read_allowlist(path):
    hints = {}
    for line in open(path):
        words = line.split("#", 1)[0].split()
        if words:
            hints[words[0]] = int(words[1])
    return hints


def main(allow_path, path):
    hints = read_allowlist(allow_path)
    text = open(path).read()
    done = set()

    def add(m):
        name = m.group(2)
        if name not in hints:
            return m.group(0)
        done.add(name)
        return "%s@stack_hint(%d)\n%sfn %s(" % (m.group(1), hints[name], m.group(1), name)

    text = re.sub(r"^(\s*)fn (\w+)\(", add, text, flags=re.M)
    missing = sorted(set(hints) - done)
    if missing:
        raise SystemExit("awslc_stack_hints: no such function: " + ", ".join(missing))
    open(path, "w").write(text)


main(*sys.argv[1:3])
