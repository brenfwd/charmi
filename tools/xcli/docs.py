"""./x d | todo: decisions and checklist items (`doc` is the core's: xcore.docs)."""

from __future__ import annotations

import argparse
import os
import re
import sys

from xcli.common import (
    MD_HEADING, ROOT, Entry, dispatch, git, k_pattern, md_entries, print_entries, print_range, read_lines, resolve, revision_file, shorten,
)


DECISION_RANGE = re.compile(r"D-(\d{1,5})(?:\s*\.\.\s*D-(\d{1,5}))?")
DECISION_BULLET = re.compile(r"^\* \*\*D-(\d{1,5})\b")
FULL_DECISIONS = 3  # up to this many ids print in full; more print title, first lines and line range
D_SUMMARY_LINES = 4  # the title and its first 3 lines
D_FULL_LINES = 40
MAX_DECISION_RANGE = 199
MAX_UNASSIGNED = 20  # notes listed under docs/decisions/unassigned/ for --rev


def decision_number(text: str) -> int:
    m = re.fullmatch(r"(?:D-?)?(\d{1,5})", text.strip(), re.IGNORECASE)
    if not m:
        sys.exit(f"x d: not a decision id: {text} (expected D-1479 or 1479)")
    return int(m.group(1))


UNASSIGNED = "docs/decisions/unassigned"


def cmd_d(args: argparse.Namespace) -> int:
    if not args.rev:
        return print_decisions(args, os.path.join(ROOT, "docs", "decisions.md"), "")
    import tempfile  # only --rev needs it; kept off the startup path of every other command

    with tempfile.TemporaryDirectory() as tmp:
        path = revision_file(args.rev, "docs/decisions.md", tmp)
        return print_decisions(args, path, f"docs/decisions.md@{args.rev}")


def unassigned_hits(rev: str, pattern: str, *, word: bool = False) -> list[str]:
    """`FILE:LINE text` rows of the notes under docs/decisions/unassigned/ at `rev` that mention `pattern` (a regex)."""
    flags = "-nIiEw" if word else "-nIiE"
    rows = git("grep", flags, "-e", pattern, rev, "--", UNASSIGNED, cwd=ROOT)
    return [row.removeprefix(rev + ":")[:160] for row in rows.split("\n") if row][:MAX_UNASSIGNED]


def print_decisions(args: argparse.Namespace, path: str, label: str) -> int:
    lines = read_lines(path)
    sections = md_entries(lines)
    if args.k:
        pat = k_pattern(args.k)
        bullets = [Entry(i + 1, 1, line, "") for i, line in enumerate(lines) if DECISION_BULLET.match(line)]
        for b in bullets:
            b.text = b.text.split(".**")[0]
        hits = sorted((e for e in sections + bullets if pat.search(e.text)), key=lambda e: e.start)
        print_entries(hits[-60:], limit=60)
        if len(hits) > 60:
            print(f"({len(hits) - 60} older matches not shown)")
        notes = unassigned_hits(args.rev, args.k) if args.rev else []
        if notes:
            print(f"unassigned notes at {args.rev}:", *notes, sep="\n  ")
        return 0 if hits or notes else 1
    wanted_ids = decision_numbers(args.ids)
    explicit = args.lines is not None or args.full
    summary = len(wanted_ids) > FULL_DECISIONS and not explicit
    limit = len(lines) if args.full else D_SUMMARY_LINES if summary else (D_FULL_LINES if args.lines is None else args.lines)
    bullets: dict[int, int] = {}
    for i, line in enumerate(lines):
        if m := DECISION_BULLET.match(line):
            bullets.setdefault(int(m.group(1)), i + 1)  # the first bullet of an id wins
    found_any = missing = False
    printed: set[int] = set()
    for wanted, from_range in wanted_ids:
        found = find_decision(bullets, sections, wanted)
        if found is None:
            if not from_range:  # a range skips the ids nobody assigned
                missing = True
                print(f"D-{wanted}: not in {label or 'docs/decisions.md'} (unassigned notes: {UNASSIGNED}/)")
                for row in unassigned_hits(args.rev, f"D-{wanted}", word=True) if args.rev else []:
                    print(f"  {row}")
        else:
            found_any = True
            if found[0] not in printed:  # a heading that covers several ids prints once
                printed.add(found[0])
                one_line = found[0] == found[1]
                print_range(path, lines, found[0], found[1], 1 if one_line else limit, clip_lines=summary,
                            more_hint="; or rerun with --full" if not args.full else "", label=label)
    if not found_any and not missing:
        print(f"no decision in {args.ids} (unassigned notes: docs/decisions/unassigned/)")
    return 0 if found_any and not missing else 1


