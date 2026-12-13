"""x map | outline | at | sym | uses | find | grep | changed: find code with small output, on any language of the
language table (xcore.lang).  Defaults come from `.xcli/config.toml` `[nav]`: `search` (grep paths), `map` (the
directory `map` lists), `base` (the ref `changed` compares with)."""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys

import xcore
from xcore import clean_room, lang, text as T
from xcore.cli import dispatch
from xcore.text import (
    MAX_BODY, MAX_OUTLINE, Entry, entries_of, find_file, git, k_pattern, looks_like_path, missing_file, per_name,
    print_entries, print_range, read_lines, resolve, revision_file, setting, shorten,
)

LINE_RANGE = re.compile(r"(\d+)-(\d+)")


def cmd_outline(args: argparse.Namespace) -> int:
    if args.rev:
        import tempfile  # only --rev needs it; kept off the startup path of every other command

        with tempfile.TemporaryDirectory() as tmp:
            path, label = revision_copy(f"{args.file}@{args.rev}", tmp)
            return print_outline(path, label, args)
    return print_outline(resolve(args.file), "", args)


def print_outline(path: str, label: str, args: argparse.Namespace) -> int:
    lines = read_lines(path)
    entries = entries_of(path, lines, consts=args.all)
    if args.range:
        first, last = map(int, LINE_RANGE.fullmatch(args.range).groups())
        entries = [e for e in entries if first <= e.start <= last]
    if args.k:
        pat = k_pattern(args.k)
        entries = [e for e in entries if pat.search(e.text)]
    print(f"== {label or os.path.relpath(path, T.ROOT)} ({len(lines)} lines)")
    print_entries(entries)
    return 0


def source_globs() -> list[str]:
    return list(lang.source_globs())


def all_sources() -> str:
    return "every tracked " + " and ".join(lang.source_globs()) + " file"


def definition_pattern(name: str) -> str:
    # No `\b`: BSD regcomp (macOS) does not support `\b` in POSIX ERE; definition_hits passes `-w` instead.
    return rf"({lang.definition_keywords()}) +{re.escape(name)}"


def definition_hits(top: str, pattern: str, paths: list[str]) -> list[tuple[str, int, str]]:
    """`(path, line, text)` of the tracked source files (the languages' source files) matching PATTERN: all of them by
    default, only those under PATHS (directories or files) when given."""
    specs = source_globs()
    if paths:
        specs = []
        for p in paths:
            if os.path.isdir(os.path.join(top, p)):
                specs += [f":(glob){p}/**/{g}" for g in source_globs()]
            elif not os.path.exists(os.path.join(top, p)) and not re.search(r"[*?\[]", p):
                missing_file(p)
            else:
                specs.append(p)
    res = subprocess.run(["git", "-C", top, "grep", "-nEw", pattern, "--", *T.guard_specs(specs)], capture_output=True, text=True,
                         check=False)
    hits = []
    for row in res.stdout.splitlines():
        path, line, text = row.split(":", 2)
        hits.append((path, int(line), text))
    return hits


@per_name
def cmd_sym(args: argparse.Namespace) -> int:
    hits = [(path, line) for path, line, _ in definition_hits(T.ROOT, definition_pattern(args.name), args.paths)]
    if not hits:
        print(f"no definition of `{args.name}` under {' '.join(args.paths) or all_sources()} "
              f"(try: git grep -n '{args.name}')")
        return 1
    found: list[tuple[str, list[str], Entry]] = []
    for path, line in hits:
        full = os.path.join(T.ROOT, path)
        lines = read_lines(full)
        match = [e for e in entries_of(full, lines, consts=True) if e.start == line]
        found.append((full, lines, match[0] if match else Entry(line, 0, lines[line - 1], args.name)))
    show_body = args.body or len(found) == 1
    if args.sigs and not (show_body and len(found) <= 3):
        print("(--sigs needs the body of up to 3 definitions: pass a path to narrow, or -b)")
    for full, lines, e in found[:30]:
        if show_body and len(found) <= 3:
            print_range(full, lines, e.start, e.end, MAX_BODY)
            language = lang.for_path(full)
            if args.sigs and language and language.body_signatures:
                language.body_signatures(T.ROOT, full, lines, e)
        else:
            print(f"{os.path.relpath(full, T.ROOT)}:{e.start}-{e.end}\t{shorten(e.text)}")
    if len(found) > 30:
        print(f"({len(found) - 30} more: pass paths to narrow)")
    return 0


