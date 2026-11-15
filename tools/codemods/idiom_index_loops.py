"""G3b unit 1 (8zb item 9): `var i = 0; while i < xs.len { let x = xs[i]; .. i = i +% 1 }` becomes `for x in xs { .. }`.

Rewritten only when it is provably the same loop:
* `i` starts at the literal 0 (the `var i[: T] = 0` line directly before the loop, or an `i = 0` line directly before
  a later loop of the same scope) and the condition is `i < XS.len` / `XS.len()` with XS a plain path (`a`, `a.b.c`);
* the body's first line is `let NAME = XS[i]`, and `i` has no other use in the body than one `i = i +% 1` /
  `i += 1`, either right after that `let` or as the body's last line;  when `i` (a usize) is also read, never
  written, in the body and the step is last, the loop becomes `for (i, NAME) in XS.enumerate()`;
* the root of XS (`a` of `a.b.c`) is not mentioned anywhere else in the body, so the body cannot grow or shrink XS;
* every other mention of `i` in the rest of its scope is another loop of this same shape (then the `var` is dropped).
* shape (a): the body does not start with a `let`, but every use of `i` is a read-only `XS[i]` (no `&`, no assignment
  through it, no method call but `len`/`eql`/`slice`/..) or the one step; each is replaced by a fresh element name
  (`for item in XS`), or `(i, item)` over `.enumerate()` when `i` is also read otherwise.  A step-last body with
  `continue` is skipped.  Not converted: a non-zero start (`xs[k..]` panics where the loop ran zero times, and
  `enumerate` would restart `i` at 0) and accessor loops (`fr.sts.vat(s, i)`: no iterator).
Re-runnable.  Usage:  uv run python tools/codemods/idiom_index_loops.py [FILE...]   (default: charmc/src and std);
prints `FILE: N loops` per changed file."""
import pathlib
import re
import sys

PATH = r"[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*"
DECL = re.compile(r"^(\s*)var (\w+)(?:: (\w+))? = 0$")
RESET = re.compile(r"^(\s*)(\w+) = 0$")
READ_ONLY_CALLS = ("len", "eql", "is_empty", "slice", "as_slice")
AFTER_WRITE = re.compile(r"^(?:\.\w+)*\s*(?:=[^=]|[-+*|&^]%?=)")
AFTER_CALL = re.compile(r"^(?:\.\w+)*\.(\w+)\(")
STEP = re.compile(r"^\s*(\w+) (?:= \1 \+% 1|\+= 1)$")
WORD_COUNT = re.compile(r"^\s*while (\w+) < (?:cheaders\.)?word_count\((.+)\) \{$")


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
        return match_word_loop(lines, w, var, is_usize)
    xs = cond.group(1)
    end = w + 1
    while end < len(lines) and not (lines[end].startswith(" " * ind + "}") and indent_of(lines[end]) == ind):
        end += 1
    body = lines[w + 1 : end]
    if end >= len(lines) or not body:
        return None
    first = re.match(rf"^\s*let (\w+) = {re.escape(xs)}\[{var}\]$", body[0])
    if not first:
        return match_loop_reads(lines, w, end, var, is_usize, xs)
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
    return end, xs, name, {w + 1, w + 1 + steps[0]}, None


