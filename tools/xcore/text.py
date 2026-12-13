"""Shared helpers of the navigation commands: the project root, files, declaration and heading outlines, git.
The outline of a file comes from the language table (xcore.lang).  Standard library only."""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
from collections.abc import Callable

import xcore
from xcore import clean_room, lang, project as projects

MD_HEADING = re.compile(r"^(?P<hashes>#{1,6}) +(?P<title>.+?)\s*$")
FENCE = re.compile(r"^\s*(`{3,}|~{3,})(.*)$")

MAX_OUTLINE = 250
MAX_BODY = 150
MAX_SECTION = 150
TEXT_WIDTH = 120
MAX_SUGGESTIONS = 5
PATH_EXTENSIONS = (".py", ".md", ".sh", ".ts", ".json", ".toml")  # besides the language table's


def _project_root() -> str:
    found = xcore.PROJECT.root if xcore.PROJECT else projects.find_root(os.getcwd())
    return found or os.getcwd()


ROOT = _project_root()  # the project root; a command that reads files at another revision swaps it for a while


def setting(table: str, key: str, default):
    """`[table] key` of the project's config.toml, else `default`."""
    config = xcore.PROJECT.config if xcore.PROJECT else {}
    return config.get(table, {}).get(key, default)


def k_pattern(pattern: str) -> re.Pattern[str]:
    """The case-insensitive regex of a `-k PATTERN`; one that does not compile (`\\{\\}`, `a(b`) is matched literally,
    with a note on stderr, instead of a traceback."""
    try:
        return re.compile(pattern, re.IGNORECASE)
    except re.error as error:
        print(f"x: -k `{pattern}` is not a valid regex ({error}); matching it literally", file=sys.stderr)
        return re.compile(re.escape(pattern), re.IGNORECASE)


class Entry:
    """One declaration or heading: lines `start..end` (1-based, inclusive), nesting `depth`, and its text."""

    def __init__(self, start: int, depth: int, text: str, name: str):
        self.start, self.end, self.depth, self.text, self.name = start, start, depth, text, name


def read_lines(path: str) -> list[str]:
    clean_room.guard_file(path, ROOT)
    with open(path, encoding="utf-8", errors="replace") as f:
        return f.read().split("\n")


def doc_dir() -> str:
    return setting("doc", "dir", "docs")


def find_file(path: str) -> str | None:
    """A path as given, or relative to the repository, or a docs shorthand (`spec` -> docs/spec.md); None if none exists."""
    for cand in (path, os.path.join(ROOT, path), os.path.join(ROOT, doc_dir(), path + ".md"),
                 os.path.join(ROOT, doc_dir(), path)):
        if os.path.isfile(cand):
            clean_room.guard_file(cand, ROOT)
            return cand
    return None


def resolve(path: str) -> str:
    found = find_file(path)
    return found if found else missing_file(path)


def closest_files(path: str) -> list[str]:
    """Up to MAX_SUGGESTIONS tracked files whose path, then whose basename, is closest to `path`."""
    import difflib

    tracked = clean_room.allowed(git("ls-files", cwd=ROOT).split("\n"), ROOT)
    by_name: dict[str, list[str]] = {}
    for f in tracked:
        by_name.setdefault(os.path.basename(f), []).append(f)
    close = difflib.get_close_matches(path, tracked, n=MAX_SUGGESTIONS, cutoff=0.5)
    for name in difflib.get_close_matches(os.path.basename(path), list(by_name), n=MAX_SUGGESTIONS, cutoff=0.6):
        close += [f for f in by_name[name] if f not in close]
    return close[:MAX_SUGGESTIONS]


def missing_file(path: str):
    """Exit with `no such file` and the tracked files closest to it."""
    close = closest_files(path)
    sys.exit(f"x: no such file: {path}" + (f" (did you mean: {', '.join(close)}?)" if close else ""))


def looks_like_path(word: str) -> bool:
    """An existing file or directory, or something spelled like one (`a/b`, `x.py`): never a NAME."""
    return os.path.exists(word) or os.path.exists(os.path.join(ROOT, word)) \
        or "/" in word or os.path.splitext(word)[1] in PATH_EXTENSIONS + lang.entry_extensions()


def split_names(words: list[str]) -> tuple[list[str], list[str]]:
    """`NAME... [PATH...]`: the leading words that are not paths are names, the rest are paths."""
    cut = next((i for i, w in enumerate(words) if looks_like_path(w)), len(words))
    return (words[:cut] or words[:1]), words[max(cut, 1):]


def per_name(run: Callable) -> Callable:
    """Make `run(args, ...)` of a NAME-and-PATHS command take several names: one block per name, in order."""

    def wrapper(args: argparse.Namespace, *rest) -> int:
        names, paths = split_names([args.name, *args.paths])
        code = 0
        for i, name in enumerate(names):
            if len(names) > 1:
                print(f"{'' if i == 0 else chr(10)}== {name}")
            code = max(code, run(argparse.Namespace(**{**vars(args), "name": name, "paths": paths}), *rest))
        return code

    return wrapper


def shorten(text: str) -> str:
    text = text.strip()
    return text if len(text) <= TEXT_WIDTH else text[: TEXT_WIDTH - 3] + "..."


