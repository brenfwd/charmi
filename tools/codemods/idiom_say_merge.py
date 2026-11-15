"""G3b unit 2 (D-3080): adjacent `say(ck, "a")?` `say(ck, "b")?` lines become one `say(ck, "ab")?`.
Only a run of lines that are each exactly `[state.]say(CK, "literal")?` with the same prefix, indentation and CK is
merged (the diagnostic text is byte-identical).  Re-runnable.
Usage:  uv run python tools/codemods/idiom_say_merge.py [FILE...]   (default: charmc/src); prints `FILE: N merges`."""
import pathlib
import re
import sys

LIT = re.compile(r'^(\s*(?:state\.)?say\(\w+, )"((?:[^"\\]|\\.)*)"\)\?$')


def rewrite(text: str) -> tuple[str, int]:
    out: list[str] = []
    merges = 0
    for line in text.split("\n"):
        cur, prev = LIT.match(line), LIT.match(out[-1]) if out else None
        if cur and prev and cur.group(1) == prev.group(1):
            out[-1] = f'{prev.group(1)}"{prev.group(2)}{cur.group(2)}")?'
            merges += 1
        else:
            out.append(line)
    return "\n".join(out), merges


def main(paths: list[str]) -> None:
    files = [pathlib.Path(p) for p in paths] or sorted(pathlib.Path("charmc/src").rglob("*.charmi"))
    for path in files:
        new, n = rewrite(path.read_text())
        if n:
            path.write_text(new)
            print(f"{path}: {n} merges")


if __name__ == "__main__":
    main(sys.argv[1:])
