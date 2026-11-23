#!/usr/bin/env python3
"""Apply tools/codemods/layout_moves.tsv (OLD<TAB>NEW per line, w23 r-layout).

Each line is `charmc move OLD NEW` (rewrites imports, verifies, all or nothing).  A line `charmc move` refuses
falls back to `git mv` and is reported (its importers are then fixed by hand).  Re-runnable on a rebase: a line
whose OLD is gone is skipped.  Afterwards every spelled `charmc/src/OLD` path in tracked text files becomes NEW
(skipped: checklists, decisions, codemods, vendored trees).  The same TSV feeds the history rewrite's renames.

  ./x run -- python3 tools/codemods/apply_layout_moves.py [--charmc build/dev/charmc] [--texts] [TSV]
"""
import argparse
import os
import re
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SKIP_PREFIXES = ("docs/checklists/", "docs/decisions", "build/", "tools/codemods/", "third_party/", "bootstrap/")
TEXT_SUFFIXES = (".py", ".sh", ".md", ".toml", ".json", ".tsv", ".txt", ".yml", ".yaml", ".charmi", ".cpp", ".ts", ".js")


def read_pairs(tsv: str) -> list[tuple[str, str]]:
    rows = [l.rstrip("\n").split("\t") for l in open(tsv) if l.strip() and not l.startswith("#")]
    return [(old, new) for old, new in rows]


def dir_pairs(files: list[tuple[str, str]]) -> dict[str, str]:
    """A directory moved as a whole: every file below OLD_DIR maps below NEW_DIR with the same tail."""
    dirs: dict[str, set[str]] = {}
    for old, new in files:
        d = os.path.dirname(old)
        while d.count("/") >= 2:
            tail = old[len(d) + 1:]
            dirs.setdefault(d, set()).add(new[: -len(tail) - 1] if new.endswith("/" + tail) else "")
            d = os.path.dirname(d)
    # only a directory that is gone (every file moved out) is a directory move
    return {d: next(iter(n)) for d, n in dirs.items() if len(n) == 1 and next(iter(n)) not in ("", d) and not os.path.exists(d)}


def rewrite_texts(tsv: str) -> int:
    """Replace every spelled `charmc/src/OLD` in tracked text files with NEW; longest OLD first."""
    files = read_pairs(tsv)
    pairs = sorted({**dir_pairs(files), **dict(files)}.items(), key=lambda kv: -len(kv[0]))
    rules = [(re.compile(r"(?<![\w/.-])" + re.escape(o) + r"(?![\w-]|\.\w)"), n) for o, n in pairs]
    tracked = subprocess.run(["git", "ls-files"], capture_output=True, text=True, check=True).stdout.split("\n")
    changed = 0
    for f in tracked:
        if not f.endswith(TEXT_SUFFIXES) or f.startswith(SKIP_PREFIXES) or not os.path.isfile(f):
            continue
        try:
            text = open(f, encoding="utf-8").read()
        except (UnicodeDecodeError, OSError):
            continue
        new = text
        for rx, repl in rules:
            new = rx.sub(repl, new)
        if new != text:
            open(f, "w", encoding="utf-8").write(new)
            changed += 1
    return changed


def module_of(path: str) -> str:
    return path[len("charmc/src/"):-len(".charmi")].replace("/", ".")


IMPORT = re.compile(r"^(\s*(?:pub\s+)?import\s+)([A-Za-z_0-9.]*[A-Za-z_0-9])(\.\*)?(?=\s|$)(\s+as\s+\w+)?", re.M)


EMBED_UP = re.compile(r'(@embed_(?:file|dir)\(")((?:\.\./)+)')


def embed_depth(text: str, path: str, deeper: dict[str, int]) -> str:
    """A file moved N directories deeper reaches its embedded data through N more `../`."""
    extra = deeper.get(path, 0)
    return EMBED_UP.sub(lambda m: m.group(1) + "../" * extra + m.group(2), text) if extra else text


