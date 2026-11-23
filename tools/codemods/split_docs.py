"""Lane r-docs-split: split docs/spec.md, docs/internals.md and docs/std.md into one file per `## ` chapter.

    docs/spec.md  ->  docs/spec/index.md  (title, intro, a generated table of contents)
                      docs/spec/01-overview.md, 02-lexical-structure-and-grammar.md, ...

The split is mechanical: the index (without its table of contents) followed by the chapter files, in order, is the
old file byte for byte (`join_back`).  Fences are respected (a `## ` inside a code block is not a heading).  Every
reference to the old files in the tracked text files is rewritten:

    docs/internals.md "Lexer"        ->  docs/internals/04-lexer.md "Lexer"   (the chapter holding that heading)
    docs/std.md#compression-phase-6e ->  docs/std/13-compression-phase-6e.md#compression-phase-6e
    [x](../std.md)                   ->  [x](../std/index.md)                (no heading named: the index)

Re-runnable: it regenerates the directories from whatever docs/NAME.md exists (a rebase that brought master's edits
of the old file back), removes the old file, and rewrites references again (also `docs/NAME/index.md "Heading"` ones
that named no chapter before); with no old file it only rewrites references.
Files in SKIP are edited by hand (code that reads the docs, fixtures that name them).
Usage: uv run python tools/codemods/split_docs.py [--root DIR]   Prints one line per written or rewritten file."""
import argparse
import os
import re
import shutil
import subprocess

DOCS = ("spec", "internals", "std")
TOC_OPEN, TOC_CLOSE = "<!-- split-docs:toc -->", "<!-- /split-docs:toc -->"
TOC_TITLE = "## Chapters"
FENCE = re.compile(r"^\s*(```+|~~~+)")
HEADING = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")
MAX_SLUG_WORDS = 6
SKIP = {
    "tools/affected.py", "tests/unit/test_affected.py", "tests/unit/test_gate_tooling.py",
    "tests/unit/test_std_thread_sync.py", "tests/unit/test_split_docs.py", "tools/codemods/split_docs.py",
    "editors/vscode/test/extract-spec-examples.ts", "editors/vscode/test/crosscheck.ts",
    "editors/vscode/test/unit/grammar-keywords.test.ts",
}
SKIP_PREFIXES = ("tests/unit/data/", "tests/unit/test_xcli_", "tests/unit/test_use_x_hook.py", "tests/unit/test_ratchet.py",
                 "editors/vscode/test/grammar/spec/", "tools/xcore/")
REF = re.compile(
    r"(?<![\w.-])(?P<prefix>docs/|\.\./|(?<=\())(?P<name>spec|internals|std)(?:\.md|/index\.md)"
    r"(?P<tail>#[\w-]+|[ \t]+\\?\"[^\"\n]+\\?\")?")


def slugify(text: str) -> str:
    """The GitHub anchor of a heading."""
    return re.sub(r"[^\w\- ]", "", text.lower()).replace(" ", "-")


def file_slug(heading: str) -> str:
    """`3. Type system` -> `type-system`; `Lexer (notes)` -> `lexer`; the part before a `(` or `:`, at most
    MAX_SLUG_WORDS words."""
    words = re.findall(r"[a-z0-9]+", re.sub(r"^\d+\.\s*", "", re.split(r"[(:]", heading)[0]).lower())
    return "-".join(words[:MAX_SLUG_WORDS]) or "chapter"


def headings(text: str) -> list[tuple[int, int, str]]:
    """`(line index, level, title)` of every heading outside fences."""
    out, fence = [], ""
    for i, line in enumerate(text.split("\n")):
        m = FENCE.match(line)
        if m:
            fence = "" if fence and m.group(1).startswith(fence[0]) else (fence or m.group(1))
        elif not fence and (h := HEADING.match(line)):
            out.append((i, len(h.group(1)), h.group(2)))
    return out


def split(text: str) -> tuple[str, list[tuple[str, str, str]]]:
    """`(preamble, [(file name, heading title, chapter text)])`; chapters start at their `## ` line."""
    lines = text.split("\n")
    starts = [i for i, level, _ in headings(text) if level == 2]
    chapters = []
    for k, start in enumerate(starts):
        end = starts[k + 1] if k + 1 < len(starts) else len(lines)
        title = HEADING.match(lines[start]).group(2)
        chapters.append((f"{k + 1:02d}-{file_slug(title)}.md", title, "\n".join(lines[start:end]) + ("\n" if end < len(lines) else "")))
    pre = "\n".join(lines[: starts[0]]) + "\n" if starts else text
    return pre, chapters


def toc_title(title: str) -> str:
    """The table-of-contents text of a chapter: its heading up to the parenthesis that names phases and decisions."""
    return title.split(" (")[0]


