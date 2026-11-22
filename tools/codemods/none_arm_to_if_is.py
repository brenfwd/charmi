"""Codemod (w22 magic audit row 10): `match x { Some(v) => body, None => {} }` -> `if x is Some(v) { body }`.

Handles the one-line form and the multi-line form where the `Some` arm is a `{ .. }` block or one line and the
`None => {}` arm is last.  Whether the rewrite still type-checks (a linear scrutinee, a value-producing match) is
left to the compiler: run the corpus check after.

    uv run python tools/codemods/none_arm_to_if_is.py tests/run tests/test examples docs/by-example
"""

import pathlib
import re
import sys

ONE_LINE = re.compile(r"^(\s*)match ([^{}]+?) \{ Some\((.+?)\) => (.+?),? None => \{\},? \}\s*$")
HEAD = re.compile(r"^(\s*)match ([^{}]+?) \{\s*$")
SOME_BLOCK = re.compile(r"^(\s*)Some\((.+)\) => \{\s*$")
SOME_EXPR = re.compile(r"^(\s*)Some\((.+?)\) => ([^{}]+?),?\s*$")
NONE_ARM = re.compile(r"^\s*None => \{\},?\s*$")


def one_line(m: re.Match) -> str:
    indent, scrut, pat, body = m.groups()
    body = body if body.startswith("{") and body.endswith("}") else "{ " + body + " }"
    return f"{indent}if {scrut} is Some({pat}) {body}"


def convert(text: str) -> tuple[str, int]:
    lines = text.split("\n")
    out: list[str] = []
    n = i = 0
    while i < len(lines):
        ln = lines[i]
        m = ONE_LINE.match(ln)
        if m:
            out.append(one_line(m))
            n += 1
            i += 1
            continue
        h = HEAD.match(ln)
        if h and i + 3 < len(lines):
            ind = h.group(1)
            arm = " " * (len(ind) + 4)
            sb = SOME_BLOCK.match(lines[i + 1])
            if sb and sb.group(1) == arm:
                close = next((j for j in range(i + 2, len(lines)) if lines[j] in (arm + "}", arm + "},")), None)
                if close and close + 2 < len(lines) and NONE_ARM.match(lines[close + 1]) and lines[close + 2] == ind + "}":
                    body = [b[4:] if b.startswith(arm + "    ") or not b.strip() else b for b in lines[i + 2 : close]]
                    out.append(f"{ind}if {h.group(2)} is Some({sb.group(2)}) {{")
                    out += body
                    out.append(ind + "}")
                    n += 1
                    i = close + 3
                    continue
            se = SOME_EXPR.match(lines[i + 1])
            if se and se.group(1) == arm and NONE_ARM.match(lines[i + 2]) and lines[i + 3] == ind + "}":
                out.append(f"{ind}if {h.group(2)} is Some({se.group(2)}) {{ {se.group(3)} }}")
                n += 1
                i += 4
                continue
        out.append(ln)
        i += 1
    return "\n".join(out), n


def main() -> None:
    total = files = 0
    for root in sys.argv[1:]:
        for f in sorted(pathlib.Path(root).rglob("*.charmi")):
            t = f.read_text()
            if "None => {}" not in t:
                continue
            new, n = convert(t)
            if n:
                f.write_text(new)
                total += n
                files += 1
    print(f"converted {total} sites in {files} files")


if __name__ == "__main__":
    main()
