"""L1 (lane defer-linear): `errdefer X.m(..)` plus a hand release `X.m(..)` at the end of the same block -> one
`defer X.m(..)` (spec 4.6, D-1620: a deferred call on a linear value runs at every exit where the value is live).

A site is converted only when the errdefer's own call also appears as a bare statement at the errdefer's indent and
nothing but other bare releases and a tail (`Ok(..)`, `{}`) follows it in the block: so no code ran after the release
that now runs before it, and the call is a release (a rollback `errdefer` has no such tail twin and is left alone).
Bare copies of the call on a deeper line directly followed by `return` are early-exit releases and are deleted too
(the `defer` runs there; not before `break` / `continue`, which stay in the block and would move the release).
Re-runnable; the result must still type-check (`./x check FILE`).
Usage: uv run python tools/codemods/defer_linear_examples.py FILE...  Prints one line per changed file."""
import re
import sys

ERRDEFER = re.compile(r"^(\s*)errdefer ([A-Za-z_][\w.]*\.[a-z_]\w*\([^()]*\))$")
RELEASE = re.compile(r"^\s*[A-Za-z_][\w.]*\.(deinit|close|finish|unlock|join|free_empty|disconnect|drop)\([^()]*\)$")
TAIL = re.compile(r"^\s*(Ok\([^()]*\)|Ok\(\{\}\)|\{\})$")
EXIT = re.compile(r"^\s*return\b")


def indent_of(line: str) -> int:
    return len(line) - len(line.lstrip())


def block_end(lines: list[str], start: int, indent: int) -> int:
    """Index of the first non-blank line after `start` that is less indented than `indent` (the block's `}`)."""
    for j in range(start + 1, len(lines)):
        if lines[j].strip() and indent_of(lines[j]) < indent:
            return j
    return len(lines)


def block_opener(lines: list[str], start: int, indent: int) -> str:
    """The line that opens the block holding line `start` (the nearest earlier line less indented than `indent`)."""
    for j in range(start - 1, -1, -1):
        if lines[j].strip() and indent_of(lines[j]) < indent:
            return lines[j].strip()
    return ""


def only_releases_after(lines: list[str], start: int, end: int, void_block: bool) -> bool:
    """Only releases and a tail follow line `start`.  A release that is the block's last line may be its value (a
    `close()` returning `IoError!void`), so it qualifies only in a `test` body, whose value is `void`."""
    rest = [ln for ln in lines[start + 1:end] if ln.strip() and not ln.strip().startswith("//")]
    if not all(RELEASE.match(ln) or TAIL.match(ln) for ln in rest):
        return False
    return void_block or any(TAIL.match(ln) for ln in rest)


def convert(lines: list[str]) -> list[str]:
    drop: set[int] = set()
    out = list(lines)
    for i, line in enumerate(lines):
        m = ERRDEFER.match(line)
        if not m:
            continue
        indent, call = len(m.group(1)), m.group(2)
        end = block_end(lines, i, indent)
        void_block = block_opener(lines, i, indent).startswith("test ")
        tail = [j for j in range(i + 1, end)
                if lines[j].strip() == call and indent_of(lines[j]) == indent
                and only_releases_after(lines, j, end, void_block)]
        if not tail:
            continue
        early = [j for j in range(i + 1, tail[0])
                 if lines[j].strip() == call and indent_of(lines[j]) > indent
                 and j + 1 < len(lines) and EXIT.match(lines[j + 1]) and indent_of(lines[j + 1]) == indent_of(lines[j])]
        out[i] = f"{m.group(1)}defer {call}"
        drop.update(tail[:1] + early)
    return [ln for k, ln in enumerate(out) if k not in drop]


def main(paths: list[str]) -> None:
    for path in paths:
        with open(path) as f:
            lines = f.read().split("\n")
        new = convert(lines)
        if new != lines:
            with open(path, "w") as f:
                f.write("\n".join(new))
            print(f"{path}: {len(lines) - len(new)} releases removed")


if __name__ == "__main__":
    main(sys.argv[1:])
