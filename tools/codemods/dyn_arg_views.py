#!/usr/bin/env python3
"""`f(dyn I(&mut x))` -> `f(&mut x)`; `f(dyn I(&x))` -> `f(&x)` (decisions dyn-arg-views).

A call argument `&x` / `&mut x` for a `dyn I` parameter is made into the view implicitly.  Only a `dyn I(&..)`
that is a whole argument (after `(` or `,`, before `,` or `)`) of a call that is not an enum constructor
(`Some`, `Ok`, `Err`, a capitalized name) or a view conversion is rewritten.  The compiler is the judge: with
`--check CMD`, each changed file is checked by `CMD FILE` and restored when that fails (a generic parameter, a
`?dyn I` parameter, a struct literal field).

Usage: dyn_arg_views.py [--check CMD] PATH...
"""
import pathlib, re, shlex, subprocess, sys

VIEW = re.compile(r"dyn\s+[A-Za-z_][\w.]*\(\s*&")
CALLEE = re.compile(r"([A-Za-z_][\w]*)\s*\($")
SKIP_CALLEES = {"Some", "Ok", "Err", "dyn"}


def close_paren(text, open_at):
    """The index of the `)` matching the `(` at `open_at` (strings and chars skipped), or -1."""
    depth, i = 0, open_at
    while i < len(text):
        c = text[i]
        if c in "\"'":
            j = i + 1
            while j < len(text) and text[j] != c and text[j] != "\n":
                j += 2 if text[j] == "\\" else 1
            i = j
        elif c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
            if depth == 0:
                return i
        i += 1
    return -1


def is_argument_start(text, at):
    """`dyn` at `at` follows `,` or the `(` of a plain call."""
    before = text[:at].rstrip()
    if before.endswith(","):
        return True
    if not before.endswith("("):
        return False
    m = CALLEE.search(before)
    if m is None:
        return False  # a parenthesized expression or a tuple
    name = m.group(1)
    return name not in SKIP_CALLEES and not name[0].isupper()


def rewrite(text):
    out, pos = [], 0
    for m in VIEW.finditer(text):
        if m.start() < pos or not is_argument_start(text, m.start()):
            continue
        open_at = text.index("(", m.start())
        close_at = close_paren(text, open_at)
        if close_at < 0 or not text[close_at + 1:].lstrip().startswith((",", ")")):
            continue
        inner = text[open_at + 1:close_at].strip()
        if "\n" in inner:
            continue
        out.append(text[pos:m.start()])
        out.append(inner)
        pos = close_at + 1
    out.append(text[pos:])
    return "".join(out)


def main(argv):
    check = None
    if argv[:1] == ["--check"]:
        check, argv = shlex.split(argv[1]), argv[2:]
    changed = restored = 0
    for root in argv:
        r = pathlib.Path(root)
        for p in [r] if r.is_file() else sorted(r.rglob("*.charmi")):
            old = p.read_text()
            new = rewrite(old)
            if new == old:
                continue
            p.write_text(new)
            if check and subprocess.run(check + [str(p)], capture_output=True).returncode != 0:
                p.write_text(old)
                restored += 1
                print(f"restored {p}")
                continue
            changed += 1
    print(f"dyn_arg_views: {changed} files rewritten, {restored} restored")


main(sys.argv[1:])
