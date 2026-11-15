"""G3b unit 1 (8zb item 9): `var i = 0; while i < xs.len { let x = xs[i]; .. i = i +% 1 }` becomes `for x in xs { .. }`.

Rewritten only when it is provably the same loop:
* `i` starts at the literal 0 (the `var i[: T] = 0` line directly before the loop, or an `i = 0` line directly before
  a later loop of the same scope) and the condition is `i < XS.len` / `XS.len()` with XS a plain path (`a`, `a.b.c`);
* the body's first line is `let NAME = XS[i]`, and `i` has no other use in the body than one `i = i +% 1` /
  `i += 1`, either right after that `let` or as the body's last line;  when `i` (a usize) is also read, never
  written, in the body and the step is last, the loop becomes `for (i, NAME) in XS.enumerate()`;
* the root of XS (`a` of `a.b.c`) is not mentioned anywhere else in the body, so the body cannot grow or shrink XS;
* every other mention of `i` in the rest of its scope is another loop of this same shape (then the `var` is dropped).
Re-runnable.  Usage:  uv run python tools/codemods/idiom_index_loops.py [FILE...]   (default: charmc/src and std);
prints `FILE: N loops` per changed file."""
import pathlib
import re
import sys

PATH = r"[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*"
DECL = re.compile(r"^(\s*)var (\w+)(?:: (\w+))? = 0$")
RESET = re.compile(r"^(\s*)(\w+) = 0$")
STEP = re.compile(r"^\s*(\w+) (?:= \1 \+% 1|\+= 1)$")


def writes(var: str, line: str) -> bool:
    """Does `line` assign to `var` or take `&mut var`?"""
    return bool(re.search(rf"\b{var}\s*(?:=[^=]|[-+*]%?=)|&mut {var}\b", line))


def indent_of(line: str) -> int:
    return len(line) - len(line.lstrip())


def scope_end(lines: list[str], start: int, ind: int) -> int:
    """First line after `start` that dedents below `ind` (the end of the enclosing block)."""
    k = start
    while k < len(lines) and (not lines[k].strip() or indent_of(lines[k]) >= ind):
        k += 1
    return k


def match_loop(lines: list[str], w: int, var: str, is_usize: bool):
    """The loop whose `while` is at `w`, as (end_line, xs, binding, dropped_lines), or None.  `binding` is `x`, or
    `(i, x)` when the body also reads `i` (then the loop iterates `xs.enumerate()`)."""
    ind = indent_of(lines[w])
    cond = re.match(rf"^\s*while {var} < ({PATH})\.len(?:\(\))? \{{$", lines[w])
    if not cond:
        return None
    xs = cond.group(1)
    end = w + 1
    while end < len(lines) and not (lines[end].startswith(" " * ind + "}") and indent_of(lines[end]) == ind):
        end += 1
    body = lines[w + 1 : end]
    if end >= len(lines) or not body:
        return None
    first = re.match(rf"^\s*let (\w+) = {re.escape(xs)}\[{var}\]$", body[0])
    if not first:
        return None
    steps = [k for k, ln in enumerate(body) if (m := STEP.match(ln)) and m.group(1) == var]
    if len(steps) != 1 or steps[0] not in (1, len(body) - 1):
        return None
    rest = [ln for k, ln in enumerate(body) if k not in (0, steps[0])]
    root = xs.split(".")[0]
    if any(re.search(rf"\b{root}\b", ln) for ln in rest):
        return None
    name = first.group(1)
    if any(re.search(rf"\b{var}\b", ln) for ln in rest):
        if not is_usize or steps[0] != len(body) - 1 or name == var or any(writes(var, ln) for ln in rest):
            return None
        name = f"({var}, {name})"
    return end, xs, name, {w + 1, w + 1 + steps[0]}


def rewrite(text: str) -> tuple[str, int]:
    lines = text.split("\n")
    count = 0
    k = 0
    while k < len(lines):
        decl = DECL.match(lines[k])
        if not decl or k + 1 >= len(lines):
            k += 1
            continue
        ind, var, is_usize = len(decl.group(1)), decl.group(2), decl.group(3) in (None, "usize")
        stop = scope_end(lines, k + 1, ind)
        loops, j = [], k  # (init line, match) per loop; each loop's `while` is right after its init line
        while j + 1 < stop:
            reset = RESET.match(lines[j])
            init_ok = j == k or (reset and reset.group(2) == var)
            m = match_loop(lines, j + 1, var, is_usize) if init_ok and indent_of(lines[j + 1]) == ind else None
            if m:
                loops.append((j, m))
                j = m[0]
            else:
                j += 1
        covered = set()
        for init, (end, _xs, _name, _drop) in loops:
            covered |= set(range(init, end + 1))
        stray = [q for q in range(k, stop) if q not in covered and re.search(rf"\b{var}\b", lines[q])]
        if not loops or loops[0][0] != k or stray:
            k += 1
            continue
        for init, (end, xs, name, drop) in reversed(loops):
            suffix = ".enumerate()" if name.startswith("(") else ""
            lines[init + 1] = " " * ind + f"for {name} in {xs}{suffix} {{"
            for q in sorted(drop - {init + 1}, reverse=True):
                del lines[q]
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
