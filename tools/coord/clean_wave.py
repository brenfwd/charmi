#!/usr/bin/env python3
"""Post-wave branch, WIP-ref, and worktree cleanup (`./x clean-wave`, CLAUDE.md, D-2487).

Implements the mandatory safety checks from `CLAUDE.md` automatically:
1. Only selects branches whose tip is an ancestor of `--target` (default `origin/master`),
   OR whose `git cherry <target> <branch>` output has zero `+` lines (every commit is on master
   by patch ID).  Branches with any unmerged commit are kept and reported.
2. Archives `scratch/STATE.md` from merged worktrees into `~/.cache/charmi-tmp/state-archive/<wave>/`
   before removing clean worktrees.
3. Writes every deleted branch name and full SHA to `~/.cache/charmi-tmp/deleted-branches-<ts>.txt`
   BEFORE running `git push origin --delete <explicit-names...>`.
4. Clears local `refs/wip/<lane>-head` and `refs/wip/<lane>-tree` markers for deleted `wip/<lane>` branches.
"""

from __future__ import annotations

import argparse
import datetime as dt
import os
import shutil
import subprocess
import sys

COORD_DIR = os.path.dirname(os.path.abspath(__file__))
DEFAULT_ROOT = os.path.dirname(os.path.dirname(COORD_DIR))
PROTECTED = {"master", "main", "green", "HEAD"}


