"""Codemod (w22 magic audit row 6): `errdefer x.finish()` + a trailing manual `x.finish()` -> `defer x.finish()`.

Applies to a function whose body starts with `errdefer R.finish()` (or `.release()`) and whose only other `R.finish()`
is the last statement before a final `Ok({})` / the closing brace, at the same indent.  Anything else is left alone.

    uv run python tools/codemods/errdefer_to_defer.py tests/run tests/test examples docs/by-example
"""

import pathlib
import re
import sys

ERRDEFER = re.compile(r"^(\s*)errdefer (\w+)\.(finish|release)\(\)\s*$")


def convert(text: str) -> tuple[str, int]:
    lines = text.split("\n")
    n = 0
    i = 0
    while i < len(lines):
        m = ERRDEFER.match(lines[i])
        if not m:
            i += 1
            continue
        indent, who, meth = m.groups()
        call = f"{who}.{meth}()"
        # the function body ends at the first line that is exactly `<indent[:-4]>}`
        close = indent[:-4] + "}"
        end = next((j for j in range(i + 1, len(lines)) if lines[j] == close), None)
        if end is None:
            i += 1
            continue
        body = range(i + 1, end)
        manual = [j for j in body if call in lines[j]]
        tail = end - 1
        while tail > i and not lines[tail].strip():
            tail -= 1
        ok = lines[tail].strip() in ("Ok({})", "Ok(())")
        last = tail - 1 if ok else tail
        if len(manual) == 1 and manual[0] == last and lines[last].strip() == call:
            lines[i] = f"{indent}defer {call}"
            del lines[last]
            n += 1
        i += 1
    return "\n".join(lines), n


def main() -> None:
    total = files = 0
    for root in sys.argv[1:]:
        for f in sorted(pathlib.Path(root).rglob("*.charmi")):
            t = f.read_text()
            if "errdefer" not in t:
                continue
            new, n = convert(t)
            if n:
                f.write_text(new)
                total += n
                files += 1
    print(f"converted {total} sites in {files} files")


if __name__ == "__main__":
    main()
