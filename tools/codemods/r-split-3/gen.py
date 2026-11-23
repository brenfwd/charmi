#!/usr/bin/env python3
"""PLAN to the TSV for `charmc move --batch` (see run.sh):  gen.py PLAN > PLAN.tsv

PLAN lines (`#` starts a comment):
  src: charmc/src/x.charmi          the file being split
  @dir/dest.charmi description      a destination stub (the move needs the file to exist), beside src
  FROM..TO dir/dest.charmi          every top-level declaration from FROM up to, not including, TO
                                    (declaration names; TO `END` is the end of the file)
A declaration is named by its first top-level line, so a plan survives edits above it (a rebase)."""
import os
import re
import sys

DECL = re.compile(r'^(?:pub\s+)?(fn|const|test|struct|enum|union|macro|comptime|static|type|extern)\b\s*"?([A-Za-z_0-9.]*)')


def top_level(path):
    out = []
    for i, line in enumerate(open(path).read().split("\n"), 1):
        m = DECL.match(line)
        if m and m.group(1) != "test":
            out.append(m.group(2))
    return out


def main(plan):
    lines = [l.rstrip("\n") for l in open(plan)]
    src = next(l[4:].strip() for l in lines if l.startswith("src:"))
    names = top_level(src)
    pos = {n: i for i, n in enumerate(names)}
    base = os.path.dirname(src)
    for line in lines:
        if line.startswith("@"):
            dest, desc = line[1:].split(" ", 1)
            f = os.path.join(base, dest)
            os.makedirs(os.path.dirname(f), exist_ok=True)
            if not os.path.exists(f):
                open(f, "w").write(f"// {os.path.basename(dest)[:-7]}: {desc}\n")
            continue
        line = line.split("#")[0].strip()
        if not line or line.startswith("src:"):
            continue
        rng, dest = line.split()
        a, b = rng.split("..")
        for n in (a, b):
            if n != "END" and n not in pos:
                sys.exit(f"{plan}: no top-level declaration `{n}` in {src}")
        end = len(names) if b == "END" else pos[b]
        for n in names[pos[a]:end]:
            print(f"{src}:{n}\t{os.path.join(base, dest)}")


if __name__ == "__main__":
    main(sys.argv[1])
