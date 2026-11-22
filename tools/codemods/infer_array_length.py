"""Codemod (w22 magic audit row 9): `let xs: [3]u8 = [1, 2, 3]` -> `let xs: [_]u8 = [1, 2, 3]`.

Only when the declared outer length is a number equal to the element count of a one-line array literal (so the
length merely restates the literal).  `[x] ** N` repeats and empty literals are left alone.  Files whose name starts
with `array` test the array syntax itself and are skipped.

    uv run python tools/codemods/infer_array_length.py tests/run tests/test examples docs/by-example
"""

import pathlib
import re
import sys

DECL = re.compile(r"^(\s*(?:pub )?(?:let|var|const)(?: mut)? \w+: )\[(\d+)\]([^=]*= )(\[.*\])\s*$")
OPEN, CLOSE = "([{", ")]}"


def element_count(lit: str) -> int | None:
    """Top-level elements of the one-line literal `[..]`, or None if it is not one well-formed literal."""
    depth, count, nonblank, in_str, esc = 0, 0, False, False, False
    for k, ch in enumerate(lit):
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch in OPEN:
            depth += 1
            if depth > 1:
                nonblank = True
        elif ch in CLOSE:
            depth -= 1
            if depth == 0 and k != len(lit) - 1:
                return None  # `[a] ** 4`, `[a] ++ [b]`
        elif depth == 1 and ch == ",":
            count += 1
            nonblank = False
        elif depth >= 1 and not ch.isspace():
            nonblank = True
    if depth != 0 or in_str or ".." in lit and "..." not in lit and re.search(r"\.\.[^.]", lit):
        return None
    return count + (1 if nonblank else 0)


def convert(text: str) -> tuple[str, int]:
    lines = text.split("\n")
    n = 0
    for i, ln in enumerate(lines):
        m = DECL.match(ln)
        if not m:
            continue
        head, size, mid, lit = m.groups()
        if "**" in lit or int(size) == 0 or element_count(lit) != int(size):
            continue
        lines[i] = f"{head}[_]{mid}{lit}"
        n += 1
    return "\n".join(lines), n


def main() -> None:
    total = files = 0
    for root in sys.argv[1:]:
        for f in sorted(pathlib.Path(root).rglob("*.charmi")):
            if f.name.startswith("array"):
                continue
            new, n = convert(f.read_text())
            if n:
                f.write_text(new)
                total += n
                files += 1
    print(f"converted {total} sites in {files} files")


if __name__ == "__main__":
    main()