def rewrite_imports(tsv: str, moved_now: set[str]) -> int:
    """`import OLD[.Item]` becomes `import NEW[.Item]` in charmc/: the longest moved prefix wins.  A plain import
    binds the last segment, so a move that changes it (backend -> backend.llvm) keeps the old name with `as`."""
    pairs = read_pairs(tsv)
    mods = {module_of(o): module_of(n) for o, n in pairs}
    new_paths = {n for _, n in pairs}
    new_modules = {module_of(n) for n in new_paths}
    known = set(mods) | {module_of(n) for _, n in pairs}  # `backend.modules` is not `backend`'s item; a NEW path is final
    for root, _, names in os.walk("charmc/src"):
        known |= {module_of(os.path.join(root, f)) for f in names if f.endswith(".charmi") and os.path.join(root, f) not in new_paths}
    dotted = {m: n for m, n in mods.items() if "." in m}  # `ct.eval.X` spells the full path: `sema.ct.eval.X`
    QUALIFIED = re.compile(r"(?<![\w.])(" + "|".join(re.escape(m) for m in sorted(dotted, key=len, reverse=True)) + r")(?=\.)")
    deeper = {n: n.count("/") - o.count("/") for o, n in pairs if n in moved_now and n.count("/") > o.count("/")}
    changed = 0
    for root, _, names in os.walk("charmc"):
        for name in names:
            if not name.endswith(".charmi"):
                continue
            path = os.path.join(root, name)
            text = open(path, encoding="utf-8").read()

            def fix(m: re.Match) -> str:
                segs = m.group(2).split(".")
                for i in range(len(segs), 0, -1):
                    old = ".".join(segs[:i])
                    if old in known:
                        if old not in mods or old in new_modules:
                            break
                        new = mods[old] + "".join("." + s for s in segs[i:])
                        alias = m.group(4) or ""
                        if i == len(segs) and not alias and not m.group(3) and mods[old].split(".")[-1] != old.split(".")[-1]:
                            alias = " as " + old.split(".")[-1]
                        return m.group(1) + new + (m.group(3) or "") + alias
                return m.group(0)

            new_text = IMPORT.sub(fix, text)
            new_text = QUALIFIED.sub(lambda m: dotted[m.group(0)], new_text)
            new_text = embed_depth(new_text, path, deeper)
            if new_text != text:
                open(path, "w", encoding="utf-8").write(new_text)
                changed += 1
    return changed


def git_move_files(tsv: str) -> None:
    moved_now = set()
    for old, new in read_pairs(tsv):
        if os.path.exists(old):
            os.makedirs(os.path.dirname(new), exist_ok=True)
            subprocess.run(["git", "mv", old, new], check=True)
            moved_now.add(new)
    print(f"imports rewritten in {rewrite_imports(tsv, moved_now)} files")
    subprocess.run(["find", "charmc/src", "-type", "d", "-empty", "-delete"], check=True)


def move_files(tsv: str, charmc: str) -> None:
    moved = fallback = skipped = 0
    for old, new in read_pairs(tsv):
        if not os.path.exists(old):
            skipped += 1
            continue
        os.makedirs(os.path.dirname(new), exist_ok=True)
        r = subprocess.run([charmc, "move", old, new], capture_output=True, text=True)
        if r.returncode == 0:
            moved += 1
            continue
        print(f"charmc move refused {old}: {(r.stderr or r.stdout).strip()[:300]}", file=sys.stderr)
        subprocess.run(["git", "mv", old, new], check=True)
        fallback += 1
    print(f"charmc move {moved}, git mv fallback {fallback}, already moved {skipped}")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("tsv", nargs="?", default=os.path.join(ROOT, "tools/codemods/layout_moves.tsv"))
    ap.add_argument("--charmc", default=os.path.join(ROOT, "build/dev/charmc"))
    ap.add_argument("--git-mv", action="store_true", help="git mv every line and rewrite import lines (no analysis; check afterwards)")
    ap.add_argument("--texts", action="store_true", help="only rewrite spelled paths in text files")
    args = ap.parse_args()
    os.chdir(ROOT)
    if args.git_mv:
        git_move_files(args.tsv)
    elif not args.texts:
        move_files(args.tsv, args.charmc)
    print(f"rewrote paths in {rewrite_texts(args.tsv)} files")
    return 0


sys.exit(main())
