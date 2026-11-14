"""CS3: `heap.page()` (an `mmap` and `munmap` per scratch list) -> the allocator the enclosing fn already has:
a parameter `alloc: Allocator` (-> `alloc`), `ck: &mut Checker` (-> `ck.alloc`), else `env: &Env` / `&mut Env`
(-> `env.allocator()`, std's malloc-backed process allocator).  Only charmc/src; `heap.Gpa.init(heap.page())` (the
Gpa's own backing) and the fns in `misc_page_alloc.exclude` (`path<TAB>fn`, where the borrow checker refuses the
borrow of `env` or the list outlives it) are left alone.  Re-runnable: uv run python
tools/codemods/misc_page_alloc.py FILE...; prints one line per changed file."""
import re
import sys

FN_START = re.compile(r"^\s*(?:pub(?:\(package\))?\s+)?(?:unsafe\s+)?fn\s+(\w+)")
PAGE = "heap.page()"
ALLOC_PARAM = re.compile(r"\balloc: (?:mem\.)?Allocator\b")
CK_PARAM = re.compile(r"\bck: &(?:mut )?Checker\b")
ENV_PARAM = re.compile(r"\benv: &(?:mut )?(?:env\.)?Env\b")
KEEP = re.compile(r"Gpa\.init\(heap\.page\(\)\)")
EXCLUDE_FILE = __file__.removesuffix(".py") + ".exclude"


def load_exclusions() -> set[tuple[str, str]]:
    try:
        with open(EXCLUDE_FILE) as f:
            return {tuple(line.rstrip("\n").split("\t", 1)) for line in f if line.strip()}
    except FileNotFoundError:
        return set()


def header(lines: list[str], start: int) -> str:
    out = []
    for line in lines[start:start + 20]:
        out.append(line)
        if line.rstrip().endswith("{"):
            break
    return " ".join(out)


def allocator_for(head: str) -> str | None:
    if ALLOC_PARAM.search(head):
        return "alloc"
    if CK_PARAM.search(head):
        return "ck.alloc"
    if ENV_PARAM.search(head):
        return "env.allocator()"
    return None


def rewrite(text: str, skip: set[str]) -> tuple[str, int]:
    lines = text.split("\n")
    n = 0
    repl: str | None = None
    for i, line in enumerate(lines):
        m = FN_START.match(line)
        if m:
            repl = None if m.group(1) in skip else allocator_for(header(lines, i))
        if repl and PAGE in line and not KEEP.search(line):
            lines[i] = line.replace(PAGE, repl)
            n += 1
    return "\n".join(lines), n


def main(paths: list[str]) -> None:
    excluded = load_exclusions()
    for path in paths:
        with open(path) as f:
            text = f.read()
        new, n = rewrite(text, {fn for p, fn in excluded if p == path})
        if n:
            with open(path, "w") as f:
                f.write(new)
            print(f"{path}: {n}")


if __name__ == "__main__":
    main(sys.argv[1:])
