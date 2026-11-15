#!/usr/bin/env python3
"""Git merge driver for docs/checklists/*.md: `checklist_merge.py BASE OURS THEIRS` (git's %O %A %B).

Lanes tick neighbouring items of the same checklist and append their own sections at the same place, which git's
line merge reports as conflicts (one evening: 9 lanes of the merge queue deferred or bounced on
docs/checklists/w21-backlog-plan.md, 2026-11-15).  This driver diffs each side against the base and applies both
sides' edits when they touch different base lines; two sides inserting at the same place keep both insertions
(ours first).  Two sides changing the same base line differently is an ordinary conflict (`git merge-file`).

Set up once per clone (worktrees share it): tools/coord/checklist_merge.py --install
"""

from __future__ import annotations

import difflib
import os
import subprocess
import sys

DRIVER = "checklist"


def read_lines(path: str) -> list[str]:
    with open(path, encoding="utf-8") as f:
        return f.read().splitlines(keepends=True)


def edits(base: list[str], side: list[str]) -> list[tuple[int, int, list[str]]]:
    """(start, end, replacement) for each changed range of base lines; an insertion has start == end."""
    matcher = difflib.SequenceMatcher(a=base, b=side, autojunk=False)
    return [(i1, i2, side[j1:j2]) for tag, i1, i2, j1, j2 in matcher.get_opcodes() if tag != "equal"]


def overlap(a: tuple[int, int, list[str]], b: tuple[int, int, list[str]]) -> bool:
    """Whether two edits touch the same base lines (two insertions at one place do not: both are kept)."""
    if a[0] == a[1] or b[0] == b[1]:  # an insertion conflicts only with a change of lines around which it sits
        point, other = (a, b) if a[0] == a[1] else (b, a)
        return other[0] < point[0] < other[1]
    return a[0] < b[1] and b[0] < a[1]


def merge_lines(base: list[str], ours: list[str], theirs: list[str]) -> list[str] | None:
    """Both sides' edits applied to base, or None when an edit of each side touches the same base lines
    differently."""
    mine, other = edits(base, ours), edits(base, theirs)
    for a in mine:
        for b in other:
            if a != b and overlap(a, b):
                return None
    # Both sides' edits in base order; at one place an insertion goes before a change, and ours before theirs.
    theirs_only = [edit for edit in other if edit not in mine]
    ordered = sorted([(*edit, 0) for edit in mine] + [(*edit, 1) for edit in theirs_only],
                     key=lambda e: (e[0], e[1] != e[0], e[3]))
    merged, cursor = [], 0
    for start, end, replacement, _side in ordered:
        merged += base[cursor:start]
        merged += replacement
        cursor = max(cursor, end)
    merged += base[cursor:]
    return merged


def main(argv: list[str]) -> int:
    if argv == ["--install"]:
        driver = f"python3 -I {os.path.abspath(__file__)} %O %A %B"
        subprocess.run(["git", "config", f"merge.{DRIVER}.name", "checklist edits merged line by line"], check=True)
        subprocess.run(["git", "config", f"merge.{DRIVER}.driver", driver], check=True)
        print(f"checklist_merge: installed merge.{DRIVER}.driver = {driver}")
        return 0
    if len(argv) != 3:
        print(__doc__, file=sys.stderr)
        return 2
    base, ours, theirs = argv
    merged = merge_lines(read_lines(base), read_lines(ours), read_lines(theirs))
    if merged is None:
        return subprocess.run(["git", "merge-file", "-L", "ours", "-L", "base", "-L", "theirs", ours, base, theirs],
                              check=False).returncode
    with open(ours, "w", encoding="utf-8") as f:
        f.write("".join(merged))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
