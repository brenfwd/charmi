"""tools/vcs.py and tools/coord/vcs.sh: every operation in a temp git repo and in a temp colocated jj repo."""

from __future__ import annotations

import os
import shutil
import signal
import subprocess
import tempfile
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
VCS_PY = os.path.join(ROOT, "tools", "vcs.py")
VCS_SH = os.path.join(ROOT, "tools", "coord", "vcs.sh")
needs_jj = unittest.skipUnless(shutil.which("jj"), "jj is not installed")

import sys  # noqa: E402

sys.path.insert(0, os.path.join(ROOT, "tools"))
import vcs  # noqa: E402


def write(d: str, name: str, text: str) -> None:
    full = os.path.join(d, name)
    os.makedirs(os.path.dirname(full), exist_ok=True)
    with open(full, "w", encoding="utf-8") as f:
        f.write(text)


class Cases:
    """Mixed into one TestCase per mode.  Layout: `remote` (bare, the origin), `main` (the checkout, on the
    trunk), both with one commit; every test gets fresh copies."""

    MODE = "git"

    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp(prefix="vcs-test-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        cfg = os.path.join(self.tmp, "jj.toml")
        write(self.tmp, "jj.toml", 'user.name = "t"\nuser.email = "t@t"\n')
        saved = dict(os.environ)
        self.addCleanup(lambda: (os.environ.clear(), os.environ.update(saved)))
        os.environ.update(GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t", GIT_COMMITTER_NAME="t",
                          GIT_COMMITTER_EMAIL="t@t", GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_SYSTEM="/dev/null",
                          JJ_CONFIG=cfg)
        os.environ.pop("CHARMI_VCS", None)
        self.trunk = vcs._trunk_names()[0]
        self.remote = os.path.join(self.tmp, "remote.git")
        self.main = os.path.join(self.tmp, "main")
        self.sh(self.tmp, "git", "init", "-q", "--bare", "-b", self.trunk, self.remote)
        self.sh(self.tmp, "git", "init", "-q", "-b", self.trunk, self.main)
        write(self.main, "a.txt", "a\n")
        self.sh(self.main, "git", "add", "-A")
        self.sh(self.main, "git", "commit", "-qm", "init")
        self.sh(self.main, "git", "remote", "add", "origin", self.remote)
        self.sh(self.main, "git", "push", "-q", "origin", self.trunk)
        self.sh(self.main, "git", "fetch", "-q", "origin")
        if self.MODE == "jj":
            self.sh(self.main, "jj", "git", "init", "--colocate")
        self.base = vcs.rev(self.trunk, self.main)

    def sh(self, cwd: str, *argv: str) -> str:
        return subprocess.run(argv, cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()

    def lane(self, name: str = "lane") -> str:
        """A worktree/workspace on a new branch `name` with one commit adding `name`.txt."""
        path = os.path.join(self.tmp, name)
        vcs.worktree_add(path, name, self.trunk, self.main)
        write(path, f"{name}.txt", "x\n")
        vcs.commit(f"add {name}", cwd=path)
        return path

    # --- detection and reads ---

    def test_kind_root_and_override(self) -> None:
        self.assertEqual(vcs.kind(self.main), self.MODE)
        sub = os.path.join(self.main, "d")
        os.makedirs(sub)
        self.assertEqual(vcs.root(sub), os.path.realpath(self.main))
        os.environ["CHARMI_VCS"] = "git"
        self.assertEqual(vcs.kind(self.main), "git")
        os.environ["CHARMI_VCS"] = "svn"
        with self.assertRaises(vcs.VcsError):
            vcs.kind(self.main)

    def test_worktree_commit_branch_head(self) -> None:
        path = self.lane()
        self.assertEqual(vcs.branch(path), "lane")
        self.assertEqual(vcs.main_checkout(path), os.path.realpath(self.main))
        tip = vcs.head(path)
        self.assertEqual(vcs.rev("lane", self.main), tip)
        self.assertEqual(vcs.rev("HEAD", path), tip)
        self.assertEqual(vcs.rev("HEAD^", path), self.base)
        self.assertEqual(vcs.rev("no-such-ref", path), "")
        self.assertTrue(vcs.is_ancestor(self.base, "HEAD", path))
        self.assertFalse(vcs.is_ancestor("HEAD", self.base, path))
        self.assertEqual(vcs.merge_base("HEAD", self.trunk, path), self.base)
        self.assertEqual(vcs.changed(self.trunk, "HEAD", path), ["lane.txt"])
        self.assertEqual(vcs.show("HEAD", "lane.txt", path), "x\n")
        self.assertIsNone(vcs.show(self.trunk, "lane.txt", path))
        self.assertTrue(vcs.has_branch("lane", path))
        self.assertEqual(vcs.git(path, "cat-file", "-t", tip).stdout.strip(), "commit")

    def test_status_and_commit_paths(self) -> None:
        path = self.lane()
        self.assertEqual(vcs.status(path), [])
        write(path, "one.txt", "1\n")
        write(path, "two.txt", "2\n")
        self.assertEqual(sorted(vcs.status(path)), ["one.txt", "two.txt"])
        vcs.commit("only one", ["one.txt"], path)
        self.assertEqual(vcs.changed("HEAD^", "HEAD", path, since_fork=False), ["one.txt"])
        self.assertEqual(vcs.status(path), ["two.txt"])
        self.assertEqual(vcs.rev("lane", self.main), vcs.head(path))

    def test_commit_refuses_session_trailer(self) -> None:
        path = self.lane()
        write(path, "b.txt", "b\n")
        before = vcs.head(path)
        with self.assertRaises(vcs.VcsError):
            vcs.commit("subject\n\nClaude-Session: https://x\n", cwd=path)
        self.assertEqual(vcs.head(path), before)

    def test_worktree_remove(self) -> None:
        path = self.lane()
        write(path, "dirty.txt", "d\n")
        with self.assertRaises(vcs.VcsError):
            vcs.worktree_remove(path, self.main)
        vcs.worktree_remove(path, self.main, force=True)
        self.assertFalse(os.path.exists(path))
        self.assertTrue(vcs.has_branch("lane", self.main))

    # --- remote ---

    def test_push_one_branch_and_fetch(self) -> None:
        path = self.lane()
        self.assertEqual(vcs.push("lane", "HEAD", path).returncode, 0)
        remote_tip = self.sh(self.remote, "git", "rev-parse", "lane")
        self.assertEqual(remote_tip, vcs.head(path))
        with self.assertRaises(vcs.VcsError):
            vcs.push("--all", cwd=path)
        self.assertTrue(vcs.fetch(path, "origin", "lane"))
        self.assertEqual(vcs.rev("origin/lane", path), remote_tip)
        self.assertEqual(vcs.push_delete(["lane"], path).returncode, 0)
        self.assertEqual(self.sh(self.remote, "git", "branch", "--list", "lane"), "")

    def test_merge_is_two_parent_and_leaves_checkouts_alone(self) -> None:
        path = self.lane()
        write(self.main, "dirty.txt", "user work\n")
        main_head = vcs.head(self.main)
        sha = vcs.merge(self.trunk, "lane", "Merge lane", self.main, set_branch=self.trunk)
        parents = vcs.git(self.main, "rev-list", "--parents", "-n1", sha).stdout.split()[1:]
        self.assertEqual(parents, [self.base, vcs.rev("lane", self.main)])
        self.assertEqual(vcs.git(self.main, "log", "-1", "--format=%s", sha).stdout.strip(), "Merge lane")
        self.assertEqual(vcs.rev(self.trunk, self.main), sha)
        with open(os.path.join(self.main, "dirty.txt"), encoding="utf-8") as f:
            self.assertEqual(f.read(), "user work\n")
        self.assertFalse(os.path.exists(os.path.join(self.main, "lane.txt")))
        if self.MODE == "jj":
            self.assertEqual(vcs.head(self.main), main_head)

    def two_lanes_editing_a(self) -> tuple[str, str]:
        path = self.lane()
        write(path, "a.txt", "lane\n")
        vcs.commit("lane edits a", cwd=path)
        other = self.lane("other")
        write(other, "a.txt", "other\n")
        vcs.commit("other edits a", cwd=other)
        return path, other

    def test_merge_conflict(self) -> None:
        self.two_lanes_editing_a()
        if self.MODE == "git":
            with self.assertRaises(vcs.VcsError):
                vcs.merge("lane", "other", "Merge other", self.main)
            self.assertEqual(vcs.conflicts(cwd=self.main), [])
            return
        sha = vcs.merge("lane", "other", "Merge other", self.main, set_branch="lane")  # kept, not aborted
        self.assertEqual(vcs.conflicts(cwd=self.main), [sha])
        self.assertEqual(vcs.rev("lane", self.main), sha)

    def test_rebase(self) -> None:
        path, other = self.two_lanes_editing_a()
        write(other, "b.txt", "b\n")
        vcs.commit("other adds b", cwd=other)
        first = vcs.rev("HEAD^", other)
        if self.MODE == "git":  # a conflict aborts and leaves the branch alone
            tip = vcs.head(other)
            self.assertFalse(vcs.rebase(first, "lane", other))
            self.assertEqual(vcs.head(other), tip)
            self.assertTrue(vcs.rebase(vcs.head(other), self.trunk, other))
            return
        self.assertTrue(vcs.rebase(first, "lane", other))  # always succeeds; the conflict is recorded
        self.assertTrue(vcs.conflicts(cwd=other))
        self.assertTrue(vcs.is_ancestor("lane", "other", other))

    def test_intent_described_first(self) -> None:
        path = os.path.join(self.tmp, "ws")
        vcs.worktree_add(path, "ws", self.trunk, self.main, intent="feat: the lane's intent")
        if self.MODE == "jj":
            self.assertEqual(self.sh(path, "jj", "log", "--no-graph", "-r", "@", "-T", "description").strip(),
                             "feat: the lane's intent")
        self.assertEqual(vcs.head(path) if self.MODE == "git" else vcs.rev("ws", path), self.base)

    def test_undo_and_op_log(self) -> None:
        path = self.lane()
        self.assertTrue(vcs.op_log(path))
        if self.MODE == "git":
            with self.assertRaises(vcs.VcsError):
                vcs.undo(path)
            return
        before = vcs.rev("lane", path)
        vcs.branch_delete("lane", path, force=True)
        self.assertFalse(vcs.has_branch("lane", path))
        vcs.undo(path)
        self.assertEqual(vcs.rev("lane", path), before)

    def test_fast_forward_carries_work_in_jj(self) -> None:
        path = self.lane()
        write(self.main, "wip.txt", "w\n")
        write(self.main, "a.txt", "edited\n")
        if self.MODE == "git":
            self.assertEqual(vcs.blocking_changes(self.main), ["a.txt"])
            return
        self.assertEqual(vcs.blocking_changes(self.main), [])
        self.assertTrue(vcs.fast_forward(vcs.head(path), self.main))
        self.assertEqual(vcs.rev(self.trunk, self.main), vcs.head(path))
        self.assertTrue(os.path.exists(os.path.join(self.main, "lane.txt")))
        with open(os.path.join(self.main, "a.txt"), encoding="utf-8") as f:
            self.assertEqual(f.read(), "edited\n")  # the working-copy change came along

    def put_main_on_side_branch(self) -> None:
        """What an agent's `jj new`/`git checkout` left behind: the main checkout on a lane branch."""
        if self.MODE == "git":
            self.sh(self.main, "git", "checkout", "-q", "-b", "side")
            return
        self.sh(self.main, "jj", "bookmark", "create", "side", "-r", "@")
        self.sh(self.main, "jj", "new", "side")

    def test_checkout_trunk_moves_a_change_free_checkout(self) -> None:
        self.put_main_on_side_branch()
        self.assertEqual(vcs.branch(self.main), "side")
        self.assertTrue(vcs.checkout_trunk(self.trunk, self.main))
        self.assertEqual(vcs.branch(self.main), self.trunk)

    def test_checkout_trunk_moves_a_detached_stale_checkout_and_attaches_git_head(self) -> None:
        self.put_main_on_side_branch()
        if self.MODE == "jj":  # @ is an empty change on an old bookmarked commit, git HEAD detached
            self.sh(self.main, "git", "checkout", "-q", "--detach")
        else:
            self.sh(self.main, "git", "checkout", "-q", "--detach", "side")
        self.assertTrue(vcs.checkout_trunk(self.trunk, self.main))
        self.assertEqual(vcs.branch(self.main), self.trunk)
        self.assertEqual(self.sh(self.main, "git", "symbolic-ref", "--short", "HEAD").strip(), self.trunk)

    def test_checkout_trunk_refuses_local_changes(self) -> None:
        self.put_main_on_side_branch()
        write(self.main, "a.txt", "edited\n")
        self.assertFalse(vcs.checkout_trunk(self.trunk, self.main))
        self.assertEqual(vcs.branch(self.main), "side")

    def test_fast_forward_to_a_commit_only_git_fetched(self) -> None:

        # 2026-12-07: the runner's after_landing fetched with plain git and jj did not know the new master yet
        other = os.path.join(self.tmp, "pusher")
        self.sh(self.tmp, "git", "clone", "-q", self.remote, other)
        write(other, "new.txt", "n\n")
        self.sh(other, "git", "add", "-A")
        self.sh(other, "git", "commit", "-qm", "new")
        self.sh(other, "git", "push", "-q", "origin", f"HEAD:{self.trunk}")
        self.sh(self.main, "git", "fetch", "-q", "origin")
        self.assertTrue(vcs.fast_forward(f"origin/{self.trunk}", self.main))
        self.assertTrue(os.path.exists(os.path.join(self.main, "new.txt")))

    def test_snapshot_clears_a_stale_index_lock(self) -> None:
        # watchman 4.9 + jj 0.47: a background snapshot left .git/index.lock; `jj st` then silently missed files
        if self.MODE == "git":
            return
        lock = os.path.join(vcs.git_dir(self.main), "index.lock")
        write(self.main, "seen.txt", "s\n")
        open(lock, "w").close()
        os.utime(lock, (0, 0))  # long stale
        vcs.snapshot(self.main)
        self.assertFalse(os.path.exists(lock))
        self.assertIn("seen.txt", self.sh(self.main, "jj", "diff", "--name-only", "--ignore-working-copy"))

    def test_snapshot_clears_a_stale_packed_refs_lock_and_owners_lock(self) -> None:
        # 2026-12-07: an empty packed-refs.lock kept reappearing in the main checkout and broke every jj op
        if self.MODE == "git":
            return
        gd = vcs.git_dir(self.main)
        locks = [os.path.join(gd, "packed-refs.lock"), os.path.join(gd, vcs.OWNERS_FILE + ".lock")]
        for lock in locks:
            open(lock, "w").close()
            os.utime(lock, (time.time() - 120, time.time() - 120))  # stale, but younger than LIVE_GIT_LOCK_SECONDS
        running, vcs._git_or_jj_running = vcs._git_or_jj_running, lambda: True
        self.addCleanup(setattr, vcs, "_git_or_jj_running", running)
        vcs.clear_stale_locks(self.main)
        self.assertTrue(os.path.exists(locks[0]))  # a live git may hold it
        self.assertFalse(os.path.exists(locks[1]))
        vcs._git_or_jj_running = lambda: False
        vcs.snapshot(self.main)
        self.assertFalse(os.path.exists(locks[0]))

    def test_clear_stale_locks_outside_a_repository_is_a_no_op(self) -> None:
        with tempfile.TemporaryDirectory() as bare:
            vcs.clear_stale_locks(bare)

    def test_stop_group_terminates_before_killing(self) -> None:
        # a SIGTERM lets git remove its lock files; the child here exits on it, so no SIGKILL (exit -15, not -9)
        proc = subprocess.Popen(["sleep", "60"], start_new_session=True)
        vcs.stop_group(proc, grace=5)
        self.assertEqual(proc.returncode, -signal.SIGTERM)

    def test_run_timeout_stops_the_child(self) -> None:
        with self.assertRaises(subprocess.TimeoutExpired):
            vcs._run(["sleep", "60"], timeout=0.2)

    def test_snapshot_fails_loudly_on_a_lock_it_may_not_remove(self) -> None:
        if self.MODE == "git":
            return
        lane = self.lane()
        self.sh(self.main, "jj", "new", "--ignore-working-copy", vcs.head(lane))  # @ moved: git HEAD must be reset
        lock = os.path.join(vcs.git_dir(self.main), "index.lock")
        open(lock, "w").close()  # fresh: someone may hold it
        sleep, vcs.time.sleep = vcs.time.sleep, lambda s: None
        self.addCleanup(setattr, vcs.time, "sleep", sleep)
        with self.assertRaises(vcs.VcsError):
            vcs.snapshot(self.main)
        self.assertTrue(os.path.exists(lock))

    def test_head_follows_a_plain_git_reset(self) -> None:
        # 2026-12-07: the runner resets its colocated checkout with git; head() must not report jj's stale @
        tip = vcs.head(self.lane())
        self.sh(self.main, "git", "reset", "-q", "--hard", tip)
        self.assertEqual(vcs.head(self.main), tip)
        self.sh(self.main, "git", "reset", "-q", "--hard", self.base)
        self.assertEqual(vcs.head(self.main), self.base)

    def test_fast_forward(self) -> None:
        path = self.lane()
        tip = vcs.head(path)
        self.assertTrue(vcs.fast_forward(tip, self.main))
        self.assertEqual(vcs.head(self.main), tip)
        self.assertTrue(os.path.exists(os.path.join(self.main, "lane.txt")))
        self.assertEqual(vcs.branch(self.main), self.trunk)
        self.assertTrue(vcs.fast_forward(self.base, self.main))  # an ancestor: already there
        self.assertEqual(vcs.head(self.main), tip)
        other = os.path.join(self.tmp, "other")
        vcs.worktree_add(other, "other", self.base, self.main)
        write(other, "o.txt", "o\n")
        self.assertFalse(vcs.fast_forward(vcs.commit("diverge", cwd=other), self.main))  # not a fast-forward

    def test_fast_forward_takes_a_detached_checkout_onto_the_branch(self) -> None:
        # 2026-12-07: a detached main checkout made `./x queue restart` refuse; clean, it is taken onto the trunk
        other = os.path.join(self.tmp, "pusher")
        self.sh(self.tmp, "git", "clone", "-q", self.remote, other)
        write(other, "new.txt", "n\n")
        self.sh(other, "git", "add", "-A")
        self.sh(other, "git", "commit", "-qm", "new")
        self.sh(other, "git", "push", "-q", "origin", f"HEAD:{self.trunk}")
        self.sh(self.main, "git", "fetch", "-q", "origin")
        self.sh(self.main, "git", "checkout", "-q", "--detach")
        if self.MODE == "jj":
            self.sh(self.main, "jj", "bookmark", "delete", self.trunk)
        self.assertEqual(vcs.branch(self.main), "")
        self.assertTrue(vcs.fast_forward(f"origin/{self.trunk}", self.main, self.trunk))
        self.assertEqual(vcs.branch(self.main), self.trunk)
        self.assertEqual(vcs.rev(self.trunk, self.main), vcs.rev(f"origin/{self.trunk}", self.main))
        self.assertTrue(os.path.exists(os.path.join(self.main, "new.txt")))

    def test_branch_delete(self) -> None:
        path = self.lane()
        vcs.worktree_remove(path, self.main)
        self.assertFalse(vcs.branch_delete("lane", self.main))  # unmerged
        self.assertTrue(vcs.has_branch("lane", self.main))
        self.assertTrue(vcs.branch_delete("lane", self.main, force=True))
        self.assertFalse(vcs.has_branch("lane", self.main))

    def test_git_worktree_for_tools(self) -> None:
        scratch = os.path.join(self.tmp, "scratch")
        self.assertTrue(vcs.git_worktree_add(scratch, self.trunk, self.main))
        self.assertEqual(vcs.git(scratch, "rev-parse", "HEAD").stdout.strip(), self.base)
        vcs.git_worktree_remove(scratch, self.main)
        self.assertFalse(os.path.exists(scratch))

    def test_plumbing_sees_the_checkouts_head(self) -> None:
        path = self.lane()
        self.assertEqual(vcs.git(path, "rev-parse", "HEAD").stdout.strip(), vcs.head(path))
        self.assertEqual(vcs.git(path, "rev-list", "--count", f"{self.trunk}..HEAD").stdout.strip(), "1")

    def test_rebase_whole_branch(self) -> None:
        path = self.lane()
        main_work = os.path.join(self.tmp, "trunkwork")
        vcs.worktree_add(main_work, "moved", self.trunk, self.main)
        write(main_work, "m.txt", "m\n")
        moved = vcs.commit("trunk moves", cwd=main_work)
        self.assertTrue(vcs.rebase("HEAD", moved, path))
        self.assertTrue(vcs.is_ancestor(moved, "lane", self.main))
        self.assertEqual(vcs.changed(moved, "lane", self.main), ["lane.txt"])

    # --- the shell side ---

    def test_shell_wrapper(self) -> None:
        path = self.lane()
        script = f'S={os.path.dirname(VCS_SH)}; . "$S/vcs.sh"; vcs kind; vcs branch; vcs rev HEAD; vcs changed {self.trunk}'
        out = self.sh(path, "sh", "-c", script).split("\n")
        self.assertEqual(out, [self.MODE, "lane", vcs.head(path), "lane.txt"])
        miss = subprocess.run(["python3", VCS_PY, "-C", path, "rev", "nope"], capture_output=True, text=True)
        self.assertEqual((miss.returncode, miss.stdout), (1, ""))
        ok = subprocess.run(["python3", VCS_PY, "-C", path, "is-ancestor", self.base, "HEAD"])
        self.assertEqual(ok.returncode, 0)

    def test_workspace_remove_refuses_unsaved_work(self) -> None:
        path = os.path.join(self.tmp, "lane")
        vcs.worktree_add(path, "lane", self.trunk, self.main)
        write(path, "new.txt", "unsnapshotted\n")  # no jj command ran in the workspace since
        with self.assertRaises(vcs.VcsError) as cm:
            vcs.workspace_remove("lane", self.main)
        self.assertIn("--force", str(cm.exception))
        self.assertTrue(os.path.isdir(path))
        vcs.workspace_remove("lane", self.main, force=True)
        self.assertFalse(os.path.exists(path))

    def test_workspace_remove_after_push(self) -> None:
        path = self.lane()
        write(path, "new.txt", "work\n")
        vcs.commit("lane work", cwd=path)
        vcs.push("lane", cwd=path)
        vcs.workspace_remove("lane", self.main)
        self.assertFalse(os.path.exists(path))
        self.assertEqual(vcs.show("lane", "new.txt", self.main), "work\n")  # kept on the branch

    def test_workspace_add_records_an_owner_and_refuses_a_second_live_one(self) -> None:
        path = os.path.join(self.tmp, "owned")
        self.assertEqual(vcs.workspace_add(path, "owned", self.trunk, "agent-a", self.main), "agent-a")
        self.assertTrue(os.path.isdir(path))
        self.assertEqual(vcs.workspace_owner(path, self.main), "agent-a")
        vcs.workspace_add(path, "owned", self.trunk, "agent-a", self.main)  # the owner again: idempotent
        with self.assertRaises(vcs.VcsError) as cm:
            vcs.workspace_add(path, "owned", self.trunk, "agent-b", self.main)
        self.assertIn("agent-a", str(cm.exception))

    def test_workspace_remove_clears_the_owner(self) -> None:
        path = os.path.join(self.tmp, "owned")
        vcs.workspace_add(path, "owned", self.trunk, "agent-a", self.main)
        vcs.workspace_remove("owned", self.main, force=True)
        self.assertEqual(vcs.workspace_owner(path, self.main), "")
        vcs.workspace_add(path, "owned", self.trunk, "agent-b", self.main)
        self.assertEqual(vcs.workspace_owner(path, self.main), "agent-b")

    def test_workspace_add_cli_takes_a_jj_revset_base(self) -> None:
        # 2026-12-07: `vcs.py workspace-add PATH BRANCH master@origin` failed with "a value is required for --revision"
        path = os.path.join(self.tmp, "cli-ws")
        base = f"{self.trunk}@origin" if self.MODE == "jj" else f"origin/{self.trunk}"
        done = subprocess.run(["python3", VCS_PY, "-C", self.main, "workspace-add", path, "cli-ws", base, "--owner", "agent-a"],
                              capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(vcs.rev("cli-ws", self.main), vcs.rev(f"origin/{self.trunk}", self.main))
        bad = subprocess.run(["python3", VCS_PY, "-C", self.main, "workspace-add", os.path.join(self.tmp, "x"), "x", "nope@nowhere"],
                             capture_output=True, text=True)
        self.assertNotEqual(bad.returncode, 0)
        self.assertIn("names no commit" if self.MODE == "jj" else "invalid reference", bad.stdout + bad.stderr)

    def main_state(self) -> tuple[str, str, str]:
        """What `workspace-add` must not touch: the main checkout's git HEAD, current branch, and jj @."""
        at = self.sh(self.main, "jj", "log", "--no-graph", "-r", "@", "-T", "commit_id") if self.MODE == "jj" else ""
        return (self.sh(self.main, "git", "rev-parse", "HEAD"), vcs.branch(self.main), at)

    def test_workspace_add_leaves_the_invoking_checkout_alone(self) -> None:
        before = self.main_state()
        path = os.path.join(self.tmp, "side")
        base = f"{self.trunk}@origin" if self.MODE == "jj" else f"origin/{self.trunk}"
        done = subprocess.run(["python3", VCS_PY, "-C", self.main, "workspace-add", path, "side", base],
                              capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.main_state(), before)
        self.assertEqual(vcs.branch(path), "side")

    def test_every_entry_point_clears_a_stale_lock_and_logs_it(self) -> None:
        log = os.path.join(self.tmp, "stale-locks.log")
        os.environ["CHARMI_STALE_LOCK_LOG"] = log
        lock = os.path.join(vcs.git_dir(self.main), "packed-refs.lock")
        for op in ("workspace-add", "workspace-remove", "snapshot"):
            write(os.path.dirname(lock), "packed-refs.lock", "")
            os.utime(lock, (1, 1))
            subprocess.run(["python3", VCS_PY, "-C", self.main, op, *(["nonesuch"] if op == "workspace-remove" else
                           [os.path.join(self.tmp, "w"), "w"] if op == "workspace-add" else [])],
                           capture_output=True, text=True)
            self.assertFalse(os.path.exists(lock), op)
        with open(log, encoding="utf-8") as f:
            self.assertEqual(f.read().count("packed-refs.lock"), 3)

    def test_a_dead_pid_owner_does_not_block(self) -> None:
        path = os.path.join(self.tmp, "owned")
        gone = subprocess.Popen(["true"])
        gone.wait()
        vcs.workspace_add(path, "owned", self.trunk, str(gone.pid), self.main)
        vcs.workspace_remove("owned", self.main, force=True)
        with vcs._owners(self.main) as table:
            table[os.path.realpath(path)] = str(gone.pid)  # a crashed owner left its claim
        self.assertEqual(vcs.workspace_owner(path, self.main), "")
        self.assertEqual(vcs.workspace_add(path, "owned", self.trunk, "agent-b", self.main), "agent-b")


class GitTests(Cases, unittest.TestCase):
    MODE = "git"


@needs_jj
class JJTests(Cases, unittest.TestCase):
    MODE = "jj"


if __name__ == "__main__":
    unittest.main()
