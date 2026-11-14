"""11w phase B (SW5, D-1829): `.write_to(dyn io.Writer(W))` -> `.write_to(W)` (write_to infers the writer type) and
`Str.lit("text")` -> `"text"` (a string literal coerces to `Str`, D-1821).  tests/reject is left alone (its files
pin the diagnostics on the old spellings).

  uv run python tools/codemods/arrinfer_b_str.py [--write] [PATH ...]     (default: std examples tests docs)

Re-runnable after a rebase or merge."""
import pathlib
import re
import sys

WRITE_TO = re.compile(r"\.write_to\(dyn io\.Writer\(")
STR_LIT = re.compile(r"\bStr\.lit\(")


def close_paren(s: str, i: int) -> int:
    """Index of the `)` matching the `(` just before s[i], or -1."""
    depth = 1
    while i < len(s):
        c = s[i]
        if c in "\"'":
            q = c
            i += 1
            while i < len(s) and s[i] != q:
                i += 2 if s[i] == "\\" else 1
        elif c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
            if depth == 0:
                return i
        i += 1
    return -1


def rewrite(s: str) -> tuple[str, int]:
    n = 0
    # write_to(dyn io.Writer(W)) -> write_to(W): the inner `)` and the outer `)` are adjacent after W
    while True:
        m = WRITE_TO.search(s)
        if m is None:
            break
        inner = close_paren(s, m.end())
        if inner < 0 or s[inner + 1 : inner + 2] != ")":
            break
        s = s[: m.start()] + ".write_to(" + s[m.end() : inner] + s[inner + 1 :]
        n += 1
    out, pos = [], 0
    for m in STR_LIT.finditer(s):
        if m.start() < pos:
            continue
        end = close_paren(s, m.end())
        arg = s[m.end() : end].strip() if end >= 0 else ""
        # only an argument position coerces (D-1821): not a method receiver (`Str.lit("a b").split`), not `&Str.lit(..)`
        if end >= 0 and (s[end + 1 : end + 2] == "." or s[max(m.start() - 1, 0) : m.start()] == "&"):
            continue
        if not re.fullmatch(r'"(?:[^"\\\n]|\\.)*"', arg):
            continue
        head = s[pos : m.start()]
        # `let s = Str.lit("x")` has no expected type: annotate it, `let s: Str = "x"` (D-1821)
        head = re.sub(r"(\blet\s+\w+)(\s*=\s*)$", r"\1: Str\2", head)
        out.append(head)
        out.append(arg)
        pos = end + 1
        n += 1
    out.append(s[pos:])
    return "".join(out), n


def main() -> None:
    args = [a for a in sys.argv[1:] if not a.startswith("--")] or ["std", "examples", "tests", "docs"]
    total = 0
    for a in args:
        p = pathlib.Path(a)
        for f in sorted([p] if p.is_file() else p.rglob("*.charmi")):
            if "reject" in f.parts or "target" in f.parts:
                continue
            s = f.read_text()
            new, n = rewrite(s)
            if n:
                print(f"{f}: {n}")
                total += n
                if "--write" in sys.argv:
                    f.write_text(new)
    print(f"{total} rewrites" + ("" if "--write" in sys.argv else " (dry run; --write to rewrite)"))


main()
