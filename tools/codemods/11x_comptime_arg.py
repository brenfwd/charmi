"""11x phase B (D-1833): drop the explicit type argument of `mem.swap(T, a, b)` / `mem.replace(T, dst, v)`: `T` follows
from `a` / `dst`.  One file per invocation (re-runnable after a rebase): python3 tools/codemods/11x_comptime_arg.py FILE."""
import re
import sys

CALL = re.compile(r"\bmem\.(swap|replace)\(")


def first_arg_end(s: str, i: int) -> int:
    """Index of the top-level `,` ending the argument starting at i, or -1."""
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
        e = first_arg_end(s, a)
        if e < 0:
            continue
        arg = s[a:e].strip()
        # a type: a capitalised name, a primitive, or a type call (`List(u8)`), never a value such as `&mut x`
        if not re.fullmatch(r"(?:[A-Z]\w*(?:\.\w+)*(?:\(.*\))?|[iu](?:8|16|32|64|128|size)|bool|f32|f64)", arg):
            continue
        out.append(s[pos:a])
        j = e + 1
        while j < len(s) and s[j] == " ":
            j += 1
        pos = j
        n += 1
    out.append(s[pos:])
    if n:
        open(path, "w").write("".join(out))
        print(f"{path}: {n}")


main(sys.argv[1])
