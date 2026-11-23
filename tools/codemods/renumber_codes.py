#!/usr/bin/env python3
"""Renumber every diagnostic code by tools/codes/mapping.tsv (w23 lane r-codes).

    uv run tools/codemods/renumber_codes.py            # rewrite the working tree (re-runnable)
    uv run tools/codemods/renumber_codes.py --check    # list old-style codes left; exit 1 if any

An old code (`T001`, `t001_foo.charmi`) becomes its new code (`T0001`, `t0001_foo.charmi`) in every tracked text
file and path.  `move` and `merge` rows rename; `split` rows only add registry entries, because their emitters
are carved out of the old code by a later lane.  The run also regenerates charmc/src/codes.charmi (registry,
names, warnings) and charmc/src/legacy_codes.charmi (old -> new, for `charmi explain`).  A second run finds
nothing to change: new codes have four digits and the old-code pattern needs exactly three.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from collections import OrderedDict

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
MAPPING = "tools/codes/mapping.tsv"
CODES_FILE = "charmc/src/codes.charmi"
LEGACY_FILE = "charmc/src/legacy_codes.charmi"

# Files that name old codes on purpose (the table, this tool, the migration proposals, the legacy map).
EXEMPT_PREFIXES = (
    "third_party/",
    "tools/codes/",
    "tools/codemods/renumber_codes.py",
    "tests/unit/test_renumber_codes.py",
    "docs/proposals/w23-",
    LEGACY_FILE,
    "charmc/src/explain.charmi",
    # A TOML parser corpus: its expected errors give columns, which a longer code would shift.
    "charmc/testdata/toml/",
)
# Registry order of the letters (docs/proposals/w23-error-codes.md section 3).
LETTER_ORDER = "SNTLBPCMFKXI"
# A code that two old codes merge into: their rows' summaries differ, so the registry names one here.
MERGED_SUMMARY = {
    "I0002": "a feature the compiler does not implement yet",
    "I0102": "the program exceeds a compiler implementation limit",
}
LINE_WIDTH = 100

# A code follows a non-alphanumeric, or a regex/string escape (`\bD005`, `\nT001`).
CODE_PATTERN = re.compile(r"(?:(?<![A-Za-z0-9])|(?<=\\[bntrfv]))([A-Za-z])(\d{3})(?![A-Za-z0-9])")


class Mapping:
    """tools/codes/mapping.tsv: `rename` is old -> new (move and merge rows), `rows` every row."""

    def __init__(self, root: str = ROOT) -> None:
        self.rows: list[dict[str, str]] = []
        with open(os.path.join(root, MAPPING), encoding="utf-8") as f:
            for line in f:
                if not line.strip() or line.startswith("#"):
                    continue
                old, new, name, block, severity, kind, summary = line.rstrip("\n").split("\t")
                self.rows.append(
                    dict(old=old, new=new, name=name, block=block, severity=severity, kind=kind, summary=summary)
                )
        self.rename = {r["old"]: r["new"] for r in self.rows if r["kind"] != "split"}

    def renamed(self, match: re.Match[str]) -> str:
        letter, digits = match.group(1), match.group(2)
        new = self.rename.get(letter.upper() + digits)
        if new is None:
            return match.group(0)
        return new.lower() if letter.islower() else new


def rewrite_text(text: str, mapping: Mapping) -> str:
    """`text` with every old code renamed; lower-case codes (file names, identifiers) stay lower-case."""
    return CODE_PATTERN.sub(mapping.renamed, text)


def old_codes_in(text: str, mapping: Mapping) -> list[str]:
    return sorted({m.group(1).upper() + m.group(2) for m in CODE_PATTERN.finditer(text)} & mapping.rename.keys())


def is_exempt(path: str) -> bool:
    return path.startswith(EXEMPT_PREFIXES)


def tracked_files(root: str) -> list[str]:
    out = subprocess.run(["git", "ls-files", "-z"], cwd=root, capture_output=True, check=True).stdout
    return [p for p in out.decode().split("\0") if p and os.path.isfile(os.path.join(root, p))]


def read_text(path: str) -> str | None:
    try:
        with open(path, encoding="utf-8", newline="") as f:
            return f.read()
    except (UnicodeDecodeError, OSError):
        return None


# -- the registry files -------------------------------------------------------------------------------------------


def clean_summary(summary: str) -> str:
    """A split row's summary without its trailing site hints, `(parser:2318, ops x5)`."""
    m = re.search(r"\s*\(([^()]|\([^()]*\))*\)$", summary)
    if m and re.search(r":\d| x\d", m.group(0)):
        return summary[: m.start()].rstrip()
    return summary


def read_summaries(text: str) -> dict[str, str]:
    """code -> summary of the rows of an existing registry file."""
    row = re.compile(r'^\s*\(\s*"([A-Z]\d{3,4})",\s*"((?:[^"\\]|\\.)+)",?\s*\),?\s*$', re.M)
    return {m.group(1): m.group(2) for m in row.finditer(text.partition("pub const CODE_NAMES")[0])}