def find_decision(bullets: dict[int, int], sections: list[Entry], wanted: int) -> tuple[int, int] | None:
    """Lines `start, end` of decision `wanted`: its bullet, else the heading whose id range holds it."""
    if wanted in bullets:
        return bullets[wanted], bullets[wanted]
    section = None
    for e in sections:
        for lo, hi in DECISION_RANGE.findall(e.text):
            if int(lo) <= wanted <= int(hi or lo):
                section = e
    return (section.start, section.end) if section else None


def decision_numbers(ids: list[str]) -> list[tuple[int, bool]]:
    """`(number, from_range)` of `D-1479`, `1479` and ranges `D-1760..D-1769` / `1760..1769`."""
    out: list[tuple[int, bool]] = []
    for text in ids:
        lo, dots, hi = text.partition("..")
        first = decision_number(lo)
        last = decision_number(hi) if dots else first
        if not first <= last <= first + MAX_DECISION_RANGE:
            sys.exit(f"x d: bad decision range: {text} (at most {MAX_DECISION_RANGE + 1} ids, ascending)")
        out += [(n, bool(dots)) for n in range(first, last + 1)]
    return out


ITEM = re.compile(r"^(?P<indent>\s*)- \[(?P<mark>[ x~])\] ?(?P<text>.*)$")
MAX_ITEM_LINES = 4
# `[x]` is done, `[~]` resolved as not applicable: neither counts as open.
RESOLVED_MARKS = "x~"
# Finished or superseded checklists live here; `x todo` without an argument skips them.
ARCHIVE_DIR = "archive"


def count_open(marks: list[str]) -> int:
    return sum(mark not in RESOLVED_MARKS for mark in marks)


def checklist_path(name: str) -> str:
    """A checklist by path, or by a fragment of its file name (`11c` -> docs/checklists/phase11c-defer.md)."""
    if os.path.isfile(name) or os.path.isfile(os.path.join(ROOT, name)):
        return resolve(name)
    folder = os.path.join(ROOT, "docs", "checklists")
    for where in (folder, os.path.join(folder, ARCHIVE_DIR)):
        found = sorted(n for n in os.listdir(where) if name in n and n.endswith(".md"))
        exact = [n for n in found if n in (name + ".md", f"phase{name}.md") or n.startswith(f"phase{name}-")]
        found = exact or found
        if found:
            break
    if len(found) != 1:
        sys.exit(f"x todo: `{name}` names {len(found)} checklists" + (": " + " ".join(found[:12]) if found else ""))
    return os.path.join(where, found[0])


def enclosing_headings(headings: list[Entry], lineno: int) -> list[Entry]:
    """The headings above LINENO that contain it, outermost first (a `##` closes the previous `##` and below)."""
    chain: list[Entry] = []
    for h in headings:
        if h.start > lineno:
            break
        level = len(h.text) - len(h.text.lstrip("#"))
        while chain and len(chain[-1].text) - len(chain[-1].text.lstrip("#")) >= level:
            chain.pop()
        chain.append(h)
    return chain


def print_open_counts(lines: list[str], headings: list[Entry], opens: list[int]) -> None:
    """One row per heading with open items: the count and the heading's own line range."""
    print(f"({len(opens)} open items, over {TODO_LISTING_LIMIT}: counts per heading; narrow with -k HEADING)")
    by_heading: dict[int, list[int]] = {}
    for i in opens:
        h = enclosing_headings(headings, i + 1)
        by_heading.setdefault(h[-1].start if h else 0, []).append(i)
    starts = [h.start for h in headings]
    for start, items in by_heading.items():
        end = next((s - 1 for s in starts if s > start), len(lines))
        title = next((h.text for h in headings if h.start == start), "(before the first heading)")
        print(f"{len(items):4} open  {start}-{end}\t{shorten(title)}")
    print("narrow with -k HEADING")


