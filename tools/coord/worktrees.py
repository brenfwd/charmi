#!/usr/bin/env python3
"""`./x worktrees`: list every git worktree with its state, and `--prune` the ones that are finished.

A worktree is *merged* when its HEAD is an ancestor of the target (default `origin/<trunk>`), *dirty* when it has
tracked changes or untracked files other than under build/ and scratch/.  `--prune` removes merged clean worktrees
(and `git branch -d`s their branches), unlocks and removes merged locked `.claude/worktrees/agent-*` worktrees, with
`--unmerged-pushed` also removes unmerged worktrees whose branch is pushed (keeping the branch), then runs
`git worktree prune`.  It never touches a dirty worktree, the main checkout, the kept worktrees, or a worktree some
process has as its cwd, and it never deletes remote branches.  A merged worktree whose directory, .git file or
index changed within `--fresh-hours` (default 6) is *fresh*, a just-created lane with no commits yet, and is kept.
"""

from __future__ import annotations

import argparse
import glob
import os
import subprocess
import sys
import time

COORD_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(COORD_DIR))  # tools/, for `import trunk`
from trunk import ORIGIN_TRUNK  # noqa: E402
import vcs  # noqa: E402  (tools/vcs.py)
DEFAULT_ROOT = os.path.dirname(os.path.dirname(COORD_DIR))
KEEP_NAMES = ("charmi-queue", "charmi-masterci", "charmi-o2")  # queue runner, master-ci, the -O2 slot
IGNORED_UNTRACKED = ("build/", "scratch/")
AGENT_WORKTREE_MARK = os.sep + os.path.join(".claude", "worktrees", "agent-")
PROTECTED_BRANCHES = {"master", "main", "green"}  # trunk-ok: old and new trunk
FRESH_HOURS = 6  # a merged worktree touched this recently is a just-created lane, not a finished one
UNITS = ((86400, "d"), (3600, "h"), (60, "m"))


def git(cwd: str, *args: str) -> subprocess.CompletedProcess[str]:
    """Git worktree plumbing through tools/vcs.py (jj workspaces are not listed yet: phase 2 of the jj move)."""
    return vcs.git(cwd, *args)


class Worktree:
    def __init__(self, path: str):
        self.path = path
        self.head = ""
        self.branch = ""  # "" for a detached HEAD
        self.locked = False
        self.merged = False
        self.tracked_dirty = 0
        self.other_untracked: list[str] = []
        self.pushed = "-"  # yes / no / - (no branch)
        self.commit_time = 0
        self.missing = False  # the directory is gone (git worktree prune clears the entry)
        self.in_progress = ""  # a rebase, bisect, cherry-pick or merge under way
        self.fresh = False  # merged only because it has no commits yet, and touched recently

    @property
    def dirty(self) -> int:
        return self.tracked_dirty + len(self.other_untracked)

    @property
    def is_agent(self) -> bool:
        return AGENT_WORKTREE_MARK in self.path


def parse_worktree_list(porcelain: str) -> list[Worktree]:
    out: list[Worktree] = []
    for line in porcelain.splitlines():
        key, _, value = line.partition(" ")
        if key == "worktree":
            out.append(Worktree(value))
        elif not out:
            continue
        elif key == "HEAD":
            out[-1].head = value
        elif key == "branch":
            out[-1].branch = value.removeprefix("refs/heads/")
        elif key == "locked":
            out[-1].locked = True
    return out


def untracked_is_ignorable(path: str) -> bool:
    return path.startswith(IGNORED_UNTRACKED)


def dirty_state(wt_path: str, ignore_untracked: bool = True) -> tuple[int, list[str]]:
    """(count of tracked changes, untracked files that count as dirty).  Untracked build/ and scratch/ files are
    ignored when `ignore_untracked` (else every untracked file counts)."""
    p = git(wt_path, "--no-optional-locks", "status", "--porcelain", "--untracked-files=all")
    if p.returncode != 0:
        return 1, []
    tracked, untracked = 0, []
    for line in p.stdout.splitlines():
        status, path = line[:2], line[3:]
        if status == "??":
            if not (ignore_untracked and untracked_is_ignorable(path)):
                untracked.append(path)
        else:
            tracked += 1
    return tracked, untracked


def is_ancestor(root: str, commit: str, target: str) -> bool:
    return bool(commit) and git(root, "merge-base", "--is-ancestor", commit, target).returncode == 0


def rev(root: str, ref: str) -> str:
    p = git(root, "rev-parse", "-q", "--verify", f"{ref}^{{commit}}")
    return p.stdout.strip() if p.returncode == 0 else ""


IN_PROGRESS_MARKERS = ("rebase-merge", "rebase-apply", "BISECT_LOG", "CHERRY_PICK_HEAD", "MERGE_HEAD", "REVERT_HEAD")