def match_word_loop(lines: list[str], w: int, var: str, is_usize: bool):
    """Shape (w): `while k < word_count(X) { let w = word_at(X, k); ..; k += 1 }` over a NUL-terminated word list
    becomes `for w in words(X)`; `k` has no other use and the root of X is not mentioned in the rest of the body."""
    ind = indent_of(lines[w])
    cond = WORD_COUNT.match(lines[w])
    if not cond or cond.group(1) != var or not is_usize:
        return None
    xs = cond.group(2)
    end = w + 1
    while end < len(lines) and not (lines[end].startswith(" " * ind + "}") and indent_of(lines[end]) == ind):
        end += 1
    body = lines[w + 1 : end]
    if end >= len(lines) or not body:
        return None
    elem = re.compile(rf"(?<![\w.])((?:cheaders\.)?)(?:word_at|each_word)\({re.escape(xs)}, {var}\)")
    first = re.match(rf"^\s*let (\w+) = {elem.pattern}$", body[0])
    steps = [k for k, ln in enumerate(body) if (m := STEP.match(ln)) and m.group(1) == var]
    if len(steps) != 1 or steps[0] not in (0, 1, len(body) - 1):
        return None
    rest = [ln for k, ln in enumerate(body) if k != steps[0] and not (first and k == 0)]
    root = re.match(r"\w+", xs).group(0)
    name = first.group(1) if first else "word"
    fresh = "" if first else rf"|\b{name}\b"  # a bare `word` must not collide with a name already in the body
    if any(re.search(rf"\b{root}\b{fresh}", elem.sub("", ln)) for ln in rest):
        return None
    if any(re.search(rf"\b{var}\b", elem.sub("", ln)) for ln in rest) or not (first or any(elem.search(ln) for ln in rest)):
        return None
    prefix = elem.search("\n".join(body)).group(1)  # `cheaders.` when the file writes it
    if first:
        return end, f"{prefix}words({xs})", name, {w + 1, w + 1 + steps[0]}, None
    return end, f"{prefix}words({xs})", name, {w + 1 + steps[0]}, (elem, name)


def element_name(xs: str) -> str:
    last = xs.split(".")[-1]
    return last[:-1] if last.endswith("s") and len(last) > 2 else "item"


def read_only_use(line: str, at: int) -> bool:
    """Is the `XS[i]` ending at `at` in `line` only read (not borrowed, assigned through or mutated by a call)?"""
    rest = line[at:]
    if rest.startswith("[") or AFTER_WRITE.match(rest):
        return False
    call = AFTER_CALL.match(rest)
    return not call or call.group(1) in READ_ONLY_CALLS


def match_loop_reads(lines: list[str], w: int, end: int, var: str, is_usize: bool, xs: str):
    """Shape (a): a body of read-only `XS[i]` uses and one step, as `match_loop` returns."""
    body = lines[w + 1 : end]
    steps = [k for k, ln in enumerate(body) if (m := STEP.match(ln)) and m.group(1) == var]
    if len(steps) != 1 or steps[0] not in (0, len(body) - 1):
        return None
    last = steps[0] == len(body) - 1
    rest = [ln for k, ln in enumerate(body) if k != steps[0]]
    root = xs.split(".")[0]
    elem = re.compile(rf"(?<![\w.&]){re.escape(xs)}\[{var}\]")
    name = element_name(xs)
    if any(re.search(rf"\b{name}\b", ln) for ln in rest) or (last and any(re.search(r"\bcontinue\b", ln) for ln in rest)):
        return None
    uses = 0
    for ln in rest:
        for m in elem.finditer(ln):
            if not read_only_use(ln, m.end()):
                return None
            uses += 1
        stripped = elem.sub("", ln)
        if re.search(rf"\b{root}\b", stripped):
            return None
    if not uses:
        return None
    if any(re.search(rf"\b{var}\b", elem.sub("", ln)) for ln in rest):
        if not is_usize or not last or any(writes(var, ln) for ln in rest):
            return None
        binding = f"({var}, {name})"
    else:
        binding = name
    return end, xs, binding, {w + 1 + steps[0]}, (elem, name)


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
        for init, (end, *_rest) in loops:
            covered |= set(range(init, end + 1))
        stray = [q for q in range(k, stop) if q not in covered and re.search(rf"\b{var}\b", lines[q])]
        if not loops or loops[0][0] != k or stray:
            k += 1
            continue
        for init, (end, xs, name, drop, subst) in reversed(loops):
            suffix = ".enumerate()" if name.startswith("(") else ""
            if subst:  # shape (a): `XS[i]` becomes the element name
                for q in range(init + 2, end):
                    lines[q] = subst[0].sub(subst[1], lines[q])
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
