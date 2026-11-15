"""tools/coord/queue_runner.py (./x queue add | run | list): lanes land batch by batch; a lane that conflicts or
breaks the cheap checks or the gate is bounced alone, a lane built on it goes with it, and the rest land.
Real git repositories in a temporary directory; the checks and the gate are stand-ins that look at marker files."""

import contextlib
import importlib.util
import io
import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
COORD = os.path.join(ROOT, "tools", "coord")
sys.path.insert(0, COORD)
spec = importlib.util.spec_from_file_location("queue_runner", os.path.join(COORD, "queue_runner.py"))
qr = importlib.util.module_from_spec(spec)
spec.loader.exec_module(qr)

GIT_ENV = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com", "GIT_COMMITTER_NAME": "t",
           "GIT_COMMITTER_EMAIL": "t@example.com"}


def git(cwd, *argv):
    done = subprocess.run(["git", *argv], cwd=cwd, capture_output=True, text=True, check=False,
                          env={**os.environ, **GIT_ENV})
    if done.returncode != 0:
        raise AssertionError(f"git {' '.join(argv)}: {done.stderr}")
    return done.stdout.strip()


class FakeSteps:
    """The cheap check fails while a file named `lint-bad` is in the tree, the gate while `gate-bad` is; a green
    gate pushes HEAD to master, as gatepush.sh does."""

    def __init__(self, worktree):
        self.worktree = worktree
        self.calls = []

    def has(self, name):
        return os.path.exists(os.path.join(self.worktree, name))

    def cheap(self):
        self.calls.append("cheap")
        return (not self.has("lint-bad"), "lint: duplicate code W006")

    def regen(self):
        self.calls.append("regen")
        return True, ""

    def gate_only(self, tests):
        self.calls.append("gate")
        merges = git(self.worktree, "rev-list", "--count", "--merges", "origin/master..HEAD")
        return (not self.has("gate-bad"), f"VERIFY full=1 bootstrap=0\nFAIL: test_x with {merges} lanes merged")

    def publish(self):
        self.calls.append("publish")

    fixes = ()  # what the fixer does in each round: a function, or None for "nobody came"

    def wait_for_fix(self, red):
        self.calls.append("wait")
        fix, self.fixes = (self.fixes[0] if self.fixes else None), self.fixes[1:]
        if fix is None:
            return False
        fix()
        git(self.worktree, "push", "-q", "-f", "origin", "HEAD:refs/heads/queue")
        return True

    def gate_and_push(self, tests):
        ok, out = self.gate_only(tests)
        self.tests = tests
        if ok:
            git(self.worktree, "push", "-q", "origin", "HEAD:master")
        return ok, out


class QueueTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.top = os.path.realpath(tmp.name)
        self.origin = os.path.join(self.top, "origin.git")
        self.main = os.path.join(self.top, "charmi")
        git(self.top, "init", "-q", "--bare", "-b", "master", self.origin)
        git(self.top, "clone", "-q", self.origin, self.main)
        for key, value in GIT_ENV.items():
            patch = mock.patch.dict(os.environ, {key: value})
            patch.start()
            self.addCleanup(patch.stop)
        self.commit("master", "base.txt", "base\n", branch_from=None)
        git(self.main, "push", "-q", "origin", "master")
        env = mock.patch.dict(os.environ, {"CHARMI_QUEUE_DIR": os.path.join(self.top, "queue"),
                                           "CHARMI_SOURCE_ROOT": self.top})
        env.start()
        self.addCleanup(env.stop)
        root = mock.patch.object(qr, "ROOT", self.main)
        root.start()
        self.addCleanup(root.stop)
        self.worktree = qr.ensure_worktree(self.main)
        self.steps = FakeSteps(self.worktree)

    def commit(self, branch, name, text, branch_from="master"):
        if branch_from:
            git(self.main, "checkout", "-q", "-B", branch, branch_from)
        os.makedirs(os.path.dirname(os.path.join(self.main, name)), exist_ok=True)
        with open(os.path.join(self.main, name), "w", encoding="utf-8") as f:
            f.write(text)
        git(self.main, "add", name)
        git(self.main, "commit", "-q", "-m", f"{branch}: {name}")
        if branch != "master":
            git(self.main, "push", "-q", "-f", "origin", branch)
            git(self.main, "checkout", "-q", "master")

    def add(self, lane, tests=""):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = qr.main(["add", lane, "--no-start", *(["--tests", tests] if tests else [])])
        return code, out.getvalue()

    def run_queue(self):
        with contextlib.redirect_stdout(io.StringIO()):
            return qr.run_batch(self.worktree, qr.pending()[:4], self.steps)

    def lanes(self, kind):
        return sorted(n.split("-", 1)[1][:-5] for n in os.listdir(qr.state(kind)))

    def on_master(self, name):
        git(self.main, "fetch", "-q", "origin")
        return name in git(self.main, "ls-tree", "--name-only", "origin/master").split()

    def events(self):
        with open(os.path.join(qr.queue_dir(), "log"), encoding="utf-8") as f:
            return f.read()

    def test_a_batch_lands_with_one_merge_commit_per_lane_and_the_union_of_the_tests(self):
        for lane in ("a", "b", "c"):
            self.commit(lane, f"{lane}.txt", lane)
        self.add("a", "tests.unit.test_a")
        self.add("b", "tests.unit.test_b -k x")
        self.add("c", "tests.unit.test_a")
        landed, bounced = self.run_queue()
        self.assertEqual([e.lane for e in landed], ["a", "b", "c"])
        self.assertEqual(bounced, [])
        self.assertEqual(self.steps.calls, ["cheap", "regen", "gate"])
        self.assertEqual(self.steps.tests, "tests.unit.test_a tests.unit.test_b -k x")
        self.assertTrue(all(self.on_master(f"{lane}.txt") for lane in "abc"))
        self.assertEqual(git(self.main, "rev-list", "--count", "--merges", "origin/master"), "3")
        self.assertEqual(self.lanes("landed"), ["a", "b", "c"])
        self.assertEqual(self.lanes("pending"), [])
        self.assertIn(" BATCH a b c\n", self.events())
        self.assertRegex(self.events(), r" LANDED a b c at [0-9a-f]{7,}")

    def test_a_lane_that_conflicts_is_bounced_and_the_others_land(self):
        self.commit("a", "base.txt", "a's version\n")
        self.commit("b", "base.txt", "b's version\n")
        self.commit("c", "c.txt", "c")
        for lane in "abc":
            self.add(lane)
        landed, bounced = self.run_queue()
        self.assertEqual(([e.lane for e in landed], bounced), (["a", "c"], []))
        self.assertIn(" DEFERRED b: conflicts with an earlier lane of the batch (base.txt)", self.events())
        self.assertEqual(self.lanes("pending"), ["b"])  # it waits for the next batch; there it conflicts with master
        landed, bounced = self.run_queue()
        self.assertEqual((landed, [e.lane for e in bounced]), ([], ["b"]))
        self.assertIn(" BOUNCED b: merge conflict with master: base.txt", self.events())

    def test_a_lane_that_breaks_the_cheap_checks_is_found_without_a_gate(self):
        self.commit("a", "a.txt", "a")
        self.commit("b", "lint-bad", "x")
        self.commit("c", "c.txt", "c")
        self.commit("d", "d.txt", "d")
        for lane in "abcd":
            self.add(lane)
        landed, bounced = self.run_queue()
        self.assertEqual(([e.lane for e in landed], [e.lane for e in bounced]), (["a", "c", "d"], ["b"]))
        self.assertEqual(self.steps.calls.count("gate"), 1)
        self.assertIn(" BOUNCED b: preflight failed (./x why queue): lint: duplicate code W006", self.events())
        self.assertFalse(self.on_master("lint-bad"))

    def test_a_lane_that_fails_the_gate_is_bisected_out(self):
        self.commit("a", "a.txt", "a")
        self.commit("b", "b.txt", "b")
        self.commit("c", "gate-bad", "x")
        for lane in "abc":
            self.add(lane)
        landed, bounced = self.run_queue()
        self.assertEqual(([e.lane for e in landed], [e.lane for e in bounced]), (["a", "b"], ["c"]))
        self.assertIn(" BOUNCED c: gate failed", self.events())
        self.assertIn(" NOFIX a b c: nothing was pushed", self.events())
        self.assertFalse(self.on_master("gate-bad"))
        self.assertTrue(self.on_master("b.txt"))

    def remove_from_batch(self, name):
        git(self.worktree, "rm", "-q", name)
        git(self.worktree, "commit", "-q", "-m", f"fix: remove {name}")

    def test_a_red_batch_that_is_fixed_on_the_queue_branch_lands_whole_with_the_fix(self):
        self.commit("a", "a.txt", "a")
        self.commit("c", "gate-bad", "x")
        self.add("a")
        self.add("c")
        self.steps.fixes = (lambda: self.remove_from_batch("gate-bad"),)
        landed, bounced = self.run_queue()
        self.assertEqual(([e.lane for e in landed], bounced), (["a", "c"], []))
        self.assertEqual(self.steps.calls, ["cheap", "regen", "gate", "wait", "cheap", "regen", "gate"])
        self.assertTrue(self.on_master("a.txt"))
        self.assertFalse(self.on_master("gate-bad"))
        self.assertRegex(self.events(), r" RED a c at [0-9a-f]{9} .*fix 1 of 2: push commits on top of origin/queue")
        self.assertIn(" FIXED a c: gating ", self.events())

    def test_after_two_fixes_that_do_not_help_the_batch_is_taken_apart(self):
        self.commit("a", "a.txt", "a")
        self.commit("c", "gate-bad", "x")
        self.add("a")
        self.add("c")
        self.steps.fixes = (lambda: self.remove_from_batch("a.txt"), lambda: self.remove_from_batch("base.txt"))
        landed, bounced = self.run_queue()
        self.assertEqual(([e.lane for e in landed], [e.lane for e in bounced]), (["a"], ["c"]))
        self.assertEqual(self.steps.calls.count("wait"), 2)
        self.assertTrue(self.on_master("a.txt"))  # the fixes that did not help are not landed
        self.assertTrue(self.on_master("base.txt"))

    def test_a_seed_refresh_is_its_own_tier(self):
        self.commit("s", "bootstrap/charmc.wasm.txt", "seed")
        self.commit("a", "a.txt", "a")
        self.add("s")
        self.add("a")
        self.assertEqual([qr.gate_tier(self.worktree, e)[:4] for e in qr.pending()], ["seed", "full"])

    def test_a_lane_in_the_batch_being_gated_cannot_be_removed(self):
        self.commit("a", "a.txt", "a")
        self.add("a")
        qr.set_gating(qr.pending())
        out = io.StringIO()
        with mock.patch.object(qr, "runner_alive", lambda: True), contextlib.redirect_stderr(out):
            self.assertEqual(qr.main(["rm", "a"]), 1)
        self.assertIn("in the batch being gated", out.getvalue())
        entry = qr.pending()[0]
        os.remove(entry.path)  # removed by hand anyway: the landing is still recorded
        entry.move("landed", commit="abc")
        self.assertEqual(self.lanes("landed"), ["a"])

    def test_gate_tests_that_match_nothing_are_dropped_with_a_note(self):
        xcli = os.path.join(self.worktree, "tools", "xcli")
        os.makedirs(xcli)
        with open(os.path.join(xcli, "__init__.py"), "w", encoding="utf-8"):
            pass
        with open(os.path.join(xcli, "build.py"), "w", encoding="utf-8") as f:
            f.write("def split_test_targets(argv):\n    return argv\n"
                    "def unmatched_targets(groups):\n    return ['-k typo', 'std.none']\n")

        class E:
            lane, tests = "a", "-k typo real std.none tests.unit.test_a typo"
        self.assertEqual(qr.matched_tests(self.worktree, E()), ["real", "tests.unit.test_a"])
        self.assertIn(" NOTE a: GATE_TESTS target(s) matching no test, not run: -k typo, std.none", self.events())

    def test_nofix_ends_the_wait_once(self):
        self.assertFalse(qr.take_nofix())
        with contextlib.redirect_stdout(io.StringIO()):
            qr.main(["nofix"])
        self.assertTrue(qr.take_nofix())
        self.assertFalse(qr.take_nofix())
        self.assertIn(" NOFIX requested", self.events())

    def test_a_bounce_quotes_the_gate_of_the_lane_alone(self):
        self.commit("a", "gate-bad", "x")
        self.commit("b", "b.txt", "b")
        self.commit("c", "c.txt", "c")
        for lane in "abc":
            self.add(lane)
        with mock.patch.object(qr, "FIX_WAIT", 0):
            landed, bounced = self.run_queue()
        self.assertEqual(([e.lane for e in landed], [e.lane for e in bounced]), (["b", "c"], ["a"]))
        self.assertIn(" BOUNCED a: gate failed (./x why queue): VERIFY full=1 bootstrap=0 | FAIL: test_x with 1 lanes merged",
                      self.events())

    def test_a_lane_built_on_a_bounced_lane_is_bounced_with_it(self):
        self.commit("a", "gate-bad", "x")
        self.commit("a2", "a2.txt", "on top of a", branch_from="a")
        self.commit("c", "c.txt", "c")
        for lane in ("a", "a2", "c"):
            self.add(lane)
        landed, bounced = self.run_queue()
        self.assertEqual([e.lane for e in landed], ["c"])
        self.assertEqual(sorted(e.lane for e in bounced), ["a", "a2"])
        self.assertIn(" BOUNCED a2: built on a, which was bounced", self.events())

    def test_a_single_failing_lane_is_bounced_without_bisecting(self):
        self.commit("a", "gate-bad", "x")
        self.add("a")
        self.assertEqual([e.lane for e in self.run_queue()[1]], ["a"])
        self.assertEqual(self.steps.calls, ["cheap", "regen", "gate"])
        self.assertEqual(self.lanes("bounced"), ["a"])

    def test_add_checks_the_branch(self):
        code, out = self.add("nowhere")
        self.assertEqual(code, 2)
        self.assertIn("push the branch first", out)
        self.commit("a", "a.txt", "a")
        self.assertEqual(self.add("a")[0], 0)
        self.assertIn("already pending", self.add("origin/a")[1])
        self.run_queue()
        self.assertIn("already on origin/master", self.add("a")[1])
        self.assertEqual(self.lanes("pending"), [])

    def test_a_lane_that_reached_master_another_way_is_cleared(self):
        self.commit("a", "a.txt", "a")
        self.add("a")
        git(self.main, "push", "-q", "origin", "origin/a:master")
        landed, bounced = self.run_queue()
        self.assertEqual((landed, bounced), ([], []))
        self.assertEqual(self.lanes("landed"), ["a"])
        self.assertEqual(self.steps.calls, [])

    def test_run_takes_batches_until_the_queue_is_empty_and_holds_the_lock(self):
        for i in range(6):
            self.commit(f"l{i}", f"l{i}.txt", "x")
            self.add(f"l{i}")
        args = type("Args", (), {"once": False, "idle": 0})()
        full = {"l1", "l4"}  # two lanes need the full gate: all six go through it together
        with contextlib.redirect_stdout(io.StringIO()), mock.patch.object(qr, "after_landing", lambda main: None):
            code = qr.cmd_run(args, steps=self.steps, wait=lambda seconds: None,
                              tier_of=lambda e: "full" if e.lane in full else "smoke")
        self.assertEqual(code, 0)
        self.assertEqual(len(self.lanes("landed")), 6)
        self.assertEqual(self.steps.calls.count("gate"), 1)
        self.assertEqual(self.steps.calls.count("publish"), 1)
        self.assertIn(" NEXT full gate: l0 l1 l2 l3 l4 l5\n", self.events())
        self.assertFalse(qr.runner_alive())

    def test_a_batch_is_the_oldest_lane_and_the_others_of_its_tier(self):
        class E:
            def __init__(self, lane):
                self.lane = lane

        tier_of = lambda e: "full" if e.lane.startswith("f") else "smoke"
        pending = [E(n) for n in ("f1", "s1", "s2", "f2", "s3")]
        tier, batch = qr.select_batch(pending, tier_of)
        self.assertEqual((tier, [e.lane for e in batch]), ("full", ["f1", "s1", "s2", "f2", "s3"]))
        tier, batch = qr.select_batch([e for e in pending if e.lane.startswith("s")], tier_of)
        self.assertEqual((tier, [e.lane for e in batch]), ("smoke", ["s1", "s2", "s3"]))
        seed_first = [E("seed"), E("s1"), E("f1")]
        tier_seed = lambda e: "seed" if e.lane == "seed" else tier_of(e)
        self.assertEqual([e.lane for e in qr.select_batch(seed_first, tier_seed, lambda e: 60)[1]], ["s1", "f1"])
        self.assertEqual(qr.select_batch(seed_first[:1], tier_seed, lambda e: 60), ("seed", seed_first[:1]))
        old = qr.select_batch(seed_first, tier_seed, lambda e: qr.SEED_MAX_WAIT)
        self.assertEqual((old[0], [e.lane for e in old[1]]), ("seed", ["seed"]))
        codegen, seed, other = E("codegen"), E("seed"), E("s1")
        built_on = lambda a, b: (a.lane, b.lane) == ("codegen", "seed")
        tier_cs = lambda e: {"seed": "seed", "codegen": "full"}.get(e.lane, "smoke")
        batch = qr.select_batch([codegen, other, seed], tier_cs, lambda e: 60, built_on)
        self.assertEqual((batch[0], [e.lane for e in batch[1]]), ("smoke", ["s1"]))  # codegen waits for its seed
        batch = qr.select_batch([codegen, seed], tier_cs, lambda e: 60, built_on)
        self.assertEqual((batch[0], [e.lane for e in batch[1]]), ("seed", ["codegen", "seed"]))
        many = [E(f"s{i}") for i in range(qr.MAX_BATCH + 5)]
        self.assertEqual(len(qr.select_batch(many, tier_of)[1]), qr.MAX_BATCH)
        self.assertEqual(qr.select_batch([], tier_of), ("", []))


if __name__ == "__main__":
    unittest.main()