AT_WHOLE_LINES = 80
AT_AROUND = 25


def print_numbered(lines: list[str], first: int, last: int) -> None:
    for n in range(first, last + 1):
        print(f"{n}\t{lines[n - 1]}")


def print_at(path: str, line: int, label: str = "") -> None:
    """The declaration holding `line`: whole when it is short, else its signature line and the lines around `line`.
    `label` replaces the file name in the headers (FILE@REV)."""
    lines = read_lines(path)
    rel = label or os.path.relpath(path, T.ROOT)
    if not 1 <= line <= len(lines):
        sys.exit(f"x at: {rel} has {len(lines)} lines")
    holder = enclosing_entry(entries_of(path, lines, consts=True), line)
    start, end = (holder.start, holder.end) if holder else (line, line)
    if end - start + 1 <= AT_WHOLE_LINES:
        print(f"== {rel}:{start}-{end}")
        print_numbered(lines, start, end)
        return
    first, last = max(start, line - AT_AROUND), min(end, line + AT_AROUND)
    print(f"== {rel}:{start}-{end} (around line {line}: {first}-{last})")
    if first > start:
        print_numbered(lines, start, start)  # the signature line
        if first > start + 1:
            print("...")
        first = max(first, start + 1)
    print_numbered(lines, first, last)
    if last < end:
        print(f"... ({end - last} more lines: read {rel}:{last + 1}-{end})")


AT_RANGE_CAP = 200


def print_range_at(path: str, first: int, last: int, label: str = "") -> bool:
    """Lines FIRST..LAST (the first AT_RANGE_CAP, then the outline of the declarations in the rest and a pointer).
    An end past the last line is clamped to it (the header shows the real range).  False, after an error line naming
    the target, when the range is bad: FIRST past the end, or LAST before FIRST."""
    lines = read_lines(path)
    rel = label or os.path.relpath(path, T.ROOT)
    if first <= len(lines) <= last:
        last = len(lines)
    if first < 1 or last < first or last > len(lines):
        print(f"x at: bad range {rel}:{first}-{last} ({rel} has {len(lines)} lines)")
        return False
    shown = min(last, first + AT_RANGE_CAP - 1)
    print(f"== {rel}:{first}-{shown}")
    print_numbered(lines, first, shown)
    if shown < last:
        rest = [e for e in entries_of(path, lines, consts=True) if shown < e.start <= last]
        print(f"... ({last - shown} more lines in {shown + 1}-{last}; declarations there:)")
        print_entries(rest)
        print(f"read {rel}:{shown + 1}-{last}")
    return True


def revision_copy(spec: str, tmp: str) -> tuple[str, str]:
    """For `FILE@REV` the file as of REV written under `tmp` (same name, so declarations are found the same way) and
    its label; a plain FILE is resolved as always.  A file or revision git does not know is an exit with a message."""
    file, at, rev = spec.partition("@")
    if not at:
        return resolve(spec), ""
    found = find_file(file)
    repo_path = os.path.relpath(found, T.ROOT) if found else file
    return revision_file(rev, repo_path, tmp), f"{repo_path}@{rev}"


def with_rev(targets: list[str], rev: str | None) -> list[str]:
    """`--rev REF` is the same as writing FILE@REF on every FILE:LINE target that has no revision of its own."""
    return [t if not rev or "@" in t else t.replace(":", f"@{rev}:", 1) for t in targets]


def cmd_at(args: argparse.Namespace) -> int:
    """For each FILE:LINE the declaration that holds it, for each FILE:A-B those lines: what `sed -n 'A,Bp'` after
    a grep would print.  FILE@REV reads the file as of a commit (what `git show REV:FILE | sed -n` would).  A bad
    range is an error line; the other targets still print."""
    import tempfile  # only FILE@REV needs it; kept off the startup path of every other command

    failed = False
    with tempfile.TemporaryDirectory() as tmp:
        for spec in with_rev(args.targets, args.rev):
            where, _, tail = spec.rpartition(":")
            span = LINE_RANGE.fullmatch(tail)
            if not where or not (span or tail.isdigit()):
                sys.exit(f"x at: expected FILE[@REV]:LINE or FILE[@REV]:A-B (e.g. {setting('nav', 'example', 'src/main.py@HEAD~3:812')}), got {spec}")
            path, label = revision_copy(where, tmp)
            if span:
                failed |= not print_range_at(path, *map(int, span.groups()), label=label)
            else:
                print_at(path, int(tail), label)
    return 1 if failed else 0