def code_entries(lines: list[str], decl: re.Pattern, consts: re.Pattern | None) -> list[Entry]:
    """Declarations of a brace or indentation language; a block ends before the next line at its indentation
    that is not its own closing brace."""
    out: list[Entry] = []
    for i, line in enumerate(lines):
        m = decl.match(line) or (consts.match(line) if consts else None)
        if not m:
            continue
        indent = len(m.group("indent"))
        name = next((g for g in (m.groupdict().get("name"), m.groupdict().get("tname")) if g), "")
        e = Entry(i + 1, indent // 4, line, name.strip('"'))
        e.end = block_end(lines, i, indent)
        out.append(e)
    return out


def opens_block(line: str) -> bool:
    """A line at a declaration's own indentation that continues its signature rather than closing it: `) void {` or a
    lone `{`."""
    text = line.strip()
    return text.startswith("{") or (text[0] in ")]" and text.endswith("{"))


def block_end(lines: list[str], start: int, indent: int) -> int:
    end = start
    for j in range(start + 1, len(lines)):
        line = lines[j]
        if not line.strip():
            continue
        this = len(line) - len(line.lstrip(" "))
        if this > indent:
            end = j
        elif this == indent and opens_block(line):
            end = j  # a signature continued over lines: `) void {`, `{`
        elif this == indent and line.lstrip()[0] in "})]":
            return j + 1
        else:
            break
    return end + 1


def next_fence(line: str, marker: str) -> str:
    """The open code fence after `line`: "" outside one, else its marker run.  A fence closes only with the same
    character, at least as many, and nothing else on the line (CommonMark)."""
    m = FENCE.match(line)
    if not m:
        return marker
    run, rest = m.group(1), m.group(2)
    if not marker:
        return "" if run[0] == "`" and "`" in rest else run
    return "" if run[0] == marker[0] and len(run) >= len(marker) and not rest.strip() else marker


def md_entries(lines: list[str]) -> list[Entry]:
    out: list[Entry] = []
    fence = ""
    for i, line in enumerate(lines):
        was_open = bool(fence)
        fence = next_fence(line, fence)
        m = None if fence or was_open else MD_HEADING.match(line)
        if m:
            out.append(Entry(i + 1, len(m.group("hashes")) - 1, line, m.group("title")))
    open_entries: list[Entry] = []  # headings whose section is still open, shallowest first
    for e in out:
        while open_entries and open_entries[-1].depth >= e.depth:
            open_entries.pop().end = e.start - 1
        open_entries.append(e)
    for e in open_entries:
        e.end = len(lines)
    return out


def entries_of(path: str, lines: list[str], consts: bool = False) -> list[Entry]:
    """The declarations (or headings) of a file, by the language of its suffix."""
    language = lang.for_path(path)
    if language is None:
        return []
    if language.markdown:
        return md_entries(lines)
    return code_entries(lines, language.decl, language.consts if consts else None)


def print_entries(entries: list[Entry], limit: int = MAX_OUTLINE) -> None:
    shown = entries
    note = ""
    if len(entries) > limit:
        top = min(e.depth for e in entries)
        shown = [e for e in entries if e.depth == top]
        note = f"({len(entries)} entries; nested ones hidden: narrow with -k PATTERN)"
        if len(shown) > 2 * limit:
            note = f"({len(entries)} entries; first {2 * limit} top-level shown: narrow with -k PATTERN)"
            shown = shown[: 2 * limit]
    for e in shown:
        print(f"{e.start}-{e.end}\t{'  ' * e.depth}{shorten(e.text)}")
    if note:
        print(note)


def print_range(path: str, lines: list[str], start: int, end: int, limit: int, clip_lines: bool = False,
                more_hint: str = "", label: str = "") -> None:
    rel = label or os.path.relpath(path, ROOT)
    last = min(end, start + limit - 1)
    print(f"== {rel}:{start}-{end}")
    for n in range(start, last + 1):
        print(f"{n}\t{shorten(lines[n - 1]) if clip_lines else lines[n - 1]}")
    if last < end:
        print(f"({end - last} more lines: read {rel}:{last + 1}-{end}{more_hint})")


def revision_file(rev: str, repo_path: str, tmp: str) -> str:
    """`repo_path` as of `rev` written under the folder `tmp` (same relative name, so declarations are found the same
    way) and its path there.  A file or revision git does not know is an exit with a message."""
    clean_room.guard_file(repo_path, ROOT)
    shown = subprocess.run(["git", "show", f"{rev}:{repo_path}"], cwd=ROOT, capture_output=True, text=True, check=False)
    if shown.returncode:
        sys.exit(f"x: no `{repo_path}` at `{rev}` ({shown.stderr.strip().splitlines()[-1] if shown.stderr.strip() else 'git show failed'})")
    copy = os.path.join(tmp, repo_path)
    os.makedirs(os.path.dirname(copy), exist_ok=True)
    with open(copy, "w", encoding="utf-8") as f:
        f.write(shown.stdout)
    return copy


SEARCHING_GIT = ("grep", "diff", "ls-files")  # the git commands that list file contents or names


def guard_specs(specs: list[str], root: str | None = None) -> list[str]:
    """The pathspecs of a git search, with a clean room's forbidden paths excluded (xcore.clean_room)."""
    return clean_room.guard_pathspecs(specs, root or ROOT)


def git(*argv: str, cwd: str | None = None) -> str:
    args = list(argv)
    if "--" in args and any(a in SEARCHING_GIT for a in args[:args.index("--")]):
        cut = args.index("--") + 1
        args[cut:] = guard_specs(args[cut:])
    return subprocess.run(["git", *args], cwd=cwd or os.getcwd(), capture_output=True, text=True,
                          check=False).stdout.strip("\n")


def unique_path(folder: str, stem: str, suffix: str) -> str:
    """`folder/stem.suffix`, or `stem-2`, `stem-3`, ... when that name is taken: two calls in the same second (an
    agent and its reviewer in one worktree) must not write each other's probe or log."""
    for n in range(1, 1000):
        path = os.path.join(folder, (stem if n == 1 else f"{stem}-{n}") + suffix)
        try:
            os.close(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644))
            return path
        except FileExistsError:
            continue
    raise SystemExit(f"x: no free name for {stem}{suffix} in {folder}")