def registry_entries(mapping: Mapping, summaries: dict[str, str]) -> "OrderedDict[str, dict[str, str]]":
    """new code -> {name, severity, summary}, ordered letter by LETTER_ORDER, then by number."""
    entries: dict[str, dict[str, str]] = {}
    for r in mapping.rows:
        if r["new"] in entries:
            continue
        if r["kind"] == "split":
            summary = summaries.get(r["new"]) or clean_summary(r["summary"])
        else:
            summary = (
                MERGED_SUMMARY.get(r["new"]) or summaries.get(r["new"]) or summaries.get(r["old"]) or r["summary"]
            )
        entries[r["new"]] = dict(name=r["name"], severity=r["severity"], summary=summary)
    order = sorted(entries, key=lambda c: (LETTER_ORDER.index(c[0]), int(c[1:])))
    return OrderedDict((c, entries[c]) for c in order)


def tuple_rows(pairs: list[tuple[str, str]]) -> str:
    """`("A", "b"),` rows, wrapped to LINE_WIDTH the way `charmc fmt` writes them."""
    lines = []
    for key, value in pairs:
        one = f'    ("{key}", "{value}"),'
        if len(one) <= LINE_WIDTH:
            lines.append(one)
        else:
            lines.append(f'    (\n        "{key}",\n        "{value}",\n    ),')
    return "\n".join(lines)


def render_registry(entries: "OrderedDict[str, dict[str, str]]") -> str:
    warnings = "\n".join(f'    "{c}",' for c, e in entries.items() if e["severity"] == "warning")
    return f"""// codes: the registry of diagnostic codes, the source of truth (w23).  A code is a letter (the
// checker that reports it) and four digits (the block, then the number in it), with a stable kebab-case
// name; tools/codes/mapping.tsv and blocks.tsv define the blocks.  A new code takes the next free number
// of its block, never a reused one.  tests/unit/test_codes.py checks the tables and StaticMap refuses a
// duplicate at compile time.  The old three-digit codes live on in legacy_codes.charmi for `charmi explain`.

import std.collections.StaticMap

/// Every code a diagnostic may carry, with its summary.
pub const ERROR_CODES = StaticMap([]u8, []u8).init(&[
{tuple_rows([(c, e["summary"]) for c, e in entries.items()])}
])

/// The stable name of every code in ERROR_CODES (`charmi explain type-mismatch`).
pub const CODE_NAMES = StaticMap([]u8, []u8).init(&[
{tuple_rows([(c, e["name"]) for c, e in entries.items()])}
])

/// The codes reported as warnings (`Diagnostics.warning`).
pub const WARNING_CODES: [_][]u8 = [
{warnings}
]
"""


def render_legacy(mapping: Mapping) -> str:
    pairs = sorted(mapping.rename.items())
    return f"""// legacy_codes: the pre-w23 diagnostic codes and the codes that replaced them, so `charmi explain T001`
// still answers for one release.  Generated by tools/codemods/renumber_codes.py from tools/codes/mapping.tsv.

import std.collections.StaticMap

/// Old three-digit code -> the new code that took it over (a split code answers with its main successor).
pub const LEGACY_CODES = StaticMap([]u8, []u8).init(&[
{tuple_rows(pairs)}
])
"""


# -- the run ------------------------------------------------------------------------------------------------------


def regenerate_registry(root: str, mapping: Mapping) -> None:
    path = os.path.join(root, CODES_FILE)
    old_text = read_text(path) or ""
    entries = registry_entries(mapping, read_summaries(old_text))
    with open(path, "w", encoding="utf-8") as f:
        f.write(render_registry(entries))
    with open(os.path.join(root, LEGACY_FILE), "w", encoding="utf-8") as f:
        f.write(render_legacy(mapping))


def renumber(root: str, mapping: Mapping, files: list[str], use_git: bool = True) -> tuple[int, int]:
    """Rewrite contents and move paths; returns (files rewritten, paths moved).  The registry files are
    regenerated first (they hold old codes only as summaries' source), then skipped by the content pass."""
    if os.path.isfile(os.path.join(root, CODES_FILE)):
        regenerate_registry(root, mapping)
    rewritten = moved = 0
    for path in files:
        full = os.path.join(root, path)
        if not is_exempt(path) and path != CODES_FILE and os.path.isfile(full):
            text = read_text(full)
            if text is not None:
                new_text = rewrite_text(text, mapping)
                if new_text != text:
                    with open(full, "w", encoding="utf-8", newline="") as f:
                        f.write(new_text)
                    rewritten += 1
        new_path = path if is_exempt(path) else rewrite_text(path, mapping)
        if new_path != path and os.path.isfile(full):
            os.makedirs(os.path.dirname(os.path.join(root, new_path)) or root, exist_ok=True)
            if use_git:
                subprocess.run(["git", "mv", path, new_path], cwd=root, check=True)
            else:
                os.rename(full, os.path.join(root, new_path))
            moved += 1
    return rewritten, moved


def check(root: str, mapping: Mapping, files: list[str]) -> list[str]:
    """`path: CODE...` for every non-exempt file or path that still names an old code."""
    found = []
    for path in files:
        if is_exempt(path) or path == CODES_FILE:
            continue
        old = old_codes_in(path, mapping)
        text = read_text(os.path.join(root, path))
        old += old_codes_in(text, mapping) if text else []
        if old:
            found.append(f"{path}: {' '.join(sorted(set(old)))}")
    return found


def main(argv: list[str]) -> int:
    mapping = Mapping()
    files = tracked_files(ROOT)
    if "--check" in argv:
        found = check(ROOT, mapping, files)
        print("\n".join(found) or "no old-style codes")
        return 1 if found else 0
    rewritten, moved = renumber(ROOT, mapping, files)
    print(f"renumbered: {rewritten} files rewritten, {moved} paths moved")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
