"""errlift phase B (D-2770): a tail `Ok(<expr>?)` becomes `<expr>` where the whole-result lift applies (`E2!T` into
`E!T` through `@from`, or the same error type).  Only a line that is a block's last statement is rewritten.  The
codemod does not know the result types: run it, `./x q check`, and put the failing sites in an exclude file
(one `path:line` per line, lines of the ORIGINAL file), then re-run on a clean tree:
    uv run python tools/codemods/errlift_whole_result.py [--exclude FILE] PATH...   (files or directories)
`--exclude` sites are skipped; `--list` prints the sites instead of rewriting."""
import re
import sys
from pathlib import Path

TAIL = re.compile(r"^(\s*)Ok\((.+)\?\)\s*$")


def balanced(s: str) -> bool:
    depth = 0
    for c in s:
        if c in "([{":
            depth += 1
        elif c in ")]}":
            depth -= 1
            if depth < 0:
                return False
    return depth == 0 and s.count('"') % 2 == 0


def postfix_only(s: str) -> bool:
    """`s` is one postfix expression: no top-level operator, space or `?` (so `a()? and b()` is not rewritten)."""
    depth, quote = 0, False
    for c in s:
        if c == '"':
            quote = not quote
        elif quote:
            continue
        elif c in "([{":
            depth += 1
        elif c in ")]}":
            depth -= 1
        elif depth == 0 and (c.isspace() or c in "?<>=+-*/%&|^!"):
            return False
    return True


def sites(lines: list[str]):
    for i, line in enumerate(lines):
        m = TAIL.match(line)
        if not m:
            continue
        inner = m.group(2)
        if inner.startswith(("*", "&")) or not balanced(inner) or not postfix_only(inner) or "//" in line:
            continue
        nxt = next((l for l in lines[i + 1:] if l.strip()), "")
        if nxt.strip().startswith("}") and len(nxt) - len(nxt.lstrip()) < len(m.group(1)):
            yield i, m.group(1) + inner


def main(argv: list[str]) -> None:
    exclude, listing, paths = set(), False, []
    it = iter(argv)
    for a in it:
        if a == "--exclude":
            exclude = {l.strip() for l in open(next(it)) if l.strip()}
        elif a == "--list":
            listing = True
        else:
            paths.append(a)
    files = []
    for p in paths:
        pp = Path(p)
        files += sorted(pp.rglob("*.charmi")) if pp.is_dir() else [pp]
    total = 0
    for f in files:
        lines = f.read_text().split("\n")
        n = 0
        for i, new in sites(lines):
            if f"{f}:{i + 1}" in exclude:
                continue
            if listing:
                print(f"{f}:{i + 1}")
            else:
                lines[i] = new
            n += 1
        if n and not listing:
            f.write_text("\n".join(lines))
        total += n
    print(f"{total} sites", file=sys.stderr)


main(sys.argv[1:])
