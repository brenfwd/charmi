"""8zb item 4a.1 (split-checker, D-1376): drop a sema parameter from every function whose body never names it.

D-1376's step 0 did this once for `bc: &mut BodyChecker`; new code brought unused ones back, and the same holds for
`ck: &mut Checker` (a helper that only reads its other arguments).  For each function in charmc/src whose parameter
NAME of type TYPE (`&TYPE` or `&mut TYPE`) is never named in its body, the parameter is removed, and the argument at
that position from every call of the function (`name(...)` in its own module, `alias.name(...)` elsewhere,
`recv.name(...)` for a method whose first parameter is `self`).  Repeated to a fixpoint: a caller whose only use of
the parameter was passing it on loses it in the next round.

Calls are found by name and arity, so a function whose name is passed as a value, or whose arity another function of
the same name shares, is skipped: list it in sema_drop_unused_param.exclude (one `file:name` per line) when the
compiler rejects the result.  Re-runnable (a second run changes nothing).

    uv run python tools/codemods/sema_drop_unused_param.py bc BodyChecker
    uv run python tools/codemods/sema_drop_unused_param.py ck Checker

prints one line per round and the functions changed."""
import pathlib
import re
import sys

ROOT = pathlib.Path("charmc/src")
EXCLUDE = pathlib.Path(__file__).with_suffix(".exclude")
FN_DECL = re.compile(r"\bfn\s+([A-Za-z_][A-Za-z0-9_]*)\s*\(")
CHAR_LITERAL = re.compile(r"'(\\.[^']*|[^'\\\n])'")


def mask(src: str) -> str:
    """`src` with comments, string and character literals blanked (same length), so brackets and names in them do
    not count."""
    out = list(src)
    i, n = 0, len(src)

    def blank(a: int, b: int) -> None:
        for k in range(a, min(b, n)):
            if out[k] != "\n":
                out[k] = " "

    while i < n:
        if src.startswith("//", i):
            j = src.find("\n", i)
            j = n if j < 0 else j
            blank(i, j)
            i = j
        elif src[i] == '"':
            j = i + 1
            while j < n and src[j] not in '"\n':
                j += 2 if src[j] == "\\" else 1
            blank(i + 1, j)
            i = j + 1
        elif src[i] == "'" and (m := CHAR_LITERAL.match(src, i)):
            blank(i + 1, m.end() - 1)
            i = m.end()
        else:
            i += 1
    return "".join(out)


def closing(masked: str, i: int) -> int:
    """The index of the bracket closing the one at `i`, or -1."""
    pairs = {"(": ")", "{": "}", "[": "]"}
    stack = []
    for j in range(i, len(masked)):
        c = masked[j]
        if c in pairs:
            stack.append(pairs[c])
        elif stack and c == stack[-1]:
            stack.pop()
            if not stack:
                return j
    return -1


def split_top(masked: str, a: int, b: int) -> list[tuple[int, int]]:
    """The spans of the comma-separated items between `a` and `b` (exclusive), at bracket depth 0, trimmed."""
    items, depth, start = [], 0, a
    for j in range(a, b + 1):
        c = masked[j] if j < b else ","
        if c in "([{":
            depth += 1
        elif c in ")]}":
            depth -= 1
        elif c == "," and depth == 0:
            s, e = start, j
            while s < e and masked[s].isspace():
                s += 1
            while e > s and masked[e - 1].isspace():
                e -= 1
            if e > s:
                items.append((s, e))
            start = j + 1
    return items


def removal(src: str, items: list[tuple[int, int]], k: int) -> tuple[int, int]:
    """The span to delete to remove item `k` with its separator: to the next item's start, or from the previous
    item's end when it is the last; a parameter alone on its line takes its whole line."""
    s, e = items[k]
    line_start = src.rfind("\n", 0, s) + 1
    if src[line_start:s].strip() == "" and k + 1 < len(items) or (k + 1 == len(items) and src[e:].startswith(",\n")):
        line_end = src.find("\n", e) + 1
        if src[e:line_end].strip() in (",", ""):
            return line_start, line_end
    if k + 1 < len(items):
        return s, items[k + 1][0]
    if k > 0:
        return items[k - 1][1], e
    return s, e


class Fn:
    def __init__(self, path, name, params, index, is_method, body):
        self.path, self.name, self.params, self.index, self.is_method, self.body = (
            path, name, params, index, is_method, body)


def module_aliases(path: pathlib.Path, caller_src: str) -> set[str]:
    """The names the module at `path` goes by in a file: its own name, and `ps` for `import sema.pat_support as ps`."""
    stem = re.escape(path.stem)
    return {path.stem} | set(re.findall(rf"^import [\w.]*\b{stem} as (\w+)$", caller_src, re.M))


def unused(name: str, masked_body: str) -> bool:
    """`name` is never named in the body."""
    return not re.search(rf"\b{name}\b", masked_body)


