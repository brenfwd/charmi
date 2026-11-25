#!/usr/bin/env python3
"""Git merge drivers for the two files nearly every lane touches: `merge_drivers.py KIND BASE OURS THEIRS`
(git's %O %A %B), KIND `ratchet` (tools/ratchet.json) or `style-baseline` (tools/style-lint-baseline.tsv).

Hygiene and split lanes lower counters and re-key baseline rows, so two lanes always clash on them.  Both files only
shrink, so the merge is exact and needs no human:

- ratchet.json: each counter takes the lower value, the keys are the union; an item list (long files, ...) is the
  three-way merge of its sets, and its counter is at most the merged list's length.
- baseline: rows (a multiset) removed by either side stay removed, rows added by either side (a re-key) are kept.

`merge_queue` applies the same merge to a train conflict when a clone has no driver installed.
Set up once per clone (worktrees share it): tools/coord/merge_drivers.py --install
"""

from __future__ import annotations

import collections
import json
import os
import subprocess
import sys

COORD_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, COORD_DIR)
import checklist_merge  # noqa: E402

RATCHET, BASELINE = "ratchet", "style-baseline"
# Driver name (.gitattributes) -> (repository path, description).
FILES = {
    RATCHET: ("tools/ratchet.json", "ratchet counters: the lower value of each"),
    BASELINE: ("tools/style-lint-baseline.tsv", "style-lint baseline rows: removals and additions of both sides"),
}


def merge_sets(base: list[str], ours: list[str], theirs: list[str]) -> list[str]:
    """Three-way merge of sets: what either side removed is gone, what either side added is in."""
    b, o, t = set(base), set(ours), set(theirs)
    return sorted((b - (b - o) - (b - t)) | (o - b) | (t - b))


def merge_ratchet(base: str, ours: str, theirs: str) -> str:
    docs = [json.loads(text) if text.strip() else {} for text in (base, ours, theirs)]
    b, o, t = ({"counts": d.get("counts", {}), "items": d.get("items", {})} for d in docs)
    items = {}
    for key in [*o["items"], *(k for k in t["items"] if k not in o["items"])]:
        items[key] = merge_sets(b["items"].get(key, []), o["items"].get(key, []), t["items"].get(key, []))
    counts = {}
    for name in sorted(set(o["counts"]) | set(t["counts"])):
        counts[name] = min(side["counts"][name] for side in (o, t) if name in side["counts"])
    for name, key in item_counters(counts, items).items():
        counts[name] = min(counts[name], len(items[key]))
    return json.dumps({"counts": counts, "items": items}, indent=1) + "\n"


def item_counters(counts: dict[str, int], items: dict[str, list[str]]) -> dict[str, str]:
    """The counters that count an item list (tools/ratchet.py ITEM_OF_COUNT), found by name."""
    sys.path.insert(0, os.path.dirname(COORD_DIR))
    import ratchet
    return {name: key for name, key in ratchet.ITEM_OF_COUNT.items() if name in counts and key in items}


def tsv_rows(text: str) -> list[tuple[str, ...]]:
    return [tuple(line.split("\t")) for line in text.splitlines() if line.strip() and not line.startswith("#")]


def merge_baseline(base: str, ours: str, theirs: str) -> str:
    b, o, t = (collections.Counter(tsv_rows(text)) for text in (base, ours, theirs))
    rows = (b - ((b - o) | (b - t))) + (o - b) + (t - b)
    header = "".join(line + "\n" for line in ours.splitlines() if line.startswith("#"))
    return header + "".join("\t".join(row) + "\n" for row in sorted(rows.elements()))


MERGES = {RATCHET: merge_ratchet, BASELINE: merge_baseline}


def merge_text(kind: str, base: str, ours: str, theirs: str) -> str:
    return MERGES[kind](base, ours, theirs)


def read(path: str) -> str:
    with open(path, encoding="utf-8") as f:
        return f.read()


def main_checkout() -> str:
    """The first worktree of the clone (always there; a lane's worktree can be deleted)."""
    common = subprocess.run(["git", "rev-parse", "--path-format=absolute", "--git-common-dir"], cwd=COORD_DIR,
                            capture_output=True, text=True, check=False).stdout.strip()
    return os.path.dirname(common) if common.endswith("/.git") else os.path.dirname(os.path.dirname(COORD_DIR))


def set_driver(repo: str, kind: str, name: str, driver: str) -> bool:
    """Set `merge.KIND.*` in REPO's config unless it is already so; whether it changed."""
    have = subprocess.run(["git", "config", "--get", f"merge.{kind}.driver"], cwd=repo, capture_output=True,
                          text=True, check=False).stdout.strip()
    if have == driver:
        return False
    subprocess.run(["git", "config", f"merge.{kind}.name", name], cwd=repo, check=True)
    subprocess.run(["git", "config", f"merge.{kind}.driver", driver], cwd=repo, check=True)
    return True


def install(root: str | None = None) -> bool:
    """Register the drivers in the config of ROOT's clone (default: this checkout's, shared by its worktrees);
    True when anything changed.  Only ROOT's config is written: a test's temporary clone never touches the real one."""
    repo = root or main_checkout()
    script = os.path.join(repo, "tools", "coord", "merge_drivers.py")
    if not os.path.isfile(script):
        script = os.path.abspath(__file__)
    changed = [set_driver(repo, kind, what, f"python3 -I {script} {kind} %O %A %B")
               for kind, (_path, what) in FILES.items()]
    checklist = os.path.join(os.path.dirname(script), "checklist_merge.py")
    changed.append(set_driver(repo, checklist_merge.DRIVER, "checklist edits merged line by line",
                              f"python3 -I {checklist} %O %A %B"))
    return any(changed)


def main(argv: list[str]) -> int:
    if argv == ["--install"]:
        print("merge_drivers: installed" if install() else "merge_drivers: already installed")
        return 0
    if len(argv) != 4 or argv[0] not in MERGES:
        print(__doc__, file=sys.stderr)
        return 2
    kind, base, ours, theirs = argv
    try:
        merged = merge_text(kind, read(base), read(ours), read(theirs))
    except ValueError as err:  # a half-edited file: leave it to the ordinary conflict
        print(f"merge_drivers: {err}", file=sys.stderr)
        return 1
    with open(ours, "w", encoding="utf-8") as f:
        f.write(merged)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
