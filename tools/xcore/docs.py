"""x doc: one section of a Markdown file (or the headings of one).  `[doc]` of config.toml: `dir` (where `x doc NAME`
looks: NAME -> DIR/NAME.md), `also` (more directories searched by file name), `skip` (files left out of the heading
search)."""

from __future__ import annotations

import argparse
import os
import re
import sys

import xcore
from xcore import clean_room, text as T
from xcore.cli import dispatch
from xcore.text import (
    FENCE, MAX_SECTION, Entry, find_file, git, k_pattern, md_entries, missing_file, next_fence, print_entries,
    print_range, read_lines, setting, shorten,
)

LIST_ITEM = re.compile(r"^(?:[-*]|\d+\.)\s")
MAX_OVERVIEW = 300


def list_items(lines: list[str], start: int, end: int) -> list[Entry]:
    """Top-level list items (`- `, `* `, `N. ` at column 0, outside fences) of lines `start..end`; an item runs
    over the indented lines after it."""
    out: list[Entry] = []
    current: Entry | None = None
    fence = ""
    for n in range(start, end + 1):
        line = lines[n - 1]
        if not line.strip():
            continue
        indented = line[0].isspace()
        is_fence = bool(FENCE.match(line))
        fence = next_fence(line, fence)
        if is_fence or fence:
            if indented and current:
                current.end = n
            elif not indented and is_fence:
                current = None  # a fence at column 0 ends the item
        elif not indented and LIST_ITEM.match(line):
            current = Entry(n, 0, line, "")
            out.append(current)
        elif indented and current:
            current.end = n
        elif not indented:
            current = None
    return out


def matcher(pattern: str | None):
    """A predicate for text matching the regex `pattern` (any text when None), case-insensitive."""
    if pattern is None:
        return lambda text: True
    regex = k_pattern(pattern)
    return lambda text: bool(regex.search(text))


def print_overview(lines: list[str], sections: list[Entry], start: int, end: int, args: argparse.Namespace) -> int:
    """`x doc --items`: the list items of lines `start..end` under their headings; `--lead N`: each heading
    (whole file: down to `--depth`) with its first N non-blank lines."""
    keep = matcher(args.k)
    heads = [s for s in sections if start <= s.start <= end and (args.items or args.query or args.k or s.depth <= args.depth)]
    rows: list[Entry] = []
    first = heads[0].start if heads else end + 1
    if args.items:
        rows += [i for i in list_items(lines, start, first - 1) if keep(i.text)]
    for k, s in enumerate(heads):
        body_end = heads[k + 1].start - 1 if k + 1 < len(heads) else end
        if args.items:
            items = [i for i in list_items(lines, s.start + 1, body_end) if keep(i.text)]
            for item in items:
                item.depth = s.depth + 1
            rows += ([s] if items else []) + items
        elif keep(s.name):
            body = [n for n in range(s.start + 1, body_end + 1) if lines[n - 1].strip()][: args.lead]
            rows += [s] + [Entry(n, s.depth + 1, lines[n - 1], "") for n in body]
    for e in rows[:MAX_OVERVIEW]:
        print(f"{e.start}-{e.end}\t{'  ' * e.depth}{shorten(e.text)}")
    if len(rows) > MAX_OVERVIEW:
        print(f"({len(rows) - MAX_OVERVIEW} more rows: pass a heading to narrow)")
    return 0 if rows else 1


MAX_HEADING_HITS = 40


def doc_globs(extra: bool = True) -> list[str]:
    """Pathspecs of the Markdown files of `[doc] dir` (and, with `extra`, of `[doc] also`)."""
    dirs = [T.doc_dir()] + (list(setting("doc", "also", [])) if extra else [])
    return [f":(glob){d}/**/*.md" for d in dirs]


def find_doc(name: str) -> str | None:
    """A Markdown file named as a path, a docs name, or (`24-macros`) by the basename of the one tracked file under
    the docs directories that has it; None when there is no such file."""
    found = find_file(name)
    if found:
        return found
    base = name.removesuffix(".md") + ".md"
    same = [f for f in git("ls-files", "--", *doc_globs(), cwd=T.ROOT).split("\n") if os.path.basename(f) == base]
    if len(same) > 1:
        sys.exit(f"x doc: `{name}` is ambiguous: {', '.join(same)}")
    return os.path.join(T.ROOT, same[0]) if same else None


def print_heading_search(query: str) -> int:
    """No file is named `query`: the headings of docs/**/*.md that contain it, each with its file and range."""
    wanted = query.lower()
    rows = []
    for rel in git("ls-files", "--", *doc_globs(False), cwd=T.ROOT).split("\n"):
        if rel in setting("doc", "skip", []):
            continue
        rows += [f"{rel}:{e.start}-{e.end}\t{shorten(e.text)}"
                 for e in md_entries(read_lines(os.path.join(T.ROOT, rel))) if wanted in e.name.lower()]
    if not rows:
        missing_file(query)
    print(f"no Markdown file named `{query}`; {len(rows)} headings under {T.doc_dir()}/ contain it:")
    print("\n".join(rows[:MAX_HEADING_HITS]))
    if len(rows) > MAX_HEADING_HITS:
        print(f"({len(rows) - MAX_HEADING_HITS} more: a longer query)")
    return 0


def find_doc_dir(name: str) -> str | None:
    """A directory of Markdown files that is one document split into chapters (docs/spec/: `index.md` and one file
    per chapter), named as a path or a docs name; None when there is none."""
    for cand in (name, os.path.join(T.ROOT, name), os.path.join(T.ROOT, T.doc_dir(), name)):
        if os.path.isfile(os.path.join(cand, "index.md")):
            clean_room.guard_file(cand, T.ROOT)
            return cand
    return None