def cmd_map(args: argparse.Namespace) -> int:
    """Each source file under a directory: its line count and the first line of its header comment."""
    given = args.dir or setting("nav", "map", ".")
    base = os.path.join(T.ROOT, given) if not os.path.isdir(given) else given
    if not os.path.isdir(base):
        sys.exit(f"x map: no such directory: {given}")
    if args.dir:
        clean_room.guard_file(base, T.ROOT)
    clean_room.note_skipped(len(clean_room.covered(base, T.ROOT)))
    if clean_room.is_skipped(base, T.ROOT):  # the default directory is itself forbidden
        return 0
    rows = []
    for folder, dirs, files in os.walk(base):
        dirs[:] = sorted(d for d in dirs if not d.startswith((".", "__")) and not clean_room.is_skipped(os.path.join(folder, d), T.ROOT))
        for name in sorted(files):
            if not name.endswith(lang.source_extensions() + (".sh",)):
                continue
            lines = read_lines(os.path.join(folder, name))
            head = next((line for line in lines[:12] if re.match(r'\s*(//|#(?!!)|""")\s*\S', line)), "")
            head = re.sub(r'^\s*(//[/!]?|#|""")\s*', "", head)
            rows.append((os.path.relpath(os.path.join(folder, name), T.ROOT), len(lines), head))
    if args.k:
        pat = k_pattern(args.k)
        rows = [r for r in rows if pat.search(r[0]) or pat.search(r[2])]
    for path, count, head in rows[:MAX_OUTLINE]:
        print(f"{count:6}  {path}\t{shorten(head)[:90]}")
    if len(rows) > MAX_OUTLINE:
        print(f"({len(rows) - MAX_OUTLINE} more files: pass a subdirectory or -k PATTERN)")
    return 0


MAX_USES = 60


def enclosing_entry(entries: list[Entry], line: int) -> Entry | None:
    """The innermost declaration that holds `line`."""
    holders = [e for e in entries if e.start <= line <= e.end and e.name]
    return max(holders, key=lambda e: e.start) if holders else None


def enclosing_label(entries: list[Entry], line: int) -> str:
    """`[name start-end] ` for the innermost declaration holding `line` (Markdown: the nearest heading), else ""."""
    holder = enclosing_entry(entries, line)
    return f"[{holder.name} {holder.start}-{holder.end}] " if holder else ""


def search_paths() -> list[str]:
    """Where `grep` looks without paths: `[nav] search` of the config."""
    return list(setting("nav", "search", ["."]))


MAX_CONTEXT = 20
INTERPRETATIONS = (("-E", "extended regex"),
                   ("-G", "basic regex: `(` and `{` are literal, `\\|` is alternation"),
                   ("-F", "fixed string"))
FIXED_ONLY = INTERPRETATIONS[-1:]


class PatternRejected(Exception):
    """`git grep` refused the pattern (or its arguments); the message is its complaint."""


def git_grep_hits(flags: list[str], pattern: str, paths: list[str], rev: str | None = None) -> dict[str, list[tuple[int, str]]]:
    """`git grep -n FLAGS PATTERN [REV] -- PATHS` as {file: [(line, text)]}; raises PatternRejected on an error."""
    res = subprocess.run(["git", "-C", T.ROOT, "grep", "-nI", *flags, "-e", pattern, *([rev] if rev else []), "--", *T.guard_specs(paths)],
                         capture_output=True, text=True, check=False)
    if res.returncode > 1:
        raise PatternRejected(res.stderr.strip() or f"rc={res.returncode}")
    hits: dict[str, list[tuple[int, str]]] = {}
    for row in res.stdout.splitlines():
        if rev:  # git prints REV:FILE:LINE:TEXT
            row = row.removeprefix(rev + ":")
        parts = row.split(":", 2)
        if len(parts) == 3 and parts[1].isdigit():
            hits.setdefault(parts[0], []).append((int(parts[1]), parts[2]))
    return hits


