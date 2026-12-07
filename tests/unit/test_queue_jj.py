"""The queue runner's jj mechanics on temporary repositories: its checkouts are colocated jj clones
(vcs.runner_clone), a batch is one `jj new` merge change per lane (merge_queue), generated files are settled on the
merge change, a source conflict becomes a resolve task (a conflicted change in the main jj repo).  The runner end to
end in this mode is test_queue_runner and test_queue_v2 (their QueueRepo checkouts are runner clones too)."""

import os
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.join(os.path.dirname(os.path.dirname(HERE)), "tools")
sys.path[:0] = [TOOLS, os.path.join(TOOLS, "coord")]
import merge_queue  # noqa: E402
import vcs  # noqa: E402

GOLDENS = "tests/charmc/goldens.txt"


def run(cwd, *argv):
    done = subprocess.run(argv, cwd=cwd, capture_output=True, text=True, check=False)
    if done.returncode != 0:
        raise AssertionError(f"{' '.join(argv)}: {done.stderr}")
    return done.stdout


@unittest.skipUnless(shutil.which("jj"), "jj is not installed")
class JjQueueTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.top = os.path.realpath(tmp.name)
        self.origin = os.path.join(self.top, "origin.git")
        self.main = os.path.join(self.top, "main")
        run(self.top, "git", "init", "-q", "--bare", "-b", "master", self.origin)
        run(self.top, "git", "clone", "-q", self.origin, self.main)
        for key, value in (("user.name", "t"), ("user.email", "t@example.com")):
            run(self.main, "git", "config", key, value)
        self.write("base.txt", "base\n")
        self.write(GOLDENS, "g\n")
        self.write("docs/decisions.md", "# Decisions\n")
        run(self.main, "git", "add", "-A")
        run(self.main, "git", "commit", "-q", "-m", "base")
        run(self.main, "git", "push", "-q", "origin", "HEAD:master")
        self.queue = os.path.join(self.top, "charmi-queue")
        self.assertTrue(vcs.runner_clone(self.queue, "origin/master", self.main))

    def write(self, name, text, root=None):
        path = os.path.join(root or self.main, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)

    def lane(self, name, files, base="origin/master"):
        run(self.main, "git", "fetch", "-q", "origin")
        run(self.main, "git", "checkout", "-q", "-B", name, base)
        for path, text in files.items():
            self.write(path, text)
        run(self.main, "git", "add", "-A")
        run(self.main, "git", "commit", "-q", "-m", name)
        run(self.main, "git", "push", "-q", "-f", "origin", name)

    def merge(self, *lanes):
        run(self.queue, "git", "fetch", "-q", "origin")
        return merge_queue.merge_lanes(self.queue, "origin/master", [f"origin/{x}" for x in lanes])

    def show(self, path):
        return run(self.queue, "git", "show", f"HEAD:{path}")

    def test_the_runner_clone_is_colocated_jj_and_tracks_no_build_output(self):
        self.assertTrue(os.path.isdir(os.path.join(self.queue, ".jj")))
        self.write("build/out.o", "x", root=self.queue)
        self.assertNotIn("build/out.o", run(self.queue, "jj", "status"))
        self.assertEqual(run(self.queue, "git", "remote", "get-url", "origin").strip(), self.origin)

    def test_a_clean_batch_is_one_merge_per_lane_on_the_first_parent_chain(self):
        self.lane("a", {"a.txt": "a\n"})
        self.lane("b", {"b.txt": "b\n"})
        _, merged, skipped = self.merge("a", "b")
        self.assertEqual((merged, skipped), (["origin/a", "origin/b"], []))
        subjects = run(self.queue, "git", "log", "--first-parent", "--merges", "--format=%s", "origin/master..HEAD")
        self.assertEqual(subjects.split("\n")[:2], ["Merge origin/b", "Merge origin/a"])
        self.assertEqual(run(self.queue, "git", "status", "--porcelain", "--untracked-files=no"), "")
        # the integ push is a plain git push of HEAD, as before
        run(self.queue, "git", "push", "-q", "origin", "HEAD:refs/heads/integ")

    def test_a_conflict_in_a_generated_file_is_settled_on_the_merge(self):
        self.lane("a", {GOLDENS: "a\n", "docs/decisions.md": "# Decisions\nA\n"})
        self.lane("b", {GOLDENS: "b\n", "docs/decisions.md": "# Decisions\nB\n", "b.txt": "b\n"})
        _, merged, skipped = self.merge("a", "b")
        self.assertEqual((merged, skipped), (["origin/a", "origin/b"], []))
        self.assertEqual(self.show(GOLDENS), "a\n")  # the batch's side; regen rewrites it
        self.assertEqual(self.show("docs/decisions.md"), "# Decisions\nA\nB\n")  # an append-only log: union
        self.assertEqual(run(self.queue, "jj", "log", "--no-graph", "-r", "conflicts()", "-T", "change_id"), "")

    def test_a_source_conflict_is_left_out_and_becomes_a_resolve_task(self):
        self.lane("a", {"base.txt": "a\n"})
        self.lane("b", {"b.txt": "b\n"})
        self.lane("master", {"base.txt": "trunk\n"})
        _, merged, skipped = self.merge("a", "b")
        self.assertEqual((merged, [ref for ref, _ in skipped]), (["origin/b"], ["origin/a"]))
        self.assertEqual(skipped[0][1], ["base.txt"])
        self.assertEqual(run(self.queue, "jj", "log", "--no-graph", "-r", "conflicts()", "-T", "change_id"), "")
        run(self.main, "jj", "git", "init", "--colocate", "--quiet")
        change = vcs.resolve_task("master@origin", "a@origin", "resolve: merge origin/a into master", self.main,
                                  fetch=("a", "master"))
        self.assertTrue(change)
        conflicted = run(self.main, "jj", "log", "--no-graph", "-r", f"conflicts() & {change}", "-T", "change_id")
        self.assertTrue(conflicted.startswith(change))
        self.assertIn("base.txt", run(self.main, "jj", "resolve", "--list", "-r", change))

    def test_a_stale_batch_takes_the_new_master_in_as_a_merge_change(self):
        self.lane("a", {"a.txt": "a\n", GOLDENS: "a\n"})
        self.merge("a")
        before = run(self.queue, "git", "rev-parse", "HEAD").strip()
        self.lane("master", {"m.txt": "m\n", GOLDENS: "m\n"})
        run(self.queue, "git", "fetch", "-q", "origin")
        trunk = run(self.queue, "git", "rev-parse", "origin/master").strip()
        commit, change, bad, clashed = merge_queue.jj_merge(self.queue, before, trunk, "Merge origin/master")
        self.assertEqual((bad, clashed), ([], True))
        merge_queue.jj_checkout(self.queue, commit)
        self.assertEqual(run(self.queue, "git", "rev-parse", "HEAD^1", "HEAD^2").split(), [before, trunk])
        self.assertTrue(os.path.exists(os.path.join(self.queue, "m.txt")))

    def test_the_gate_merges_a_moved_master_into_a_jj_batch(self):
        # 2026-12-07: rebase_auto tried `jj rebase` on a batch (immutable lane commits) and the gate refused it
        self.lane("a", {"a.txt": "a\n"})
        self.merge("a")
        self.lane("master", {"m.txt": "m\n"})
        script = os.path.join(TOOLS, "coord", "rebase_auto.sh")
        done = subprocess.run(["sh", script, "origin/master"], cwd=self.queue, capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stderr)
        trunk = run(self.queue, "git", "rev-parse", "origin/master").strip()
        self.assertEqual(run(self.queue, "git", "merge-base", "HEAD", trunk).strip(), trunk)
        self.assertEqual(run(self.queue, "git", "log", "-1", "--format=%s").strip(), "Merge origin/master")

    def test_master_is_pushed_only_as_a_fast_forward(self):
        self.lane("a", {"a.txt": "a\n"})
        self.merge("a")
        self.lane("master", {"m.txt": "m\n"})  # master moved: the batch is no longer a fast-forward of it
        refused = subprocess.run(["git", "push", "-q", "origin", "HEAD:master"], cwd=self.queue, capture_output=True,
                                 text=True, check=False)
        self.assertNotEqual(refused.returncode, 0)
        run(self.queue, "git", "fetch", "-q", "origin")
        self.merge("a")  # rebuilt on the new master: a fast-forward again
        run(self.queue, "git", "push", "-q", "origin", "HEAD:master")

    def test_a_restarted_runner_rebuilds_over_a_half_made_batch(self):
        self.lane("a", {"a.txt": "a\n"})
        self.merge("a")
        self.write("a.txt", "half-written\n", root=self.queue)  # killed mid-stage
        run(self.queue, "jj", "new", "--no-edit", "@", "-m", "stray")
        _, merged, _ = self.merge("a")
        self.assertEqual(merged, ["origin/a"])
        self.assertEqual(self.show("a.txt"), "a\n")
        heads = run(self.queue, "jj", "log", "--no-graph", "-r", "heads(mutable())", "-T", 'change_id ++ "\\n"')
        self.assertEqual(len(heads.split()), 1)  # the earlier batch and the stray change were abandoned


if __name__ == "__main__":
    unittest.main()