def dir_files(directory: str) -> list[str]:
    """The Markdown files of a split document: the index first, then the chapters in name order."""
    names = sorted(f for f in os.listdir(directory) if f.endswith(".md") and f != "index.md")
    files = [os.path.join(directory, f) for f in ["index.md", *names]]
    return [f for f in files if os.path.relpath(f, T.ROOT) in clean_room.allowed([os.path.relpath(f, T.ROOT)], T.ROOT)]


def section_hits(sections: list[Entry], query: str) -> list[Entry]:
    """The headings containing `query` (lower case); the exact ones (or starting with it and a space) when there are any."""
    hits = [e for e in sections if query in e.name.lower()]
    exact = [e for e in hits if e.name.lower() == query or e.name.lower().startswith(query + " ")]
    return exact or hits


def cmd_doc_dir(args: argparse.Namespace, directory: str) -> int:
    """`x doc NAME` over a split document: no heading lists every file's headings; a heading is looked up in all
    the files (one match: its section; several: where each is)."""
    files = dir_files(directory)
    if not args.query:
        ok = [doc_in_file(path, args, quiet=bool(args.k)) == 0 for path in files]
        if args.k and not any(ok):
            print(f"no heading in {os.path.relpath(directory, T.ROOT)}/ matches /{args.k}/", file=sys.stderr)
        return 0 if any(ok) or not args.k else 1
    query = " ".join(args.query).lower()
    found = [(path, section_hits(md_entries(read_lines(path)), query)) for path in files]
    found = [(path, hits) for path, hits in found if hits]
    exact = [(path, hits) for path, hits in found if any(e.name.lower() == query for e in hits)]
    found = exact or found
    if not found:
        print(f"no heading in {os.path.relpath(directory, T.ROOT)}/ contains `{query}` ({xcore.PROG} doc {args.file} lists the headings)")
        return 1
    if len(found) == 1:
        return doc_in_file(found[0][0], args)
    print(f"{sum(len(h) for _, h in found)} headings match in {len(found)} files; pass a longer query or a file:")
    for path, hits in found:
        rel = os.path.relpath(path, T.ROOT)
        print("\n".join(f"{rel}:{e.start}-{e.end}\t{shorten(e.text)}" for e in hits[:10]))
    return 0


def cmd_doc(args: argparse.Namespace) -> int:
    path = find_doc(args.file)
    if path is None:
        directory = find_doc_dir(args.file)
        if directory:
            return cmd_doc_dir(args, directory)
        return print_heading_search(" ".join([args.file, *args.query]))
    return doc_in_file(path, args)


def doc_in_file(path: str, args: argparse.Namespace, quiet: bool = False) -> int:
    """The headings of one file, or its section matching the query; `quiet`: nothing when no heading matches."""
    lines = read_lines(path)
    sections = md_entries(lines)
    rel = os.path.relpath(path, T.ROOT)
    overview = args.items or args.lead is not None
    if not args.query:
        keep = matcher(args.k)
        shown = [e for e in sections if (keep(e.name) if args.k else e.depth <= args.depth)]
        if quiet and not shown:
            return 1
        print(f"== {rel} ({len(lines)} lines)")
        if overview:
            return print_overview(lines, sections, 1, len(lines), args)
        print_entries(shown)
        if not shown:
            print(f"no heading in {rel} matches /{args.k}/", file=sys.stderr)
        return 0 if shown else 1
    query = " ".join(args.query).lower()
    hits = section_hits(sections, query)
    if not hits:
        print(f"no heading in {rel} contains `{query}` ({xcore.PROG} doc {args.file} lists the headings)")
        return 1
    if len(hits) > 1:
        print(f"{len(hits)} headings match; pass a longer query:")
        print_entries(hits, limit=40)
        return 0
    e = hits[0]
    if overview:
        print(f"== {rel}:{e.start}-{e.end}")
        return print_overview(lines, sections, e.start, e.end, args)
    print_range(path, lines, e.start, e.end, args.lines)
    inner = [s for s in sections if e.start < s.start <= e.end]
    if e.end - e.start + 1 > args.lines and inner:
        print("subsections:")
        print_entries(inner, limit=60)
    return 0


def add_doc(sub) -> None:
    c = sub.add_parser("doc")
    c.add_argument("file", help="a path, or the name of a file in the docs directory (NAME -> DIR/NAME.md)")
    c.add_argument("query", nargs="*")
    c.add_argument("-k", metavar="REGEX", help="only the headings (with --items: list items) matching REGEX, at any depth")
    c.add_argument("-n", "--lines", type=int, default=MAX_SECTION)
    c.add_argument("--depth", type=int, default=2, help="heading levels listed without a query (default 3 levels)")
    c.add_argument("--items", action="store_true",
                   help="one line per top-level list item (start-end, first line) under its heading, for the section or file")
    c.add_argument("--lead", type=int, metavar="N", help="each heading with its first N non-blank lines")
    c.set_defaults(run=cmd_doc)


def validate(p: argparse.ArgumentParser, args: argparse.Namespace) -> None:
    if args.items and args.lead is not None:
        p.error("doc: --items and --lead are exclusive")
    if args.k == "":
        p.error("doc: -k needs a non-empty REGEX")
    if args.k and args.query:
        p.error("doc: -k filters the listing; give a heading or -k, not both")
    if args.lead is not None and args.lead < 0:
        p.error("doc: --lead needs N >= 0")


ADDERS = {"doc": add_doc}


def main(cmd: str, argv: list[str]) -> int:
    return dispatch(cmd, argv, ADDERS, validate)