def index_text(preamble: str, chapters: list[tuple[str, str, str]]) -> str:
    rows = "\n".join(f"- [{toc_title(title)}]({name})" for name, title, _ in chapters)
    return f"{preamble}{TOC_OPEN}\n{TOC_TITLE}\n\n{rows}\n{TOC_CLOSE}\n"


def join_back(index: str, chapter_texts: list[str]) -> str:
    """The old file: the index without its table of contents, then the chapters."""
    head = index.split(TOC_OPEN)[0]
    return head + "".join(chapter_texts)


def heading_table(name: str, chapters: list[tuple[str, str, str]]) -> list[tuple[str, str, str]]:
    """`(normalized title, anchor, chapter file)` of every heading of the old file, in order."""
    rows = []
    for fname, _, body in chapters:
        rows += [(normalize(t), slugify(t), fname) for _, _, t in headings(body)]
    return rows


def normalize(title: str) -> str:
    return re.sub(r"\s+", " ", title.replace("`", "")).strip().lower()


def chapter_of(table: list[tuple[str, str, str]], quoted: str) -> str | None:
    """The chapter file of the heading a reference names: exact title, then a title starting with it, then containing it."""
    want = normalize(quoted)
    words = re.findall(r"\w+", want)
    for test in (lambda t: t == want, lambda t: t.startswith(want), lambda t: want in t,
                 lambda t: set(words) <= set(re.findall(r"\w+", t))):
        for title, _, fname in table:
            if test(title):
                return fname
    return None


def chapter_of_anchor(table: list[tuple[str, str, str]], anchor: str) -> str | None:
    return next((fname for _, a, fname in table if a == anchor), None)


def rewrite_refs(text: str, tables: dict[str, list[tuple[str, str, str]]]) -> str:
    def sub(m: re.Match) -> str:
        name, tail = m.group("name"), m.group("tail") or ""
        table = tables[name]
        target = None
        if tail.startswith("#"):
            target = chapter_of_anchor(table, tail[1:])
        elif tail:
            target = chapter_of(table, tail.strip().strip('\\"'))
        return f"{m.group('prefix')}{name}/{target or 'index.md'}{tail}"

    return REF.sub(sub, text)


def tracked_text_files(root: str) -> list[str]:
    out = subprocess.run(["git", "ls-files"], cwd=root, capture_output=True, text=True, check=True).stdout
    return [f for f in out.split("\n") if f and f not in SKIP and not f.startswith(SKIP_PREFIXES)]


def write(root: str, rel: str, text: str) -> None:
    path = os.path.join(root, rel)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)


def load_chapters(directory: str) -> list[tuple[str, str, str]]:
    """The chapters of an already split document: `(file name, heading title, text)` of the numbered files."""
    out = []
    for fname in sorted(os.listdir(directory)):
        if fname != "index.md":
            with open(os.path.join(directory, fname), encoding="utf-8") as f:
                body = f.read()
            out.append((fname, HEADING.match(body.split("\n")[0]).group(2), body))
    return out


def split_all(root: str) -> dict[str, list[tuple[str, str, str]]]:
    tables = {}
    for name in DOCS:
        old = os.path.join(root, "docs", f"{name}.md")
        if not os.path.exists(old):  # already split: only the references are rewritten again
            directory = os.path.join(root, "docs", name)
            chapters = load_chapters(directory)
            with open(os.path.join(directory, "index.md"), encoding="utf-8") as f:
                write(root, f"docs/{name}/index.md", index_text(f.read().split(TOC_OPEN)[0], chapters))
            tables[name] = heading_table(name, chapters)
            continue
        with open(old, encoding="utf-8") as f:
            pre, chapters = split(f.read())
        shutil.rmtree(os.path.join(root, "docs", name), ignore_errors=True)
        write(root, f"docs/{name}/index.md", index_text(pre, chapters))
        for fname, _, body in chapters:
            write(root, f"docs/{name}/{fname}", body)
        tables[name] = heading_table(name, chapters)
        subprocess.run(["git", "rm", "-q", "-f", f"docs/{name}.md"], cwd=root, check=True)
        print(f"docs/{name}/: {len(chapters)} chapters")
    return tables


def rewrite_all(root: str, tables: dict[str, list[tuple[str, str, str]]]) -> None:
    for rel in tracked_text_files(root):
        path = os.path.join(root, rel)
        if not os.path.isfile(path):
            continue
        try:
            with open(path, encoding="utf-8") as f:
                old = f.read()
        except UnicodeDecodeError:
            continue
        new = rewrite_refs(old, tables)
        if new != old:
            with open(path, "w", encoding="utf-8") as f:
                f.write(new)
            print(rel)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default=os.getcwd())
    args = ap.parse_args()
    tables = split_all(args.root)
    subprocess.run(["git", "add", "-A", "docs"], cwd=args.root, check=True)
    rewrite_all(args.root, tables)


if __name__ == "__main__":
    main()