def grep_with_fallback(interpretations, flags: list[str], pattern: str, paths: list[str], rev: str | None = None):
    """The hits of the first interpretation of `pattern` that `git grep` accepts (a note says which one, when it is
    not the first); an error from the last one ends the command."""
    for n, (flag, meaning) in enumerate(interpretations):
        try:
            hits = git_grep_hits([flag, *flags], pattern, paths, rev)
        except PatternRejected as rejected:
            if n == len(interpretations) - 1:
                sys.exit(f"x grep: git grep failed: {rejected}")
            continue
        if n:
            print(f"(pattern read as {meaning})")
        return hits


@per_name
def cmd_uses(args: argparse.Namespace) -> int:
    """Every use of NAME, each with the declaration it is in: what `grep -n` then `sed -n` would find."""
    paths = args.paths or source_globs()
    hits = grep_with_fallback(FIXED_ONLY, ["-w"], args.name, paths)
    return print_hits(hits, f"use of `{args.name}`", args.paths or [all_sources()])


FIND_USES = 20


def describe_definitions(name: str, paths: list[str]) -> int:
    """The signature and doc of NAME's definitions: from the first language that can describe them (a compiler or
    language server), else where each is defined with its first line."""
    describe = next((lang_.describe for lang_ in lang.source_languages() if lang_.describe), None)
    if describe:
        return describe(name, paths)
    hits = definition_hits(T.ROOT, definition_pattern(name), paths)
    for path, line, text in hits[:FIND_USES]:
        print(f"{path}:{line}\t{shorten(text)}")
    if not hits:
        print(f"no definition of `{name}`")
    return 0 if hits else 1


@per_name
def cmd_find(args: argparse.Namespace) -> int:
    """Per name: where it is defined with its signature and doc (the declaration text without a compiler), then its
    uses grouped by declaration (at most FIND_USES): what `sig` and `uses` print, in one call."""
    print("-- definition")
    code = describe_definitions(args.name, args.paths)
    hits = grep_with_fallback(FIXED_ONLY, ["-w"], args.name, args.paths or source_globs())
    print("-- uses")
    print_hits(hits, f"use of `{args.name}`", args.paths or [all_sources()], limit=FIND_USES)
    return code


def filtered_pathspecs(paths: list[str], include: list[str], exclude: list[str]) -> list[str]:
    """`paths` as git pathspecs narrowed by `--include` globs (a file or directory in `paths` matches only below it,
    so the globs narrow the paths instead of adding to them) and cut by `--exclude` globs, each matched at any depth."""
    if include:
        paths = [spec for p in paths for spec in
                 ([p] if p.startswith(":(") or os.path.isfile(os.path.join(T.ROOT, p))  # pathspec magic or a named file:
                  # kept as given, whatever its name
                  else [f":(glob){p.rstrip('/') or '.'}/**/{g}" for g in include])]
    # `**/` matches at any depth; a glob pathspec does not match below a directory it names, so `/**` too
    return paths + [f":(exclude,glob)**/{g}{below}" for g in exclude for below in ("", "/**")]


def keep_matching(hits: dict[str, list[tuple[int, str]]], pattern: str) -> dict[str, list[tuple[int, str]]]:
    """The hits whose line text or enclosing declaration (its name or first line) matches the regex `pattern`."""
    try:
        wanted = re.compile(pattern)
    except re.error as e:
        sys.exit(f"x grep: bad -k pattern: {e}")
    kept: dict[str, list[tuple[int, str]]] = {}
    for path, rows in hits.items():
        full = os.path.join(T.ROOT, path)
        lines = read_lines(full)
        entries = entries_of(full, lines, consts=True) if path.endswith(lang.entry_extensions()) else []
        for line, text in rows:
            holder = enclosing_entry(entries, line)
            declaration = lines[holder.start - 1] if holder else ""
            if wanted.search(text) or wanted.search(declaration) or wanted.search(enclosing_label(entries, line)):
                kept.setdefault(path, []).append((line, text))
    return kept


AT_DEFAULT = 3
CLOSEST_NAMES = 5
IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_]{2,}")


def grep_patterns(args: argparse.Namespace) -> tuple[list[str], list[str]]:
    """(patterns, paths): the `-e` patterns, then the positional REGEX; with `-e` the positional words that look
    like paths (`./x grep -e a -e b dir`) are paths, the first other one is one more pattern."""
    words = [args.regex] if args.regex is not None else []
    words += args.paths
    if not args.patterns:
        if not words:
            sys.exit("x grep: expected REGEX (or -e REGEX)")
        return words[:1], words[1:]
    extra = [] if not words or looks_like_path(words[0]) else words[:1]
    return args.patterns + extra, words[len(extra):]