def _git(root: str, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", *args], cwd=root, capture_output=True, text=True, check=check)


def is_merged_into(root: str, target_sha: str, branch_sha: str) -> tuple[bool, str]:
    """Return `(True, reason)` iff `branch_sha` is an ancestor of `target_sha` or patch-equivalent via `git cherry`."""
    if _git(root, "merge-base", "--is-ancestor", branch_sha, target_sha, check=False).returncode == 0:
        return True, "ancestor"
    cherry = _git(root, "cherry", target_sha, branch_sha, check=False)
    if cherry.returncode != 0:
        return False, "cherry-error"
    lines = [ln for ln in cherry.stdout.splitlines() if ln.strip()]
    if not lines:
        return True, "empty"
    if all(ln.startswith("- ") for ln in lines):
        return True, "patch-id"
    plus_count = sum(1 for ln in lines if ln.startswith("+ "))
    return False, f"{plus_count} unmerged commit(s)"


def remote_branches(root: str, remote: str = "origin") -> dict[str, str]:
    p = _git(root, "for-each-ref", "--format=%(objectname) %(refname:short)", f"refs/remotes/{remote}", check=False)
    out: dict[str, str] = {}
    prefix = remote + "/"
    for line in p.stdout.splitlines():
        parts = line.strip().split(None, 1)
        if len(parts) != 2 or not parts[1].startswith(prefix):
            continue
        name = parts[1][len(prefix):]
        if name in PROTECTED:
            continue
        out[name] = parts[0]
    return out


def plan_cleanup(root: str, target_ref: str = "origin/master", remote: str = "origin",
                 only_names: list[str] | None = None) -> tuple[list[tuple[str, str, str]], list[tuple[str, str, str]]]:
    """Return `(to_delete, to_keep)` where each entry is `(branch_name, sha, reason)`."""
    target_sha = _git(root, "rev-parse", "--verify", f"{target_ref}^{{commit}}").stdout.strip()
    branches = remote_branches(root, remote=remote)
    if only_names:
        wanted = set(only_names) | {f"wip/{n}" for n in only_names}
        branches = {k: v for k, v in branches.items() if k in wanted}

    to_delete: list[tuple[str, str, str]] = []
    to_keep: list[tuple[str, str, str]] = []
    for name in sorted(branches):
        sha = branches[name]
        # For a wip/<lane> commit whose single uncommitted snapshot commit sits on top of a merged HEAD,
        # never delete it if its snapshot commit has `+` diff not on master (`is_merged_into` checks `sha` directly!).
        merged, why = is_merged_into(root, target_sha, sha)
        if merged:
            to_delete.append((name, sha, why))
        else:
            to_keep.append((name, sha, why))
    return to_delete, to_keep


def archive_and_remove_worktrees(
    root: str,
    target_sha: str,
    lanes: list[str],
    archive_dir: str,
    dry_run: bool = False,
) -> list[str]:
    parent = os.path.dirname(os.path.abspath(root))
    removed: list[str] = []
    for lane in lanes:
        if lane in ("master", "main", "masterci", "o2", "p8", "libc"):
            continue
        wt = os.path.join(parent, f"charmi-{lane}")
        if not os.path.isdir(wt) or os.path.abspath(wt) == os.path.abspath(root):
            continue
        dirty = _git(wt, "status", "--porcelain", "--untracked-files=no", check=False)
        if dirty.returncode != 0 or dirty.stdout.strip():
            continue
        wt_head = _git(wt, "rev-parse", "HEAD", check=False).stdout.strip()
        if not wt_head:
            continue
        merged, _ = is_merged_into(root, target_sha, wt_head)
        if not merged:
            continue
        state_file = os.path.join(wt, "scratch", "STATE.md")
        if os.path.isfile(state_file) and not dry_run:
            os.makedirs(archive_dir, exist_ok=True)
            shutil.copy2(state_file, os.path.join(archive_dir, f"{lane}-STATE.md"))
        if not dry_run:
            r = _git(root, "worktree", "remove", "--force", wt, check=False)
            if r.returncode != 0:
                continue
        removed.append(wt)
    return removed


def execute_cleanup(
    root: str,
    target_ref: str = "origin/master",
    remote: str = "origin",
    only_names: list[str] | None = None,
    wave_label: str = "",
    log_dir: str = "",
    remove_worktrees: bool = True,
    dry_run: bool = False,
) -> dict:
    if remote and not dry_run:
        _git(root, "fetch", "-q", "--prune", remote, check=False)
    target_sha = _git(root, "rev-parse", "--verify", f"{target_ref}^{{commit}}").stdout.strip()
    to_delete, to_keep = plan_cleanup(root, target_ref=target_ref, remote=remote, only_names=only_names)

    ts = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    wave = wave_label or ts
    base_tmp = log_dir or os.path.join(os.path.expanduser("~"), ".cache", "charmi-tmp")
    record_path = os.path.join(base_tmp, f"deleted-branches-{wave}.txt")
    archive_dir = os.path.join(base_tmp, "state-archive", wave)

    if to_delete and not dry_run:
        os.makedirs(base_tmp, exist_ok=True)
        with open(record_path, "a", encoding="utf-8") as f:
            for name, sha, why in to_delete:
                f.write(f"{sha} {name} ({why})\n")
        names = [name for name, _, _ in to_delete]
        _git(root, "push", remote, "--delete", *names, check=True)
        for name in names:
            if name.startswith("wip/"):
                lane = name[len("wip/"):]
                _git(root, "update-ref", "-d", f"refs/wip/{lane}-head", check=False)
                _git(root, "update-ref", "-d", f"refs/wip/{lane}-tree", check=False)
            _git(root, "branch", "-D", name, check=False)

    lane_candidates = sorted({
        (name[4:] if name.startswith("wip/") else name)
        for name, _, _ in to_delete
    } | set(only_names or []))
    removed_wts: list[str] = []
    if remove_worktrees and lane_candidates:
        removed_wts = archive_and_remove_worktrees(root, target_sha, lane_candidates, archive_dir, dry_run=dry_run)

    return {
        "deleted": to_delete,
        "kept": to_keep,
        "removed_worktrees": removed_wts,
        "record_path": record_path if to_delete else "",
    }


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--root", default="", help="repository root")
    ap.add_argument("--target", default="origin/master", help="merged target ref (default: origin/master)")
    ap.add_argument("--remote", default="origin", help="remote name (default: origin)")
    ap.add_argument("--wave", default="", help="wave label for state archive & deleted-branches log")
    ap.add_argument("--no-worktrees", action="store_true", help="do not remove clean merged worktrees")
    ap.add_argument("--dry-run", action="store_true", help="report what would be deleted without deleting")
    ap.add_argument("lanes", nargs="*", help="optional lane names to restrict cleanup to")
    args = ap.parse_args(argv)

    root = args.root
    if not root:
        p = subprocess.run(["git", "rev-parse", "--show-toplevel"], capture_output=True, text=True)
        root = p.stdout.strip() if p.returncode == 0 and p.stdout.strip() else DEFAULT_ROOT

    res = execute_cleanup(
        root,
        target_ref=args.target,
        remote=args.remote,
        only_names=args.lanes or None,
        wave_label=args.wave,
        remove_worktrees=not args.no_worktrees,
        dry_run=args.dry_run,
    )
    mode = " (dry-run)" if args.dry_run else ""
    print(f"clean-wave{mode}: {len(res['deleted'])} branch(es) redundant, {len(res['kept'])} kept, "
          f"{len(res['removed_worktrees'])} worktree(s) removed")
    for name, sha, why in res["deleted"]:
        print(f"  delete {name:28} {sha[:10]} ({why})")
    for name, sha, why in res["kept"]:
        print(f"  keep   {name:28} {sha[:10]} ({why})")
    if res["record_path"] and not args.dry_run:
        print(f"  recorded in {res['record_path']}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
