"""Usage: restore_comments.py [--dry] NAME...  Puts back the `//` comment blocks (`// SAFETY: ...` among them)
that `charmc move` dropped above the declarations it moved out of std/NAME.charmi.

For each declaration line of master's std/NAME.charmi with a `//` block right above it (doc comments `///` and
attributes may sit between), the same declaration line in std/NAME.charmi or std/NAME/*.charmi gets the block back
when it lacks it.  Declaration lines that occur more than once are skipped (reported)."""

import glob
import os
import re
import subprocess
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
from trunk import ORIGIN_TRUNK  # noqa: E402

DECL = re.compile(r"^\s*(pub(\([a-z]+\))? )?((unsafe|inline|extern|comptime) )*(fn|const|var) ")


VISIBILITY = re.compile(r"^pub(\([a-z]+\))? ")


def key_of(s):
    """A declaration line without its visibility (the split opened some: `pub(package)`) and its parameters (a
    longer line was wrapped by the formatter)."""
    return VISIBILITY.sub("", s.strip()).split("(")[0]


def lines_of(text):
    return text.split("\n")


def is_plain_comment(s):
    t = s.strip()
    return t.startswith("//") and not t.startswith("///")


def is_prefix(s):
    t = s.strip()
    return t.startswith("///") or t.startswith("@")


def block_above(ls, i):
    """The `//` block above line i, skipping doc comments and attributes in between."""
    j = i - 1
    while j >= 0 and is_prefix(ls[j]):
        j -= 1
    end = j + 1
    while j >= 0 and is_plain_comment(ls[j]):
        j -= 1
    return ls[j + 1:end], end


def master_blocks(name):
    text = subprocess.run(["git", "show", f"{ORIGIN_TRUNK}:std/{name}.charmi"], capture_output=True, text=True,
                          check=True).stdout
    ls = lines_of(text)
    seen, blocks = {}, {}
    for i, s in enumerate(ls):
        if DECL.match(s):
            key = key_of(s)
            seen[key] = seen.get(key, 0) + 1
            block, _ = block_above(ls, i)
            if block:
                blocks[key] = [b.strip() for b in block]
    return {k: v for k, v in blocks.items() if seen[k] == 1}, [k for k, n in seen.items() if n > 1]


def main():
    dry = "--dry" in sys.argv
    total = 0
    for name in [a for a in sys.argv[1:] if not a.startswith("--")]:
        blocks, dup = master_blocks(name)
        for path in [f"std/{name}.charmi"] + sorted(glob.glob(f"std/{name}/*.charmi")):
            with open(path, encoding="utf-8") as f:
                ls = lines_of(f.read())
            out, changed = [], 0
            for i, s in enumerate(ls):
                key = key_of(s)
                if DECL.match(s) and key in blocks:
                    have, at = block_above(ls, i)
                    if not have:
                        indent = s[: len(s) - len(s.lstrip())]
                        pos = len(out) - (i - at)  # before the doc comments and attributes
                        out[pos:pos] = [indent + b for b in blocks[key]]
                        changed += 1
                out.append(s)
            if changed:
                total += changed
                print(f"{path}: {changed} blocks restored")
                if not dry:
                    with open(path, "w", encoding="utf-8") as f:
                        f.write("\n".join(out))
        if dup:
            print(f"{name}: skipped repeated declaration lines: {len(dup)}")
    print(f"total {total}")


main()
