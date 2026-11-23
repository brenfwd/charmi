"""comptime-type-infer phase B (D-1833, D-3362): drop the leading type argument of a std call when the compiler infers
it: `mem.eql(u8, a, b)` -> `mem.eql(a, b)`, `testing.expect_eq(i32, x, y)` -> `testing.expect_eq(x, y)`.

Which functions: every top-level `pub fn f(comptime T: type, ...)` in std/ whose remaining parameters have no other
`comptime X: type` and mention `T` in a non-`fn` parameter type (a source D-1833 can read).  Which calls: `alias.f(TYPE, ..)`
where `alias` is an `import std.MOD [as alias]` of that file and the first argument is spelled like a type.

Safety rules (a call is kept as written when):
- a string literal or `&array` is passed for a by-value `T` (`expect_eq(T, \"ab\", s)`: `&[2]u8` vs `[]u8`, T0004);
- every argument that feeds `T` is a literal (a number, `-1`, `[..]`/`&[..]`, `.Variant`, `null`): inference cannot decide;
- the call has fewer arguments than the function has parameters;
- the file does not type-check afterwards.  With `--check` each converted file is run through `./x check`; the calls on
  the diagnostics' lines are reverted and the file re-checked (at most 6 rounds); a file whose baseline does not check, or
  that still fails, is restored whole.
Text inside comments and string literals is never touched.  Re-runnable: converted calls no longer match.

  uv run python tools/codemods/drop_inferable_T.py [--write] [--check] [--fns] PATH...   (dry run lists each call)
Files under charmc/src/fmt are skipped (other lanes edit them)."""
import pathlib
import re
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parents[2]
PRIMS = {"bool", "f32", "f64", "char", "usize", "isize", "void"} | {f"{p}{n}" for p in "iu" for n in (8, 16, 32, 64, 128)}
IMPORT = re.compile(r"^\s*import\s+std\.([\w.]+?)(?:\s+as\s+(\w+))?\s*$", re.M)
SKIP_DIRS = ("charmc/src/fmt/", "tests/reject/", "tests/run/comptime_infer_")  # the phase A tests mix both spellings on purpose
CHECK_ROUNDS = 6


def mask(src: str) -> str:
    """`src` with comment and string/char literal contents blanked (same length, newlines kept)."""
    out, i, n = list(src), 0, len(src)
    while i < n:
        c = src[i]
        if c == "/" and src.startswith("//", i):
            j = src.find("\n", i)
            j = n if j < 0 else j
            out[i:j] = " " * (j - i)
            i = j
        elif c in "\"'":
            j = i + 1
            while j < n and src[j] != c and src[j] != "\n":
                j += 2 if src[j] == "\\" else 1
            for k in range(i + 1, min(j, n)):
                out[k] = " "
            i = j + 1
        else:
            i += 1
    return "".join(out)


def split_args(code: str, open_i: int) -> tuple[list[tuple[int, int]], int] | None:
    """Spans of the arguments of the call whose `(` is at open_i, and the index of its `)`; None when unbalanced."""
    depth, spans, start, i = 0, [], open_i + 1, open_i
    while i < len(code):
        c = code[i]
        if c in "([{":
            depth += 1
        elif c in ")]}":
            depth -= 1
            if depth == 0:
                if code[start:i].strip():
                    spans.append((start, i))
                return spans, i
        elif c == "," and depth == 1:
            spans.append((start, i))
            start = i + 1
        i += 1
    return None