def closest_names(pattern: str, specs: list[str]) -> list[str]:
    """Up to CLOSEST_NAMES identifiers of the searched files nearest (difflib) to the longest word in `pattern`."""
    import difflib  # loaded only when a search found nothing

    words = IDENTIFIER.findall(pattern)
    if not words:
        return []
    res = subprocess.run(["git", "-C", T.ROOT, "grep", "-ohIE", IDENTIFIER.pattern, "--", *T.guard_specs(specs)],
                         capture_output=True, text=True, check=False)
    known = sorted(set(res.stdout.split()))
    return difflib.get_close_matches(max(words, key=len), known, n=CLOSEST_NAMES, cutoff=0.6)


def first_declarations(hits: dict[str, list[tuple[int, str]]], count: int) -> list[tuple[str, int]]:
    """`(file, line)` of the first COUNT distinct declarations holding a hit, in the order `print_hits` lists them."""
    found: list[tuple[str, int]] = []
    seen: set[tuple[str, int]] = set()
    for path, rows in sorted(hits.items(), key=lambda kv: -len(kv[1])):
        if not path.endswith(lang.entry_extensions()):
            continue
        full = os.path.join(T.ROOT, path)
        entries = entries_of(full, read_lines(full), consts=True)
        for line, _ in rows:
            holder = enclosing_entry(entries, line)
            if holder and (path, holder.start) not in seen:
                seen.add((path, holder.start))
                found.append((full, line))
                if len(found) == count:
                    return found
    return found


def grep_one(args: argparse.Namespace, pattern: str, paths: list[str], specs: list[str]) -> int:
    flags = (["-i"] if args.ignore_case else []) + (["-w"] if args.word else [])
    hits = grep_with_fallback(FIXED_ONLY if args.fixed else INTERPRETATIONS, flags, pattern, specs, args.rev)
    if args.rev and hits:
        import tempfile  # only --rev needs it; kept off the startup path of every other command

        with tempfile.TemporaryDirectory() as tmp:  # the hit files as of REV, where the declarations are read from
            for path in hits:
                revision_file(args.rev, path, tmp)
            saved, T.ROOT = T.ROOT, tmp
            try:
                return print_grep(args, pattern, hits, paths, specs)
            finally:
                T.ROOT = saved
    return print_grep(args, pattern, hits, paths, specs)


def print_grep(args: argparse.Namespace, pattern: str, hits: dict[str, list[tuple[int, str]]], paths: list[str],
               specs: list[str]) -> int:
    what = f"match of `{pattern}`"
    if args.keep:
        hits = keep_matching(hits, args.keep)
        what += f" in a line or declaration matching `{args.keep}`"
    if args.files_only or args.count:
        return print_file_counts(hits, what, paths, with_counts=args.count)
    before, after = (min(max(n, args.context), MAX_CONTEXT) for n in (args.before, args.after))
    code = print_hits(hits, what, paths, before, after, args.max or MAX_USES)
    if code:
        near = closest_names(pattern, specs)
        if near:
            print("closest names: " + ", ".join(near))
    elif args.at:
        for full, line in first_declarations(hits, args.at):
            print_at(full, line)
    return code


def cmd_grep(args: argparse.Namespace) -> int:
    """A regex search grouped by file, each hit with its declaration; several patterns (`-e`): one block each."""
    patterns, given = grep_patterns(args)
    paths = given or search_paths()
    specs = filtered_pathspecs(paths, args.include, args.exclude)
    codes = []
    for i, pattern in enumerate(patterns):
        if len(patterns) > 1:
            print(f"{'' if i == 0 else chr(10)}== {pattern}")
        codes.append(grep_one(args, pattern, paths, specs))
    return min(codes)  # fails only when every pattern missed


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


