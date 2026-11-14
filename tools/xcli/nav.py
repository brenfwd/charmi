"""./x map | outline | sym | uses | grep | changed: find code with small output."""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys

from xcli.common import (MAX_BODY, MAX_OUTLINE, ROOT, Entry, dispatch, entries_of, git, print_entries, print_range, read_lines, resolve, shorten)


def cmd_outline(args: argparse.Namespace) -> int:
    path = resolve(args.file)
    lines = read_lines(path)
    entries = entries_of(path, lines, consts=args.all)
    if args.k:
        pat = re.compile(args.k, re.IGNORECASE)
        entries = [e for e in entries if pat.search(e.text)]
    print(f"== {os.path.relpath(path, ROOT)} ({len(lines)} lines)")
    print_entries(entries)
    return 0


SOURCE_GLOBS = ("*.charmi", "*.py")
ALL_SOURCES = "every tracked *.charmi and *.py file"
DEFINITION_KEYWORDS = "fn|macro|const|def|class"


def definition_pattern(name: str) -> str:
    return rf"\b({DEFINITION_KEYWORDS}) +{re.escape(name)}\b"


def definition_hits(top: str, pattern: str, paths: list[str]) -> list[tuple[str, int, str]]:
    """`(path, line, text)` of the tracked source files (`*.charmi`, `*.py`) matching PATTERN: all of them by
    default, only those under PATHS (directories or files) when given."""
    specs = list(SOURCE_GLOBS)
    if paths:
        specs = []
        for p in paths:
            if os.path.isdir(os.path.join(top, p)):
                specs += [f":(glob){p}/**/{g}" for g in SOURCE_GLOBS]
            else:
                specs.append(p)
    res = subprocess.run(["git", "-C", top, "grep", "-nE", pattern, "--", *specs], capture_output=True, text=True,
                         check=False)
    hits = []
    for row in res.stdout.splitlines():
        path, line, text = row.split(":", 2)
        hits.append((path, int(line), text))
    return hits


def cmd_sym(args: argparse.Namespace) -> int:
    hits = [(path, line) for path, line, _ in definition_hits(ROOT, definition_pattern(args.name), args.paths)]
    if not hits:
        print(f"no definition of `{args.name}` under {' '.join(args.paths) or ALL_SOURCES} "
              f"(try: git grep -n '{args.name}')")
        return 1
    found: list[tuple[str, list[str], Entry]] = []
    for path, line in hits:
        full = os.path.join(ROOT, path)
        lines = read_lines(full)
        match = [e for e in entries_of(full, lines, consts=True) if e.start == line]
        found.append((full, lines, match[0] if match else Entry(line, 0, lines[line - 1], args.name)))
    show_body = args.body or len(found) == 1
    for full, lines, e in found[:30]:
        if show_body and len(found) <= 3:
            print_range(full, lines, e.start, e.end, MAX_BODY)
        else:
            print(f"{os.path.relpath(full, ROOT)}:{e.start}-{e.end}\t{shorten(e.text)}")
    if len(found) > 30:
        print(f"({len(found) - 30} more: pass paths to narrow)")
    return 0


def cmd_map(args: argparse.Namespace) -> int:
    """Each source file under a directory: its line count and the first line of its header comment."""
    base = os.path.join(ROOT, args.dir) if not os.path.isdir(args.dir) else args.dir
    if not os.path.isdir(base):
        sys.exit(f"ctx: no such directory: {args.dir}")
    rows = []
    for folder, dirs, files in os.walk(base):
        dirs[:] = sorted(d for d in dirs if not d.startswith((".", "__")))
        for name in sorted(files):
            if not name.endswith((".charmi", ".py", ".sh")):
                continue
            lines = read_lines(os.path.join(folder, name))
            head = next((line for line in lines[:12] if re.match(r'\s*(//|#(?!!)|""")\s*\S', line)), "")
            head = re.sub(r'^\s*(//[/!]?|#|""")\s*', "", head)
            rows.append((os.path.relpath(os.path.join(folder, name), ROOT), len(lines), head))
    if args.k:
        pat = re.compile(args.k, re.IGNORECASE)
        rows = [r for r in rows if pat.search(r[0]) or pat.search(r[2])]
    for path, count, head in rows[:MAX_OUTLINE]:
        print(f"{count:6}  {path}\t{shorten(head)[:90]}")
    if len(rows) > MAX_OUTLINE:
        print(f"({len(rows) - MAX_OUTLINE} more files: pass a subdirectory or -k PATTERN)")
    return 0


MAX_USES = 60
HIT_CONTEXT_FILES = (".charmi", ".py", ".md", ".markdown")  # hits show the declaration or heading they are in


def enclosing_entry(entries: list[Entry], line: int) -> Entry | None:
    """The innermost declaration that holds `line`."""
    holders = [e for e in entries if e.start <= line <= e.end and e.name]
    return max(holders, key=lambda e: e.start) if holders else None


