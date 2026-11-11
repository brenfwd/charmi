"""11x phase B (D-1833): drop the two explicit type arguments of `sort.sort_ctx(T, C, xs, ctx, less)`: `T` follows from
`xs: &mut List(T)` (the constructor call that made its type) and `C` from `ctx: &C`.  One file per invocation
(re-runnable after a rebase): python3 tools/codemods/11x_sort_ctx.py FILE.  Needs a charmc that infers `T` from a
generic struct argument (tests/run/comptime_infer_generic_struct.charmi)."""
import re
import sys

CALL = re.compile(r"(?<![\w.])(?:sort\.)?sort_ctx\(")


def arg_end(s: str, i: int) -> int:
    """Index of the top-level `,` ending the single-line argument starting at i, or -1."""
    depth = 0
    while i < len(s):
        c = s[i]
        if c in "([{":
            depth += 1
        elif c in ")]}":
            if depth == 0:
                return -1
            depth -= 1
        elif c == "," and depth == 0:
            return i
        elif c in "\"'\n":
            return -1
        i += 1
    return -1


def main(path: str) -> None:
    s = open(path).read()
    out, pos, n = [], 0, 0
    for m in CALL.finditer(s):
        if m.start() < pos:
            continue
        a = m.end()
        e1 = arg_end(s, a)
        e2 = arg_end(s, e1 + 1) if e1 >= 0 else -1
        if e2 < 0:
            continue
        # the two dropped arguments are types: capitalised or qualified names, primitives, type calls, tuples
        ok = all(
            re.fullmatch(r"(?:[A-Za-z_][\w.]*(?:\(.*\))?|\(.*\))", x.strip())
            and not x.strip().startswith(("&", "self"))
            for x in (s[a:e1], s[e1 + 1:e2])
        )
        if not ok:
            continue
        out.append(s[pos:a])
        j = e2 + 1
        while j < len(s) and s[j] == " ":
            j += 1
        pos = j
        n += 1
    out.append(s[pos:])
    if n:
        open(path, "w").write("".join(out))
        print(f"{path}: {n}")


main(sys.argv[1])
