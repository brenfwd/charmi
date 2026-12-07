#!/usr/bin/env python3
"""./x ratchet: counts that may only fall, so parallel lanes cannot regress each other (checked in: tools/ratchet.json).

Counted over tracked files: decision citations per area, phase/slice wording, files over 1,500 lines and functions
over 150 lines in charmc/src and std, and distinct CHARMI_* environment variables.  A rise fails (exit 1) and names
what rose and where; `--update` lowers the baseline (never raises it, unless `--force`).  Stdlib only; about 1 s.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
BASELINE = "tools/ratchet.json"
CITATION_AREAS = ("charmc/src", "std", "tests", "docs", "tools", "editors", "examples")
CITATION_EXEMPT = ("docs/decisions.md", "docs/decisions/", "tests/unit/data/xcli_nav/")  # the last: copies of repo text
# Records of the past and plans: a variable they name is not one the tools read.
ENV_VAR_EXEMPT = ("docs/decisions.md", "docs/decisions/", "docs/checklists/", "docs/proposals/")
SELF_FILES = (BASELINE, "tools/ratchet.py", "tests/unit/test_ratchet.py")  # name the patterns, so they are not counted
DECISION = re.compile(r"D-[0-9]{3,4}\b")
HISTORY_WORDING = {
    "TEMP(8": ("TEMP(8", re.compile(r"TEMP\(8")),
    "phase N": ("hase ", re.compile(r"[Pp]hase [0-9]")),
    "charmi0": ("charmi0", re.compile(r"charmi0")),
    "slice X": ("lice ", re.compile(r"\b[Ss]lice [A-Z0-9]\b")),
}
FN_DECL = re.compile(r"^(?P<indent> *)(?:pub )?(?:mut )?(?:unsafe )?(?:extern )?(?:comptime )?fn (?P<name>[A-Za-z_]\w*)")
ENV_VAR = re.compile(r"\bCHARMI_[A-Z0-9_]*[A-Z0-9]\b")
MAX_FILE_LINES = 1500
MAX_FN_LINES = 150
SOURCE_AREAS = ("charmc/src/", "std/")
Counts = dict[str, int]
Items = dict[str, list[str]]  # counter name -> the offenders, so a rise can name the new ones


def tracked_files(root: str) -> list[str]:
    out = subprocess.run(["git", "ls-files", "-z"], cwd=root, capture_output=True, text=True, check=True).stdout
    return [p for p in out.split("\0") if p and p not in SELF_FILES]


def read_text(root: str, path: str) -> str | None:
    try:
        with open(os.path.join(root, path), "rb") as f:
            data = f.read()
    except OSError:
        return None
    return None if b"\0" in data[:4096] else data.decode("utf-8", errors="ignore")


def matching_lines(pat: re.Pattern, text: str) -> int:
    """Lines of `text` the pattern matches (found by match position: most files have none)."""
    return len({text.rfind("\n", 0, m.start()) for m in pat.finditer(text)})


def area_of(path: str) -> str | None:
    return next((a for a in CITATION_AREAS if path.startswith(a + "/")), None)


def long_functions(path: str, lines: list[str]) -> list[str]:
    if len(lines) <= MAX_FN_LINES:
        return []
    from xcli.common import code_entries  # the same function ranges as `./x outline`

    return [f"{path}:{e.name}" for e in code_entries(lines, FN_DECL, None) if e.end - e.start + 1 > MAX_FN_LINES]


def measure(root: str = ROOT) -> tuple[Counts, Items]:
    counts: Counts = {}
    items: Items = {"long_files": [], "long_functions": [], "env_vars": []}
    env_vars: set[str] = set()
    for path in tracked_files(root):
        text = read_text(root, path)
        if text is None:
            continue
        area = area_of(path)
        if area and not path.startswith(CITATION_EXEMPT):
            n = matching_lines(DECISION, text)
            counts[f"decision citations: {area}"] = counts.get(f"decision citations: {area}", 0) + n
        for name, (needle, pat) in HISTORY_WORDING.items():  # the literal needle skips the regex on most files
            n = matching_lines(pat, text) if needle in text else 0
            counts[f"history wording: {name}"] = counts.get(f"history wording: {name}", 0) + n
        if "CHARMI_" in text and not path.startswith(ENV_VAR_EXEMPT):
            env_vars.update(ENV_VAR.findall(text))
        if path.endswith(".charmi") and path.startswith(SOURCE_AREAS):
            lines = text.split("\n")
            if len(lines) > MAX_FILE_LINES:
                items["long_files"].append(path)
            items["long_functions"] += long_functions(path, lines)
    for area in CITATION_AREAS:
        counts.setdefault(f"decision citations: {area}", 0)
    items["env_vars"] = sorted(env_vars)
    counts[f"files over {MAX_FILE_LINES} lines"] = len(items["long_files"])
    counts[f"functions over {MAX_FN_LINES} lines"] = len(items["long_functions"])
    counts["distinct CHARMI_* variables"] = len(env_vars)
    return counts, items


ITEM_OF_COUNT = {
    f"files over {MAX_FILE_LINES} lines": "long_files",
    f"functions over {MAX_FN_LINES} lines": "long_functions",
    "distinct CHARMI_* variables": "env_vars",
}


def compare(base: Counts, cur: Counts, base_items: Items, cur_items: Items) -> list[str]:
    """One message per counter that rose, naming new offenders where the counter has them."""
    problems = []
    for name, now in cur.items():
        was = base.get(name, 0)
        if now <= was:
            continue
        msg = f"ratchet: {name} rose {was} -> {now}"
        key = ITEM_OF_COUNT.get(name)
        if key:
            new = sorted(set(cur_items[key]) - set(base_items.get(key, [])))
            msg += ": new " + ", ".join(new[:8]) + (f" (+{len(new) - 8} more)" if len(new) > 8 else "")
        elif name.startswith("decision citations"):
            msg += f" (find them: ./x grep 'D-[0-9]{{3,4}}' {name.split(': ')[1]}); explain in words, not by number"
        else:
            msg += " (find them: ./x grep -e 'TEMP\\(8' -e 'phase [0-9]' -e charmi0 -e 'slice [A-Z0-9]')"
        problems.append(msg)
    return problems


def load(root: str) -> dict:
    try:
        with open(os.path.join(root, BASELINE)) as f:
            return json.load(f)
    except FileNotFoundError:
        return {"counts": {}, "items": {}}


def lowered(old: dict, cur: Counts, cur_items: Items, force: bool) -> dict:
    """The new baseline: each counter takes min(old, current); `force` takes the current value."""
    counts, items = {}, {}
    for name, now in cur.items():
        was = old["counts"].get(name)
        take_cur = force or was is None or now <= was
        counts[name] = now if take_cur else was
        key = ITEM_OF_COUNT.get(name)
        if key:
            items[key] = cur_items[key] if take_cur else old["items"].get(key, [])
    # "limits": budgets of measurements ratchet cannot make here (tools/bootstrap_peak.py); only a person edits them
    return {"counts": dict(sorted(counts.items())), "items": items, "limits": old.get("limits", {})}


def run(root: str = ROOT, update: bool = False, force: bool = False, quiet: bool = False) -> int:
    base = load(root)
    cur, cur_items = measure(root)
    problems = compare(base["counts"], cur, base["items"], cur_items) if base["counts"] and not force else []
    if update or force or not base["counts"]:
        new = lowered(base if base["counts"] else {"counts": {}, "items": {}}, cur, cur_items, force)
        os.makedirs(os.path.join(root, os.path.dirname(BASELINE)), exist_ok=True)
        with open(os.path.join(root, BASELINE), "w") as f:
            json.dump(new, f, indent=1)
            f.write("\n")
        if not quiet:
            print(f"ratchet: baseline written ({len(new['counts'])} counters)")
    for p in problems:
        print(p, file=sys.stderr)
    if problems:
        print(f"ratchet: FAIL; lower the counts ({BASELINE} only goes down; `./x ratchet --update`)", file=sys.stderr)
        return 1
    if not quiet and not update:
        print(f"ratchet: ok ({len(cur)} counters)")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--root", default=ROOT)
    ap.add_argument("--update", action="store_true", help="lower the baseline to the current counts")
    ap.add_argument("--force", action="store_true", help="with --update: also raise counts (a reviewed exception)")
    ap.add_argument("-q", "--quiet", action="store_true")
    args = ap.parse_args(argv)
    return run(args.root, args.update or args.force, args.force, args.quiet)


if __name__ == "__main__":
    sys.exit(main())
