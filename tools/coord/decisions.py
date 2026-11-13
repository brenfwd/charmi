#!/usr/bin/env python3
"""Conflict-free unassigned decision notes (`docs/decisions/unassigned/<slug>.md`, D-2487).

Parallel lanes can draft decision entries in `docs/decisions/unassigned/<slug>.md` with
placeholder `D-XXXX` (or `D-TBD`) instead of contending on the tail of `docs/decisions.md`
and colliding on reserved `D-NNNN` blocks:

    ./x decision new my-feature "Short title of decision"
    ./x decision next-id
    ./x decision assign [--commit]
"""

from __future__ import annotations

import argparse
import datetime as dt
import os
import re
import subprocess
import sys

COORD_DIR = os.path.dirname(os.path.abspath(__file__))
DEFAULT_ROOT = os.path.dirname(os.path.dirname(COORD_DIR))
DECISION_ID_RE = re.compile(r"\bD-(\d{3,5})\b")
PLACEHOLDER_RE = re.compile(r"\bD-(?:XXXX|TBD)\b")


def highest_decision_id(decisions_path: str) -> int:
    if not os.path.isfile(decisions_path):
        return 0
    with open(decisions_path, encoding="utf-8") as f:
        text = f.read()
    nums = [int(m.group(1)) for m in DECISION_ID_RE.finditer(text)]
    return max(nums) if nums else 0


def unassigned_files(root: str) -> list[str]:
    udir = os.path.join(root, "docs", "decisions", "unassigned")
    if not os.path.isdir(udir):
        return []
    out: list[str] = []
    for name in sorted(os.listdir(udir)):
        if not name.endswith(".md") or name.startswith(".") or name.lower() == "readme.md":
            continue
        full = os.path.join(udir, name)
        if os.path.isfile(full):
            out.append(full)
    return out


def create_note(root: str, slug: str, title: str) -> str:
    clean = re.sub(r"[^a-zA-Z0-9._-]+", "-", slug.strip()).strip("-")
    if not clean:
        raise ValueError("slug must not be empty")
    if clean.endswith(".md"):
        clean = clean[:-3]
    udir = os.path.join(root, "docs", "decisions", "unassigned")
    os.makedirs(udir, exist_ok=True)
    path = os.path.join(udir, f"{clean}.md")
    if os.path.exists(path):
        raise FileExistsError(f"already exists: {path}")
    today = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d")
    with open(path, "w", encoding="utf-8") as f:
        f.write(f"### D-XXXX: {title.strip()} ({today})\n\n")
    return path


def assign_unassigned(root: str, commit: bool = False) -> list[tuple[str, list[str]]]:
    """Assign sequential `D-NNNN` IDs to every file in `docs/decisions/unassigned/*.md` and append to `docs/decisions.md`."""
    files = unassigned_files(root)
    if not files:
        return []
    decisions_path = os.path.join(root, "docs", "decisions.md")
    cur_id = highest_decision_id(decisions_path)
    existing = ""
    if os.path.isfile(decisions_path):
        with open(decisions_path, encoding="utf-8") as f:
            existing = f.read()

    assigned: list[tuple[str, list[str]]] = []
    appended_blocks: list[str] = []

    for path in files:
        with open(path, encoding="utf-8") as f:
            raw = f.read().strip()
        if not raw:
            os.unlink(path)
            continue
        ids_for_file: list[str] = []

        def _repl(_m: re.Match[str]) -> str:
            nonlocal cur_id
            cur_id += 1
            did = f"D-{cur_id}"
            ids_for_file.append(did)
            return did

        rendered = PLACEHOLDER_RE.sub(_repl, raw)
        if not ids_for_file and not DECISION_ID_RE.search(rendered.splitlines()[0]):
            cur_id += 1
            did = f"D-{cur_id}"
            ids_for_file.append(did)
            lines = rendered.splitlines()
            if lines[0].startswith("### "):
                lines[0] = f"### {did}: " + lines[0][4:]
            else:
                lines.insert(0, f"### {did}: {os.path.basename(path)[:-3]}")
            rendered = "\n".join(lines)
        appended_blocks.append(rendered)
        assigned.append((os.path.relpath(path, root), ids_for_file))

    if appended_blocks:
        sep = "\n\n" if existing and not existing.endswith("\n\n") else ("" if not existing else "")
        if existing and existing.endswith("\n") and not existing.endswith("\n\n"):
            sep = "\n"
        new_text = existing + sep + "\n\n".join(appended_blocks) + "\n"
        os.makedirs(os.path.dirname(decisions_path), exist_ok=True)
        with open(decisions_path, "w", encoding="utf-8") as f:
            f.write(new_text)
        for path in files:
            if os.path.exists(path):
                os.unlink(path)

    if assigned and os.path.exists(os.path.join(root, ".git")):
        subprocess.run(["git", "add", "--", "docs/decisions.md"], cwd=root, check=False)
        udir = os.path.join(root, "docs", "decisions", "unassigned")
        if os.path.exists(udir) or True:
            subprocess.run(["git", "add", "-A", "--", "docs/decisions/unassigned"], cwd=root, check=False)
        if commit:
            summary = ", ".join(i for _, ids in assigned for i in ids) or "decisions"
            subprocess.run(["git", "commit", "-qm", f"docs: assign {summary} in docs/decisions.md"], cwd=root, check=True)
    return assigned


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--root", default="", help="repository root (default: git toplevel or repo root)")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_new = sub.add_parser("new", help="create docs/decisions/unassigned/<slug>.md")
    p_new.add_argument("slug")
    p_new.add_argument("title")

    sub.add_parser("next-id", help="print the next available D-NNNN decision ID")

    p_assign = sub.add_parser("assign", help="number docs/decisions/unassigned/*.md and append to docs/decisions.md")
    p_assign.add_argument("--commit", action="store_true", help="commit the assigned decisions")

    args = ap.parse_args(argv)
    root = args.root
    if not root:
        p = subprocess.run(["git", "rev-parse", "--show-toplevel"], capture_output=True, text=True)
        root = p.stdout.strip() if p.returncode == 0 and p.stdout.strip() else DEFAULT_ROOT

    if args.cmd == "next-id":
        nxt = highest_decision_id(os.path.join(root, "docs", "decisions.md")) + 1
        print(f"D-{nxt}")
        return 0
    if args.cmd == "new":
        try:
            created = create_note(root, args.slug, args.title)
        except (ValueError, FileExistsError) as e:
            print(f"decisions.py: {e}", file=sys.stderr)
            return 2
        print(os.path.relpath(created, root))
        return 0
    if args.cmd == "assign":
        assigned = assign_unassigned(root, commit=args.commit)
        if not assigned:
            print("decisions: no unassigned notes")
            return 0
        for rel, ids in assigned:
            print(f"decisions: {rel} -> {', '.join(ids)}")
        return 0
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
