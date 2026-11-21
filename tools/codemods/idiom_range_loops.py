"""G3b (8zb item 9, idiom I2): `var i[: T] = 0; while i < B { ..; i = i +% 1 }` becomes `for i in 0..B { .. }`.

Rewritten only when it is provably the same loop:
* `i` starts at the literal 0 (the `var` line directly before the loop, or an `i = 0` line directly before a later
  loop of the same scope) and the condition is `i < B` with B a plain local (`n`) or a field `x.len` / `x.nb` of one;
* the body ends with the single step `i = i +% 1` / `i += 1`, has no `continue` and never writes `i`;
* the root of B is never declared `var` in the file and never assigned or mutably borrowed in the body (so the bound
  cannot change while the loop runs);
* every other mention of `i` in the rest of its scope is another loop of this same shape (then the `var` is dropped).
Re-runnable.  Usage:  uv run python tools/codemods/idiom_range_loops.py [FILE...]   (default: charmc/src and std);
prints `FILE: N loops` per changed file."""
import pathlib
import re
import sys

from idiom_index_loops import DECL, RESET, STEP, indent_of, scope_end, writes

BOUND = re.compile(r"^\s*while (\w+) < (\w+(?:\.(?:len|nb))?) \{$")


def match_loop(lines: list[str], w: int, var: str, text: str):
    """The counted loop whose `while` is at `w`, as (end_line, bound), or None."""
    cond = BOUND.match(lines[w])
    if not cond or cond.group(1) != var:
        return None
    ind = indent_of(lines[w])
    bound = cond.group(2)
    end = w + 1
    while end < len(lines) and not (lines[end].startswith(" " * ind + "}") and indent_of(lines[end]) == ind):
        end += 1
    body = lines[w + 1 : end]
    if end >= len(lines) or not body:
        return None
    step = STEP.match(body[-1])
    if not step or step.group(1) != var:
        return None
    rest = body[:-1]
    root = bound.split(".")[0]
    if root == var or re.search(rf"\bvar {root}\b", text):
        return None
    for ln in rest:
        if writes(var, ln) or re.search(r"\bcontinue\b", ln) or writes(root, ln) or re.search(rf"\b{root}\s*(?:=[^=]|[-+*|&^]%?=)", ln):
            return None
        if STEP.match(ln) and STEP.match(ln).group(1) == var:
            return None
    return end, bound


def rewrite(text: str) -> tuple[str, int]:
    lines = text.split("\n")
    count = 0
    k = 0
    while k < len(lines):
        decl = DECL.match(lines[k])
        if not decl or k + 1 >= len(lines):
            k += 1
            continue
        ind, var = len(decl.group(1)), decl.group(2)
        stop = scope_end(lines, k + 1, ind)
        loops, j = [], k
        while j + 1 < stop:
            reset = RESET.match(lines[j])
            init_ok = j == k or (reset and reset.group(2) == var)
            m = match_loop(lines, j + 1, var, text) if init_ok and indent_of(lines[j + 1]) == ind else None
            if m:
                loops.append((j, m))
                j = m[0]
            else:
                j += 1
        covered = set()
        for init, (end, _) in loops:
            covered |= set(range(init, end + 1))
        stray = [q for q in range(k, stop) if q not in covered and re.search(rf"\b{var}\b", lines[q])]
        if not loops or loops[0][0] != k or stray:
            k += 1
            continue
        for init, (end, bound) in reversed(loops):
            lines[init + 1] = " " * ind + f"for {var} in 0..{bound} {{"
            del lines[end - 1]  # the step
            del lines[init]
            count += 1
        k += 1
    return "\n".join(lines), count


def main(paths: list[str]) -> None:
    files = [pathlib.Path(p) for p in paths] or sorted(
        list(pathlib.Path("charmc/src").rglob("*.charmi")) + list(pathlib.Path("std").rglob("*.charmi")))
    for path in files:
        text = path.read_text()
        new, n = rewrite(text)
        if n:
            path.write_text(new)
            print(f"{path}: {n} loops")


if __name__ == "__main__":
    main(sys.argv[1:])
