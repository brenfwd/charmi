"""drop-usize-range (D-3349 phase B): `for i in 0usize..N {` -> `for i in 0..N {` where `i` stays a `usize`.

Rule (conservative, recorded in D-3349):
  * the start is `<digits>usize`, the loop is a single-line-header `for NAME in START..END {`;
  * END not a bare integer literal (`n`, `buf.len`, `x.min(288)`): its type decides, so dropping the start suffix
    cannot change NAME's type (a mismatching END would have been an error before).  Always dropped.
  * END a bare literal (`15`, `15usize`): both bounds are untyped after the drop, so NAME is `usize` only if the body
    indexes with it (`xs[i]`, `xs[i + 1]`, per the D-3349 pre-scan).  Dropped only when the body has such an index
    and never rebinds NAME (`let NAME`, `for NAME in`, `|NAME`).  Otherwise the suffix stays.
  * each file is then compiled with `./x check FILE`; if it fails, the loops are retried one at a time and only the
    ones that check are kept.  A loop that fails alone is left as it was.
  * `charmc/src/fmt` is skipped.

  uv run python tools/codemods/drop_usize_range.py [paths...]     # default: std charmc/src; rewrites in place
  uv run python tools/codemods/drop_usize_range.py --dry [paths]  # list candidates only
Re-runnable: only `Nusize..` starts match."""
import pathlib
import re
import subprocess
import sys

HEADER = re.compile(r"\bfor\s+(\w+)\s+in\s+(\d+)usize\.\.([^{\n]*?)\s*\{")
BARE_LITERAL = re.compile(r"\d+(usize)?")
INDEX_CHARS = re.compile(r"[\s\w+\-*/%()]*")


def skip_literal(s: str, i: int) -> int:
    q = s[i]
    i += 1
    while i < len(s) and s[i] != q:
        i += 2 if s[i] == "\\" else 1
    return i + 1


def body_of(s: str, open_brace: int) -> str:
    """Text between the `{` at open_brace and its match."""
    depth, j = 0, open_brace
    while j < len(s):
        c = s[j]
        if c in "\"'":
            j = skip_literal(s, j)
            continue
        if s.startswith("//", j):
            j = s.find("\n", j)
            if j < 0:
                break
            continue
        if c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0:
                return s[open_brace + 1 : j]
        j += 1
    return s[open_brace + 1 :]


def indexes_with(body: str, name: str) -> bool:
    word = re.compile(rf"\b{name}\b")
    for m in re.finditer(r"\[([^\[\]]*)\]", body):
        inner = m.group(1)
        parts = [p for p in inner.split("..") if p.strip()]
        if word.search(inner) and parts and all(INDEX_CHARS.fullmatch(p) for p in parts):
            return True
    return False


def rebinds(body: str, name: str) -> bool:
    return re.search(rf"\blet\s+(mut\s+)?{name}\b|\bfor\s+{name}\s+in\b|\|[^|\n]*\b{name}\b[^|\n]*\|", body) is not None


def safe(m: re.Match, s: str) -> bool:
    name, end = m.group(1), m.group(3)
    if not BARE_LITERAL.fullmatch(end.strip()):
        return True
    body = body_of(s, m.end() - 1)
    return indexes_with(body, name) and not rebinds(body, name)


def rewrite(s: str, m: re.Match) -> str:
    """The header with the start suffix and a bare literal end's suffix dropped."""
    end = m.group(3).strip()
    if BARE_LITERAL.fullmatch(end):
        end = end.removesuffix("usize")
    return f"for {m.group(1)} in {m.group(2)}..{end} {{"


def apply(s: str, picks: list) -> str:
    out, last = [], 0
    for m in picks:
        out.append(s[last : m.start()])
        out.append(rewrite(s, m))
        last = m.end()
    out.append(s[last:])
    return "".join(out)


def checks(path: pathlib.Path) -> bool:
    r = subprocess.run(["./x", "check", str(path)], capture_output=True, text=True)
    return r.returncode == 0 and not any(w in r.stdout + r.stderr for w in ("error[", "error:", "FAIL"))


def convert(path: pathlib.Path, dry: bool) -> int:
    orig = path.read_text()
    cands = [m for m in HEADER.finditer(orig) if safe(m, orig)]
    if not cands or dry:
        if cands:
            print(f"{path}: {len(cands)} candidates")
        return len(cands)
    path.write_text(apply(orig, cands))
    if checks(path):
        return len(cands)
    # retry one loop at a time against the original text, keeping those that check
    kept: list = []
    for m in cands:
        path.write_text(apply(orig, kept + [m]))
        if checks(path):
            kept.append(m)
    path.write_text(apply(orig, kept) if kept else orig)
    print(f"{path}: kept {len(kept)} of {len(cands)}")
    return len(kept)


def main() -> None:
    args = [a for a in sys.argv[1:] if a != "--dry"]
    dry = "--dry" in sys.argv
    roots = [pathlib.Path(a) for a in args] or [pathlib.Path("std"), pathlib.Path("charmc/src")]
    total = 0
    for root in roots:
        for f in sorted([root] if root.is_file() else root.rglob("*.charmi")):
            if "charmc/src/fmt" in str(f):
                continue
            total += convert(f, dry)
    print(f"{'candidates' if dry else 'converted'}: {total}")


if __name__ == "__main__":
    main()
