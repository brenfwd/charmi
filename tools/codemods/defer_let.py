"""Lane m-defer-init (D-defer-let): `let x = e` (or `var`) directly followed by `defer x.deinit()` (or
`errdefer x.deinit()`) at the same indent -> one `defer let x = e` (`errdefer let x = e`).

The rewrite is exact: `defer let x = e` is `let x = e` then `defer x.m()` with `m` the type's `@release` method, else
`deinit`; no type carries `@release` before this lane (phase A), so `m` is `deinit` wherever the codemod applies.
Only a one-line binding of one name is converted (a line that ends the statement: the next line is the release);
lines inside a multi-line string or a `quote { }` are left alone (generated source is not statements).
Re-runnable; the result must still type-check (`./x check FILE`).
Usage: uv run python tools/codemods/defer_let.py FILE...  Prints one line per changed file."""
import re
import sys

BINDING = re.compile(r"^(\s*)(let|var) ([A-Za-z_]\w*)(\s*:\s*[^=]+)? = (.+)$")
RELEASE = r"^{indent}(defer|errdefer) {name}\.deinit\(\)\s*$"


def in_generated_source(lines: list[str], i: int) -> bool:
    """Whether line `i` sits inside a multi-line string (an odd number of `\"\"\"` before it) or a `quote {`."""
    text = "\n".join(lines[:i])
    if text.count('"""') % 2 == 1:
        return True
    depth = 0
    for ln in lines[:i]:
        if re.search(r"\bquote\s*\{", ln) or depth > 0:
            depth += ln.count("{") - ln.count("}")
            depth = max(depth, 0)
    return depth > 0


def convert(src: str) -> tuple[str, int]:
    lines = src.split("\n")
    out: list[str] = []
    n = 0
    i = 0
    while i < len(lines):
        m = BINDING.match(lines[i])
        value = m.group(5).rstrip() if m else ""
        let_else = " else " in value and not value.startswith(("if ", "match "))
        if m and i + 1 < len(lines) and not let_else and not value.endswith(("{", "(", "[", ",", "=")):
            indent, kw, name = m.group(1), m.group(2), m.group(3)
            if name != "_":
                rel = re.match(RELEASE.format(indent=re.escape(indent), name=name), lines[i + 1])
                if rel and not in_generated_source(lines, i):
                    out.append(f"{indent}{rel.group(1)} {lines[i][len(indent):]}")
                    n += 1
                    i += 2
                    continue
        out.append(lines[i])
        i += 1
    return "\n".join(out), n


def main() -> None:
    for path in sys.argv[1:]:
        with open(path) as f:
            src = f.read()
        new, n = convert(src)
        if n:
            with open(path, "w") as f:
                f.write(new)
            print(f"{path}: {n}")


if __name__ == "__main__":
    main()