TODO_LISTING_LIMIT = 40  # open items above which `./x todo FILE` lists per-heading counts, not the items


def cmd_todo(args: argparse.Namespace) -> int:
    """The open items of a checklist (not the ticked ones); no argument: every checklist with open items."""
    folder = os.path.join(ROOT, "docs", "checklists")
    if not args.file:
        for name in sorted(n for n in os.listdir(folder) if n.endswith(".md")):
            marks = [m.group("mark") for line in read_lines(os.path.join(folder, name)) if (m := ITEM.match(line))]
            if count_open(marks):
                print(f"{len(marks) - count_open(marks):4} done {count_open(marks):4} open  docs/checklists/{name}")
        return 0
    path = checklist_path(args.file)
    lines = read_lines(path)
    headings = md_entries(lines)
    marks = [m.group("mark") for line in lines if (m := ITEM.match(line))]
    print(f"== {os.path.relpath(path, ROOT)}: {len(marks) - count_open(marks)} done, {count_open(marks)} open")
    pat = k_pattern(args.k) if args.k else None
    opens = [i for i, line in enumerate(lines) if (m := ITEM.match(line)) and m.group("mark") not in RESOLVED_MARKS]
    if not pat and not args.all and len(opens) > TODO_LISTING_LIMIT:
        print_open_counts(lines, headings, opens)
        return 0
    last_heading = None
    for i, line in enumerate(lines):
        m = ITEM.match(line)
        if not m or (m.group("mark") in RESOLVED_MARKS and not args.all):
            continue
        body = [line]
        for nxt in lines[i + 1:]:
            if not nxt.strip() or ITEM.match(nxt) or MD_HEADING.match(nxt):
                break
            body.append(nxt)
        if pat and not pat.search("\n".join(body)) \
                and not any(pat.search(h.text) for h in enclosing_headings(headings, i + 1)):
            continue
        heading = next((h for h in reversed(headings) if h.start <= i + 1), None)
        if heading is not None and heading is not last_heading:
            print(shorten(heading.text))
            last_heading = heading
        print(f"{i + 1}\t{shorten(body[0])}")
        for extra in body[1:MAX_ITEM_LINES]:
            print(f"\t{shorten(extra)}")
        if len(body) > MAX_ITEM_LINES:
            print(f"\t({len(body) - MAX_ITEM_LINES} more lines: read {i + 1 + MAX_ITEM_LINES}-{i + len(body)})")
    return 0


def add_d(sub) -> None:
    d = sub.add_parser("d")
    d.add_argument("ids", nargs="*")
    d.add_argument("-k", metavar="PATTERN")
    d.add_argument("-n", "--lines", type=int, default=None, help="full text, at most N lines per entry (default 40, then the line range to read)")
    d.add_argument("--full", action="store_true", help="full text of each entry, no line cap")
    d.add_argument("--rev", metavar="REF", help="read docs/decisions.md (and the unassigned notes) as of a commit or branch")
    d.set_defaults(run=cmd_d)


def add_todo(sub) -> None:
    t = sub.add_parser("todo")
    t.add_argument("file", nargs="?", help="a path or a fragment of the file name: 11c, phase12a")
    t.add_argument("-k", metavar="PATTERN", help="items or headings matching (a heading: all its open items)")
    t.add_argument("--all", action="store_true", help="ticked items too")
    t.set_defaults(run=cmd_todo)


def validate(p: argparse.ArgumentParser, args: argparse.Namespace) -> None:
    if args.cmd == "d" and not args.ids and not args.k:
        p.error("d needs decision numbers or -k PATTERN")


ADDERS = {"d": add_d, "todo": add_todo}


def main(cmd: str, argv: list[str]) -> int:
    return dispatch(cmd, argv, ADDERS, validate)