def operation_in_progress(wt_path: str) -> str:
    git_dir = git(wt_path, "rev-parse", "--absolute-git-dir").stdout.strip()
    return next((m for m in IN_PROGRESS_MARKERS if os.path.exists(os.path.join(git_dir, m))), "")


def activity_time(wt_path: str) -> float:
    """Newest mtime of the worktree directory, its .git file and its index (0 when none can be read)."""
    git_dir = git(wt_path, "rev-parse", "--absolute-git-dir").stdout.strip()
    stamps = []
    for path in (wt_path, os.path.join(wt_path, ".git"), os.path.join(git_dir, "index")):
        try:
            stamps.append(os.stat(path).st_mtime)
        except OSError:
            continue
    return max(stamps, default=0.0)


def collect(root: str, target: str = ORIGIN_TRUNK, remote: str = "origin", now: float | None = None,
            fresh_hours: float = FRESH_HOURS) -> list[Worktree]:
    """Every worktree of the repository at `root` (the main checkout first) with its state filled in."""
    now = time.time() if now is None else now
    target_sha = rev(root, target)
    wts = parse_worktree_list(git(root, "worktree", "list", "--porcelain").stdout)
    for wt in wts:
        wt.merged = bool(target_sha) and is_ancestor(root, wt.head, target_sha)
        wt.missing = not os.path.isdir(wt.path)
        if not wt.missing:
            wt.tracked_dirty, wt.other_untracked = dirty_state(wt.path)
            wt.in_progress = operation_in_progress(wt.path)
            wt.fresh = wt.merged and now - activity_time(wt.path) < fresh_hours * 3600
        if wt.branch:
            remote_sha = rev(root, f"refs/remotes/{remote}/{wt.branch}")
            wt.pushed = "yes" if remote_sha and remote_sha == wt.head else "no"
        stamp = git(root, "log", "-1", "--format=%ct", wt.head).stdout.strip()
        wt.commit_time = int(stamp) if stamp.isdigit() else 0
    return wts


def process_cwds() -> list[str]:
    """The real cwd of every process we may read (`/proc/*/cwd`)."""
    cwds = []
    for link in glob.glob("/proc/[0-9]*/cwd"):
        try:
            cwds.append(os.path.realpath(os.readlink(link)))
        except OSError:
            continue
    return cwds


def cwd_user(wt_path: str, cwds: list[str]) -> bool:
    real = os.path.realpath(wt_path)
    return any(c == real or c.startswith(real + os.sep) for c in cwds)


def age(now: float, then: int) -> str:
    seconds = max(0, int(now - then))
    for size, unit in UNITS:
        if seconds >= size:
            return f"{seconds // size}{unit}"
    return f"{seconds}s"


def display_path(path: str, base: str) -> str:
    rel = os.path.relpath(path, base)
    return path if rel.startswith("..") else rel


def yes_no(flag: bool) -> str:
    return "yes" if flag else "no"


def table(wts: list[Worktree], base: str, now: float) -> list[str]:
    rows = [("PATH", "BRANCH", "MERGED", "FRESH", "DIRTY", "PUSHED", "LOCKED", "AGE")]
    for wt in wts:
        rows.append((display_path(wt.path, base), wt.branch or "(detached)", yes_no(wt.merged), "fresh" if wt.fresh else "-",
                     str(wt.dirty),
                     wt.pushed, yes_no(wt.locked), age(now, wt.commit_time)))
    widths = [max(len(r[i]) for r in rows) for i in range(len(rows[0]))]
    lines = ["  ".join(cell.ljust(w) for cell, w in zip(r, widths)).rstrip() for r in rows]
    clean_merged = sum(1 for wt in wts if wt.merged and not wt.dirty)
    dirty = sum(1 for wt in wts if wt.dirty)
    unmerged = sum(1 for wt in wts if not wt.merged)
    unpushed = sum(1 for wt in wts if not wt.merged and wt.pushed == "no")
    lines.append(f"{len(wts)} worktrees: {clean_merged} merged clean, {dirty} dirty, {unmerged} unmerged "
                 f"({unpushed} unpushed), {sum(1 for wt in wts if wt.locked)} locked")
    return lines


def keep_reason(wt: Worktree, main_path: str, keep: list[str], cwds: list[str]) -> str:
    """Why `wt` is never pruned ("" when it may be)."""
    real = os.path.realpath(wt.path)
    if real == os.path.realpath(main_path):
        return "main checkout"
    if os.path.basename(wt.path) in KEEP_NAMES:
        return "kept worktree"
    if any(real == os.path.realpath(k) or os.path.basename(wt.path) == k for k in keep):
        return "--keep"
    if cwd_user(wt.path, cwds):
        return "a process has it as cwd"
    return ""


