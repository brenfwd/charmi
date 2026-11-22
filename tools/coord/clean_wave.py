#!/usr/bin/env python3
"""Post-wave branch, WIP-ref, and worktree cleanup (`./x clean-wave`, CLAUDE.md, D-2487).

Implements the mandatory safety checks from `CLAUDE.md` automatically:
1. Only selects branches whose tip is an ancestor of `--target` (default `origin/<trunk>`),
   OR whose `git cherry <target> <branch>` output has zero `+` lines (every commit is on master
   by patch ID).  Branches with any unmerged commit are kept and reported.
2. Archives `scratch/STATE.md` from merged worktrees into `~/.cache/charmi-tmp/state-archive/<wave>/`
   before removing clean worktrees.
3. Writes every deleted branch name and full SHA to `~/.cache/charmi-tmp/deleted-branches-<ts>.txt`
   BEFORE running `git push origin --delete <explicit-names...>`.
4. Never deletes a local branch whose own tip is not on the target (unpushed local commits), never removes a
   worktree with modified or untracked files, and, when no lane names are given, keeps branches that have a live
   worktree or a recent `wip/<lane>` snapshot (a lane that is still running).
5. Clears local `refs/wip/<lane>-head` and `refs/wip/<lane>-tree` markers for deleted `wip/<lane>` branches.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import shutil
import subprocess
import sys
import time

COORD_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(COORD_DIR))  # tools/, for `import trunk`
from trunk import ORIGIN_TRUNK  # noqa: E402
if COORD_DIR not in sys.path:
    sys.path.insert(0, COORD_DIR)
import worktrees  # noqa: E402  (shared worktree state and removal, also `./x worktrees`)

DEFAULT_ROOT = os.path.dirname(os.path.dirname(COORD_DIR))
PROTECTED = {"master", "main", "green", "HEAD", "integ", "queue", "wip/main", "wip/queue"}  # trunk-ok: old and new trunk
PROTECTED_PREFIXES = ("seed-",)
PUSH_BATCH = 20  # refs per `git push --delete`: one protected ref fails the whole push, so batches stay small
SNAPSHOT_GRACE_HOURS = 1.0  # charmi-wip-snapshot writes every 10 minutes while a lane runs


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


def is_protected(name: str) -> bool:
    return name in PROTECTED or name.startswith(PROTECTED_PREFIXES)


def queued_lanes() -> set[str]:
    """Lanes in the integration queue (`pending/` and `train/`): the queue runner still needs their branches."""
    base = os.environ.get("CHARMI_QUEUE_DIR") or os.path.expanduser("~/.local/share/charmi-coord/queue")
    lanes: set[str] = set()
    for kind in ("pending", "train"):
        folder = os.path.join(base, kind)
        for fname in os.listdir(folder) if os.path.isdir(folder) else []:
            try:
                with open(os.path.join(folder, fname), encoding="utf-8") as f:
                    lanes.add(json.load(f)["lane"])
            except (OSError, ValueError, KeyError):
                continue
    return lanes


def remote_branches(root: str, remote: str = "origin") -> dict[str, str]:
    p = _git(root, "for-each-ref", "--format=%(objectname) %(refname:short)", f"refs/remotes/{remote}", check=False)
    out: dict[str, str] = {}
    prefix = remote + "/"
    for line in p.stdout.splitlines():
        parts = line.strip().split(None, 1)
        if len(parts) != 2 or not parts[1].startswith(prefix):
            continue
        name = parts[1][len(prefix):]
        if is_protected(name):
            continue
        out[name] = parts[0]
    return out


def lane_of(branch: str) -> str:
    return branch[len("wip/"):] if branch.startswith("wip/") else branch


def live_worktrees(root: str) -> tuple[set[str], set[str]]:
    """The branch names checked out in a worktree, and the lane names of the `charmi-<lane>` worktree directories."""
    branches: set[str] = set()
    lanes: set[str] = set()
    out = _git(root, "worktree", "list", "--porcelain", check=False).stdout
    for line in out.splitlines():
        if line.startswith("worktree "):
            base = os.path.basename(line[len("worktree "):])
            if base.startswith("charmi-"):
                lanes.add(base[len("charmi-"):])
        elif line.startswith("branch refs/heads/"):
            branches.add(line[len("branch refs/heads/"):])
    return branches, lanes


def in_use_reason(root: str, name: str, branches: dict[str, str], worktrees: tuple[set[str], set[str]],
                  now: float, grace_hours: float) -> str:
    """Why the lane of remote branch `name` still looks live ("" when it does not): a worktree or a fresh snapshot."""
    wt_branches, wt_lanes = worktrees
    lane = lane_of(name)
    if name in wt_branches or lane in wt_branches or lane in wt_lanes:
        return "live worktree"
    snapshot = branches.get(f"wip/{lane}")
    if snapshot:
        stamp = _git(root, "log", "-1", "--format=%ct", snapshot, check=False).stdout.strip()
        if stamp.isdigit() and now - int(stamp) < grace_hours * 3600:
            return "recent wip snapshot"
    return ""


def plan_cleanup(root: str, target_ref: str = ORIGIN_TRUNK, remote: str = "origin",
                 only_names: list[str] | None = None, now: float | None = None,
                 grace_hours: float = SNAPSHOT_GRACE_HOURS,
                 ) -> tuple[list[tuple[str, str, str]], list[tuple[str, str, str]]]:
    """Return `(to_delete, to_keep)` where each entry is `(branch_name, sha, reason)`.

    Without `only_names` (sweep mode) a branch whose lane has a live worktree or a recent snapshot is kept."""
    now = time.time() if now is None else now
    target_sha = _git(root, "rev-parse", "--verify", f"{target_ref}^{{commit}}").stdout.strip()
    branches = remote_branches(root, remote=remote)
    if only_names:
        wanted = set(only_names) | {f"wip/{n}" for n in only_names}
        branches = {k: v for k, v in branches.items() if k in wanted}

    worktrees = live_worktrees(root)
    queued = queued_lanes()
    to_delete: list[tuple[str, str, str]] = []
    to_keep: list[tuple[str, str, str]] = []
    for name in sorted(branches):
        sha = branches[name]
        # For a wip/<lane> commit whose single uncommitted snapshot commit sits on top of a merged HEAD,
        # never delete it if its snapshot commit has `+` diff not on master (`is_merged_into` checks `sha` directly!).
        merged, why = is_merged_into(root, target_sha, sha)
        busy = "" if only_names or not merged else in_use_reason(root, name, branches, worktrees, now, grace_hours)
        if lane_of(name) in queued:
            to_keep.append((name, sha, "queued"))
        elif name.endswith("-phaseb") and not only_names:
            to_keep.append((name, sha, "phase-b branch (waits for a seed)"))
        elif busy:
            to_keep.append((name, sha, busy))
        elif merged:
            to_delete.append((name, sha, why))
        else:
            to_keep.append((name, sha, why))
    return to_delete, to_keep


def delete_remote_branches(root: str, remote: str, names: list[str]) -> tuple[list[str], list[tuple[str, str]]]:
    """Delete `names` on `remote` in batches; a refused batch is retried ref by ref.

    Returns `(deleted, [(name, git's reason)])`: a protected or otherwise refused ref never aborts the rest."""
    deleted: list[str] = []
    failed: list[tuple[str, str]] = []
    for i in range(0, len(names), PUSH_BATCH):
        batch = names[i:i + PUSH_BATCH]
        if _git(root, "push", remote, "--delete", *batch, check=False).returncode == 0:
            deleted += batch
            continue
        for name in batch:
            p = _git(root, "push", remote, "--delete", name, check=False)
            if p.returncode == 0:
                deleted.append(name)
            else:
                lines = [ln for ln in p.stderr.splitlines() if ln.strip()]
                failed.append((name, lines[-1].strip() if lines else f"exit {p.returncode}"))
    return deleted, failed


def local_branch_is_redundant(root: str, target_sha: str, name: str) -> bool:
    """True when local branch `name` is absent or its own tip is on the target (the remote tip was the one verified)."""
    p = _git(root, "rev-parse", "-q", "--verify", f"refs/heads/{name}^{{commit}}", check=False)
    return p.returncode != 0 or is_merged_into(root, target_sha, p.stdout.strip())[0]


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
        if lane in ("master", "main", "masterci", "o2", "p8", "libc"):  # trunk-ok: old and new trunk
            continue
        wt = os.path.join(parent, f"charmi-{lane}")
        if not os.path.isdir(wt) or os.path.abspath(wt) == os.path.abspath(root):
            continue
        tracked, untracked = worktrees.dirty_state(wt, ignore_untracked=False)
        if tracked or untracked:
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
            if worktrees.remove_worktree(root, worktrees.Worktree(wt)):
                continue
        removed.append(wt)
    return removed


def execute_cleanup(
    root: str,
    target_ref: str = ORIGIN_TRUNK,
    remote: str = "origin",
    only_names: list[str] | None = None,
    wave_label: str = "",
    log_dir: str = "",
    remove_worktrees: bool = True,
    dry_run: bool = False,
    grace_hours: float = SNAPSHOT_GRACE_HOURS,
) -> dict:
    if remote and not dry_run:
        _git(root, "fetch", "-q", "--prune", remote, check=False)
    target_sha = _git(root, "rev-parse", "--verify", f"{target_ref}^{{commit}}").stdout.strip()
    to_delete, to_keep = plan_cleanup(root, target_ref=target_ref, remote=remote, only_names=only_names,
                                       grace_hours=grace_hours)

    ts = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    wave = wave_label or ts
    base_tmp = log_dir or os.path.join(os.path.expanduser("~"), ".cache", "charmi-tmp")
    record_path = os.path.join(base_tmp, f"deleted-branches-{wave}.txt")
    archive_dir = os.path.join(base_tmp, "state-archive", wave)

    kept_local: list[str] = []
    failed_remote: list[tuple[str, str]] = []
    if to_delete and not dry_run:
        os.makedirs(base_tmp, exist_ok=True)
        with open(record_path, "a", encoding="utf-8") as f:
            for name, sha, why in to_delete:
                f.write(f"{sha} {name} ({why})\n")
        names, failed_remote = delete_remote_branches(root, remote, [name for name, _, _ in to_delete])
        for name in names:
            if name.startswith("wip/"):
                lane = name[len("wip/"):]
                _git(root, "update-ref", "-d", f"refs/wip/{lane}-head", check=False)
                _git(root, "update-ref", "-d", f"refs/wip/{lane}-tree", check=False)
            if local_branch_is_redundant(root, target_sha, name):
                _git(root, "branch", "-D", name, check=False)
            elif _git(root, "rev-parse", "-q", "--verify", f"refs/heads/{name}", check=False).returncode == 0:
                kept_local.append(name)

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
        "kept_local": kept_local,
        "failed": failed_remote,
        "record_path": record_path if to_delete else "",
    }


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--root", default="", help="repository root")
    ap.add_argument("--target", default=ORIGIN_TRUNK, help=f"merged target ref (default: {ORIGIN_TRUNK})")
    ap.add_argument("--remote", default="origin", help="remote name (default: origin)")
    ap.add_argument("--wave", default="", help="wave label for state archive & deleted-branches log")
    ap.add_argument("--grace-hours", type=float, default=SNAPSHOT_GRACE_HOURS,
                    help="sweep mode (no lane names): keep a lane whose wip/ snapshot is younger than this")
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
        grace_hours=args.grace_hours,
    )
    mode = " (dry-run)" if args.dry_run else ""
    print(f"clean-wave{mode}: {len(res['deleted'])} branch(es) redundant, {len(res['kept'])} kept, "
          f"{len(res['removed_worktrees'])} worktree(s) removed")
    for name, sha, why in res["deleted"]:
        print(f"  delete {name:28} {sha[:10]} ({why})")
    for name, sha, why in res["kept"]:
        print(f"  keep   {name:28} {sha[:10]} ({why})")
    for name in res["kept_local"]:
        print(f"  keep   {name:28} local branch has commits not on {args.target}")
    for name, reason in res["failed"]:
        print(f"  FAILED {name:28} {reason}")
    if res["record_path"] and not args.dry_run:
        print(f"  recorded in {res['record_path']}")
    return 1 if res["failed"] else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