def enclosing(entries: list[Entry], line: int) -> str:
    """The name of the innermost declaration that holds `line`."""
    holder = enclosing_entry(entries, line)
    return holder.name if holder else ""


DEFAULT_SEARCH_PATHS = ["charmc", "std", "tests", "tools", "examples"]


def git_grep_hits(flags: list[str], pattern: str, paths: list[str]) -> dict[str, list[tuple[int, str]]]:
    """`git grep -n FLAGS PATTERN -- PATHS` as {file: [(line, text)]}; a bad pattern ends the command."""
    res = subprocess.run(["git", "-C", ROOT, "grep", "-nI", *flags, "-e", pattern, "--", *paths],
                         capture_output=True, text=True, check=False)
    if res.returncode > 1:
        sys.exit(f"ctx: git grep failed: {res.stderr.strip() or 'rc=' + str(res.returncode)}")
    hits: dict[str, list[tuple[int, str]]] = {}
    for row in res.stdout.splitlines():
        parts = row.split(":", 2)
        if len(parts) == 3 and parts[1].isdigit():
            hits.setdefault(parts[0], []).append((int(parts[1]), parts[2]))
    return hits


def cmd_uses(args: argparse.Namespace) -> int:
    """Every use of NAME, each with the declaration it is in: what `grep -n` then `sed -n` would find."""
    paths = args.paths or list(SOURCE_GLOBS)
    return print_hits(git_grep_hits(["-w", "-F"], args.name, paths), f"use of `{args.name}`", args.paths or [ALL_SOURCES])


def cmd_grep(args: argparse.Namespace) -> int:
    """A regex search grouped by file, each hit with its declaration."""
    paths = args.paths or DEFAULT_SEARCH_PATHS + ["docs"]
    flags = ["-F" if args.fixed else "-E"] + (["-i"] if args.ignore_case else []) + (["-w"] if args.word else [])
    hits = git_grep_hits(flags, args.regex, paths)
    what = f"match of `{args.regex}`"
    if args.files_only or args.count:
        return print_file_counts(hits, what, paths, with_counts=args.count)
    return print_hits(hits, what, paths)


def print_no_hits(what: str, paths: list[str]) -> int:
    print(f"no {what} under {' '.join(paths)}")
    return 1


def print_file_counts(hits: dict[str, list[tuple[int, str]]], what: str, paths: list[str], with_counts: bool) -> int:
    """`grep -l` / `grep -c`: the files with hits, the biggest first; no hit text."""
    if not hits:
        return print_no_hits(what, paths)
    for path, rows in sorted(hits.items(), key=lambda kv: (-len(kv[1]), kv[0])):
        print(f"{path}\t{len(rows)}" if with_counts else path)
    return 0


def print_hits(hits: dict[str, list[tuple[int, str]]], what: str, paths: list[str]) -> int:
    """At most MAX_USES hits, the biggest files first, each with the declaration it is in; per-file counts for the rest."""
    total = sum(len(v) for v in hits.values())
    if not total:
        return print_no_hits(what, paths)
    print(f"{total} hits in {len(hits)} files")
    shown = 0
    files = sorted(hits.items(), key=lambda kv: -len(kv[1]))
    for n, (path, rows) in enumerate(files):
        if shown >= MAX_USES:
            rest = files[n:]
            print(f"({sum(len(r) for _, r in rest)} more in: "
                  + ", ".join(f"{p} ({len(r)})" for p, r in rest[:12]) + (" ..." if len(rest) > 12 else "")
                  + "; pass a path to see them)")
            break
        full = os.path.join(ROOT, path)
        entries = entries_of(full, read_lines(full), consts=True) if path.endswith(HIT_CONTEXT_FILES) else []
        print(f"{path} ({len(rows)})")
        for line, text in rows[: MAX_USES - shown]:
            where = enclosing(entries, line)  # Markdown: the nearest heading, `4.6 Defer`
            print(f"  {line}\t{'[' + where + '] ' if where else ''}{shorten(text)[:100]}")
        shown += len(rows)
    return 0


HUNK = re.compile(r"^@@ -\d+(?:,\d+)? \+(?P<start>\d+)(?:,(?P<count>\d+))? @@")
MAX_CHANGED_FILES = 80
MAX_TOUCHED = 12


def changed_lines(base: str) -> dict[str, list[int]]:
    """{file: new-side line numbers} that differ from `base` in the working tree (tracked files)."""
    out = git("-c", "core.quotepath=false", "diff", "-U0", "--no-color", "--no-ext-diff", "--no-renames", base, cwd=ROOT)
    lines_of: dict[str, list[int]] = {}
    current = ""
    for row in out.split("\n"):
        if row.startswith("+++ "):
            current = row[6:].rstrip("\t") if row.startswith("+++ b/") else ""
            continue
        m = HUNK.match(row)
        if m and current:
            start, count = int(m["start"]), int(m["count"] if m["count"] is not None else 1)
            lines_of.setdefault(current, []).extend(range(start, start + max(count, 1)))
    return lines_of


