"""ST3b: `List(T).init(xs.alloc)` -> `xs.new_like()` where `xs` is a parameter declared `xs: &List(T)` or
`xs: &mut List(T)` of the same `T` in the enclosing fn (`new_like` exists in the seed's std).  Only parameters
are trusted for the type: a local or field `xs` is left alone.  Re-runnable; one or more files per invocation:
uv run python tools/codemods/st3b_new_like.py FILE... ; prints one line per changed file."""
import re
import sys

FN_START = re.compile(r"^\s*(?:pub\s+)?(?:unsafe\s+)?fn\s+\w+")
PARAM = re.compile(r"(\w+)\s*:\s*&(?:mut\s+)?List\(([^()]*(?:\([^()]*\))?[^()]*)\)")


def fn_header(lines: list[str], start: int) -> str:
    """The text from the `fn` line up to the first line that ends the signature (`{` at the end)."""
    out = []
    for line in lines[start:start + 12]:
        out.append(line)
        if line.rstrip().endswith("{"):
            break
    return "\n".join(out)


def rewrite(text: str) -> tuple[str, int]:
    lines = text.split("\n")
    params: dict[str, str] = {}
    n = 0
    for i, line in enumerate(lines):
        if FN_START.match(line):
            params = {m.group(1): m.group(2).strip() for m in PARAM.finditer(fn_header(lines, i))}
        if not params:
            continue

        def sub(m: re.Match) -> str:
            nonlocal n
            if params.get(m.group(2)) == m.group(1):
                n += 1
                return f"{m.group(2)}.new_like()"
            return m.group(0)

        lines[i] = re.sub(r"List\(([^()]*(?:\([^()]*\))?[^()]*)\)\.init\((\w+)\.alloc\)", sub, line)
    return "\n".join(lines), n


def main(paths: list[str]) -> None:
    for path in paths:
        with open(path) as f:
            text = f.read()
        new, n = rewrite(text)
        if n:
            with open(path, "w") as f:
                f.write(new)
            print(f"{path}: {n}")


if __name__ == "__main__":
    main(sys.argv[1:])