def print_hits(hits: dict[str, list[tuple[int, str]]], what: str, paths: list[str], before: int = 0,
               after: int = 0, limit: int = MAX_USES) -> int:
    """At most `limit` (default MAX_USES) hits, the biggest files first, each with the declaration it is in and `before` / `after`
    context lines around it; per-file counts for the rest."""
    total = sum(len(v) for v in hits.values())
    if not total:
        return print_no_hits(what, paths)
    print(f"{total} hits in {len(hits)} files")
    shown = 0
    files = sorted(hits.items(), key=lambda kv: -len(kv[1]))
    for n, (path, rows) in enumerate(files):
        if shown >= limit:
            rest = files[n:]
            print(f"({sum(len(r) for _, r in rest)} more in: "
                  + ", ".join(f"{p} ({len(r)})" for p, r in rest[:12]) + (" ..." if len(rest) > 12 else "")
                  + "; pass a path to see them)")
            break
        full = os.path.join(T.ROOT, path)
        lines = read_lines(full)
        entries = entries_of(full, lines, consts=True) if path.endswith(lang.entry_extensions()) else []
        print(f"{path} ({len(rows)})")
        last_printed = 0
        hit_lines = {line for line, _ in rows}
        for line, text in rows[: limit - shown]:
            around = range(max(1, line - before), min(len(lines), line + after) + 1)
            for n in around:
                if n <= last_printed or (n in hit_lines and n != line):  # shown already, or shown as its own hit
                    continue
                if last_printed and n > last_printed + 1 and (before or after):
                    print("  --")
                if n == line:
                    print(f"  {line}\t{enclosing_label(entries, line)}{shorten(text)[:100]}")
                else:
                    print(f"  {n}-\t{shorten(lines[n - 1])[:100]}")
                last_printed = n
        if len(rows) > limit - shown:
            print(f"  +{len(rows) - (limit - shown)} more in {path}")
        shown += len(rows)
    if before or after:
        print(f"(context lines are marked N-; the whole declaration: {xcore.PROG} at FILE:LINE)")
    return 0


HUNK = re.compile(r"^@@ -\d+(?:,\d+)? \+(?P<start>\d+)(?:,(?P<count>\d+))? @@")
MAX_CHANGED_FILES = 80
MAX_TOUCHED = 12


def changed_lines(base: str, paths: list[str] = ()) -> dict[str, list[int]]:
    """{file: new-side line numbers} that differ from `base` in the working tree (tracked files)."""
    out = git("-c", "core.quotepath=false", "diff", "-U0", "--no-color", "--no-ext-diff", "--no-renames", base, "--",
              *paths, cwd=T.ROOT)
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
    full = os.path.join(T.ROOT, path)
    if not os.path.isfile(full) or not path.endswith(lang.entry_extensions()):
        return []
    entries = entries_of(full, read_lines(full), consts=True)
    holders = {id(e): e for e in (enclosing_entry(entries, n) for n in lines) if e}
    return sorted(holders.values(), key=lambda e: e.start)


def base_ref() -> str:
    """The ref `changed` compares with: `[nav] base` of the config."""
    return setting("nav", "base", "origin/main")


def cmd_changed(args: argparse.Namespace) -> int:
    """For a reviewer: the files changed since BASE with +/- counts and the declarations touched."""
    given = args.args[0] if args.args else ""
    if given and not git("rev-parse", "--verify", "--quiet", given + "^{commit}", cwd=T.ROOT) and (
            os.path.exists(os.path.join(T.ROOT, given)) or os.path.exists(given)):
        given = ""  # `x changed PATH...`: the base is the default
    else:
        args.args = args.args[1:]
    paths = args.args
    base = given or git("merge-base", base_ref(), "HEAD", cwd=T.ROOT)
    if not base or not git("rev-parse", "--verify", "--quiet", base + "^{commit}", cwd=T.ROOT):
        print(f"no base commit `{given or f'merge-base {base_ref()} HEAD'}`: pass one: {xcore.PROG} changed BASE")
        return 1
    if args.diff:
        return print_diff_by_declaration(base, paths, args.k)
    stats = [r.split("\t") for r in
             git("-c", "core.quotepath=false", "diff", "--numstat", "--no-renames", base, "--", *paths, cwd=T.ROOT).split("\n")
             if r]
    lines_of = changed_lines(base, paths)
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


MAX_DIFF_LINES = 150
TOP_LEVEL = "(outside any declaration)"