def std_functions(std_dir: pathlib.Path) -> dict[tuple[str, str], tuple[int, list[bool], list[bool]]]:
    """(module path, fn) -> (parameter count, per-parameter 'feeds T')  for the inferable-leading-T functions."""
    table = {}
    for path in sorted(std_dir.rglob("*.charmi")):
        mod = ".".join(path.relative_to(std_dir).with_suffix("").parts)
        if mod.endswith(".mod"):
            mod = mod[:-4]
        src = path.read_text()
        code = mask(src)
        for m in re.finditer(r"^pub fn (\w+)\(", code, re.M):
            parsed = split_args(code, m.end() - 1)
            if not parsed:
                continue
            params = [src[a:b].strip() for a, b in parsed[0]]
            first = re.fullmatch(r"comptime (\w+): type", params[0]) if params else None
            if not first or len(params) < 2:
                continue
            t = first.group(1)
            if any(re.fullmatch(r"comptime \w+: type", p) for p in params[1:]):
                continue
            feeds = [False] + [is_source(t, p.split(":", 1)[-1]) for p in params[1:]]
            by_value = [False] + [bool(re.fullmatch(rf"\w+:\s*{t}", p)) for p in params[1:]]
            if any(feeds):
                table[(mod, m.group(1))] = (len(params), feeds, by_value)
    return table


def is_source(t: str, ty: str) -> bool:
    """D-1833: a parameter type that names `t` as `t`, `&t`, `[]t`, `*t` or inside a constructor `C(..t..)`."""
    ty = re.sub(r"^(?:[&*]\s*(?:mut\s+)?|\[\]\s*(?:mut\s+)?)+", "", ty.strip())
    return ty == t or bool(re.fullmatch(rf"[\w.]+\([^()]*\b{t}\b[^()]*\)", ty))


def looks_like_type(text: str) -> bool:
    base = re.sub(r"^(?:[&*?]\s*(?:mut\s+)?|\[\s*\w*\s*\](?:mut\s+)?)+", "", text.strip())
    base = base.split("(", 1)[0].strip()
    if base in PRIMS:
        return True
    last = base.split(".")[-1]
    return bool(re.fullmatch(r"[A-Z]\w*", last)) and not re.fullmatch(r"[A-Z][A-Z0-9_]+", last)


def is_literal(text: str) -> bool:
    """An argument the checker cannot take a type from: a number, array literal, `.Variant`, `null`, `Some(..)`/`None`,
    or an expression on a constant of a primitive type (`u128.MAX - 1`: `cannot infer T from a literal`), or a
    SCREAMING_CASE constant, which may be an untyped literal (`clib.CLIB_TRI` from bindgen is `comptime_int`: T0004)."""
    t = text.strip()
    if re.fullmatch(rf"(?:{'|'.join(sorted(PRIMS))})\.\w+\b.*", t) or re.match(r"(Some|Ok|Err)\(|None\b", t):
        return True
    if re.fullmatch(r"(?:\w+\.)*[A-Z][A-Z0-9_]*", t):
        return True
    return bool(re.match(r"-?\d|&?\[|\.\w|null\b", t)) and not re.match(r"&?\[[^\]]*\]\w", t)


EXCLUDE_FILE = pathlib.Path(__file__).with_suffix(".exclude")


def load_exclusions() -> set[tuple[str, str]]:
    """(path, first line of the call) pairs that type-check only with `T` written (one `path<TAB>call` per line)."""
    if not EXCLUDE_FILE.exists():
        return set()
    rows = (ln.split("\t", 1) for ln in EXCLUDE_FILE.read_text().splitlines() if "\t" in ln)
    return {(p, c.strip()) for p, c in rows}


