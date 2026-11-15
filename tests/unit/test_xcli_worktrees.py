"""`./x worktrees` and `--prune` (tools/coord/worktrees.py) on a temporary repository with a worktree in each state.
No wall-clock assertions: the clock and the process cwds are injected."""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "tools", "coord"))

import clean_wave  # noqa: E402
import worktrees  # noqa: E402


def git(repo: str, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, text=True).stdout.strip()


def write(path: str, text: str) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)


class WorktreesTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = os.path.realpath(self._tmp.name)
        self.origin = os.path.join(self.base, "origin.git")
        self.main = os.path.join(self.base, "charmi")
        git(self.base, "init", "-q", "--bare", "-b", "master", self.origin)
        git(self.base, "init", "-q", "-b", "master", self.main)
        git(self.main, "config", "user.email", "t@example.com")
        git(self.main, "config", "user.name", "T")
        write(os.path.join(self.main, ".git", "info", "exclude"), ".claude/\n")
        git(self.main, "remote", "add", "origin", self.origin)
        write(os.path.join(self.main, "a.txt"), "a\n")
        git(self.main, "add", "a.txt")
        git(self.main, "commit", "-q", "-m", "init")
        git(self.main, "push", "-q", "-u", "origin", "master")

    def add(self, rel: str, branch: str, fresh: bool = False) -> str:
        """A worktree on a new branch; its mtimes are set old unless `fresh` (no sleeping: os.utime)."""
        path = os.path.join(self.base, rel)
        git(self.main, "worktree", "add", "-q", "-b", branch, path, "master")
        if not fresh:
            self.age(path)
        return path

    def age(self, path: str, hours: float = 48) -> None:
        git_dir = git(path, "rev-parse", "--absolute-git-dir")
        stamp = os.stat(path).st_mtime - hours * 3600
        for p in (path, os.path.join(path, ".git"), os.path.join(git_dir, "index")):
            if os.path.exists(p):
                os.utime(p, (stamp, stamp))

    def commit_in(self, path: str, name: str) -> None:
        write(os.path.join(path, name), name)
        git(path, "add", name)
        git(path, "-c", "user.email=t@example.com", "-c", "user.name=T", "commit", "-q", "-m", name)

    def prune(self, dry_run: bool = False, unmerged_pushed: bool = False, keep=(), cwds=()) -> str:
        wts = worktrees.collect(self.main)
        lines, _ = worktrees.prune(self.main, wts, list(keep), unmerged_pushed, dry_run, list(cwds))
        return "\n".join(lines)

    def exists(self, rel: str) -> bool:
        return os.path.isdir(os.path.join(self.base, rel))

    def branches(self) -> set[str]:
        return set(git(self.main, "branch", "--format=%(refname:short)").split())

    def build_states(self) -> None:
        self.add("charmi-merged", "merged")
        self.add("charmi-buildonly", "buildonly")
        write(os.path.join(self.base, "charmi-buildonly", "build", "o.bin"), "x")
        write(os.path.join(self.base, "charmi-buildonly", "scratch", "STATE.md"), "x")
        self.age(os.path.join(self.base, "charmi-buildonly"))
        dirty = self.add("charmi-dirty", "dirty")
        write(os.path.join(dirty, "a.txt"), "changed\n")
        stray = self.add("charmi-stray", "stray")
        write(os.path.join(stray, "stray.txt"), "x")
        agent = os.path.join(self.main, ".claude", "worktrees", "agent-1")
        git(self.main, "worktree", "add", "-q", "-b", "agent-1", agent, "master")
        self.age(agent)
        git(self.main, "worktree", "lock", agent)
        locked = self.add("charmi-locked", "locked")
        git(self.main, "worktree", "lock", locked)
        pushed = self.add("charmi-pushed", "pushed")
        self.commit_in(pushed, "p.txt")
        git(pushed, "push", "-q", "origin", "pushed")
        git(self.main, "fetch", "-q", "origin")
        unpushed = self.add("charmi-unpushed", "unpushed")
        self.commit_in(unpushed, "u.txt")
        self.add("charmi-queue", "queue")
        self.add("charmi-keepme", "keepme")
        self.add("charmi-busy", "busy")

    def test_table_columns_and_summary(self) -> None:
        self.build_states()
        wts = worktrees.collect(self.main)
        by = {os.path.basename(w.path): w for w in wts}
        self.assertTrue(by["charmi-merged"].merged and by["charmi-merged"].dirty == 0)
        self.assertEqual(by["charmi-dirty"].tracked_dirty, 1)
        self.assertEqual(by["charmi-stray"].other_untracked, ["stray.txt"])
        self.assertEqual(by["charmi-buildonly"].dirty, 0)
        self.assertTrue(by["charmi-locked"].locked)
        self.assertEqual((by["charmi-pushed"].merged, by["charmi-pushed"].pushed), (False, "yes"))
        self.assertEqual(by["charmi-unpushed"].pushed, "no")
        lines = worktrees.table(wts, self.base, now=by["charmi-pushed"].commit_time + 7200)
        pushed_row = next(ln for ln in lines if ln.startswith("charmi-pushed"))
        self.assertEqual(pushed_row.split(), ["charmi-pushed", "pushed", "no", "-", "0", "yes", "no", "2h"])
        self.assertRegex(lines[-1], r"^12 worktrees: \d+ merged clean, 2 dirty, 2 unmerged \(1 unpushed\), 2 locked$")

    def test_prune_removes_only_merged_clean(self) -> None:
        self.build_states()
        out = self.prune(keep=["charmi-keepme"], cwds=[os.path.join(self.base, "charmi-busy", "sub")])
        self.assertRegex(out, r"removed +charmi-merged")
        self.assertFalse(self.exists("charmi-merged"))
        self.assertFalse(self.exists("charmi-buildonly"))
        self.assertFalse(os.path.isdir(os.path.join(self.main, ".claude", "worktrees", "agent-1")))
        for kept in ("charmi-dirty", "charmi-stray", "charmi-locked", "charmi-pushed", "charmi-unpushed",
                     "charmi-queue", "charmi-keepme", "charmi-busy"):
            self.assertTrue(self.exists(kept), kept)
        self.assertRegex(out, r"skip +charmi-dirty +1 tracked change")
        self.assertRegex(out, r"skip +charmi-stray +untracked outside build/ and scratch/: stray.txt")
        self.assertRegex(out, r"skip +charmi-locked +locked")
        self.assertRegex(out, r"skip +charmi-busy +a process has it as cwd")
        self.assertRegex(out, r"skip +charmi-keepme +--keep")
        self.assertRegex(out, r"skip +charmi-queue +kept worktree")
        self.assertRegex(out, r"skip +charmi-pushed +unmerged")
        self.assertRegex(out, r"skip +charmi +main checkout")
        branches = self.branches()
        self.assertFalse({"merged", "buildonly", "agent-1"} & branches)
        self.assertTrue({"master", "dirty", "pushed", "unpushed", "locked"} <= branches)

    def test_unmerged_pushed_keeps_branch_and_skips_unpushed(self) -> None:
        self.build_states()
        out = self.prune(unmerged_pushed=True)
        self.assertFalse(self.exists("charmi-pushed"))
        self.assertIn("pushed", self.branches())
        self.assertTrue(self.exists("charmi-unpushed"))
        self.assertRegex(out, r"skip +charmi-unpushed +unmerged, branch not pushed")

    def test_missing_directory_and_rebase_in_progress_are_skipped(self) -> None:
        gone = self.add("charmi-gone", "gone")
        busy = self.add("charmi-rebasing", "rebasing")
        git_dir = git(busy, "rev-parse", "--absolute-git-dir")
        os.makedirs(os.path.join(git_dir, "rebase-merge"))
        os.rename(gone, gone + ".moved")
        out = self.prune()
        self.assertRegex(out, r"skip +charmi-gone +directory missing")
        self.assertRegex(out, r"skip +charmi-rebasing +rebase-merge in progress")
        self.assertTrue(self.exists("charmi-rebasing"))
        self.assertNotIn("gone", git(self.main, "worktree", "list"))

    def test_fresh_worktree_kept_and_old_merged_pruned(self) -> None:
        self.add("charmi-fresh", "fresh", fresh=True)
        self.add("charmi-old", "old")
        wts = worktrees.collect(self.main)
        by = {os.path.basename(w.path): w for w in wts}
        self.assertTrue(by["charmi-fresh"].fresh and not by["charmi-old"].fresh)
        lines = worktrees.table(wts, self.base, now=by["charmi-fresh"].commit_time)
        self.assertRegex(next(ln for ln in lines if ln.startswith("charmi-fresh")), r" yes +fresh ")
        out = self.prune()
        self.assertRegex(out, r"skip +charmi-fresh +fresh: no commits yet")
        self.assertTrue(self.exists("charmi-fresh"))
        self.assertFalse(self.exists("charmi-old"))
        self.age(os.path.join(self.base, "charmi-fresh"))
        self.assertRegex(self.prune(), r"removed +charmi-fresh")

    def test_untracked_new_file_kept_even_when_old(self) -> None:
        lane = self.add("charmi-newwork", "newwork")
        write(os.path.join(lane, "feature.py"), "x")
        self.age(lane)
        self.assertRegex(self.prune(), r"skip +charmi-newwork +untracked outside build/ and scratch/: feature.py")
        self.assertTrue(self.exists("charmi-newwork"))

    def test_dry_run_changes_nothing(self) -> None:
        self.build_states()
        before = git(self.main, "worktree", "list", "--porcelain")
        out = self.prune(dry_run=True, unmerged_pushed=True)
        self.assertRegex(out, r"would remove +charmi-merged +merged, clean; would delete branch merged")
        self.assertEqual(git(self.main, "worktree", "list", "--porcelain"), before)
        self.assertIn("merged", self.branches())

    def test_remote_branches_untouched(self) -> None:
        self.build_states()
        self.prune(unmerged_pushed=True)
        self.assertIn("pushed", git(self.origin, "branch", "--format=%(refname:short)").split())

    def test_clean_wave_refuses_any_untracked(self) -> None:
        self.add("charmi-lane", "lane")
        write(os.path.join(self.base, "charmi-lane", "build", "o.bin"), "x")
        target = git(self.main, "rev-parse", "origin/master")
        removed = clean_wave.archive_and_remove_worktrees(self.main, target, ["lane"], os.path.join(self.base, "arch"))
        self.assertEqual(removed, [])


if __name__ == "__main__":
    unittest.main()