def diff_hunks(base: str, paths: list[str]) -> dict[str, list[tuple[int, list[str]]]]:
    """{file: [(first changed new-side line, hunk body lines)]} of the working tree against `base` (no context lines; the `@@` header of each stays)."""
    out = git("-c", "core.quotepath=false", "diff", "-U0", "--no-color", "--no-ext-diff", "--no-renames",
              base, "--", *paths, cwd=T.ROOT)
    hunks: dict[str, list[tuple[int, list[str]]]] = {}
    current = ""
    body: list[str] | None = None
    for row in out.split("\n"):
        if row.startswith("diff --git"):
            body = None
        elif body is None and row.startswith("+++ "):
            current = row[6:].rstrip("\t") if row.startswith("+++ b/") else ""
        elif body is None and row.startswith("--- "):
            current = row[6:].rstrip("\t") if row.startswith("--- a/") else current
        elif m := HUNK.match(row):
            body = [row]
            hunks.setdefault(current, []).append((int(m["start"]), body))
        elif body is not None:
            body.append(row)
    result = {}
    for path, found in hunks.items():
        result[path] = [(first_changed_line(start, body), body) for start, body in found]
    return result


def first_changed_line(start: int, body: list[str]) -> int:
    """The new-side line of the first `+` or `-` row of a hunk body that starts at new-side line `start`."""
    line = start
    for row in body[1:]:  # the first row is the `@@` header
        if row[:1] in ("+", "-"):
            return line
        line += 1
    return start


def print_diff_by_declaration(base: str, paths: list[str], pattern: str | None) -> int:
    """The diff since `base` grouped under the declaration each hunk changes (a hunk is under the one holding its
    first changed line), capped at MAX_DIFF_LINES lines; -k keeps the declarations whose name or signature matches."""
    pat = k_pattern(pattern) if pattern else None
    groups: list[tuple[str, list[str]]] = []
    for path, found in diff_hunks(base, paths).items():
        full = os.path.join(T.ROOT, path)
        known = os.path.isfile(full) and path.endswith(lang.entry_extensions())
        entries = entries_of(full, read_lines(full), consts=True) if known else []
        by_label: dict[str, list[str]] = {}
        for line, body in found:
            holder = enclosing_entry(entries, line)
            label = f"{path}:{holder.start}-{holder.end}\t{shorten(holder.text)}" if holder else f"{path}\t{TOP_LEVEL}"
            if pat and not (holder and (pat.search(holder.text) or pat.search(holder.name))):
                continue
            by_label.setdefault(label, []).extend(body)
        groups.extend(by_label.items())
    if not groups:
        print(f"no changed declarations since {base[:8]}" + (f" matching `{pattern}`" if pattern else ""))
        return 0
    used = 0
    for number, (label, body) in enumerate(groups):
        if used >= MAX_DIFF_LINES - 1:
            print(f"({len(groups) - number} more declarations: narrow with -k PATTERN or paths)")
            return 0
        shown = body[:MAX_DIFF_LINES - used - 1]
        print(f"== {label}")
        print("\n".join(shown))
        used += 1 + len(shown)
        if len(shown) < len(body):
            print(f"({len(body) - len(shown)} more diff lines in this declaration: narrow with -k PATTERN or paths)")
    return 0


def line_range(text: str) -> str:
    if not LINE_RANGE.fullmatch(text):
        raise argparse.ArgumentTypeError(f"expected a line range A-B, got `{text}`")
    return text


def add_outline(sub) -> None:
    o = sub.add_parser("outline")
    o.add_argument("file")
    o.add_argument("range", nargs="?", metavar="A-B", type=line_range, help="only declarations starting in lines A-B")
    o.add_argument("-k", metavar="PATTERN", help="only entries matching this regex")
    o.add_argument("--all", action="store_true", help="also plain constants")
    o.add_argument("--rev", metavar="REF", help="the file as of a commit or branch (instead of git show REF:FILE)")
    o.set_defaults(run=cmd_outline)


def add_sym(sub) -> None:
    s = sub.add_parser("sym")
    s.add_argument("name", metavar="NAME...")
    s.add_argument("paths", nargs="*")
    s.add_argument("-b", "--body", action="store_true", help="print bodies for up to 3 definitions")
    s.add_argument("--sigs", action="store_true",
                   help="after each body: the signature of every function and type it references")
    s.set_defaults(run=cmd_sym)