def find_edits(src: str, table, rel: str = "", excluded=frozenset()) -> list[dict]:
    aliases = {}
    for m in IMPORT.finditer(src):
        mod = m.group(1)
        aliases[m.group(2) or mod.split(".")[-1]] = mod
    if not aliases:
        return []
    code = mask(src)
    pat = re.compile(r"(?<![\w.])(" + "|".join(map(re.escape, aliases)) + r")\.(\w+)\(")
    edits = []
    for m in pat.finditer(code):
        entry = table.get((aliases[m.group(1)], m.group(2)))
        if not entry:
            continue
        nparams, feeds, by_value = entry
        parsed = split_args(code, m.end() - 1)
        if not parsed or len(parsed[0]) < nparams:
            continue
        spans, close = parsed
        first = src[spans[0][0] : spans[0][1]]
        if not looks_like_type(first) or (rel, src[m.start() : close + 1].splitlines()[0].strip()) in excluded:
            continue
        if all(is_literal(src[a:b]) for (a, b), f in zip(spans, feeds) if f):
            continue
        if any(src[a:b].strip().startswith(('"', '&')) for (a, b), v in zip(spans, by_value) if v):
            continue  # a string literal or `&array` for a by-value `T` is `&[N]u8`, the other argument's `[]u8` disagrees (T0004)
        a2 = spans[1][0]
        a2 += len(src[a2 : spans[1][1]]) - len(src[a2 : spans[1][1]].lstrip())
        edits.append({"cut": (spans[0][0] + len(first) - len(first.lstrip()), a2), "call": (m.start(), close),
                      "text": src[m.start() : close + 1]})
    return edits


def apply(src: str, edits: list[dict]) -> str:
    for e in sorted(edits, key=lambda e: -e["cut"][0]):
        src = src[: e["cut"][0]] + src[e["cut"][1] :]
    return src


def line_of(src: str, i: int) -> int:
    return src.count("\n", 0, i) + 1


def check_lines(path: pathlib.Path) -> set[int] | None:
    """Lines with diagnostics in `path` (./x check, empty set when clean); None when the checker gave no answer."""
    r = subprocess.run([str(ROOT / "x"), "check", str(path)], capture_output=True, text=True, cwd=ROOT)
    if r.returncode == 0:
        return set()
    if r.returncode != 1:
        return None
    return {int(m.group(1)) for m in re.finditer(re.escape(path.name) + r":(\d+):\d+", r.stdout + r.stderr)}


def convert_checked(path: pathlib.Path, src: str, edits: list[dict]) -> tuple[str, list[dict]]:
    """Write the converted file, revert the edits on failing lines, re-check; restore `src` when it never checks."""
    if check_lines(path) != set():
        print(f"SKIP baseline does not check: {path}")
        return src, []
    for _ in range(CHECK_ROUNDS):
        path.write_text(apply(src, edits))
        bad = check_lines(path)
        if bad == set():
            return apply(src, edits), edits
        if bad is None:
            break
        new_src = path.read_text()
        # error lines are in the converted text; map them back through the line shift of each earlier cut
        shift_lines = {line_of(src, e["call"][0]): (line_of(src, e["call"][1]), e) for e in edits}
        drop = []
        for ln in bad:
            for start, (end, e) in shift_lines.items():
                if start - 1 <= ln <= end + 1:
                    drop.append(e)
        if not drop:
            break
        edits = [e for e in edits if e not in drop]
        del new_src
    path.write_text(src)
    print(f"REVERTED whole file (does not check): {path}")
    return src, []


def main(argv: list[str]) -> int:
    write, check = "--write" in argv, "--check" in argv
    paths = [a for a in argv if not a.startswith("--")]
    table = std_functions(ROOT / "std")
    if "--fns" in argv:
        for (mod, fn), (n, *_) in sorted(table.items()):
            print(f"{mod}.{fn} ({n} params)")
        return 0
    files = []
    for p in paths:
        p = pathlib.Path(p)
        files += sorted(p.rglob("*.charmi")) if p.is_dir() else [p]
    excluded = load_exclusions()
    total = 0
    for f in files:
        rel = str(f.resolve().relative_to(ROOT))
        if rel.startswith(SKIP_DIRS):
            continue
        src = f.read_text()
        edits = find_edits(src, table, rel, excluded)
        if not edits:
            continue
        if write and check:
            _, edits = convert_checked(f, src, edits)
        elif write:
            f.write_text(apply(src, edits))
        total += len(edits)
        print(f"{rel}: {len(edits)} call(s)")
        if not write:
            for e in edits:
                print(f"  {line_of(src, e['call'][0])}: {e['text'].splitlines()[0]}")
    print(f"{total} call(s)")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
