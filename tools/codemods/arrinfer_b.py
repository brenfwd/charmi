"""arrinfer-b (WD1, D-2680): `name: [N]T = [a, b, ...]` -> `name: [_]T = [a, b, ...]` when the literal has exactly N
elements.  Declarations whose literal length differs, repeat literals (`[x] ** N`) and `[0]T = []` are left alone.

  uv run python tools/codemods/arrinfer_b.py            # dry run: lists every declaration it would change
  uv run python tools/codemods/arrinfer_b.py --write    # rewrite charmc/src (or the given paths), then ./x fmt

Re-runnable after a rebase or merge: only still-`[N]` declarations match."""
import pathlib
import re
import sys

DECL = re.compile(r"(\b(?:const|let|var|static)\b[^=\n:]*:\s*)\[(\d+)\]((?:\[\d+\])*[^=\n]*?)\s*=\s*\[")


def skip_literal(s: str, i: int) -> int:
    """i is at a quote; index just past the string or char literal."""
    q = s[i]
    i += 1
    while i < len(s) and s[i] != q:
        i += 2 if s[i] == "\\" else 1
    return i + 1


def literal_len(s: str, i: int) -> int:
    """Element count of the list literal whose `[` is at s[i]; -1 when it is a repeat (`** N`) or unparsable."""
    depth, count, seen, j = 0, 0, False, i
    while j < len(s):
        c = s[j]
        if c in "\"'":
            j = skip_literal(s, j)
            seen = True
            continue
        if c == "/" and s.startswith("//", j):
            j = s.find("\n", j)
            if j < 0:
                return -1
            continue
        if c in "([{":
            depth += 1
            if depth > 1:
                seen = True
        elif c in ")]}":
            depth -= 1
            if depth == 0:
                tail = s[j + 1 : j + 6].lstrip()
                if tail.startswith("**"):
                    return -1
                return count + (1 if seen else 0)
        elif c == "," and depth == 1:
            count += 1
            seen = False
        elif not c.isspace() and depth >= 1:
            seen = True
        j += 1
    return -1


def rewrite(path: pathlib.Path) -> list[tuple[int, str]]:
    s = path.read_text()
    out, pos, changes = [], 0, []
    for m in DECL.finditer(s):
        n = int(m.group(2))
        if n == 0 or "[" in m.group(1):
            continue
        # a trailing comma counts no element: `seen` is reset after it, so `[a, b,]` is 2
        if literal_len(s, m.end() - 1) != n:
            continue
        out.append(s[pos : m.start(2) - 1])
        out.append("[_]")
        pos = m.end(2) + 1
        changes.append((s.count("\n", 0, m.start()) + 1, s[m.start() : m.end(2) + 1].strip()))
    out.append(s[pos:])
    if changes and "--write" in sys.argv:
        path.write_text("".join(out))
    return changes


def main() -> None:
    args = [a for a in sys.argv[1:] if not a.startswith("--")] or ["charmc/src"]
    total = 0
    for a in args:
        p = pathlib.Path(a)
        for f in sorted([p] if p.is_file() else p.rglob("*.charmi")):
            for line, text in rewrite(f):
                print(f"{f}:{line}: {text}")
                total += 1
    print(f"{total} declarations" + ("" if "--write" in sys.argv else " (dry run; --write to rewrite)"))


main()