def add_at(sub) -> None:
    a = sub.add_parser("at")
    a.add_argument("targets", nargs="+", metavar="FILE:LINE|FILE:A-B")
    a.add_argument("--rev", metavar="REF", help="read the files as of REF (the same as FILE@REF)")
    a.set_defaults(run=cmd_at)


def add_map(sub) -> None:
    m = sub.add_parser("map")
    m.add_argument("dir", nargs="?")
    m.add_argument("-k", metavar="PATTERN")
    m.set_defaults(run=cmd_map)


def add_uses(sub) -> None:
    u = sub.add_parser("uses")
    u.add_argument("name")
    u.add_argument("paths", nargs="*")
    u.set_defaults(run=cmd_uses)


def add_grep(sub) -> None:
    g = sub.add_parser("grep")
    g.add_argument("regex", nargs="?")
    g.add_argument("paths", nargs="*")
    g.add_argument("-e", dest="patterns", action="append", default=[], metavar="REGEX",
                   help="a pattern; repeatable: one result block per pattern")
    g.add_argument("--at", dest="at", nargs="?", type=int, const=AT_DEFAULT, default=0, metavar="N",
                   help=f"after the hits, print the declaration of the first N (default {AT_DEFAULT}) distinct ones hit")
    g.add_argument("-i", "--ignore-case", action="store_true")
    g.add_argument("-F", "--fixed", action="store_true", help="REGEX is a fixed string")
    g.add_argument("-w", "--word", action="store_true", help="match whole words only")
    g.add_argument("-l", "--files-only", "--files", "--names", action="store_true", help="only the names of files with hits")
    g.add_argument("-c", "--count", action="store_true",
                   help="only file names with their hit counts (with -l too: the same as -c)")
    g.add_argument("--include", action="append", default=[], metavar="GLOB",
                   help="only files (any depth, below the paths) matching GLOB; repeatable; named files are kept")
    g.add_argument("--exclude", action="append", default=[], metavar="GLOB",
                   help="skip files and directories (any depth) matching GLOB; repeatable")
    g.add_argument("--rev", metavar="REF", help="search the files as of a commit or branch (git grep REF; paths as in the repository)")
    g.add_argument("-k", "--keep", metavar="PATTERN",
                   help="keep only hits whose line or enclosing declaration matches this regex")
    g.add_argument("-m", "--max", type=int, default=0, metavar="N",
                   help=f"show at most N hits (default {MAX_USES}); the rest as per-file counts")
    for flag, dest in (("-A", "after"), ("-B", "before"), ("-C", "context")):
        g.add_argument(flag, dest=dest, type=int, default=0, metavar="N",
                       help=f"{flag} N: N context lines per hit (at most {MAX_CONTEXT}); `{xcore.PROG} at FILE:LINE` shows more")
    for flag in ("-n", "-r", "-R", "-E", "-H"):  # already what this command does; accepted so habits do not fail
        g.add_argument(flag, action="store_true", help=argparse.SUPPRESS)
    g.set_defaults(run=cmd_grep)


def add_find(sub) -> None:
    f = sub.add_parser("find")
    f.add_argument("name", metavar="NAME...")
    f.add_argument("paths", nargs="*")
    f.set_defaults(run=cmd_find)


def add_changed(sub) -> None:
    ch = sub.add_parser("changed")
    ch.add_argument("args", nargs="*", metavar="[BASE] [paths]",
                    help=f"a commit (default: merge-base with {base_ref()}), then paths to restrict to")
    ch.add_argument("--diff", action="store_true", help="the diff itself, grouped by the declaration each hunk changes")
    ch.add_argument("-k", metavar="PATTERN", help="with --diff: only declarations whose name or signature matches")
    ch.set_defaults(run=cmd_changed)


ADDERS = {"at": add_at, "outline": add_outline, "sym": add_sym, "map": add_map, "uses": add_uses, "grep": add_grep,
          "find": add_find, "changed": add_changed}


def bare_at_means_default(argv: list[str]) -> list[str]:
    """A `--at` not followed by a number is `--at=3`, so it does not swallow the path after it."""
    return [f"--at={AT_DEFAULT}" if a == "--at" and not (i + 1 < len(argv) and argv[i + 1].isdigit()) else a
            for i, a in enumerate(argv)]


def main(cmd: str, argv: list[str]) -> int:
    return dispatch(cmd, bare_at_means_default(argv) if cmd == "grep" else argv, ADDERS)