def scan(files, name: str, type_: str, excluded: set[str], wanted=unused) -> list[Fn]:
    """The functions with a parameter NAME of type `&TYPE` or `&mut TYPE` for which `wanted(NAME, masked body)`."""
    pattern = re.compile(rf"^{name}\s*:\s*&\s*(mut\s+)?{type_}$")
    found = []
    for path, (src, masked) in files.items():
        for m in FN_DECL.finditer(masked):
            p0 = m.end() - 1
            p1 = closing(masked, p0)
            if p1 < 0:
                continue
            j = p1 + 1
            while j < len(masked) and masked[j] not in "{;=":
                j += 1
            if j >= len(masked) or masked[j] != "{":
                continue
            b1 = closing(masked, j)
            params = split_top(masked, p0 + 1, p1)
            texts = [re.sub(r"\s+", " ", src[a:b]) for a, b in params]
            hits = [k for k, t in enumerate(texts) if pattern.match(t)]
            if not hits or f"{path}:{m.group(1)}" in excluded:
                continue
            if not wanted(name, masked[j:b1 + 1]):
                continue
            is_method = bool(texts) and texts[0].startswith("self")
            found.append(Fn(path, m.group(1), (p0, p1), hits[0], is_method, (j, b1)))
    return found


def arities(files) -> dict[str, set[int]]:
    """Every function name's arities across charmc/src (a name shared by two arities is ambiguous at a call)."""
    out: dict[str, set[int]] = {}  # name -> arities
    for src, masked in files.values():
        for m in FN_DECL.finditer(masked):
            p1 = closing(masked, m.end() - 1)
            if p1 > 0:
                out.setdefault(m.group(1), set()).add(len(split_top(masked, m.end(), p1)))
    return out


def one_round(name: str, type_: str, excluded: set[str]) -> list[str]:
    files = read_sources()
    targets = scan(files, name, type_, excluded)
    shapes = arities(files)
    by_name: dict[str, list[Fn]] = {}
    for f in targets:
        by_name.setdefault(f.name, []).append(f)
    edits: dict[pathlib.Path, list[tuple[int, int]]] = {}
    changed = []
    for fname, fs in by_name.items():
        f = fs[0]
        src, masked = files[f.path]
        sites = call_sites(files, fs, shapes)
        if sites is None:
            continue
        for path, args, index in sites:
            edits.setdefault(path, []).append(removal(files[path][0], args, index))
        p_items = split_top(masked, f.params[0] + 1, f.params[1])
        edits.setdefault(f.path, []).append(removal(src, p_items, f.index))
        changed.append(f"{f.path}:{fname}")
    for path, spans in edits.items():
        src = files[path][0]
        for a, b in sorted(set(spans), reverse=True):
            src = src[:a] + src[b:]
        path.write_text(src)
    return changed


def read_sources() -> dict[pathlib.Path, tuple[str, str]]:
    """Every charmc/src file's text and its `mask`."""
    files = {}
    for p in sorted(ROOT.rglob("*.charmi")):
        s = p.read_text()
        files[p] = (s, mask(s))
    return files


def call_sites(files, fs: list[Fn], shapes) -> list[tuple[pathlib.Path, list[tuple[int, int]], int]] | None:
    """The calls of the function `fs[0]` as (file, argument spans, index of the parameter's argument), or None when
    they cannot all be found by name and arity: `fs` holds every target declaration of the name."""
    f = fs[0]
    fname = f.name
    masked = files[f.path][1]
    nparams = len(split_top(masked, f.params[0] + 1, f.params[1]))
    # one declaration of the name among the targets; a method's calls (`recv.name(...)`) name no module, so its
    # name must be unique across charmc/src
    if len(fs) > 1 or (f.is_method and len(shapes.get(fname, ())) > 1):
        return None
    call = re.compile(rf"(?<![A-Za-z0-9_]){re.escape(fname)}\s*\(")
    sites = []
    ok = True
    for path, (s2, m2) in files.items():
        for c in call.finditer(m2):
            start = c.start()
            if re.search(r"\bfn\s+$", m2[max(0, start - 8):start]):
                continue  # a declaration
            a0 = c.end() - 1
            a1 = closing(m2, a0)
            args = split_top(m2, a0 + 1, a1)
            dotted = m2[:start].rstrip().endswith(".")
            if dotted:
                recv = re.search(r"([A-Za-z_][A-Za-z0-9_]*)\s*$", m2[:start].rstrip()[:-1])
                recv_name = recv.group(1) if recv else ""
                if recv_name == "Self" or recv_name in module_aliases(f.path, s2):
                    index, want = f.index, nparams
                elif f.is_method:
                    index, want = f.index - 1, nparams - 1
                else:
                    continue  # another module's function of the same name
            else:
                if path != f.path and not re.search(rf"^import [\w.]*\b{re.escape(f.path.stem)}\.{re.escape(fname)}\b", s2, re.M):
                    continue
                index, want = f.index, nparams
            if len(args) != want:
                if not dotted and path == f.path:
                    ok = False  # used another way (a value, a partial call): leave the function alone
                continue
            sites.append((path, args, index))
    return sites if ok else None


def main(argv: list[str]) -> None:
    name, type_ = argv
    excluded = set(EXCLUDE.read_text().split()) if EXCLUDE.exists() else set()
    total = 0
    for round_ in range(1, 20):
        changed = one_round(name, type_, excluded)
        if not changed:
            break
        total += len(changed)
        print(f"round {round_}: {len(changed)} functions lose `{name}`")
        for c in changed:
            print("  ", c)
    print(f"total {total}")


if __name__ == "__main__":
    main(sys.argv[1:])
