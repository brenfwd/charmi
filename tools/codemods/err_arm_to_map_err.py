"""Codemod (w22 magic audit row 10): a two-arm result match that only forwards the error becomes `?`.

    match X { Ok(v) => v, Err(e) => return Err(e) }       ->  X?
    match X { Ok(v) => v, Err(e) => return Err(F(e)) }    ->  X.map_err(F)?

(one-line and three-line block forms; the compiler check after the run rejects any site where `?` converts
differently from the hand-written arm).

    uv run python tools/codemods/err_arm_to_map_err.py tests/run tests/test examples docs/by-example
"""

import pathlib
import re
import sys

OK_ARM = r"Ok\((?P<v>\w+)\) => (?P=v)"
ERR_ARM = r"Err\((?P<e>\w+)\) => return Err\((?:(?P=e)|(?P<f>[\w.]+)\((?P=e)\))\)"
ONE = re.compile(rf"match ([^{{}}]+?) \{{ {OK_ARM},? {ERR_ARM},? \}}")
HEAD = re.compile(r"^(.*?)\bmatch ([^{}]+?) \{\s*$")
OK_LINE = re.compile(rf"^\s*{OK_ARM},?\s*$")
ERR_LINE = re.compile(rf"^\s*{ERR_ARM},?\s*$")


def replacement(scrut: str, fn: str | None) -> str:
    return f"{scrut}.map_err({fn})?" if fn else f"{scrut}?"


def convert(text: str) -> tuple[str, int]:
    lines = text.split("\n")
    out: list[str] = []
    n = i = 0
    while i < len(lines):
        ln = lines[i]
        m = ONE.search(ln)
        if m:
            out.append(ln[: m.start()] + replacement(m.group(1), m.group("f")) + ln[m.end() :])
            n += 1
            i += 1
            continue
        h = HEAD.match(ln)
        if h and i + 3 < len(lines) and OK_LINE.match(lines[i + 1]) and lines[i + 3].strip() == "}":
            e = ERR_LINE.match(lines[i + 2])
            if e:
                out.append(h.group(1) + replacement(h.group(2), e.group("f")))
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
            if "return Err(" not in t:
                continue
            new, n = convert(t)
            if n:
                f.write_text(new)
                total += n
                files += 1
    print(f"converted {total} sites in {files} files")


if __name__ == "__main__":
    main()
