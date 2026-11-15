"""AB5, second part: the `?? return Err(Abort.Internal)` sites D-1661's codemod kept, in the forms it missed, on one
line (`Internal` is `@from(None)`, so `X?` is the same):
  `*(X ?? return Err(Abort.Internal))`   -> `*X?`
  `(X ?? return Err(Abort.Internal)).f`  -> `X?.f`
  `= X ?? return Err(Abort.Internal)`    -> `= X?`       (end of line)
where `X` is a postfix chain (names, `.field`, balanced `(..)` calls, `[..]`) that is the whole operand.  Sites in a
function whose error type is not `Abort` (or in a closure) are a type error after the rewrite: list `path:line` of
those in an exclude file and pass `--exclude FILE`; the run is re-runnable.
uv run python tools/codemods/ab5_option_try.py [--exclude FILE] PATH...   (prints one line per changed file)"""
import re
import sys

NAME = r"[A-Za-z_]\w*"
ARGS = r"\((?:[^()]|\((?:[^()]|\([^()]*\))*\))*\)"
CHAIN = rf"{NAME}(?:\.{NAME}|{ARGS}|\[[^\[\]]*\])*"
FAIL = r" \?\? return Err\(Abort\.Internal\)"
RULES = [
    (re.compile(rf"\*\(({CHAIN}){FAIL}\)"), r"*\1?"),
    (re.compile(rf"(?<![\w)\]])\(({CHAIN}){FAIL}\)\.(?=\w)"), r"\1?."),
    (re.compile(rf"(?<![=<>!])(= )({CHAIN}){FAIL}$"), r"\1\2?"),
]


def rewrite(path: str, skip: set[str]) -> int:
    with open(path) as f:
        lines = f.read().split("\n")
    n = 0
    for i, line in enumerate(lines):
        if f"{path}:{i + 1}" in skip or "?? return Err(Abort.Internal)" not in line:
            continue
        new = line
        for rule, repl in RULES:
            new = rule.sub(repl, new)
        if new != line:
            lines[i] = new
            n += 1
    if n:
        with open(path, "w") as f:
            f.write("\n".join(lines))
    return n


def main(argv: list[str]) -> None:
    skip: set[str] = set()
    if argv[:1] == ["--exclude"]:
        skip = {x.strip() for x in open(argv[1]) if x.strip()}
        argv = argv[2:]
    for path in argv:
        n = rewrite(path, skip)
        if n:
            print(f"{path}: {n}")


main(sys.argv[1:])
