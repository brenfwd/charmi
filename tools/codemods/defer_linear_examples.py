"""L1 (lane defer-linear): `errdefer X.m(..)` plus a hand release `X.m(..)` at the end of the same block -> one
`defer X.m(..)` (spec 4.6, D-1620: a deferred call on a linear value runs at every exit where the value is live).

Only the safe shape is converted, so the codemod can also run on charmc/ and std/ (phase B):
- the errdefer's own call appears as a bare statement at its indent, and nothing but other bare releases and a tail
  (`Ok(simple)`, `{}`) follows it in the block, so no code ran after the release that now runs before it; a rollback
  `errdefer` has no such tail twin and is left alone;
- a release that is the block's last line may be the block's value (`f.close()` returning `IoError!void`): it counts
  only in a `test` body and only for a `void` release (`deinit`, `finish`, `unlock`);
- the releases in the tail run in reverse order of the converted errdefers, and every other release there is of a
  converted value too, so `defer`'s last-in-first-out order is the old order;
- a bare copy of the call on a deeper line directly followed by `return`, `return Ok(simple)` or `return Err(simple)`
  is an early-exit release and is deleted (the `defer` runs there); not before `break` / `continue`, which stay in
  the block, nor before a `return` that calls something, which would now run before the release;
- a block holding an unbalanced `"` (a multi-line string) or inside `quote { }` is left alone: lines of generated
  source are not statements.
Other hand releases before an early exit stay (correct: a `defer` is disarmed where its value was consumed).
Re-runnable; the result must still type-check (`./x check FILE`).
Usage: uv run python tools/codemods/defer_linear_examples.py FILE...  Prints one line per changed file."""
import re
import sys

ERRDEFER = re.compile(r"^(\s*)errdefer ([A-Za-z_][\w.]*\.[a-z_]\w*\([^()]*\))$")
RELEASE = re.compile(r"^\s*[A-Za-z_][\w.]*\.(deinit|close|finish|unlock|join|free_empty|disconnect|drop)\([^()]*\)$")
TAIL = re.compile(r"^\s*(Ok\([\w.]*\)|Ok\(\{\}\)|\{\})$")
SIMPLE = r"(\{\}|[\w.]*)"
EXIT = re.compile(rf"^\s*return(\s+(Ok|Err)\({SIMPLE}\))?\s*$")
VOID_RELEASE = re.compile(r"\.(deinit|finish|unlock)\([^()]*\)$")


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


def code_lines(lines: list[str], start: int, end: int) -> list[int]:
    return [j for j in range(start, end) if lines[j].strip() and not lines[j].strip().startswith("//")]


def only_releases_after(lines: list[str], start: int, end: int, void_block: bool) -> bool:
    """Only releases and a tail follow line `start`; a last-line release counts only for a void one in a test."""
    rest = [lines[j] for j in code_lines(lines, start + 1, end)]
    if not all(RELEASE.match(ln) or TAIL.match(ln) for ln in rest):
        return False
    if any(TAIL.match(ln) for ln in rest):
        return True
    last = rest[-1] if rest else lines[start]
    return void_block and VOID_RELEASE.search(last.strip()) is not None


def holds_source_text(lines: list[str], start: int, end: int, indent: int) -> bool:
    """The block holds an unbalanced `"` (a multi-line string) or sits inside `quote { }`."""
    if any(lines[j].replace('\\"', "").count('"') % 2 for j in range(start, end)):
        return True
    level = indent
    for j in range(start - 1, -1, -1):
        if lines[j].strip() and indent_of(lines[j]) < level:
            if "quote {" in lines[j]:
                return True
            level = indent_of(lines[j])
    return False


def lifo_safe(lines: list[str], pairs: dict[int, int]) -> dict[int, int]:
    """Drop conversions whose tail would run in another order as `defer`s: after a converted tail release `j` only
    releases of values whose errdefer came earlier (so their `defer` runs later) may follow."""
    while True:
        bad = set()
        for i, j in pairs.items():
            end = block_end(lines, i, indent_of(lines[i]))
            earlier = {lines[e].strip().removeprefix("errdefer ") for e in pairs if e < i and pairs[e] < end}
            if any(RELEASE.match(lines[k]) and lines[k].strip() not in earlier for k in code_lines(lines, j + 1, end)):
                bad.add(i)
        if not bad:
            return pairs
        pairs = {i: j for i, j in pairs.items() if i not in bad}


def convert(lines: list[str]) -> list[str]:
    pairs: dict[int, int] = {}
    for i, line in enumerate(lines):
        m = ERRDEFER.match(line)
        if not m:
            continue
        indent, call = len(m.group(1)), m.group(2)
        end = block_end(lines, i, indent)
        if holds_source_text(lines, i, end, indent):
            continue
        void_block = block_opener(lines, i, indent).startswith("test ")
        tail = [j for j in range(i + 1, end)
                if lines[j].strip() == call and indent_of(lines[j]) == indent
                and only_releases_after(lines, j, end, void_block)]
        if tail:
            pairs[i] = tail[0]
    out = list(lines)
    drop: set[int] = set()
    for i, j in lifo_safe(lines, pairs).items():
        indent, call = indent_of(lines[i]), lines[i].strip().removeprefix("errdefer ")
        early = [e for e in range(i + 1, j)
                 if lines[e].strip() == call and indent_of(lines[e]) > indent
                 and e + 1 < len(lines) and EXIT.match(lines[e + 1]) and indent_of(lines[e + 1]) == indent_of(lines[e])]
        out[i] = f"{lines[i][:indent]}defer {call}"
        drop.update([j] + early)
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