def remove_worktree(root: str, wt: Worktree) -> str:
    """`git worktree remove --force` (unlocking a locked one first); "" on success, else git's error.  The caller has
    checked the worktree is clean; --force is for the ignorable untracked build/ and scratch/ files."""
    if wt.locked:
        git(root, "worktree", "unlock", wt.path)
    p = git(root, "worktree", "remove", "--force", wt.path)
    if p.returncode == 0:
        return ""
    if wt.locked:
        git(root, "worktree", "lock", wt.path)
    return (p.stderr.strip().splitlines() or ["git worktree remove failed"])[-1]


def prune_decision(wt: Worktree, unmerged_pushed: bool) -> tuple[str, str]:
    """("remove" | "remove-keep-branch" | "skip", reason) for a worktree that is not on the keep list."""
    if wt.missing:
        return "skip", "directory missing (git worktree prune clears it)"
    if wt.in_progress:
        return "skip", f"{wt.in_progress} in progress"
    if wt.tracked_dirty:
        return "skip", f"{wt.tracked_dirty} tracked change(s)"
    if wt.other_untracked:
        shown = ", ".join(wt.other_untracked[:3])
        return "skip", f"untracked outside build/ and scratch/: {shown}"
    if wt.fresh:
        return "skip", "fresh: no commits yet and touched recently (--fresh-hours)"
    if wt.locked and not (wt.is_agent and wt.merged):
        return "skip", "locked"
    if wt.merged:
        return "remove", "merged, clean"
    if not unmerged_pushed:
        return "skip", "unmerged (use --unmerged-pushed)"
    if not wt.branch:
        return "skip", "unmerged, detached HEAD"
    if wt.pushed != "yes":
        return "skip", "unmerged, branch not pushed"
    return "remove-keep-branch", "unmerged, branch pushed"


def prune(root: str, wts: list[Worktree], keep: list[str], unmerged_pushed: bool, dry_run: bool,
          cwds: list[str]) -> tuple[list[str], dict[str, int]]:
    lines: list[str] = []
    counts = {"removed": 0, "skipped": 0}
    main_path = wts[0].path
    for wt in wts:
        name = display_path(wt.path, os.path.dirname(os.path.abspath(main_path)))
        reason = keep_reason(wt, main_path, keep, cwds)
        action, why = ("skip", reason) if reason else prune_decision(wt, unmerged_pushed)
        if action != "skip" and not dry_run:
            err = remove_worktree(root, wt)
            if err:
                action, why = "skip", err
        if action == "skip":
            counts["skipped"] += 1
            lines.append(f"  skip    {name:36} {why}")
            continue
        counts["removed"] += 1
        verb = "would remove" if dry_run else "removed"
        note = ""
        if action == "remove" and wt.branch and wt.branch not in PROTECTED_BRANCHES:
            if dry_run:
                note = f"; would delete branch {wt.branch}"
            else:
                gone = vcs.branch_delete(wt.branch, root)
                note = f"; deleted branch {wt.branch}" if gone else f"; branch {wt.branch} kept (not fully merged)"
        lines.append(f"  {verb:7} {name:36} {why}{note}")
    if not dry_run:
        git(root, "worktree", "prune")
    return lines, counts


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--root", default="", help="repository root (any worktree of it)")
    ap.add_argument("--target", default=ORIGIN_TRUNK, help=f"merged target ref (default: {ORIGIN_TRUNK})")
    ap.add_argument("--prune", action="store_true", help="remove merged clean worktrees (and their branches)")
    ap.add_argument("--dry-run", action="store_true", help="with --prune: report only")
    ap.add_argument("--unmerged-pushed", action="store_true",
                    help="with --prune: also remove unmerged worktrees whose branch is pushed (the branch is kept)")
    ap.add_argument("--keep", nargs="+", action="extend", default=[], metavar="PATH",
                    help="with --prune: a worktree path or directory name never to remove")
    ap.add_argument("--fresh-hours", type=float, default=FRESH_HOURS,
                    help="with --prune: keep a merged worktree touched within this many hours (default: %(default)s)")
    args = ap.parse_args(argv)
    root = args.root or DEFAULT_ROOT
    now = time.time()
    wts = collect(root, args.target, now=now, fresh_hours=args.fresh_hours)
    if not args.prune:
        print("\n".join(table(wts, os.path.expanduser("~/source"), now)))
        return 0
    lines, counts = prune(root, wts, args.keep, args.unmerged_pushed, args.dry_run, process_cwds())
    mode = " (dry-run)" if args.dry_run else ""
    print(f"worktrees --prune{mode}: {counts['removed']} removed, {counts['skipped']} skipped")
    print("\n".join(lines))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
