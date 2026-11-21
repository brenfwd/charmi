#!/usr/bin/env python3
"""`for x in v.iter() {` -> `for x in v {`; `for x in v.iter_mut() {` -> `for x in &mut v {`.

Only when the loop header is on one line and `v` is a plain place (names, fields, `self`, calls, indexes).
Usage: for_into_iter.py DIR...   (the compiler confirms the receiver types have the method)
"""
import pathlib, re, sys

HEAD = re.compile(r"^(\s*(?:[\w']+:\s*)?for\b[^{]*?\bin\s+)(?P<recv>[^{}]+?)\.(?P<m>iter|iter_mut)\(\)(\s*\{)\s*$")
PLACE = re.compile(r"^[A-Za-z_][\w]*(?:\.[A-Za-z_]\w*|\[[^\[\]{}]*\])*$")

def rewrite(line):
    m = HEAD.match(line.rstrip("\n"))
    if not m:
        return line
    recv, meth = m["recv"], m["m"]
    if meth == "iter":
        new = recv
    elif PLACE.match(recv):
        new = "&mut " + recv
    else:
        return line
    return f"{m.group(1)}{new}{m.group(4)}\n" if line.endswith("\n") else f"{m.group(1)}{new}{m.group(4)}"

def main(dirs):
    changed = 0
    for d in dirs:
        for p in pathlib.Path(d).rglob("*.charmi"):
            old = p.read_text().splitlines(keepends=True)
            new = [rewrite(l) for l in old]
            if new != old:
                p.write_text("".join(new))
                changed += sum(a != b for a, b in zip(old, new))
    print(f"for_into_iter: {changed} loops rewritten")

main(sys.argv[1:])
