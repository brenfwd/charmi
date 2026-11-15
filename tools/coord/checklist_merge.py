#!/usr/bin/env python3
"""Git merge driver for docs/checklists/*.md: `checklist_merge.py BASE OURS THEIRS` (git's %O %A %B).

Lanes tick neighbouring items of the same checklist, which git's line merge reports as a conflict (one evening:
6 lanes of the merge queue deferred or bounced on docs/checklists/w21-backlog-plan.md, 2026-11-15).  When the three
versions have the same number of lines, each line is taken from the side that changed it; a line both sides
changed differently, or any added or removed line, falls back to `git merge-file` (an ordinary conflict).

Set up once per clone (worktrees share it): tools/coord/checklist_merge.py --install
"""

from __future__ import annotations

import os
import subprocess
import sys

DRIVER = "checklist"


def read_lines(path: str) -> list[str]:
    with open(path, encoding="utf-8") as f:
        return f.read().splitlines(keepends=True)


def merge_lines(base: list[str], ours: list[str], theirs: list[str]) -> list[str] | None:
    """Line by line, or None when that is not a safe merge."""
    if not len(base) == len(ours) == len(theirs):
        return None
    merged = []
    for b, o, t in zip(base, ours, theirs):
        if o == t or t == b:
            merged.append(o)
        elif o == b:
            merged.append(t)
        else:
            return None
    return merged


def main(argv: list[str]) -> int:
    if argv == ["--install"]:
        driver = f"python3 -I {os.path.abspath(__file__)} %O %A %B"
        subprocess.run(["git", "config", f"merge.{DRIVER}.name", "checklist items ticked line by line"], check=True)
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