def touched_declarations(path: str, lines: list[int]) -> list[Entry]:
    """The innermost declarations holding the changed `lines` of `path`, in file order."""
    full = os.path.join(ROOT, path)
    if not os.path.isfile(full) or not path.endswith((".charmi", ".py", ".md")):
        return []
    entries = entries_of(full, read_lines(full), consts=True)
    holders = {id(e): e for e in (enclosing_entry(entries, n) for n in lines) if e}
    return sorted(holders.values(), key=lambda e: e.start)


def cmd_changed(args: argparse.Namespace) -> int:
    """For a reviewer: the files changed since BASE with +/- counts and the declarations touched."""
    base = args.base or git("merge-base", "origin/master", "HEAD", cwd=ROOT)
    if not base or not git("rev-parse", "--verify", "--quiet", base + "^{commit}", cwd=ROOT):
        print(f"no base commit `{args.base or 'merge-base origin/master HEAD'}`: pass one: ./x changed BASE")
        return 1
    stats = [r.split("\t") for r in
             git("-c", "core.quotepath=false", "diff", "--numstat", "--no-renames", base, cwd=ROOT).split("\n") if r]
    lines_of = changed_lines(base)
    print(f"{len(stats)} files changed since {base[:8]}")
    for added, removed, path in stats[:MAX_CHANGED_FILES]:
        print(f"{path}\t+{added} -{removed}" if added != "-" else f"{path}\t(binary)")
        decls = touched_declarations(path, lines_of.get(path, []))
        for e in decls[:MAX_TOUCHED]:
            print(f"  {e.start}-{e.end}\t{shorten(e.text)}")
        if len(decls) > MAX_TOUCHED:
            print(f"  ({len(decls) - MAX_TOUCHED} more declarations)")
    if len(stats) > MAX_CHANGED_FILES:
        print(f"({len(stats) - MAX_CHANGED_FILES} more files: git diff --stat {base[:8]})")
    return 0


def add_outline(sub) -> None:
    o = sub.add_parser("outline", help="declarations (or headings) of one file with their line ranges")
    o.add_argument("file")
    o.add_argument("-k", metavar="PATTERN", help="only entries matching this regex")
    o.add_argument("--all", action="store_true", help="also plain constants")
    o.set_defaults(run=cmd_outline)


def add_sym(sub) -> None:
    s = sub.add_parser("sym", help="where NAME is defined; prints the body when there is one definition")
    s.add_argument("name")
    s.add_argument("paths", nargs="*")
    s.add_argument("-b", "--body", action="store_true", help="print bodies for up to 3 definitions")
    s.set_defaults(run=cmd_sym)


def add_map(sub) -> None:
    m = sub.add_parser("map", help="files of a directory with line counts and header-comment summaries")
    m.add_argument("dir", nargs="?", default="charmc/src")
    m.add_argument("-k", metavar="PATTERN")
    m.set_defaults(run=cmd_map)


def add_uses(sub) -> None:
    u = sub.add_parser("uses", help="every use of NAME with the declaration it is in")
    u.add_argument("name")
    u.add_argument("paths", nargs="*")
    u.set_defaults(run=cmd_uses)


def add_grep(sub) -> None:
    g = sub.add_parser("grep", help="regex search grouped by file, each hit with its declaration, capped")
    g.add_argument("regex")
    g.add_argument("paths", nargs="*")
    g.add_argument("-i", "--ignore-case", action="store_true")
    g.add_argument("-F", "--fixed", action="store_true", help="REGEX is a fixed string")
    g.add_argument("-w", "--word", action="store_true", help="match whole words only")
    g.add_argument("-l", "--files-only", action="store_true", help="only the names of files with hits")
    g.add_argument("-c", "--count", action="store_true",
                   help="only file names with their hit counts (with -l too: the same as -c)")
    for flag in ("-n", "-r", "-R", "-E", "-H"):  # already what this command does; accepted so habits do not fail
        g.add_argument(flag, action="store_true", help=argparse.SUPPRESS)
    g.set_defaults(run=cmd_grep)


def add_changed(sub) -> None:
    ch = sub.add_parser("changed", help="files changed since BASE with +/- and the declarations touched")
    ch.add_argument("base", nargs="?", help="a commit (default: merge-base with origin/master)")
    ch.set_defaults(run=cmd_changed)


ADDERS = {"outline": add_outline, "sym": add_sym, "map": add_map, "uses": add_uses, "grep": add_grep,
          "changed": add_changed}


def main(cmd: str, argv: list[str]) -> int:
    return dispatch(cmd, argv, ADDERS)
