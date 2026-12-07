"""tools/coord/queue_runner.py (./x queue add | run | list | rm): the integration train.  Every pending lane is
merged naively onto master as origin/integ; preflight, regen, spot checks and the full gate run on it; a red stage or
a real conflict waits for a fixer's push to origin/integ and starts again; a green train fast-forwards master.
Real git repositories in a temporary directory; the stages are stand-ins that look at marker files, and the fixer
is a function the fake wait runs."""

import contextlib
import datetime
import hashlib
import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
COORD = os.path.join(ROOT, "tools", "coord")
sys.path.insert(0, COORD)
spec = importlib.util.spec_from_file_location("queue_runner", os.path.join(COORD, "queue_runner.py"))
qr = importlib.util.module_from_spec(spec)
sys.modules["queue_runner"] = qr  # fast_lane imports it by name: the same module, so the tests' patches reach it
spec.loader.exec_module(qr)
# These tests drive the gated machinery (prechecks, smoke, bootstrap) that waves skip; tests/unit/test_queue_wave.py
# covers the wave mode the live runner uses.
qr.WAVE, qr.PRECHECK = False, True
import fast_lane  # noqa: E402
import lane_class  # noqa: E402
classify_real = lane_class.classify
import queue_stats  # noqa: E402

REAL_CLASSIFY = lane_class.classify  # QueueRepo replaces it for the batch tests
REAL_CLASHES_WITH = qr.clashes_with

GIT_ENV = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com", "GIT_COMMITTER_NAME": "t",
           "GIT_COMMITTER_EMAIL": "t@example.com"}
GOLDENS = "tests/charmc/goldens.txt"  # a generated file (merge_queue.AUTO_THEIRS_GLOBS)


def git(cwd, *argv):
    done = subprocess.run(["git", *argv], cwd=cwd, capture_output=True, text=True, check=False,
                          env={**os.environ, **GIT_ENV})
    if done.returncode != 0:
        raise AssertionError(f"git {' '.join(argv)}: {done.stderr}")
    return done.stdout.strip()


class StillWaiting(Exception):
    """The fake wait has no fixer left: the real runner would still be waiting."""


class FakeSteps:
    """Preflight is red while a file `lint-bad` is in the tree, the spot checks while `spot-bad` is, the gate while
    `gate-bad` is; regen rewrites the goldens and commits them.  Files `fmt-bad*` holding "unformatted" fail the fmt
    check (`fmt` formats and commits them, unless `fmt_noop`), `fmt-syntax*` fail it as broken code, `style-bad`
    fails the lint check while it holds "bad".  `fixes` are what the fixers do, one per wait."""

    def __init__(self, worktree, master_ci_dir=""):
        self.worktree = worktree
        self.calls = []
        self.fixes = []
        self.kept, self.probe_count = [], 0
        self.spot_tests = None
        self.dev_names, self.dev_always_red = None, False
        self.smoke_probes = []  # the `checks` of each smoke probe
        self.spot_names = []  # corpus tests a red `spot-bad` stage names
        self.rerun_runs = None
        self.rerun_always_red = False  # the spot re-run is red on every tree: master itself
        self.rerun_times_out_without_a_red_file = False  # ... or hits its timeout where no `spotr-` file is
        self.on_gate = None  # called inside the gate (a test's `./x queue evict` while it runs)
        self.fmt_noop = False  # fmt changes nothing (a formatter that disagrees with the check)
        self.ratchet_now = None  # the counts tools/ratchet.json must hold (a dict) for the ratchet check to be green
        self.style_now = None  # the text tools/style-lint-baseline.tsv must hold for the style-lint check to be green
        self.kicks = 0  # master-ci starts asked for (one per push to the trunk)
        self.master_ci_dir = master_ci_dir  # master-ci's verdicts (`latest`); none there unless a test writes one

    def has(self, name):
        return os.path.exists(os.path.join(self.worktree, name))

    def begin(self):
        self.calls.append("begin")

    def tree_files(self, prefix, holding=""):
        return sorted(n for n in os.listdir(self.worktree) if n.startswith(prefix) and holding in self.text(n))

    def text(self, name):
        path = os.path.join(self.worktree, name)
        if not os.path.isfile(path):
            return ""
        with open(path, encoding="utf-8") as f:
            return f.read()

    def preflight(self, only=None, train_charmc=False):
        self.calls.append("preflight" if only is None else f"preflight:{only}")
        self.train_charmc_used = train_charmc
        if only in (None, "lint"):
            if self.has("lint-bad"):
                return False, "lint: duplicate code X0201"
            if self.has("lint-nofile"):  # the lint tests name no file
                return False, "lint: FAIL docs: test_x (m.C); fix: x\npreflight: FAIL: lint (run `./x lint`)"
            if "bad" in self.text("style-bad"):
                return False, ("style-bad:3: style-lint[cognitive-complexity] f: too complex\n"
                               "style-lint: FAIL: 1 new finding(s)\npreflight: FAIL: lint (run `./x lint`)")
        if only in (None, "lint") and self.ratchet_now is not None:
            held = json.loads(self.text("tools/ratchet.json") or "{}")
            if held != self.ratchet_now:
                return False, ("ratchet: x rose 3 -> 4\nratchet: FAIL; lower the counts (tools/ratchet.json only goes "
                               "down; `./x ratchet --update`)\npreflight: FAIL: lint (run `./x lint`)")
        if only in (None, "lint") and self.style_now is not None and self.text(STYLE_FILE) != self.style_now:
            return False, ("style-lint: tools/style-lint-baseline.tsv: `r\tf.charmi\ti` no longer offends: delete the row "
                           "(`./x style-lint --update`)\npreflight: FAIL: lint (run `./x lint`)")
        if only in (None, "fmt"):
            syntax = self.tree_files("fmt-syntax")
            unformatted = self.tree_files("fmt-bad", "unformatted")
            if syntax or unformatted:
                lines = [f"Diff in {n}:\n--- {n}" for n in unformatted] + [
                    f"error: {n} not formatted: it has syntax errors" for n in syntax]
                return False, "\n".join(lines) + "\npreflight: FAIL: formatting check failed (fix with `./x fmt`)"
        return True, "preflight: lint 1 s\npreflight: fmt 2 s"

    def style_update(self):
        self.calls.append("style")
        with open(os.path.join(self.worktree, STYLE_FILE), "w", encoding="utf-8") as f:
            f.write(self.style_now)
        return True, ""

    def ratchet_update(self):
        self.calls.append("ratchet")
        with open(os.path.join(self.worktree, "tools", "ratchet.json"), "w", encoding="utf-8") as f:
            json.dump(self.ratchet_now, f)
        return True, ""

    def fmt(self, files):
        self.calls.append("fmt")
        if self.fmt_noop:
            return False, "nothing changed"
        for name in files:
            with open(os.path.join(self.worktree, name), "w", encoding="utf-8") as f:
                f.write("formatted\n")
        git(self.worktree, "commit", "-q", "-am", "integ: charmi fmt")
        return True, ""

    def regen(self):
        self.calls.append("regen")
        path = os.path.join(self.worktree, GOLDENS)
        if os.path.exists(path):
            with open(path, "w", encoding="utf-8") as f:
                f.write("regenerated\n")
            if git(self.worktree, "status", "--porcelain"):
                git(self.worktree, "commit", "-q", "-am", "regen")
        return True, ""

    def spot(self, tests):
        self.calls.append("spot")
        self.spot_tests = tests
        if self.has("spot-bad"):  # `spot_names`: the corpus tests it names, if any (its re-run is green: a flake)
            return False, "".join(f"$ ./x test -k {n}\nFAIL     {n}\n" for n in self.spot_names) or "FAIL: test_spot"
        red = self.spot_red_names()
        return not red, "$ ./x test std.x\nx test: std passed\n" + self.spot_red_output(red)

    def smoke(self, checks=None, heavy=True):  # red while a file `smoke-bad` is in the tree, naming the check it breaks
        self.calls.append("smoke" if checks is None else "smoke-probe")
        if checks is not None:
            self.smoke_probes.append(checks)
        if self.has("smoke-bad"):
            return False, "SMOKE std-link FAIL 3 s\nFAIL     smoke/std-link\nerror[P0202]: frame too big"
        return True, "SMOKE std-link PASS 3 s"

    def spot_red_names(self):
        """The corpus tests a `spotr-NAME` file in the tree fails (the spot stage and its re-run name them)."""
        return sorted(n[len("spotr-"):] for n in os.listdir(self.worktree) if n.startswith("spotr-"))

    def spot_red_output(self, names):
        return "".join(f"$ ./x test -k run/{n}.charmi\nFAIL     run/{n}.charmi\n" for n in names)

    def spot_rerun(self, runs):
        self.calls.append("spot-rerun")
        self.rerun_runs = runs
        asked = {w for run in runs for w in run}
        red = [n for n in self.spot_red_names() if f"run/{n}.charmi" in asked]
        if self.rerun_always_red:
            return False, self.spot_red_output(["master"])
        if self.rerun_times_out_without_a_red_file and not red:
            return False, "x test --local: no result in 1800 s"
        return not red, self.spot_red_output(red)

    def quick(self):
        self.calls.append("quick")
        return not self.has("quick-bad"), "FAIL: corpus quick"

    def gate(self, call="gate"):
        self.calls.append(call)
        if self.on_gate:
            self.on_gate()
        together = self.has("pair-a") and self.has("pair-b")  # red only when both lanes are in
        # `dev-bad` and `stage2-bad` also name a failing corpus test, as the real bootstrap does
        names = "\n  FAIL     run/x.charmi" if self.has("dev-bad") or self.has("stage2-bad") or self.dev_pair_red() else ""
        red = self.has("gate-bad") or self.has("dev-bad") or self.has("stage2-bad") or together or self.dev_pair_red()
        return not red, "VERIFY full=1 bootstrap=0\nFAIL: test_x" + names

    def dev_pair_red(self):
        return self.has("dev-pair-a") and self.has("dev-pair-b")

    def dev_rerun(self, names):  # the dev compiler: red for `dev-bad` and the pair, green for `stage2-bad`
        self.calls.append("dev")
        self.dev_names = names
        return not (self.has("dev-bad") or self.dev_pair_red() or self.dev_always_red), "FAIL     run/x.charmi"

    def bootstrap_gate(self):  # the batch gate: the same markers, recorded as "bootstrap"
        return self.gate("bootstrap")

    def keep_red_logs(self, sha):
        self.kept.append(sha)

    def archive_eviction(self, lane):
        return f"/logs/evicted/{lane}"

    @contextlib.contextmanager
    def probe_logs(self):
        self.probe_count += 1
        yield

    def wait_for_push(self, tip, other_fix=lambda: False):
        """Runs the next fix, then answers as the real wait does: integ's new tip, or "" for another fix."""
        self.calls.append("wait")
        if not self.fixes:
            raise StillWaiting
        self.fixes.pop(0)()
        git(self.worktree, "fetch", "-q", "origin")
        new = git(self.worktree, "rev-parse", "origin/integ")
        return "" if new == tip and other_fix() else new

    def publish(self):
        self.calls.append("publish")

    def kick_master_ci(self):
        self.kicks += 1

    def fix_drift(self, paths):
        self.calls.append("fix_drift")
        return self.regen()

    def candidate_seed(self):
        self.calls.append("candidate_seed")


class QueueRepo:
    """A bare origin, a clone with master, the queue directory and the runner's worktrees in a temporary directory."""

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
        self.commit("master", GOLDENS, "base goldens\n", branch_from=None)
        git(self.main, "push", "-q", "origin", "master")
        env = mock.patch.dict(os.environ, {"CHARMI_QUEUE_DIR": os.path.join(self.top, "queue"),
                                           "CHARMI_SOURCE_ROOT": self.top})
        env.start()
        self.addCleanup(env.stop)
        for name, value in (("ROOT", self.main), ("after_landing", lambda main: None)):
            patch = mock.patch.object(qr, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        # The merge drivers go into the test clone's config, never the live clone's: writing that one raced other
        # agents' git commands for .git/config.lock (4 errors in the 2026-11-24 train).
        drivers = mock.patch.object(qr.merge_drivers, "COORD_DIR", self.main)
        drivers.start()
        self.addCleanup(drivers.stop)
        self.worktree = qr.ensure_worktree(self.main)
        self.master_ci = os.path.join(self.top, "master-ci")
        os.makedirs(self.master_ci)
        self.steps = FakeSteps(self.worktree, self.master_ci)
        self.fast_steps = FakeSteps(qr.ensure_worktree(self.main, fast_lane.FAST_LANE), self.master_ci)
        self.patch(qr, "PRECHECK", False)  # the per-lane check of gated lanes has its own tests (test_queue_v2)
        self.set_evict(False)  # the fixer path; the eviction tests turn it on
        # Every lane of these tests would be fast (none touches charmc): the batch tests take them all as gated,
        # the fast-path tests (FastPathTest) classify them for real.
        # lanes are gated here; a master move is classified for real (classify_real) where a test says so
        self.patch(qr.lane_class, "classify", lambda *args: (lane_class.GATED, ["(test)"]))

    def patch(self, target, name, value):
        patcher = mock.patch.object(target, name, value)
        patcher.start()
        self.addCleanup(patcher.stop)

    def set_evict(self, on):
        """The hybrid model's batch (on): a red lane is evicted and a conflicting one set aside, both to
        needs-author; off: the integration train of before it, where both wait for a fixer."""
        self.patch(qr, "EVICT", on)
        self.patch(qr, "CONFLICTS_TO_AUTHOR", on)
        # the old train took every lane, clashing or not
        self.patch(qr, "clashes_with", REAL_CLASHES_WITH if on else lambda worktree: lambda lane, other: False)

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
            self.fetch_runner()

    def fetch_runner(self):
        """The runner's checkouts are clones of their own: they see a push once they fetch, as the runner's own
        fetches would have it by then."""
        for path in (getattr(self, "worktree", ""), getattr(getattr(self, "fast_steps", None), "worktree", "")):
            if path and os.path.isdir(path):
                git(path, "fetch", "-q", "origin")

    def add(self, lane, tests="", *flags):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = qr.main(["add", lane, "--no-start", "--no-smoke", *flags, *(["--tests", tests] if tests else [])])
        return code, out.getvalue()

    def run_queue(self, once=False):
        args = type("Args", (), {"once": once, "idle": 0, "forever": False})()
        with contextlib.redirect_stdout(io.StringIO()):
            code = qr.cmd_run(args, steps=self.steps, wait=lambda seconds: None, fast_steps=self.fast_steps)
        git(self.main, "fetch", "-q", "--prune", "origin")  # the runner's checkouts are clones of their own
        return code

    def fixer(self, *removed, merge=None, touch=None):
        """A fixer: on a branch from origin/integ, merges `merge` (keeping its side), removes files or adds the file
        `touch` (a fix of something else), and pushes to origin/integ (fast-forward)."""
        def fix():
            work = os.path.join(self.top, "fixer")
            if not os.path.isdir(work):
                git(self.top, "clone", "-q", self.origin, work)
            git(work, "fetch", "-q", "origin")
            git(work, "checkout", "-q", "-B", "fix", "origin/integ")
            if merge:
                subprocess.run(["git", "merge", "-q", "--no-edit", "-X", "theirs", f"origin/{merge}"], cwd=work,
                               capture_output=True, check=False)
            for name in removed:
                git(work, "rm", "-q", name)
                git(work, "commit", "-q", "-m", f"fix: remove {name}")
            if touch:
                with open(os.path.join(work, touch), "w", encoding="utf-8") as f:
                    f.write("fixed\n")
                git(work, "add", touch)
                git(work, "commit", "-q", "-m", f"fix: {touch}")
            git(work, "push", "-q", "origin", "HEAD:integ")
        return fix

    def lanes(self, kind):
        return sorted(n.split("-", 1)[1][:-5] for n in os.listdir(qr.state(kind)))

    def master_files(self):
        git(self.main, "fetch", "-q", "origin")
        return git(self.main, "ls-tree", "-r", "--name-only", "origin/master").split()

    def master_text(self, name):
        git(self.main, "fetch", "-q", "origin")
        return git(self.main, "show", f"origin/master:{name}")

    def events(self):
        with open(os.path.join(qr.queue_dir(), "log"), encoding="utf-8") as f:
            return f.read()


class TrainTest(QueueRepo, unittest.TestCase):
    def test_a_lanes_tests_edited_mid_train_are_the_ones_the_next_spot_checks_run(self):
        self.commit("a", "spot-bad", "x")
        self.add("a", "tests.unit.test_a")
        runs = []
        fix = self.fixer("spot-bad")

        def edit_then_fix():
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(qr.main(["edit", "a", "--tests", "tests.unit.test_b"]), 0)
            fix()

        self.steps.fixes = [edit_then_fix]
        real_spot = self.steps.spot
        self.steps.spot = lambda tests: (runs.append(tests), real_spot(tests))[1]
        self.assertEqual(self.run_queue(once=True), 0)
        self.assertEqual(runs, [[["tests.unit.test_a"]], [["tests.unit.test_b"]]])

    def test_add_warns_on_a_claude_session_trailer_and_queues_the_lane(self):
        self.commit("a", "a.txt", "a\n")
        git(self.main, "checkout", "-q", "a")
        git(self.main, "commit", "-q", "--allow-empty", "-m", "x\n\nClaude-Session: https://claude.ai/code/s1")
        git(self.main, "push", "-q", "-f", "origin", "a")
        git(self.main, "checkout", "-q", "master")
        code, out = self.add("a")
        self.assertEqual(code, 0)
        self.assertIn("warning: 1 commit(s) carry a Claude-Session trailer", out)
        self.assertEqual(self.lanes("pending"), ["a"])

    def test_the_runners_own_commits_carry_no_session_trailer(self):
        self.commit("a", "a.txt", "a\n")
        self.add("a")
        self.assertEqual(self.run_queue(once=True), 0)
        log = git(self.main, "log", "origin/master", "--format=%B")
        self.assertNotIn("Claude-Session", log)
        self.assertIn("Merge", log)

    def test_a_refused_master_push_is_red_not_an_endless_merge_loop(self):
        hook = os.path.join(self.origin, "hooks", "pre-receive")
        with open(hook, "w", encoding="utf-8") as f:
            f.write('#!/bin/sh\nwhile read old new ref; do [ "$ref" = refs/heads/master ] && { echo "no thanks" >&2; exit 1; }; done; exit 0\n')
        os.chmod(hook, 0o755)
        self.commit("a", "a.txt", "a\n")
        self.add("a")
        with self.assertRaises(StillWaiting):
            self.run_queue(once=True)
        self.assertEqual(self.steps.calls.count("spot"), 1)  # no "master moved" merge-and-retest cycle
        self.assertIn(" RED push at ", self.events())
        self.assertNotIn("MASTER moved", self.events())
        self.assertNotIn("a.txt", self.master_files())

    def test_adding_a_pending_lane_again_makes_no_second_entry(self):
        self.commit("a", "a.txt", "a\n")
        self.add("a")
        code, out = self.add("a")
        self.assertEqual((code, self.lanes("pending")), (0, ["a"]))
        self.assertIn("already pending", out)

    def test_a_subcommand_word_is_not_a_lane_name(self):
        for word in qr.SUBCOMMANDS:
            code, out = self.add(word)
            self.assertEqual(code, 2, word)
            self.assertIn("subcommand", out)


    def test_a_batch_of_pending_lanes_is_merged_naively_and_lands_after_the_four_stages(self):
        for lane in "abcde":
            self.commit(lane, f"{lane}.txt", lane)
        self.add("a", "tests.unit.test_a")
        self.add("b", "tests.unit.test_b -k x")
        self.add("c", "tests.unit.test_a -k x")
        for lane in "de":
            self.add(lane)
        self.assertEqual(self.run_queue(once=True), 0)
        self.assertEqual(self.steps.calls, ["begin", "preflight", "regen", "spot", "smoke", "bootstrap", "publish", "candidate_seed"])
        # a's plain target runs whole; each lane's -k filters apply only to its own targets (one run for all applied
        # b's `-k x` to a's test_a too).
        self.assertEqual(self.steps.spot_tests, [["tests.unit.test_a"], ["tests.unit.test_b", "-k", "x"],
                                                 ["tests.unit.test_a", "-k", "x"]])
        self.assertTrue(all(f"{lane}.txt" in self.master_files() for lane in "abcd"))
        self.assertEqual(git(self.main, "rev-list", "--count", "--merges", "origin/master"), "4")
        self.assertEqual(git(self.main, "rev-parse", "origin/master"), git(self.main, "rev-parse", "origin/integ"))
        # at most MAX_BATCH (4) lanes: e waits for the next batch
        self.assertEqual((self.lanes("landed"), self.lanes("pending"), self.lanes("train")), (list("abcd"), ["e"], []))
        for line in (" TRAIN 4 lane(s): a b c d\n", " PASS preflight at ", " PASS bootstrap at "):
            self.assertIn(line, self.events())
        self.assertRegex(self.events(), r" LANDED a b c d at [0-9a-f]{7,}")
        self.assertEqual(self.steps.kicks, 1)  # master-ci starts at once on the new trunk

    def test_a_conflict_only_in_generated_files_takes_a_side_and_is_regenerated(self):
        self.commit("a", GOLDENS, "a's goldens\n")
        self.commit("b", GOLDENS, "b's goldens\n")
        self.add("a")
        self.add("b")
        self.run_queue(once=True)
        self.assertEqual(self.lanes("landed"), ["a", "b"])
        self.assertEqual(self.master_text(GOLDENS), "regenerated")
        self.assertNotIn("CONFLICT", self.events())

    def test_a_real_conflict_merges_the_others_and_waits_for_the_fixer(self):
        self.commit("a", "base.txt", "a's version\n")
        self.commit("b", "base.txt", "b's version\n")
        self.commit("c", "c.txt", "c")
        for lane in "abc":
            self.add(lane)
        with self.assertRaises(StillWaiting):
            self.run_queue(once=True)
        self.assertIn(" CONFLICT b base.txt (a fixer merges origin/b into origin/integ and pushes)", self.events())
        self.assertEqual(self.steps.calls, ["begin", "wait"])  # no stage runs on a train that lacks a lane
        self.assertNotIn("c.txt", self.master_files())
        self.assertEqual(self.lanes("train"), ["a", "b", "c"])  # nothing is dropped
        self.steps.calls, self.steps.fixes = [], [self.fixer(merge="b")]
        self.run_queue(once=True)  # a new runner resumes the train on origin/integ and goes on waiting
        self.assertIn(" RESUMED train a b c ", self.events())
        self.assertEqual(self.steps.calls, ["wait", "preflight", "regen", "spot", "smoke", "bootstrap", "publish", "candidate_seed"])
        self.assertEqual(self.lanes("landed"), ["a", "b", "c"])
        self.assertEqual(self.master_text("base.txt"), "b's version")

    def test_a_fix_that_leaves_a_lane_unmerged_waits_again_and_lands_nothing(self):
        self.commit("a", "base.txt", "a's version\n")
        self.commit("b", "base.txt", "b's version\n")
        for lane in "ab":
            self.add(lane)
        # The first fix pushes something else and leaves b out; only the second merges b.
        self.steps.fixes = [self.fixer(touch="other.txt"), self.fixer(merge="b")]
        self.run_queue(once=True)
        self.assertIn(" CONFLICT b: not merged into origin/integ (a fixer merges origin/b into origin/integ", self.events())
        self.assertEqual(self.steps.calls, ["begin", "wait", "wait", "preflight", "regen", "spot", "smoke", "bootstrap", "publish", "candidate_seed"])
        self.assertEqual(self.lanes("landed"), ["a", "b"])
        self.assertEqual(self.master_text("base.txt"), "b's version")

    def test_a_conflicting_lane_that_a_later_lane_merged_is_not_a_conflict(self):
        self.commit("a", "base.txt", "a's version\n")
        self.commit("b", "base.txt", "b's version\n")
        git(self.main, "checkout", "-q", "-B", "c", "b")
        git(self.main, "merge", "-q", "-X", "theirs", "--no-edit", "origin/a")  # c reconciles a and b
        git(self.main, "push", "-q", "-f", "origin", "c")
        git(self.main, "checkout", "-q", "master")
        for lane in "abc":
            self.add(lane)
        self.assertEqual(self.run_queue(once=True), 0)
        self.assertNotIn("CONFLICT", self.events())
        self.assertEqual(self.lanes("landed"), ["a", "b", "c"])
        self.assertEqual(self.master_text("base.txt"), "a's version")

    def test_an_ordinary_batch_gets_the_fast_gate_and_records_nothing(self):
        self.commit("a", "a.txt", "a")
        self.add("a")
        self.run_queue(once=True)
        self.assertNotIn("gate", self.steps.calls)
        self.assertIn("bootstrap", self.steps.calls)
        self.assertEqual(self.gated_records(), {})
        self.assertIn(" GATE fast ", self.events())

    def test_a_batch_changing_the_seed_tooling_keeps_the_full_gate(self):
        self.commit("a", "tools/wasm_seed.py", "a")
        self.add("a")
        self.run_queue(once=True)
        self.assertIn("gate", self.steps.calls)
        self.assertNotIn("bootstrap", self.steps.calls)
        self.assertIn(" GATE full ", self.events())

    def test_a_red_stage_waits_for_a_push_and_starts_again_from_preflight(self):
        self.commit("a", "a.txt", "a")
        self.commit("b", "gate-bad", "x")
        self.add("a")
        self.add("b")
        self.steps.fixes = [self.fixer("gate-bad")]
        self.run_queue(once=True)
        self.assertEqual(self.steps.calls, ["begin", "preflight", "regen", "spot", "smoke", "bootstrap", "wait",
                                            "preflight", "regen", "spot", "smoke", "bootstrap", "publish", "candidate_seed"])
        self.assertRegex(self.events(), r" RED bootstrap at [0-9a-f]{7,} \(\./x why queue\): VERIFY full=1 bootstrap=0"
                                        r" \| FAIL: test_x; a fixer pushes the fix to origin/integ")
        self.assertIn(" PUSHED origin/integ ", self.events())
        self.assertEqual(self.lanes("landed"), ["a", "b"])
        self.assertIn("a.txt", self.master_files())
        self.assertNotIn("gate-bad", self.master_files())

    def master_fix(self, name):
        """A fix landed on master directly (not pushed to integ): removes `name` there."""
        def fix():
            git(self.main, "rm", "-q", name)
            git(self.main, "commit", "-q", "-m", f"fix: remove {name}")
            git(self.main, "push", "-q", "origin", "master")
        return fix

    def test_a_train_waiting_for_a_trunk_fix_resumes_when_integ_moves(self):
        self.commit("master", "gate-bad", "x", branch_from=None)
        git(self.main, "push", "-q", "origin", "master")
        self.commit("a", "a.txt", "a")
        self.add("a")
        self.steps.fixes = [self.fixer("gate-bad")]
        self.run_queue(once=True)
        self.assertIn(" PUSHED origin/integ ", self.events())
        self.assertEqual(self.lanes("landed"), ["a"])

    def test_a_train_waiting_for_a_trunk_fix_resumes_when_master_moves(self):
        # 2026-11-28: the fix landed on master directly while the train waited on integ alone
        self.commit("master", "gate-bad", "x", branch_from=None)
        git(self.main, "push", "-q", "origin", "master")
        self.commit("a", "a.txt", "a")
        self.add("a")
        self.steps.fixes = [self.master_fix("gate-bad")]
        self.run_queue(once=True)
        self.assertIn(" TRUNK MOVED origin/master ", self.events())
        self.assertNotIn(" PUSHED origin/integ ", self.events())
        self.assertEqual(self.lanes("landed"), ["a"])
        self.assertIn("a.txt", self.master_files())
        self.assertNotIn("gate-bad", self.master_files())

    def test_a_train_waiting_for_a_trunk_fix_takes_in_a_priority_lane_queued_meanwhile(self):
        # 2026-11-28: masterci-fix-e5d2 (--priority) sat in pending while the red train waited for it
        self.set_evict(True)
        self.commit("a", "a.txt", "a")
        self.add("a")
        train = qr.in_train() or qr.pending()
        qr.start_train(self.worktree, train, self.steps)
        self.commit("fix", "fix.txt", "fix")
        self.add("fix", "", "--priority")
        self.steps.fixes = [lambda: None]
        qr.await_fix(self.worktree, self.steps, train)
        self.assertEqual([e.lane for e in train], ["a", "fix"])
        self.assertEqual(self.lanes("train"), ["a", "fix"])
        self.assertIn(" PRIORITY fix join the train", self.events())
        self.assertIn("fix.txt", git(self.worktree, "ls-tree", "--name-only", "origin/integ"))

    def test_a_red_train_evicts_the_lane_that_turns_it_red_and_lands_the_rest(self):
        self.set_evict(True)
        for lane, name in (("a", "a.txt"), ("b", "gate-bad"), ("c", "c.txt")):
            self.commit(lane, name, "x")
            self.add(lane)
        self.run_queue(once=True)
        self.assertEqual((self.lanes("landed"), self.lanes("needs-author"), self.lanes("train")), (["a", "c"], ["b"], []))
        self.assertRegex(self.events(), r" EVICTED b bootstrap VERIFY full=1 bootstrap=0 \| FAIL: test_x ")
        self.assertRegex(self.events(), r" NEEDS-AUTHOR b EVICTED bootstrap ")
        # the bisect is announced, and each probe named, so that its gates do not look like restarts of the batch
        self.assertRegex(self.events(), r" BISECT bootstrap red at [0-9a-f]{7,} \(VERIFY full=1 bootstrap=0 \| FAIL: test_x\)"
                                        r": probing 3 lane\(s\)")
        self.assertIn(" PROBE bootstrap on master + nothing\n", self.events())
        self.assertIn(" PROBE bootstrap on master + a b\n", self.events())
        # the rest re-run only the red stage (and regen, which commits the merged tree's generated files)
        after = self.steps.calls[self.steps.calls.index("bootstrap") + 1:]
        self.assertEqual([c for c in after if c in ("preflight", "regen", "spot", "smoke", "bootstrap")][-2:], ["regen", "bootstrap"])
        self.assertNotIn("wait", self.steps.calls)
        self.assertEqual(sorted(self.master_files()), ["a.txt", "base.txt", "c.txt", GOLDENS])

    def add_lanes(self, *lanes):
        for lane, name in lanes:
            self.commit(lane, name, "x")
            self.add(lane)

    def between(self, first, last):
        """The recorded calls between the first `first` and the next `last`."""
        calls = self.steps.calls
        start = calls.index(first)
        return calls[start:calls.index(last, start + 1) + 1] if last in calls[start + 1:] else calls[start:]

    def test_a_dev_reproducible_bootstrap_red_is_attributed_with_dev_probes_only(self):
        self.set_evict(True)
        self.add_lanes(("a", "a.txt"), ("b", "dev-bad"), ("c", "c.txt"))
        self.run_queue(once=True)
        self.assertEqual((self.lanes("landed"), self.lanes("needs-author")), (["a", "c"], ["b"]))
        self.assertRegex(self.events(), r" ATTRIBUTE bootstrap red: re-running 1 failing test\(s\) with the dev compiler")
        self.assertIn(" PROBE dev re-run on master + nothing\n", self.events())
        self.assertIn(" PROBE dev re-run on master + a b\n", self.events())
        self.assertRegex(self.events(), r" EVICTED b bootstrap \(dev re-run: run/x.charmi\) ")
        self.assertNotIn(" PROBE bootstrap ", self.events())
        self.assertEqual(self.steps.dev_names, ["run/x.charmi"])
        after = self.steps.calls[self.steps.calls.index("dev"):]
        self.assertEqual(after.count("bootstrap"), 1)  # only the rest's re-run, after the eviction

    def test_a_pair_that_is_red_only_together_under_the_dev_compiler_is_named(self):
        self.set_evict(True)
        self.add_lanes(("a", "dev-pair-a"), ("m", "m.txt"), ("b", "dev-pair-b"))
        self.run_queue(once=True)
        self.assertRegex(self.events(), r" EVICTED b bootstrap \(dev re-run: run/x.charmi\) \(red only together with a\) ")
        self.assertEqual((self.lanes("landed"), self.lanes("needs-author")), (["a", "m"], ["b"]))

    def test_a_spot_red_is_attributed_by_re_running_the_failing_targets_only(self):
        self.set_evict(True)
        self.add_lanes(("a", "a.txt"), ("b", "spotr-A"), ("c", "c.txt"))
        self.run_queue(once=True)
        self.assertEqual((self.lanes("landed"), self.lanes("needs-author")), (["a", "c"], ["b"]))
        self.assertIn(" ATTRIBUTE spot checks red: re-running 1 target(s): run/A.charmi on the train\n", self.events())
        self.assertIn(" PROBE spot re-run on master + a b\n", self.events())
        self.assertRegex(self.events(), r" EVICTED b spot checks \(re-run: run/A.charmi\) ")
        self.assertNotIn(" PROBE spot checks ", self.events())
        calls = self.steps.calls
        first = calls.index("spot")
        resumed = calls.index("spot", first + 1)  # the train's own spot stage again, after the eviction
        self.assertEqual({c for c in calls[first + 1:resumed] if c != "regen"}, {"spot-rerun"})

    def test_two_lanes_failing_two_targets_are_evicted_without_a_full_spot_run_between(self):
        self.set_evict(True)
        self.add_lanes(("a", "spotr-A"), ("m", "m.txt"), ("b", "spotr-B"))
        self.run_queue(once=True)
        self.assertEqual((self.lanes("landed"), self.lanes("needs-author")), (["m"], ["a", "b"]))
        events = self.events()
        evicted_a = events.index(" EVICTED a spot checks (re-run: run/A.charmi run/B.charmi)")
        still = events.index(" ATTRIBUTE still red after evicting a: run/B.charmi")
        evicted_b = events.index(" EVICTED b spot checks (re-run: run/B.charmi)")
        self.assertLess(evicted_a, still)
        self.assertLess(still, evicted_b)
        self.assertEqual(self.steps.calls.count("spot"), 2)  # the red one, and the resumed one that is green
        self.assertIn(" ATTRIBUTE green after evicting b: resuming at the spot checks", events)

    def test_a_spot_red_whose_re_run_is_green_on_the_train_is_a_flake_and_the_train_continues(self):
        self.set_evict(True)
        self.steps.spot_names = ["run/flaky.charmi"]
        self.add_lanes(("a", "a.txt"), ("b", "spot-bad"))
        self.run_queue(once=True)
        events = self.events()
        self.assertIn(" FLAKE 1 target(s): run/flaky.charmi: green on the train when run again; continuing at the smoke stage", events)
        self.assertNotIn(" PROBE spot", events)
        self.assertEqual(self.steps.calls.count("spot"), 1)  # not run again
        self.assertEqual((self.lanes("landed"), self.lanes("needs-author")), (["a", "b"], []))

    def test_a_capped_spot_re_run_red_on_master_alone_is_a_red_master_not_a_bisect(self):
        """2026-11-28: capped runs skipped the TrunkRed check and fell back to 90 min of spot probes."""
        probed = []
        def probe(lanes):
            probed.append(lanes)
            return True, "FAIL: test_overview (tests.charmc.test_charmi_cmd.HelpTests.test_overview)"
        with mock.patch.object(qr, "git"), mock.patch.object(qr, "log"):
            with self.assertRaises(qr.TrunkRed):
                qr.attribute_by_rerun(".", None, ["a", "b"], "spot checks", "1 target(s)", lambda: (False, "red"),
                                      probe, "spot re-run", "spot", rerun_decides=False, trunk_decides=True)
        self.assertEqual(probed, [[]])

    def priority_fix_queued_mid_train(self):
        """master is red on run/A (a `spotr-A` file); lane `p`, queued --priority while the train runs, removes it."""
        self.set_evict(True)
        self.commit("master", "spotr-A", "x")
        git(self.main, "push", "-q", "origin", "master")
        git(self.main, "checkout", "-q", "-B", "p", "master")
        git(self.main, "rm", "-q", "spotr-A")
        git(self.main, "commit", "-q", "-m", "p: fix the trunk")
        git(self.main, "push", "-q", "-f", "origin", "p")
        git(self.main, "checkout", "-q", "master")
        self.add_lanes(("a", "a.txt"), ("b", "b.txt"))
        real_spot = self.steps.spot
        def spot_then_queue_p(tests):
            if not self.lanes("pending") and "p" not in self.lanes("train"):
                self.add("p", "", "--priority")
            return real_spot(tests)
        self.steps.spot = spot_then_queue_p

    def test_a_spot_red_that_master_fixed_during_the_gate_is_re_run_on_the_new_master_not_probed(self):
        self.set_evict(True)
        self.commit("master", "spotr-A", "x")
        git(self.main, "push", "-q", "origin", "master")
        self.add_lanes(("a", "a.txt"), ("b", "b.txt"))
        real_spot = self.steps.spot

        def spot_while_master_fixes_it(tests):
            result = real_spot(tests)  # red: the batch was built on the broken master
            git(self.main, "rm", "-q", "spotr-A")
            git(self.main, "commit", "-q", "-m", "fix the trunk")
            git(self.main, "push", "-q", "origin", "master")
            return result
        self.steps.spot = spot_while_master_fixes_it
        self.run_queue(once=True)
        events = self.events()
        self.assertIn(" STALE spot checks red on a batch built before ", events)
        self.assertNotIn(" PROBE ", events)
        self.assertEqual(self.steps.calls.count("spot"), 1)  # only the failing targets ran again
        self.assertEqual((self.lanes("landed"), self.lanes("needs-author")), (["a", "b"], []))

    def test_a_green_train_runs_the_smoke_stage_once_between_the_spot_checks_and_the_bootstrap(self):
        self.add_lanes(("a", "a.txt"))
        self.run_queue(once=True)
        stages = [c for c in self.steps.calls if c in ("preflight", "regen", "spot", "smoke", "bootstrap")]
        self.assertEqual(stages, ["preflight", "regen", "spot", "smoke", "bootstrap"])

    def test_a_spot_red_naming_nothing_is_bisected_as_before(self):
        self.set_evict(True)
        self.add_lanes(("a", "a.txt"), ("b", "spot-bad"))  # "FAIL: test_spot": no target
        self.run_queue(once=True)
        self.assertNotIn("ATTRIBUTE", self.events())
        self.assertNotIn("spot-rerun", self.steps.calls)
        self.assertEqual(self.lanes("needs-author"), ["b"])

    def test_a_bootstrap_red_without_failing_tests_does_not_use_the_dev_compiler(self):
        self.set_evict(True)
        self.add_lanes(("a", "a.txt"), ("b", "gate-bad"))
        self.run_queue(once=True)
        self.assertNotIn("dev", self.steps.calls)
        self.assertNotIn("ATTRIBUTE", self.events())
        self.assertRegex(self.events(), r" EVICTED b bootstrap ")

    def test_two_lanes_that_fail_only_together_are_named_as_a_pair(self):
        self.set_evict(True)
        for lane, name in (("a", "pair-a"), ("m", "m.txt"), ("b", "pair-b")):
            self.commit(lane, name, "x")
            self.add(lane)
        self.run_queue(once=True)
        self.assertRegex(self.events(), r" EVICTED b bootstrap \(red only together with a\) ")
        self.assertEqual((self.lanes("landed"), self.lanes("needs-author")), (["a", "m"], ["b"]))
        self.assertEqual(self.steps.kept, [self.steps.kept[0]])  # the red stage's logs were kept once, before probing
        self.assertGreater(self.steps.probe_count, 0)

    def test_two_culprits_are_both_evicted_in_turn(self):
        self.set_evict(True)
        for lane, name in (("a", "lint-bad"), ("b", "b.txt"), ("c", "spot-bad")):
            self.commit(lane, name, "x")
            self.add(lane)
        self.run_queue(once=True)
        self.assertEqual((self.lanes("landed"), self.lanes("needs-author")), (["b"], ["a", "c"]))
        self.assertEqual(self.events().count("Z EVICTED "), 2)

    def test_an_evicted_lane_is_held_until_its_branch_moves_then_lands(self):
        self.set_evict(True)
        self.commit("a", "gate-bad", "x")
        self.commit("b", "b.txt", "x")
        self.add("a")
        self.add("b")
        self.run_queue(once=True)
        self.assertEqual(self.lanes("needs-author"), ["a"])
        self.steps.calls.clear()
        self.run_queue(once=True)  # a's branch has not moved: no train
        self.assertEqual(self.steps.calls, [])
        git(self.main, "checkout", "-q", "-B", "a", "origin/a")
        git(self.main, "rm", "-q", "gate-bad")
        git(self.main, "commit", "-q", "-m", "a: fixed")
        git(self.main, "push", "-q", "origin", "a")
        git(self.main, "checkout", "-q", "master")
        self.run_queue(once=True)
        self.assertEqual(self.lanes("landed"), ["a", "b"])
        self.assertIn(" RETRY a ", self.events())

    def test_a_manual_eviction_abandons_the_gate_and_merges_the_rest_again(self):
        self.set_evict(True)
        for lane, name in (("a", "a.txt"), ("b", "b.txt"), ("c", "c.txt")):
            self.commit(lane, name, "x")
            self.add(lane)
        calls = []

        def evict_b_in_the_gate():
            calls.append(1)
            if len(calls) == 1:
                with contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(qr.main(["evict", "b", "--reason", "slow"]), 0)
                raise qr.EvictionRequested()

        self.steps.on_gate = evict_b_in_the_gate
        self.run_queue(once=True)
        self.assertEqual((self.lanes("landed"), self.lanes("needs-author"), self.lanes("train")), (["a", "c"], ["b"], []))
        self.assertIn(" EVICTED b (manual: slow)\n", self.events())
        self.assertEqual(len(calls), 2)  # the gate ran again on the remaining lanes
        self.assertEqual(sorted(self.master_files()), ["a.txt", "base.txt", "c.txt", GOLDENS])
        self.assertEqual(os.listdir(qr.evict_dir()), [])

    def test_evict_takes_a_pending_lane_to_needs_author_and_rm_removes_it(self):
        self.commit("a", "a.txt", "x")
        self.add("a")
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(qr.main(["evict", "a", "--reason", "wrong"]), 0)
            self.assertEqual((self.lanes("pending"), self.lanes("needs-author")), ([], ["a"]))
            self.assertEqual(qr.main(["evict", "nope"]), 1)
            self.assertEqual(qr.main(["rm", "a"]), 0)
        self.assertEqual((self.lanes("needs-author"), self.lanes("removed")), ([], ["a"]))

    def test_a_running_stage_is_killed_by_its_process_group_when_an_eviction_is_requested(self):
        steps = qr.Steps(self.worktree)
        self.patch(qr, "EVICT_POLL_SECONDS", 0.05)
        with open(os.path.join(qr.evict_dir(), "x"), "w", encoding="utf-8") as f:
            f.write("r\n")
        with self.assertRaises(qr.EvictionRequested):
            steps.sh("probe", "sh", "-c", "sleep 600 & wait", write_log=False)

    def test_a_single_red_lane_is_evicted_and_nothing_lands(self):
        self.set_evict(True)
        self.commit("a", "lint-bad", "x")
        self.add("a")
        self.run_queue(once=True)
        self.assertEqual((self.lanes("needs-author"), self.lanes("landed"), self.lanes("train")), (["a"], [], []))
        self.assertNotIn("lint-bad", self.master_files())

    def test_a_tip_pushed_during_the_batch_runs_every_stage_after_an_eviction(self):
        # QueueLife_moved-tip.cfg: b is evicted at the bootstrap after a pushed a2 (red at the spot checks); the
        # batch merged again at a2 must not resume at the bootstrap, which would land a2 untested.
        self.set_evict(True)
        self.commit("a", "a.txt", "x")
        self.commit("b", "gate-bad", "x")
        self.add("a")
        self.add("b")
        archive = self.steps.archive_eviction

        def push_a2_then_archive(lane):  # the author pushes after the probes named b, before the batch is merged again
            if lane == "b":
                self.commit("a", "spot-bad", "x", branch_from="origin/a")
            return archive(lane)

        self.steps.archive_eviction = push_a2_then_archive
        self.run_queue(once=True)
        self.assertNotIn("spot-bad", self.master_files())  # landed untested before the fix
        self.assertIn(" MOVED a during the batch: every stage runs again", self.events())
        self.assertEqual(sorted(self.lanes("needs-author")), ["a", "b"])

    def test_a_restart_between_the_push_and_the_record_keeps_the_lanes_merges(self):
        # QueueLife_crash-record.cfg: the runner stops after the trunk push; the next one records the lanes landed
        # with their merges (master-ci's revert finds them), not "already on master" nor batched again.
        self.set_evict(True)
        for lane in ("a", "b"):
            self.commit(lane, f"{lane}.txt", "x")
            self.add(lane)

        class Stopped(Exception):
            pass

        def stop():
            raise Stopped()

        self.steps.kick_master_ci = stop
        with self.assertRaises(Stopped):
            self.run_queue(once=True)
        self.assertEqual(self.lanes("train"), ["a", "b"])
        del self.steps.kick_master_ci
        self.steps.calls.clear()
        self.run_queue(once=True)
        self.assertEqual(self.lanes("landed"), ["a", "b"])
        self.assertNotIn("bootstrap", self.steps.calls)  # no batch gate again
        merges = git(self.main, "rev-list", "--first-parent", "--merges", "origin/master").split()
        for entry in qr.entries("landed"):
            with open(entry.path, encoding="utf-8") as f:
                self.assertIn(json.load(f)["merge"], merges)

    def test_a_stale_listing_does_not_release_a_lane_held_again_at_its_new_tip(self):
        # QueueLife_release-listed.cfg: two release_moved callers list the held lane; one releases it, the batch holds
        # it again at the new tip, and the other's stale Entry must not release it a second time.
        self.commit("a", "a.txt", "x")
        self.add("a")
        qr.hold_for_author(qr.pending()[0], "CONFLICT", "x", self.worktree, tip=git(self.main, "rev-parse", "origin/a"))
        stale = qr.needing_author()
        self.commit("a", "a2.txt", "x", branch_from="origin/a")
        qr.fetch_or_log(self.worktree)
        qr.release_moved(self.worktree)
        self.assertEqual(self.lanes("pending"), ["a"])
        qr.hold_for_author(qr.pending()[0], "CONFLICT", "x", self.worktree, tip=git(self.main, "rev-parse", "origin/a"))
        with mock.patch.object(qr, "needing_author", lambda: stale):
            qr.release_moved(self.worktree)
        self.assertEqual(self.lanes("needs-author"), ["a"])

    def test_a_red_train_waits_with_no_deadline_and_lands_nothing(self):
        self.commit("a", "lint-bad", "x")
        self.add("a")
        self.steps.fixes = [self.fixer("base.txt")]  # a push that does not fix it: red again, wait again
        with self.assertRaises(StillWaiting):
            self.run_queue(once=True)
        self.assertEqual(self.steps.calls, ["begin", "preflight", "wait", "preflight", "wait"])
        self.assertEqual(self.events().count(" RED preflight at "), 2)
        self.assertEqual((self.lanes("train"), self.lanes("landed")), (["a"], []))
        self.assertNotIn("lint-bad", self.master_files())

    def test_lanes_added_during_a_red_train_go_in_the_next_train(self):
        self.commit("a", "spot-bad", "x")
        self.commit("d", "d.txt", "d")
        self.add("a")

        def add_d_then_fix():
            self.add("d")
            self.fixer("spot-bad")()
        self.steps.fixes = [add_d_then_fix]
        self.run_queue()
        self.assertIn(" TRAIN 1 lane(s): a\n", self.events())
        self.assertIn(" TRAIN 1 lane(s): d\n", self.events())
        first_landing = self.events().index(" LANDED a ")
        self.assertLess(first_landing, self.events().index(" TRAIN 1 lane(s): d\n"))
        self.assertEqual(self.lanes("landed"), ["a", "d"])
        self.assertEqual(self.steps.calls.count("publish"), 2)
        self.assertFalse(qr.runner_alive())

    def master_moves_during_the_gate(self, path: str) -> None:
        gate = self.steps.bootstrap_gate

        def gate_then_master_moves():
            self.commit("master", path, "m", branch_from=None)
            git(self.main, "push", "-q", "origin", "master")
            return gate()
        self.steps.bootstrap_gate = gate_then_master_moves

    def test_a_master_move_charmc_does_not_compile_lands_without_a_spot_re_run(self):
        self.commit("a", "a.txt", "a")
        self.add("a", "tests.unit.test_a")
        self.master_moves_during_the_gate("tools/m.py")
        self.patch(qr.lane_class, "classify", classify_real)  # the master move is classified for real: FAST
        self.run_queue(once=True)
        self.assertEqual(self.steps.calls, ["begin", "preflight", "regen", "spot", "smoke", "bootstrap", "publish", "candidate_seed"])
        self.assertIn("changes nothing charmc compiles", self.events())
        self.assertEqual(self.lanes("landed"), ["a"])

    def test_when_master_moves_it_is_merged_in_and_only_the_spot_checks_run_again(self):
        self.commit("a", "a.txt", "a")
        self.add("a", "tests.unit.test_a")
        gate = self.steps.bootstrap_gate

        def gate_then_master_moves():
            self.commit("master", "charmc/m.txt", "m", branch_from=None)
            git(self.main, "push", "-q", "origin", "master")
            return gate()
        self.steps.bootstrap_gate = gate_then_master_moves
        self.run_queue(once=True)
        self.assertEqual(self.steps.calls, ["begin", "preflight", "regen", "spot", "smoke", "bootstrap", "spot", "publish", "candidate_seed"])
        self.assertIn(" MASTER moved: merging origin/master into integ", self.events())
        self.assertTrue({"a.txt", "charmc/m.txt"} <= set(self.master_files()))
        self.assertEqual(self.lanes("landed"), ["a"])

    def gated_records(self):
        path = qr.gated_dir()
        records = {}
        for name in os.listdir(path) if os.path.isdir(path) else []:
            with open(os.path.join(path, name), encoding="utf-8") as f:
                records[name] = f.read()
        return records

    def test_a_landed_train_records_the_gated_tree_for_master_ci(self):
        self.commit("a", "tools/wasm_seed.py", "a")  # seed tooling: the batch keeps the full gate, which records
        self.add("a")
        self.steps.gate = lambda: (self.steps.calls.append("gate"), (True, "BASE x\nnoise\nVERIFY full=0 bootstrap=0 9 s\n"))[1]
        self.run_queue(once=True)
        master = git(self.main, "rev-parse", "origin/master")
        record = self.gated_records()[git(self.main, "rev-parse", "origin/master^{tree}")]
        self.assertTrue(record.startswith(master + " gate "))
        self.assertIn("VERIFY full=0 bootstrap=0 9 s\n", record)
        self.assertNotIn("noise", record)

    def test_a_red_gate_records_nothing_and_a_master_merged_after_the_gate_is_not_gated(self):
        self.commit("a", "gate-bad", "x")
        self.add("a")
        with self.assertRaises(StillWaiting):
            self.run_queue(once=True)
        self.assertEqual(self.gated_records(), {})
        self.fixer("gate-bad")()
        gate = self.steps.bootstrap_gate

        def gate_then_master_moves():
            self.commit("master", "m.txt", "m", branch_from=None)
            git(self.main, "push", "-q", "origin", "master")
            return gate()
        self.steps.bootstrap_gate = gate_then_master_moves
        self.run_queue(once=True)
        self.assertEqual(self.lanes("landed"), ["a"])
        # master is the gated tree merged with m.txt, which no gate saw: master-ci gives it the full run
        self.assertNotIn(git(self.main, "rev-parse", "origin/master^{tree}"), self.gated_records())
        self.assertEqual(self.gated_records(), {})  # a fast-gated tree is never recorded

    def test_a_resumed_train_whose_gate_merges_a_moved_master_lands(self):
        self.commit("a", "a.txt", "a")
        self.commit("a", "gate-bad", "x", branch_from="a")
        self.add("a")
        with self.assertRaises(StillWaiting):
            self.run_queue(once=True)  # red gate; the runner stops while it waits
        self.commit("master", "m.txt", "m", branch_from=None)
        git(self.main, "push", "-q", "origin", "master")
        self.fixer("gate-bad")()  # pushed while no runner ran: the next one resumes and gates it
        gate = self.steps.bootstrap_gate

        def gate_merging_master():  # gate.sh merges a moved origin/master into HEAD before it gates
            git(self.worktree, "fetch", "-q", "origin")
            git(self.worktree, "merge", "-q", "--no-edit", "origin/master")
            return gate()
        self.steps.calls, self.steps.bootstrap_gate = [], gate_merging_master
        self.run_queue(once=True)
        self.assertIn(" RESUMED train a ", self.events())
        self.assertEqual(self.steps.calls, ["preflight", "regen", "spot", "smoke", "bootstrap", "publish", "candidate_seed"])
        self.assertEqual(self.events().count(" PUSHED origin/integ "), 0)
        self.assertEqual(self.lanes("landed"), ["a"])
        self.assertTrue({"a.txt", "m.txt"} <= set(self.master_files()))
        self.assertNotIn("gate-bad", self.master_files())

    def test_add_checks_the_branch_and_a_lane_in_the_train_cannot_be_removed(self):
        code, out = self.add("nowhere")
        self.assertEqual(code, 2)
        self.assertIn("push the branch first", out)
        self.commit("a", "a.txt", "a")
        self.assertEqual(self.add("a")[0], 0)
        self.assertIn("already pending", self.add("origin/a")[1])
        qr.pending()[0].move("train")
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertEqual(qr.main(["rm", "a"]), 1)
        self.assertIn("in the running train", err.getvalue())
        self.commit("a", "a2.txt", "more", branch_from="a")
        self.assertIn("goes in the next one", self.add("a")[1])
        self.assertEqual(self.lanes("pending"), ["a"])
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(qr.main(["rm", "a"]), 0)
        self.assertEqual(self.lanes("removed"), ["a"])

    def test_a_lane_that_reached_master_another_way_is_cleared(self):
        self.commit("a", "a.txt", "a")
        self.add("a")
        git(self.main, "push", "-q", "origin", "origin/a:master")
        self.run_queue(once=True)
        self.assertEqual(self.lanes("landed"), ["a"])
        self.assertEqual(self.steps.calls, [])
        self.assertIn(" LANDED a (already on master)", self.events())

    def test_tests_that_match_nothing_are_dropped_with_a_note(self):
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
        self.assertIn(" NOTE a: --tests target(s) matching no test, not run: -k typo, std.none", self.events())

    def test_add_refuses_a_test_file_missing_on_the_tip_and_the_train_drops_one_the_merge_removed(self):
        self.commit("a", "tests/real.charmi", "test")
        code, out = self.add("a", "tests/real.charmi tests/gone.charmi")
        self.assertEqual(code, 2)
        self.assertIn("do not exist on a", out)
        self.assertIn("tests/gone.charmi", out)
        self.assertEqual(self.add("a", "-k gone/x tests/real.charmi")[0], 0)

        class E:
            lane, tests = "a", "std.x tests/real.charmi tests/gone.charmi"
        os.makedirs(os.path.join(self.worktree, "tests"), exist_ok=True)
        with open(os.path.join(self.worktree, "tests", "real.charmi"), "w", encoding="utf-8"):
            pass
        with mock.patch.object(qr.subprocess, "run", return_value=mock.Mock(returncode=0, stdout="")):
            self.assertEqual(qr.matched_tests(self.worktree, E()), ["std.x", "tests/real.charmi"])
        self.assertIn(" WARN a: --tests file(s) not in the merged tree, not run: tests/gone.charmi", self.events())

    def test_evicting_a_lane_keeps_the_fixers_merges_of_the_other_lanes(self):
        self.set_evict(True)
        self.patch(qr, "CONFLICTS_TO_AUTHOR", False)  # the conflict waits for a fixer
        self.patch(qr, "clashes_with", lambda worktree: lambda lane, other: False)
        self.commit("a", "base.txt", "a's version\n")
        self.commit("b", "base.txt", "b's version\n")  # conflicts with a: the fixer resolves it
        self.commit("c", "spot-bad", "x")  # the culprit
        for lane in "abc":
            self.add(lane)
        self.steps.fixes = [self.fixer(merge="b")]
        self.run_queue(once=True)
        self.assertEqual((self.lanes("landed"), self.lanes("needs-author")), (["a", "b"], ["c"]))
        self.assertIn(" KEPT the fixer's resolution of b ", self.events())
        self.assertNotIn(" CONFLICT b: not merged", self.events().split("EVICTED")[1])
        self.assertEqual(self.master_text("base.txt"), "b's version")
        self.assertNotIn("spot-bad", self.master_files())

    def entry_data(self, lane):
        (name,) = [n for n in os.listdir(qr.state("pending")) if n.endswith(f"-{lane}.json")]
        with open(os.path.join(qr.state("pending"), name), encoding="utf-8") as f:
            return json.load(f)

    def test_add_warns_of_a_conflict_with_master_and_with_a_queued_lane_and_still_queues(self):
        self.commit("a", "shared.txt", "a\n")
        self.commit("b", "shared.txt", "b\n")
        self.commit("c", "base.txt", "c\n")  # conflicts with master once master moves on
        self.commit("master", "base.txt", "master moved\n")
        git(self.main, "push", "-q", "origin", "master")
        self.assertEqual(self.add("a")[0], 0)
        code, out = self.add("b")
        self.assertEqual(code, 0)
        self.assertIn("WARNING b conflicts with queued lane a: shared.txt", out)
        self.assertNotIn("conflicts with origin/master", out)
        self.assertEqual(self.entry_data("b")["clashes"], {"a": ["shared.txt"]})
        self.assertIn(" CLASH b with a: shared.txt", self.events())
        code, out = self.add("c")
        self.assertIn("WARNING c conflicts with origin/master: base.txt", out)
        self.assertEqual(self.lanes("pending"), ["a", "b", "c"])

    def test_add_does_not_blame_a_lane_for_a_queued_lane_that_clashes_with_master(self):
        self.commit("old", "base.txt", "old\n")
        self.commit("master", "base.txt", "master moved\n")
        git(self.main, "push", "-q", "origin", "master")
        self.commit("new", "new.txt", "new\n")
        self.add("old")
        code, out = self.add("new")
        self.assertEqual((code, self.entry_data("new")["clashes"]), (0, {}))
        self.assertNotIn("WARNING new", out)

    def test_add_says_nothing_of_clean_lanes_and_of_generated_files_the_train_resolves(self):
        self.commit("a", GOLDENS, "a goldens\n")
        self.commit("b", GOLDENS, "b goldens\n")
        self.add("a")
        code, out = self.add("b")
        self.assertEqual((code, self.entry_data("b")["clashes"]), (0, {}))
        self.assertNotIn("WARNING", out)

    def run_add_smoke(self, exit_code, flags=(), machost=False):
        """`add --smoke` in a checkout of lane a, ci.sh replaced by a stand-in that exits with exit_code; machost
        usable or not (never probed), its `./x remote` run answering remote_code."""
        real_run = subprocess.run
        self.remote_cmd = None

        def run(cmd, *rest, **kw):
            if cmd[0].endswith("/x") and cmd[1:2] == ["remote"]:
                self.remote_cmd = cmd
                return mock.Mock(returncode=self.remote_code)
            if cmd[0] == "./x":
                self.smoke_cmd = cmd
                return mock.Mock(returncode=exit_code)
            return real_run(cmd, *rest, **kw)
        out = io.StringIO()
        with mock.patch.object(qr.subprocess, "run", run), mock.patch.object(qr, "machost_usable", lambda: machost), \
                contextlib.chdir(self.main), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            return qr.main(["add", "a", "--no-start", *flags, "--tests", "std.x"])

    def test_smoke_red_does_not_queue_and_green_does(self):
        self.commit("a", "a.txt", "a\n")
        git(self.main, "checkout", "-q", "a")
        self.addCleanup(git, self.main, "checkout", "-q", "master")
        self.assertEqual(self.run_add_smoke(1, ["--smoke"]), 1)
        self.assertEqual(self.lanes("pending"), [])
        self.assertEqual(self.run_add_smoke(0, ["--smoke"]), 0)
        self.assertEqual(self.lanes("pending"), ["a"])
        self.assertIn("GATE_TESTS=std.x", self.smoke_cmd)
        self.assertTrue(self.entry_data("a")["smoke"])

    remote_code = 0

    def test_smoke_runs_the_lane_tests_on_machost_when_usable(self):
        self.commit("a", "a.txt", "a\n")
        git(self.main, "checkout", "-q", "a")
        self.addCleanup(git, self.main, "checkout", "-q", "master")
        self.remote_code = 1
        self.assertEqual(self.run_add_smoke(0, ["--smoke"], machost=True), 1)  # red there: not queued, ci.sh not run
        self.assertEqual(self.remote_cmd[1:], ["remote", "q", "test", "std.x"])
        self.remote_code = 0
        self.assertEqual(self.run_add_smoke(0, ["--smoke"], machost=True), 0)
        self.assertIn("GATE_TESTS=", self.smoke_cmd)  # the local smoke no longer runs them
        self.assertNotIn("GATE_TESTS=std.x", self.smoke_cmd)

    def test_smoke_is_opt_in(self):
        self.commit("a", "a.txt", "a\n")
        git(self.main, "checkout", "-q", "a")
        self.addCleanup(git, self.main, "checkout", "-q", "master")
        self.smoke_cmd = None
        self.assertEqual(self.run_add_smoke(1), 0)  # a red smoke would have refused it
        self.assertIsNone(self.smoke_cmd)
        self.assertFalse(self.entry_data("a")["smoke"])

    def test_smoke_of_another_checkout_is_refused(self):
        self.commit("a", "a.txt", "a\n")  # this checkout's HEAD is master, not origin/a
        self.assertEqual(self.run_add_smoke(0, ["--smoke"]), 1)
        self.assertEqual(self.lanes("pending"), [])


class AddTestsCheckTest(unittest.TestCase):
    """`./x queue add --tests` takes test targets and `-k NAME`, not a command line."""

    def test_corpus_shorthand_names_and_modules_are_not_missing_files(self):
        present = {"tests/run/web_live_follow.charmi", "tests/reject/x.charmi", "tests/run/y.charmi"}
        exists = present.__contains__
        tests = "run/web_live_follow reject/x std.http tests.unit.test_x -k run/nope -k a/b tests/run/y.charmi"
        self.assertEqual(qr.missing_test_files(tests, exists), [])
        self.assertEqual(qr.missing_test_files("run/gone tests/run/gone.charmi reject/x", exists),
                         ["run/gone", "tests/run/gone.charmi"])

    def test_a_command_line_is_refused_naming_its_words(self):
        self.assertEqual(qr.bad_test_words("uv run python -m unittest tests.unit.test_cache_entry"),
                         ["uv", "run", "python", "-m", "unittest"])
        self.assertEqual(qr.bad_test_words("tests.unit.test_a std.json -k select tests/run/x.charmi"), [])
        self.assertEqual(qr.bad_test_words("tests.unit.test_a -k"), ["-k (with no name)"])
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            code = qr.cmd_add(type("Args", (), {"lane": "l", "tests": "./x test std.json", "no_start": True, "smoke": False, "quiet": False})())
        self.assertEqual(code, 2)
        self.assertIn("not targets: ./x test", err.getvalue())


class EvictionLogsTest(unittest.TestCase):
    """The red stage's logs survive the bisect; `./x why` lists them before the probes' evidence."""

    def test_probes_keep_the_red_logs_and_why_shows_the_original_failure_first(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        with mock.patch.dict(os.environ, {"CHARMI_CPU_WEIGHT": "1", "CHARMI_IO_WEIGHT": "1"}):
            steps = qr.Steps(tmp.name)
        steps.log_dir = os.path.join(tmp.name, "logs")
        steps.begin()
        steps.write_stage_log("full gate", False, "original failure line")
        steps.keep_red_logs("abc1234")
        with steps.probe_logs():
            steps.write_stage_log("full gate", False, "probe one failure")
        with steps.probe_logs():
            steps.write_stage_log("full gate", True, "probe two fine")
        self.assertEqual(sorted(os.listdir(steps.log_dir)), ["probe-1", "probe-2", "red-abc1234"])
        self.assertEqual(os.listdir(os.path.join(steps.log_dir, "red-abc1234")), ["train-full-gate.out"])
        for age, rel in enumerate(("red-abc1234", "probe-1", "probe-2")):  # fix the order why sorts by
            path = os.path.join(steps.log_dir, rel, "train-full-gate.out")
            os.utime(path, (1000 + age, 1000 + age))
        why = subprocess.run([os.path.join(ROOT, "x"), "why", steps.log_dir], capture_output=True, text=True,
                             check=False).stdout
        self.assertLess(why.index("red-abc1234/train-full-gate.out"), why.index("probe-1/train-full-gate.out"))
        self.assertNotIn("probe-2/train-full-gate.out", why)  # green: not shown
        steps.begin()
        self.assertEqual(os.listdir(steps.log_dir), [])

    def test_an_evictions_logs_survive_the_next_train(self):
        """The next train starts at once after an eviction; its begin() deleted the only evidence (r-codes,
        2026-11-23)."""
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        with mock.patch.dict(os.environ, {"CHARMI_CPU_WEIGHT": "1", "CHARMI_IO_WEIGHT": "1"}):
            steps = qr.Steps(tmp.name)
        steps.log_dir = os.path.join(tmp.name, "logs")
        for attempt in ("first", "second"):  # a lane evicted again: only its latest eviction is kept
            steps.begin()
            steps.write_stage_log("full gate", False, f"{attempt} failure")
            steps.keep_red_logs("abc1234")
            with steps.probe_logs():
                steps.write_stage_log("full gate", False, "probe failure")
            kept = steps.archive_eviction("lane")
        steps.begin()
        self.assertEqual(kept, os.path.join(steps.log_dir, "evicted", "lane"))
        self.assertEqual(sorted(os.listdir(kept)), ["probe-1", "red-abc1234"])
        with open(os.path.join(kept, "red-abc1234", "train-full-gate.out"), encoding="utf-8") as f:
            self.assertIn("second failure", f.read())

    def test_the_evidence_is_the_verdict_not_gits_warnings_on_stderr(self):
        """stderr is interleaved with stdout, and the evidence skips git's warnings: the rename-limit warning was
        the whole EVICTED line of r-codes (2026-11-23)."""
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        with mock.patch.dict(os.environ, {"CHARMI_CPU_WEIGHT": "1", "CHARMI_IO_WEIGHT": "1"}):
            steps = qr.Steps(tmp.name)
        steps.log_dir = os.path.join(tmp.name, "logs")
        script = ("echo 'warning: exhaustive rename detection was skipped due to too many files.' >&2; "
                  "echo '  charmc  FAIL'; echo 'VERIFY full=1 bootstrap=0 1200 s'; "
                  "echo 'warning: you may want to set your diff.renameLimit variable' >&2; exit 1")
        ok, out = steps.sh("full gate", "sh", "-c", script)
        self.assertFalse(ok)
        self.assertLess(out.index("rename detection"), out.index("VERIFY"))  # in order, not stderr last
        self.assertEqual(qr.failure_lines(out), "charmc  FAIL | VERIFY full=1 bootstrap=0 1200 s")
        self.assertEqual(qr.failure_lines("warning: x\nlast line\nwarning: y\n"), "last line")

    def test_a_timed_out_target_is_the_evidence_not_the_corpus_summary(self):
        """Spot checks of train c9be805a8 (2026-11-28): the lane tests hit sh's 3600 s timeout, the corpus passed,
        and the INFRA line read `200 passed, 0 failed`, as if a pass were re-run."""
        out = ("$ ./x test std.fiber std.io\n/q/x test std.fiber: no result in 3600 s\n$ ./x test -k run/a.charmi\n"
               "PASS     run/a.charmi\n\n200 passed, 0 failed, 0 test bugs (of 200 tests)\n")
        self.assertEqual(qr.failure_lines(out, 2), "/q/x test std.fiber: no result in 3600 s")
        self.assertTrue(qr.policy.is_infra(out))

    def test_a_passing_test_whose_name_says_error_is_not_the_evidence(self):
        # fix-perf-3, 2026-12-06: the summary was five `... ok` lines that contain "error".
        out = ('test std.wire: "a negative signed size is an error, not a huge size" ... ok\n'
               'test push_hub: "a hub error composes" ... ok\n'
               "FAIL run/sql_sqlite_functions.charmi: 8 functions not in the table\n"
               'test std.rpc: "surfaces a read error" ... ok\n'
               "corpus + unit (quick)    FAIL    1358\n")
        got = qr.failure_lines(out)
        self.assertNotIn("... ok", got)
        self.assertEqual(got, "FAIL run/sql_sqlite_functions.charmi: 8 functions not in the table | "
                              "corpus + unit (quick)    FAIL    1358")

    def test_failure_lines_lead_with_the_first_failing_test_and_name_a_kill(self):
        noise = "".join(f"FAIL     t{i}\n" for i in range(8))
        out = ("    FAIL: test_x (m.C.test_x)\n    Traceback (most recent call last):\n    AssertionError: -9 != 0 : \n"
               + noise + "GATE FAILED quick tier\n")
        got = qr.failure_lines(out)
        self.assertTrue(got.startswith("killed (memory), retry | FAIL: test_x (m.C.test_x) | AssertionError: -9 != 0"), got)
        self.assertTrue(got.endswith("GATE FAILED quick tier"), got)
        plain = qr.failure_lines("ERROR: test_y (m.C.test_y)\nValueError: boom\n")
        self.assertIn("ERROR: test_y (m.C.test_y)", plain)


class EditAndServiceTest(unittest.TestCase):
    """`./x queue edit` is seen by an Entry already loaded; the unit file is generated, never started here."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        env = mock.patch.dict(os.environ, {"CHARMI_QUEUE_DIR": os.path.join(tmp.name, "queue")})
        env.start()
        self.addCleanup(env.stop)

    def queued(self, kind: str, tests: str):
        path = os.path.join(qr.state(kind), "001-lane.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"lane": "lane", "tests": tests}, f)
        return qr.Entry(path)

    def test_a_loaded_entry_re_reads_its_tests(self):
        for kind in ("pending", "train"):
            entry = self.queued(kind, "std.a")
            self.assertEqual(entry.tests, "std.a")
            code = qr.cmd_edit(type("Args", (), {"lane": "origin/lane", "tests": "std.b -k x"})())
            self.assertEqual(code, 0)
            self.assertEqual(entry.tests, "std.b -k x")
            os.remove(entry.path)
            self.assertEqual(entry.tests, "std.b -k x")  # file gone: the last value read

    def test_edit_refuses_a_command_and_an_unknown_lane(self):
        self.queued("pending", "std.a")
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(qr.cmd_edit(type("Args", (), {"lane": "lane", "tests": "uv run x"})()), 2)
            self.assertEqual(qr.cmd_edit(type("Args", (), {"lane": "nope", "tests": "std.a"})()), 1)

    def test_the_unit_runs_the_runner_in_the_slice_without_an_idle_exit(self):
        text = qr.unit_text("/src/charmi")
        for line in ("WorkingDirectory=/src/charmi", "Slice=charmi.slice", "MemoryMax=8G", "Restart=on-failure",
                     "CPUWeight=10000", "IOWeight=10000",
                     "ExecStart=/usr/bin/env python3 -I /src/charmi/tools/coord/queue_runner.py run --forever"):
            self.assertIn(line, text.splitlines())

    def test_install_unit_writes_the_file_once(self):
        with tempfile.TemporaryDirectory() as home, mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": home}), \
                mock.patch.object(qr, "systemctl") as ctl, mock.patch.object(qr, "main_checkout", return_value="/m"):
            self.assertTrue(qr.install_unit())
            self.assertFalse(qr.install_unit())
            with open(os.path.join(home, "systemd", "user", qr.SERVICE), encoding="utf-8") as f:
                self.assertEqual(f.read(), qr.unit_text("/m"))
            ctl.assert_called_once_with("daemon-reload")


class ChunkRunTest(unittest.TestCase):
    def test_plain_and_filter_runs_are_split_and_a_mixed_run_is_kept(self):
        self.assertEqual(qr.chunk_run(["a", "b", "c"], size=2), [["a", "b"], ["c"]])
        self.assertEqual(qr.chunk_run(["-k", "x", "-k", "y", "-k", "z"], size=2), [["-k", "x", "-k", "y"], ["-k", "z"]])
        self.assertEqual(qr.chunk_run(["m", "-k", "x", "n"], size=1), [["m", "-k", "x", "n"]])
        self.assertEqual(qr.chunk_run([], size=2), [])


class SpotRunsTest(unittest.TestCase):
    """Steps.spot runs `./x test` once per run of spot_tests, all of them, and is red when any run is red."""

    def test_every_run_runs_and_one_red_run_makes_the_stage_red(self):
        with tempfile.TemporaryDirectory() as top:
            seen = os.path.join(top, "seen")
            with open(os.path.join(top, "x"), "w", encoding="utf-8") as f:
                f.write(f'#!/bin/sh\necho "$*" >> {seen}\ncase "$*" in *bad*) echo FAIL: bad; exit 1;; esac\n')
            os.chmod(os.path.join(top, "x"), 0o755)
            with mock.patch.dict(os.environ, {"HOME": top, "CHARMI_QUEUE_DIR": top}):
                steps = qr.Steps(top)
                ok, out = steps.spot([["test", "tests.unit.test_bad"], ["test", "tests.unit.test_ok", "-k", "y"]])
                with open(os.path.join(top, ".cache", "charmi-tmp", qr.QUEUE_LANE, "train-spot-checks.out"),
                          encoding="utf-8") as f:
                    logged = f.read()  # every run's output, not only the last run's
                self.assertIn("FAIL: bad", logged)
                self.assertIn("test_ok -k y", logged)
                self.assertTrue(steps.spot([["tests.unit.test_ok"]])[0])
            with open(seen, encoding="utf-8") as f:
                self.assertEqual(sorted(f.read().splitlines()), ["test test tests.unit.test_bad",  # runs run at once
                                                                 "test test tests.unit.test_ok -k y", "test tests.unit.test_ok"])
        self.assertFalse(ok)
        self.assertIn("$ ./x test test tests.unit.test_ok -k y", out)


class SpotParallelTest(unittest.TestCase):
    """A wave's spot runs run at once: two runs that each wait for the other's start both finish."""

    def test_runs_overlap(self):
        with tempfile.TemporaryDirectory() as top:
            with open(os.path.join(top, "x"), "w", encoding="utf-8") as f:
                # each run marks its start, then waits (bounded) for the other's mark: green only when they overlap
                f.write(f'#!/bin/sh\ntouch {top}/started-$2\nother=a; [ "$2" = a ] && other=b\n'
                        f'for i in $(seq 100); do [ -e {top}/started-$other ] && exit 0; sleep 0.1; done\nexit 1\n')
            os.chmod(os.path.join(top, "x"), 0o755)
            with mock.patch.dict(os.environ, {"HOME": top, "CHARMI_QUEUE_DIR": top}), \
                    mock.patch.object(qr, "mem_available_gib", lambda: 64.0), \
                    mock.patch.object(qr, "WAVE", True):  # waves run in parallel, the memory gate admits both
                ok, out = qr.Steps(top).spot([["a"], ["b"]])
        self.assertTrue(ok, out)


class SpotResumeTest(unittest.TestCase):
    """A retried spot stage on the same tree re-runs only the chunks that did not pass; a chunk's timeout is INFRA."""

    def make_steps(self, top):
        os.makedirs(os.path.join(top, "queue"))
        with open(os.path.join(top, "x"), "w", encoding="utf-8") as f:
            f.write(f'#!/bin/sh\necho "$*" >> {top}/seen\ncase "$*" in *bad*) [ -e {top}/fixed ] || exit 1;; esac\n')
        os.chmod(os.path.join(top, "x"), 0o755)
        for args in (["init", "-q"], ["add", "x"], ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "x"]):
            subprocess.run(["git", *args], cwd=top, check=True, capture_output=True)
        return qr.Steps(top)

    def test_a_retry_on_the_same_tree_skips_the_green_chunks(self):
        with tempfile.TemporaryDirectory() as top, mock.patch.dict(
                os.environ, {"HOME": top, "CHARMI_QUEUE_DIR": os.path.join(top, "queue")}):
            steps = self.make_steps(top)
            runs = [["tests.unit.test_a"], ["tests.unit.test_bad"]]
            self.assertFalse(steps.spot(runs)[0])
            open(os.path.join(top, "fixed"), "w").close()
            self.assertTrue(steps.spot(runs)[0])
            with open(os.path.join(top, "seen"), encoding="utf-8") as f:
                self.assertEqual(sorted(f.read().splitlines()), ["test tests.unit.test_a", "test tests.unit.test_bad",
                                                                 "test tests.unit.test_bad"])

    def test_progress_of_another_tree_is_ignored(self):
        with tempfile.TemporaryDirectory() as top:
            path = os.path.join(top, "p.json")
            qr.write_json(path, {"tree": "t1", "done": ["a"]})
            self.assertEqual(qr.spot_progress(path, "t1"), ["a"])
            self.assertEqual(qr.spot_progress(path, "t2"), [])
            self.assertEqual(qr.spot_progress(path, ""), [])

    def test_progress_carries_over_to_the_batch_less_an_evicted_lane(self):
        with tempfile.TemporaryDirectory() as top:
            path = os.path.join(top, "p.json")
            qr.write_json(path, {"tree": "t1", "base": "m", "lanes": ["a1", "b1", "c1"], "done": ["x"]})
            self.assertEqual(qr.spot_progress(path, "t2", "m", ["a1", "c1"]), ["x"])  # b evicted
            self.assertEqual(qr.spot_progress(path, "t2", "m", ["a1", "d1"]), [])  # a lane joined
            self.assertEqual(qr.spot_progress(path, "t2", "m", ["a1", "b2"]), [])  # b moved
            self.assertEqual(qr.spot_progress(path, "t2", "m2", ["a1"]), [])  # the trunk moved
            self.assertEqual(qr.spot_progress(path, "t2", "m", []), [])

    def test_a_timeout_names_the_command_still_running(self):
        proc = subprocess.Popen(["sleep", "30"], start_new_session=True)
        self.addCleanup(proc.wait)
        self.addCleanup(proc.kill)
        self.assertIn("sleep 30", qr.running_commands(proc.pid))

    def test_a_chunk_timeout_is_infra(self):
        self.assertTrue(qr.policy.is_infra(f"x test: no result in {qr.SPOT_CHUNK_TIMEOUT} s"))

    def test_heavy_stage_pauses_prechecks_and_leaves_a_marker_for_master_ci(self):
        with tempfile.TemporaryDirectory() as top, mock.patch.dict(os.environ, {"CHARMI_QUEUE_DIR": top}):
            marker = os.path.join(top, qr.HEAVY_FILE)
            with qr.heavy_stage():
                self.assertTrue(qr.HEAVY.is_set())
                with open(marker, encoding="utf-8") as f:
                    self.assertEqual(f.read(), str(os.getpid()))
            self.assertFalse(qr.HEAVY.is_set())
            self.assertFalse(os.path.exists(marker))

    def test_a_prechecks_own_spot_stage_does_not_preempt_it(self):
        """Regression (2026-12-06): the precheck's spot checks set HEAVY, which is its preempt signal: it dropped itself forever."""
        with tempfile.TemporaryDirectory() as top, mock.patch.dict(os.environ, {"CHARMI_QUEUE_DIR": top}):
            precheck, batch = qr.Steps(top), qr.Steps(top)
            precheck.heavy = False
            precheck.preempt = qr.HEAVY.is_set
            self.assertFalse(precheck.preempt())  # no batch: prechecks run
            with precheck.heavy_scope():
                self.assertFalse(precheck.preempt())
            with batch.heavy_scope():  # a batch's heavy stage defers it
                self.assertTrue(precheck.preempt())
            self.assertFalse(precheck.preempt())  # the batch ended: prechecks resume

    def test_a_prechecks_smoke_probe_does_not_preempt_it(self):
        """Regression (2026-12-07): a precheck's smoke re-run on master (a probe) set HEAVY and dropped the precheck."""
        with tempfile.TemporaryDirectory() as top, mock.patch.dict(os.environ, {"CHARMI_QUEUE_DIR": top}):
            precheck = qr.Steps(top)
            precheck.heavy = False
            seen = []
            with mock.patch.object(precheck, "ensure_dev_charmc", return_value=(True, "")), \
                    mock.patch.object(precheck, "sh", side_effect=lambda *a, **k: (seen.append(qr.HEAVY.is_set()), (True, ""))[1]):
                precheck.smoke(["std-link"])
            self.assertEqual(seen, [False])

    def test_a_batch_that_aborts_in_its_heavy_stage_leaves_no_heavy_state(self):
        with tempfile.TemporaryDirectory() as top, mock.patch.dict(os.environ, {"CHARMI_QUEUE_DIR": top}):
            with self.assertRaises(RuntimeError), qr.Steps(top).heavy_scope():
                raise RuntimeError("aborted")
            self.assertFalse(qr.HEAVY.is_set())
            self.assertFalse(os.path.exists(os.path.join(top, qr.HEAVY_FILE)))


class CandidateSeedTest(unittest.TestCase):
    """A candidate seed built after a landing is named by its source tree hash, pinned by the next train only once it
    is uploaded, and old untagged seed releases expire.  The build is a fake: files in the candidate directory."""

    SEED = b"fake wasm seed"
    DEPS = ('[seed]\nversion = "c76668b7"\nurl = "https://example.invalid/releases/download/seed-c76668b7/charmc.wasm.gz"\n'
            'sha256 = "' + "0" * 64 + '"\nunpack = false\n')

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.top = os.path.realpath(tmp.name)
        self.repo = os.path.join(self.top, "repo")
        os.makedirs(os.path.join(self.repo, "third_party"))
        os.makedirs(os.path.join(self.repo, "bootstrap"))
        with open(os.path.join(self.repo, "third_party", "deps.toml"), "w", encoding="utf-8") as f:
            f.write(self.DEPS)
        with open(os.path.join(self.repo, "bootstrap", "charmc.wasm.txt"), "w", encoding="utf-8") as f:
            f.write("tree old\n")
        git(self.top, "init", "-q", self.repo)
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "base")
        for patch in (mock.patch.dict(os.environ, {"CHARMI_QUEUE_DIR": os.path.join(self.top, "queue")}),
                      mock.patch.object(qr.seed_step.deps, "adopt")):
            patch.start()
            self.addCleanup(patch.stop)
        os.makedirs(os.path.join(self.top, "queue"))
        self.dir = qr.candidate_dir()

    def leave_candidate(self, uploaded, key="abcdef012345"):
        with open(os.path.join(self.dir, "charmc.wasm.gz"), "wb") as f:
            f.write(self.SEED)
        with open(os.path.join(self.dir, "charmc.wasm.txt"), "w", encoding="utf-8") as f:
            f.write(f"tree {key}ffff\n")
        record = {"key": key, "commit": "c" * 40, "tree": key + "ffff", "uploaded": uploaded,
                  "sha256": hashlib.sha256(self.SEED).hexdigest()}
        with open(os.path.join(self.dir, qr.seed_step.CANDIDATE_FILE), "w", encoding="utf-8") as f:
            json.dump(record, f)

    def pin(self):
        with contextlib.redirect_stdout(io.StringIO()):
            qr.pin_candidate_seed(self.repo)

    def deps_text(self):
        with open(os.path.join(self.repo, "third_party", "deps.toml"), encoding="utf-8") as f:
            return f.read()

    def test_seeds_are_named_by_the_source_tree_hash(self):
        self.assertEqual(qr.seed_step.seed_key("0123456789abcdef0123"), "0123456789ab")
        self.assertEqual(qr.seed_step.release_tag("0123456789ab"), "seed-0123456789ab")

    def test_an_uploaded_candidate_is_pinned_in_a_commit(self):
        self.leave_candidate(uploaded=True)
        self.pin()
        text = self.deps_text()
        self.assertIn("seed-abcdef012345/charmc.wasm.gz", text)
        self.assertIn(hashlib.sha256(self.SEED).hexdigest(), text)
        self.assertIn("pin candidate seed abcdef012345", git(self.repo, "log", "-1", "--format=%s"))
        with open(os.path.join(self.repo, "bootstrap", "charmc.wasm.txt"), encoding="utf-8") as f:
            self.assertEqual(f.read(), "tree abcdef012345ffff\n")
        self.pin()  # already the pin: no second commit
        self.assertEqual(git(self.repo, "rev-list", "--count", "HEAD"), "2")

    def test_a_candidate_that_was_not_uploaded_is_not_pinned(self):
        self.leave_candidate(uploaded=False)
        self.pin()
        self.assertEqual(self.deps_text(), self.DEPS)
        self.assertEqual(git(self.repo, "rev-list", "--count", "HEAD"), "1")

    def test_no_candidate_pins_nothing(self):
        self.pin()
        self.assertEqual(git(self.repo, "rev-list", "--count", "HEAD"), "1")

    def test_a_corrupt_seed_file_is_not_pinned(self):
        self.leave_candidate(uploaded=True)
        with open(os.path.join(self.dir, "charmc.wasm.gz"), "wb") as f:
            f.write(b"truncated")
        self.pin()
        self.assertEqual(self.deps_text(), self.DEPS)

    def test_upload_is_off_unless_the_flag_file_exists(self):
        self.assertNotIn("--upload", qr.candidate_seed_args("c" * 40))
        open(os.path.join(qr.queue_dir(), qr.SEED_UPLOAD_FLAG), "w").close()
        self.assertIn("--upload", qr.candidate_seed_args("c" * 40))
        self.assertIn(self.dir, qr.candidate_seed_args("c" * 40))

    def test_untagged_seeds_expire_after_90_days_and_the_pin_and_tagged_releases_stay(self):
        now = datetime.datetime(2027, 3, 1, tzinfo=datetime.timezone.utc)
        releases = [{"tagName": "seed-old1", "createdAt": "2026-11-01T00:00:00Z"},
                    {"tagName": "seed-pinned", "createdAt": "2026-11-01T00:00:00Z"},
                    {"tagName": "seed-new", "createdAt": "2027-02-20T00:00:00Z"},
                    {"tagName": "v0.1.0", "createdAt": "2026-10-01T00:00:00Z"}]
        self.assertEqual(qr.seed_step.expired_seeds(releases, "seed-pinned", now), ["seed-old1"])


class PublishTest(unittest.TestCase):
    """Steps.publish starts publish_o2.sh in the background (the next train does not wait for the -O2 build), from a
    copy of tools/coord (it sources lib.sh beside it), and starts no second one while one runs."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.top = tmp.name
        coord = os.path.join(self.top, "worktree", "tools", "coord")
        os.makedirs(coord)
        self.release, self.done = os.path.join(self.top, "release"), os.path.join(self.top, "done")
        with open(os.path.join(coord, "lib.sh"), "w", encoding="utf-8") as f:
            f.write("FROM_LIB=yes\n")
        with open(os.path.join(coord, "publish_o2.sh"), "w", encoding="utf-8") as f:
            f.write('S=$(cd -- "$(dirname -- "$0")" && pwd)\n. "$S/lib.sh"\n'
                    f'while [ ! -e {self.release} ]; do sleep 0.05; done\n'
                    f'echo "$FROM_LIB" > {self.done}\n')
        for env in ({"CHARMI_QUEUE_DIR": os.path.join(self.top, "queue")}, {"HOME": self.top}):
            patch = mock.patch.dict(os.environ, env)
            patch.start()
            self.addCleanup(patch.stop)
        os.makedirs(os.path.join(self.top, "queue"))
        self.steps = qr.Steps(os.path.join(self.top, "worktree"))

    def wait_done(self):
        with open(os.path.join(qr.queue_dir(), "publish.pid"), encoding="utf-8") as f:
            pid = int(f.read())
        with contextlib.suppress(ChildProcessError):
            os.waitpid(pid, 0)  # it is this process's child: wait for its exit, not for a time

    def test_publish_returns_while_the_build_runs_and_does_not_start_a_second(self):
        with contextlib.redirect_stdout(io.StringIO()):
            self.steps.publish()
            self.assertFalse(os.path.exists(self.done))  # still blocked on `release`: publish did not wait
            self.steps.publish()
        with open(os.path.join(qr.queue_dir(), "log"), encoding="utf-8") as f:
            self.assertIn("NOTE publish_o2.sh still running from an earlier landing", f.read())
        open(self.release, "w").close()
        self.wait_done()
        with open(self.done, encoding="utf-8") as f:
            self.assertEqual(f.read(), "yes\n")  # the copy found lib.sh beside it


class RobustnessTest(unittest.TestCase):
    """Atomic entry files, unreadable entries, refused master pushes, checked fetches, the probe, publish pids."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.top = os.path.realpath(tmp.name)
        for env in ({"CHARMI_QUEUE_DIR": os.path.join(self.top, "queue")}, {"HOME": self.top}):
            patch = mock.patch.dict(os.environ, env)
            patch.start()
            self.addCleanup(patch.stop)
        for name, value in (("FETCH_DELAYS", ()),):
            patch = mock.patch.object(qr, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def test_write_entry_leaves_no_tmp_and_replaces_whole(self):
        path = os.path.join(qr.state("pending"), "1-a.json")
        qr.write_entry(path, {"lane": "a", "tests": "x"})
        qr.update_entry(path, tests="y")
        self.assertEqual(sorted(os.listdir(qr.state("pending"))), ["1-a.json"])
        with open(path, encoding="utf-8") as f:
            self.assertEqual(json.load(f), {"lane": "a", "tests": "y"})

    def test_an_unreadable_entry_is_skipped_and_logged(self):
        qr.write_entry(os.path.join(qr.state("pending"), "2-good.json"), {"lane": "good"})
        with open(os.path.join(qr.state("pending"), "1-bad.json"), "w", encoding="utf-8") as f:
            f.write('{"lane": "ba')
        with open(os.path.join(qr.state("pending"), "3-nolane.json"), "w", encoding="utf-8") as f:
            f.write("{}")
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual([e.lane for e in qr.pending()], ["good"])
        with open(os.path.join(qr.queue_dir(), "log"), encoding="utf-8") as f:
            text = f.read()
        self.assertIn("pending/1-bad.json is unreadable", text)
        self.assertIn("pending/3-nolane.json is unreadable", text)

    def test_edit_of_an_entry_that_moved_finds_it_in_the_train(self):
        path = os.path.join(qr.state("pending"), "1-a.json")
        qr.write_entry(path, {"lane": "a", "tests": "x"})
        entry = qr.Entry(path)
        listed = [entry]
        entry.move("train")  # the runner moved it after the edit listed it
        with mock.patch.object(qr, "pending", return_value=listed):
            code = qr.cmd_edit(type("Args", (), {"lane": "a", "tests": "std.z"})())
        self.assertEqual((code, entry.tests), (0, "std.z"))
        self.assertEqual(os.listdir(qr.state("pending")), [])  # no resurrected pending copy

    def test_a_failing_fetch_is_retried_then_reported(self):
        calls = []

        def fake_git(cwd, *argv, check=False):
            calls.append(argv)
            return subprocess.CompletedProcess(argv, 1, "", "network down")
        with mock.patch.object(qr, "git", fake_git), mock.patch.object(qr.time, "sleep") as sleep, \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertFalse(qr.fetch_or_log("/w", delays=(1, 2)))
        self.assertEqual(len(calls), 3)
        self.assertEqual([c.args[0] for c in sleep.call_args_list], [1, 2])

    def test_the_unmatched_probe_has_no_silent_fallback_and_its_target_exists(self):
        self.assertNotIn("hasattr", qr.UNMATCHED_PROBE)
        sys.path.insert(0, os.path.join(ROOT, "tools"))
        try:
            from xcli import build
        finally:
            sys.path.remove(os.path.join(ROOT, "tools"))
        self.assertTrue(callable(build.unmatched_targets))

    @unittest.skipUnless(os.path.isdir("/proc/self"), "needs /proc (is_process_of is true without it)")
    def test_a_publish_pid_of_another_process_is_not_a_running_publish(self):
        self.assertFalse(qr.is_publish_process(os.getpid()))
        child = subprocess.Popen(["sh", "-c", "echo up; sleep 30; :", "publish_o2.sh"], stdout=subprocess.PIPE)
        self.addCleanup(child.kill)
        self.addCleanup(child.stdout.close)
        child.stdout.readline()  # it has exec-ed sh: /proc shows its command line, not the forking parent's
        self.assertTrue(qr.is_publish_process(child.pid))

    def test_no_fork_is_not_advertised(self):
        spec = importlib.util.spec_from_file_location("run_tests", os.path.join(ROOT, "tests", "run_tests.py"))
        rt = importlib.util.module_from_spec(spec)
        sys.path.insert(0, os.path.join(ROOT, "tests"))
        try:
            spec.loader.exec_module(rt)
        finally:
            sys.path.remove(os.path.join(ROOT, "tests"))
        self.assertNotIn("--no-fork", rt.build_arg_parser().format_help())


class SmokeRoutingTests(unittest.TestCase):
    def test_lane_tests_go_to_machost_when_usable(self) -> None:
        self.assertEqual(qr.smoke_plan("std.json tests.unit.test_x", True), (True, ""))

    def test_everything_local_when_machost_is_down_or_no_tests(self) -> None:
        self.assertEqual(qr.smoke_plan("std.json", False), (False, "std.json"))
        self.assertEqual(qr.smoke_plan("  ", True), (False, "  "))


class FormattableTests(unittest.TestCase):
    def test_only_the_trees_preflight_formats(self) -> None:
        paths = ["std/json.charmi", "charmc/src/cli.charmi", "editors/vscode/test/grammar/spec/3.5-interfaces.charmi",
                 "std/README.md", "stdx/a.charmi"]
        self.assertEqual(qr.formattable(paths), ["std/json.charmi", "charmc/src/cli.charmi"])


class FixDriftCompilerTest(unittest.TestCase):
    def run_fix_drift(self, build_ok: bool, argvs: list | None = None) -> list[str]:
        steps = qr.Steps(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, steps.worktree, True)
        os.makedirs(os.path.join(steps.worktree, "std"))
        with open(os.path.join(steps.worktree, "std", "a.charmi"), "w", encoding="utf-8") as f:
            f.write("")
        names: list[str] = []

        def fake_sh(name, *argv, **kw):
            names.append(name)
            if argvs is not None:
                argvs.append(argv)
            if name == "fmt-compiler-build":
                return build_ok, "build"
            return True, "/head/charmc\n"

        with mock.patch.object(steps, "sh", fake_sh), mock.patch.object(steps, "regen", lambda: (True, "")), \
                mock.patch.object(qr, "git", lambda *a, **k: mock.Mock(stdout="")):
            steps.fix_drift(["std/a.charmi"])
        return names

    def test_builds_heads_compiler_before_naming_it_and_formatting(self):
        self.assertEqual(self.run_fix_drift(True), ["fmt-compiler-build", "fmt-compiler", "fmt"])

    def test_build_does_not_need_uv_on_path(self):
        argvs: list = []
        self.run_fix_drift(True, argvs)
        build = [a for a in argvs[0] if not a.endswith("charmc-slot")]
        self.assertEqual(build[0], sys.executable)
        self.assertNotIn("uv", build)

    def test_a_failed_build_never_falls_back_to_a_stale_dev_compiler(self):
        self.assertEqual(self.run_fix_drift(False), ["fmt-compiler-build"])


if __name__ == "__main__":
    unittest.main()


class DispatcherTest(unittest.TestCase):
    """./x queue goes through merge_queue.main: every queue_runner subcommand reaches it, and a subcommand word is
    never taken for a lane to merge."""

    def setUp(self):
        spec = importlib.util.spec_from_file_location("merge_queue", os.path.join(COORD, "merge_queue.py"))
        self.mq = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.mq)

    def test_every_queue_runner_subcommand_is_routed(self):
        self.assertEqual(set(self.mq.QUEUE_COMMANDS), set(qr.SUBCOMMANDS))
        self.assertLessEqual({"evict", "rm", "remove"}, set(self.mq.QUEUE_COMMANDS))
        for word in ("restart", "status", "edit"):
            fake = mock.Mock()
            fake.main.return_value = 7
            with mock.patch.dict(sys.modules, {"queue_runner": fake}):
                self.assertEqual(self.mq.main([word, "x"]), 7)
            fake.main.assert_called_once_with([word, "x"])

    def test_a_lane_named_like_a_subcommand_is_refused(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertEqual(self.mq.main(["somelane", "restart"]), 2)
        self.assertIn("subcommand", err.getvalue())


class CwdUntouchedTest(unittest.TestCase):
    """`./x queue evict|rm|remove LANE` and the bare lane-merging CLI leave the cwd repo's HEAD and reflog alone (an
    unrouted `evict` once reset the main checkout and merged the lane into it, 2026-11-27)."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = tmp.name
        self.repo = os.path.join(self.tmp, "repo")
        os.makedirs(self.repo)
        for argv in (["init", "-q", "-b", "master"], ["config", "user.name", "t"], ["config", "user.email", "t@x"]):
            git(self.repo, *argv)
        for name in ("base", "lane"):
            with open(os.path.join(self.repo, f"{name}.txt"), "w", encoding="utf-8") as f:
                f.write(name)
            git(self.repo, "add", "-A")
            git(self.repo, "commit", "-qm", name)
            if name == "base":
                git(self.repo, "branch", "lane")
        git(self.repo, "reset", "-q", "--hard", "HEAD~1")

    def state(self):
        return (git(self.repo, "rev-parse", "HEAD"), git(self.repo, "reflog"), git(self.repo, "status", "--porcelain"))

    def run_cli(self, *argv):
        env = {**os.environ, "CHARMI_QUEUE_DIR": os.path.join(self.tmp, "queue")}
        return subprocess.run([sys.executable, "-I", os.path.join(COORD, "merge_queue.py"), *argv], cwd=self.repo, env=env,
                              capture_output=True, text=True, check=False, timeout=120)

    def test_queue_subcommands_never_touch_the_cwd_repo(self):
        before = self.state()
        for argv in (["evict", "lane", "--reason", "x"], ["rm", "lane"], ["remove", "lane"]):
            done = self.run_cli(*argv)
            self.assertEqual(done.returncode, 1, done.stderr)  # the lane is not queued
            self.assertNotIn("unrecognized", done.stderr)
        self.assertEqual(self.state(), before)

    def test_the_lane_merging_cli_refuses_without_a_root(self):
        before = self.state()
        done = self.run_cli("lane")
        self.assertEqual(done.returncode, 2)
        self.assertIn("--root", done.stderr)
        self.assertEqual(self.state(), before)


BOOTSTRAP_RED = """  FAIL     run/url_wpt.charmi
  FAIL     run/web_push_hub/
  FAIL     run/url_wpt.charmi
  FAIL     test/error_format.charmi
  TEST BUG reject/x
bootstrap_corpus: 2173 passed, 3 failed (of 2176 tests)
"""


class BootstrapFailuresTest(unittest.TestCase):
    def test_the_named_tests_in_order_without_duplicates(self):
        self.assertEqual(qr.bootstrap_failures(BOOTSTRAP_RED),
                         ["run/url_wpt.charmi", "run/web_push_hub/", "test/error_format.charmi"])

    def test_other_reds_name_none(self):
        self.assertEqual(qr.bootstrap_failures("bootstrap: stage2 != stage3\nFAIL: x"), [])

    def test_at_most_attribute_max(self):
        out = "\n".join(f"  FAIL     run/t{i}.charmi" for i in range(qr.ATTRIBUTE_MAX + 5))
        self.assertEqual(len(qr.bootstrap_failures(out)), qr.ATTRIBUTE_MAX)


class SpotFailuresTest(unittest.TestCase):
    """spot_failures: the `./x test` arguments that re-run what a red spot stage failed."""

    def run_out(self, header, body, summary="x test: unittest FAILED (exit 1)"):
        return f"$ ./x test {header}\n{body}\n{summary}\n"

    def test_the_real_red_log_of_app_packager_9_names_the_one_corpus_test(self):
        with open(os.path.join(os.path.dirname(__file__), "data", "spot_red_app_packager_9.out"), encoding="utf-8") as f:
            out = f.read()
        self.assertEqual(qr.spot_failures(out), [["-k", "run/leak_check/cli_parse/"]])  # the green 298 s run is dropped

    def test_each_kind_of_failure_gives_its_argument(self):
        with tempfile.TemporaryDirectory() as tree:
            os.makedirs(os.path.join(tree, "charmc", "src", "frontend"))
            open(os.path.join(tree, "charmc", "src", "frontend", "parser.charmi"), "w", encoding="utf-8").close()
            out = (self.run_out("std.http frontend.parser", 'test std.http: "x y" ... FAILED\n'
                                'test std.http: "z" ... FAILED\ntest frontend.parser: "p" ... FAILED') +
                   self.run_out("tests.unit.test_m", "FAIL: test_x (tests.unit.test_m.Class.test_x)\n"
                                "ERROR: test_y (tests.unit.test_m.Class.test_y)") +
                   self.run_out("-k run/a.charmi", "PASS     run/a.charmi", "x test: corpus passed"))
            self.assertEqual(qr.spot_failures(out, tree), [
                ["std.http", "charmc/src/frontend/parser.charmi"],
                ["tests.unit.test_m", "-k", "test_x", "-k", "test_y"]])

    def test_a_red_run_that_names_nothing_is_kept_whole_and_green_runs_are_dropped(self):
        out = (self.run_out("-k run/a.charmi std.b", "compile failed") + self.run_out("std.c", "ok", "x test: std passed"))
        self.assertEqual(qr.spot_failures(out), [["-k", "run/a.charmi", "std.b"]])
        self.assertEqual(qr.spot_failures(self.run_out("std.c", "ok", "x test: std passed")), [])
        self.assertEqual(qr.spot_failures("no headers, FAIL: x"), [])

    def test_a_charmc_module_without_a_file_keeps_the_run_whole(self):
        out = self.run_out("charmc/src/x.charmi std.y", 'test no.such.module: "t" ... FAILED')
        self.assertEqual(qr.spot_failures(out, "/nonexistent"), [["charmc/src/x.charmi", "std.y"]])

    def test_more_than_attribute_max_targets_keep_the_first_attribute_max(self):
        body = "\n".join(f"FAIL     run/t{i}.charmi" for i in range(qr.ATTRIBUTE_MAX + 5))
        runs = qr.spot_failures(self.run_out("-k run", body, "x test: corpus FAILED"))
        self.assertEqual(runs, [[w for i in range(qr.ATTRIBUTE_MAX) for w in ("-k", f"run/t{i}.charmi")]])
        self.assertTrue(runs.capped)
        body = "\n".join(f"FAIL     run/t{i}.charmi" for i in range(qr.ATTRIBUTE_MAX))
        runs = qr.spot_failures(self.run_out("-k run", body))
        self.assertEqual((len(runs[0]), runs.capped), (2 * qr.ATTRIBUTE_MAX, False))

    def test_a_unittest_module_is_narrowed_to_its_failing_tests_once_each(self):
        out = self.run_out("tests.unit.test_big", "FAIL: test_a (tests.unit.test_big.C.test_a) (program='x')\n"
                           "FAIL: test_a (tests.unit.test_big.C.test_a) (program='y')\nFAIL: test_b (tests.unit.test_big.D.test_b)")
        self.assertEqual(qr.spot_failures(out), [["tests.unit.test_big", "-k", "test_a", "-k", "test_b"]])

    def test_the_real_red_log_of_4c833eec1_yields_only_its_failing_targets_not_the_200_it_listed(self):
        """Its 4 runs listed 209 targets (a 200-test corpus run kept whole: 26 min); 3 are red, each now capped."""
        with open(os.path.join(os.path.dirname(__file__), "data", "spot_red_4c833eec1.out"), encoding="utf-8") as f:
            out = f.read()
        runs = qr.spot_failures(out)
        self.assertEqual(len(runs), 3)  # the green run 2 is dropped
        self.assertEqual(runs[0], ["tests.unit.test_std", "-k", "test_safety_comments", "tests.unit.test_cross", "-k",
                                   "test_corpus_links_and_runs", "-k", "test_std_tests_build_for_aarch64_linux", "-k",
                                   "test_std_tests_build_for_macos", "-k", "test_std_tests_run_on_aarch64_linux_static"])
        self.assertEqual(len(runs[1]), 4)  # the 2 failed of 153
        self.assertEqual(len(runs[2]), 2 * qr.ATTRIBUTE_MAX)  # 17 failed, the first 12 are kept
        self.assertTrue(runs.capped)
        self.assertLess(len(qr.spot_target_names(runs)), 30)


class RerunInconclusiveTest(unittest.TestCase):
    def test_a_timeout_and_a_failed_dev_build_say_nothing_about_the_tests(self):
        self.assertTrue(qr.rerun_inconclusive("x test --local: no result in 1800 s"))
        self.assertTrue(qr.rerun_inconclusive("dev build failed\nerror"))
        self.assertFalse(qr.rerun_inconclusive("FAIL     run/x.charmi"))


class ToolingUnitModulesTest(unittest.TestCase):
    """tooling_unit_modules: the tests/unit modules a fast lane touching tools/ or tests/unit must also run."""

    def setUp(self):
        self.tree = tempfile.TemporaryDirectory()
        self.addCleanup(self.tree.cleanup)
        unit = os.path.join(self.tree.name, "tests", "unit")
        os.makedirs(unit)
        for name, text in {"test_a.py": "from tools.coord import queue_runner as qr\n", "test_b.py": "import os\n",
                           "test_c.py": "PATH = 'tools/coord/smoke.sh'\n", "test_d.py": "import queue_runner_other\n",
                           "helper.py": "import queue_runner\n"}.items():
            with open(os.path.join(unit, name), "w", encoding="utf-8") as f:
                f.write(text)

    def modules(self, *files):
        return qr.tooling_unit_modules(self.tree.name, set(files))

    def test_the_modules_that_import_or_name_a_changed_tools_file(self):
        self.assertEqual(self.modules("tools/coord/queue_runner.py"), ["tests.unit.test_a"])
        self.assertEqual(self.modules("tools/coord/smoke.sh", "tools/coord/queue_runner.py"), ["tests.unit.test_a", "tests.unit.test_c"])

    def test_a_changed_test_module_runs_itself(self):
        self.assertEqual(self.modules("tests/unit/test_b.py"), ["tests.unit.test_b"])

    def test_a_lane_outside_tooling_runs_none(self):
        self.assertEqual(self.modules("std/str.charmi", "docs/x.md"), [])

    def test_tooling_unit_runs_skips_modules_the_lane_names_itself(self):
        entry = types.SimpleNamespace(lane="t", tests="tests.unit.test_a")
        with mock.patch.object(qr, "lane_files", return_value={"t": {"tools/coord/queue_runner.py", "tools/coord/smoke.sh"}}), \
                mock.patch.object(qr, "log"):
            self.assertEqual(qr.tooling_unit_runs(self.tree.name, [entry]), [["tests.unit.test_c"]])


class DevRerunTest(unittest.TestCase):
    """Steps.dev_rerun with `sh` and git faked: a rebuild when HEAD:charmc changes, never for the same tree."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.worktree = tmp.name
        env = mock.patch.dict(os.environ, {"CHARMI_QUEUE_DIR": os.path.join(tmp.name, "queue")})
        env.start()
        self.addCleanup(env.stop)
        self.steps = qr.Steps(self.worktree, logs="dev-rerun-test")
        self.steps.log_dir = os.path.join(tmp.name, "logs")
        self.tree = "tree1"
        self.ran = []
        self.unmatched = []
        for name, fake in (("git", self.fake_git), ("drop_unmatched", self.fake_drop)):
            patch = mock.patch.object(qr, name, fake)
            patch.start()
            self.addCleanup(patch.stop)
        patch = mock.patch.object(self.steps, "sh", self.fake_sh)
        patch.start()
        self.addCleanup(patch.stop)

    def fake_git(self, worktree, *args):
        return subprocess.CompletedProcess([], 0, stdout=self.tree + "\n", stderr="")

    def fake_drop(self, worktree, words, who):
        pairs = zip(words[::2], words[1::2])  # ("-k", name) pairs
        return [w for pair in pairs if pair[1] not in self.unmatched for w in pair]

    def fake_sh(self, stage, *argv, env=None, **kw):
        self.ran.append((stage, argv, env))
        return True, "ok"

    def test_rebuilds_only_when_the_charmc_tree_changed_including_a_deletion(self):
        self.steps.dev_rerun(["run/a.charmi"])
        self.assertEqual([s for s, _, _ in self.ran], ["dev build", "dev re-run"])
        argv, env = self.ran[1][1], self.ran[1][2]
        self.assertEqual(argv[1:], ("test", "--local", "-k", "run/a.charmi"))
        self.assertEqual(env, {"CHARMC": os.path.join(self.worktree, "build", "dev", "charmc")})
        self.ran.clear()
        self.steps.dev_rerun(["run/a.charmi"])
        self.assertEqual([s for s, _, _ in self.ran], ["dev re-run"])
        self.ran.clear()
        self.tree = "tree2"  # a lane deleted a charmc/src file: no mtime changes, the tree id does
        self.steps.dev_rerun(["run/a.charmi"])
        self.assertEqual([s for s, _, _ in self.ran], ["dev build", "dev re-run"])

    def test_names_absent_from_the_tree_are_dropped_and_none_left_is_green(self):
        self.unmatched = ["run/new.charmi"]
        self.steps.dev_rerun(["run/new.charmi", "run/a.charmi"])
        self.assertEqual(self.ran[-1][1][1:], ("test", "--local", "-k", "run/a.charmi"))
        self.ran.clear()
        ok, out = self.steps.dev_rerun(["run/new.charmi"])
        self.assertEqual((ok, self.ran), (True, []))

    def test_a_failed_dev_build_is_red_and_says_so(self):
        self.fake_sh = lambda stage, *argv, **kw: (stage != "dev build", "boom")
        with mock.patch.object(self.steps, "sh", self.fake_sh):
            ok, out = self.steps.dev_rerun(["run/a.charmi"])
        self.assertFalse(ok)
        self.assertTrue(out.startswith("dev build failed"))

    def test_a_manual_eviction_kills_a_dev_probe_like_any_stage(self):
        steps = qr.Steps(self.worktree, logs="dev-rerun-test2")
        with mock.patch.object(qr, "EVICT_POLL_SECONDS", 0.05):
            with open(os.path.join(qr.evict_dir(), "x"), "w", encoding="utf-8") as f:
                f.write("r\n")
            with self.assertRaises(qr.EvictionRequested):
                steps.sh("dev re-run", "sh", "-c", "sleep 600 & wait", write_log=False)

    def test_the_spot_re_run_shares_the_dev_build_with_dev_rerun(self):
        self.steps.dev_rerun(["run/a.charmi"])
        self.ran.clear()
        ok, out = self.steps.spot_rerun([["-k", "run/a.charmi"], ["-k", "run/b.charmi"]])
        self.assertEqual([s for s, _, _ in self.ran], ["spot re-run", "spot re-run"])  # no second build
        self.assertEqual(self.ran[0][1][1:], ("test", "--local", "-k", "run/a.charmi"))
        self.assertEqual(self.ran[0][2], {"CHARMC": os.path.join(self.worktree, "build", "dev", "charmc")})
        self.assertIn("$ ./x test -k run/b.charmi\nok", out)
        self.ran.clear()
        self.tree = "tree2"
        self.steps.spot_rerun([["-k", "run/a.charmi"]])
        self.assertEqual([s for s, _, _ in self.ran], ["dev build", "spot re-run"])

    def test_smoke_runs_the_script_with_the_dev_charmc_and_logs_the_seconds_per_check(self):
        report = "SMOKE std-link PASS 41 s\nSMOKE wasm SKIP 0 s (no WASI SDK)\nSMOKE static PASS 9 s\n"

        def fake_sh(stage, *argv, env=None, **kw):
            self.ran.append((stage, argv, env))
            return True, report if stage == "smoke" else "ok"

        with mock.patch.object(self.steps, "sh", fake_sh), mock.patch.object(qr, "log") as logged:
            ok, out = self.steps.smoke(["std-link", "static"])
        self.assertTrue(ok)
        self.assertEqual([s for s, _, _ in self.ran], ["dev build", "smoke"])
        stage, argv, env = self.ran[1]
        self.assertEqual(argv[1:3], ("run", "--"))
        self.assertEqual(argv[-2:], ("std-link", "static"))
        self.assertTrue(argv[4].endswith(os.path.join("tools", "coord", "smoke.sh")))
        self.assertEqual(env, {"CHARMC": os.path.join(self.worktree, "build", "dev", "charmc")})
        logged.assert_called_with("SMOKE std-link 41 s, static 9 s")  # a skipped check has no seconds worth naming

    def test_a_spot_re_run_of_targets_the_tree_lacks_is_green(self):
        self.unmatched = ["run/new.charmi"]
        ok, out = self.steps.spot_rerun([["-k", "run/new.charmi"]])
        self.assertEqual((ok, self.ran), (True, []))

    def test_a_failed_dev_build_makes_the_spot_re_run_red(self):
        with mock.patch.object(self.steps, "sh", lambda stage, *argv, **kw: (stage != "dev build", "boom")):
            ok, out = self.steps.spot_rerun([["-k", "run/a.charmi"]])
        self.assertFalse(ok)
        self.assertTrue(out.startswith("dev build failed"))

    def test_a_manual_eviction_kills_a_spot_re_run_probe(self):
        steps = qr.Steps(self.worktree, logs="spot-rerun-test")
        with mock.patch.object(qr, "EVICT_POLL_SECONDS", 0.05):
            with open(os.path.join(qr.evict_dir(), "x"), "w", encoding="utf-8") as f:
                f.write("r\n")
            with self.assertRaises(qr.EvictionRequested):
                steps.sh("spot re-run", "sh", "-c", "sleep 600 & wait", write_log=False)


class SlowUnitModulesTest(unittest.TestCase):
    """test_cross (~26 min) is dropped from the spot checks unless the train touches cross/target code."""

    def drop(self, changed, words):
        done = subprocess.CompletedProcess([], 0, stdout="\n".join(changed), stderr="")
        with mock.patch.object(qr, "git", return_value=done), mock.patch.object(qr, "log"):
            return qr.drop_slow_modules("/w", words)

    def test_it_is_dropped_when_no_cross_path_changed(self):
        self.assertEqual(self.drop(["tools/coord/x.py"], ["tests.unit.test_cross", "tests.unit.test_a"]),
                         ["tests.unit.test_a"])

    def test_it_stays_when_cross_or_darwin_code_changed(self):
        words = ["tests.unit.test_cross"]
        self.assertEqual(self.drop(["charmc/src/codegen/x.charmi"], words), words)
        self.assertEqual(self.drop(["std/darwin_x.charmi"], words), words)

    def test_a_k_filter_is_kept_as_named(self):
        words = ["tests.unit.test_cross", "-k", "arm"]
        self.assertEqual(self.drop(["tools/coord/x.py"], words), words)

    def test_an_unreadable_diff_keeps_it(self):
        with mock.patch.object(qr, "git", return_value=subprocess.CompletedProcess([], 1, stdout="", stderr="")):
            self.assertEqual(qr.drop_slow_modules("/w", ["tests.unit.test_cross"]), ["tests.unit.test_cross"])


class ImportClosureRunsTest(unittest.TestCase):
    """spot_tests adds one `-k` run of the corpus tests whose import closure reaches a changed std module."""

    def setUp(self):  # its failure NOTE went to the live queue log once (2026-11-22)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        env = mock.patch.dict(os.environ, {"CHARMI_QUEUE_DIR": os.path.join(tmp.name, "queue")})
        env.start()
        self.addCleanup(env.stop)

    def test_no_tool_in_the_worktree_adds_no_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(qr.import_closure_runs(tmp), [])

    def test_the_tools_names_become_one_k_run(self):
        done = subprocess.CompletedProcess([], 0, stdout="run/a.charmi\nreject/pkg/\n", stderr="")
        with tempfile.TemporaryDirectory() as tmp:
            os.makedirs(os.path.join(tmp, "tools"))
            open(os.path.join(tmp, "tools", "affected.py"), "w").close()
            with mock.patch.object(qr.subprocess, "run", return_value=done) as run:
                self.assertEqual(qr.import_closure_runs(tmp), [["-k", "run/a.charmi", "-k", "reject/pkg/"]])
            argv = run.call_args.args[0]
            self.assertEqual(argv[argv.index("--cap") + 1], str(qr.SPOT_CORPUS_CAP))
            failed = subprocess.CompletedProcess([], 1, stdout="", stderr="boom")
            with mock.patch.object(qr.subprocess, "run", return_value=failed):
                self.assertEqual(qr.import_closure_runs(tmp), [])


class RegenInALaneTest(unittest.TestCase):
    """tools/coord/regen.sh outside the train leaves decision notes unnumbered and commits nothing of the lane's."""

    def run_regen(self, train, notes=True):
        with tempfile.TemporaryDirectory() as tmp:
            repo = os.path.join(tmp, "repo")
            os.makedirs(os.path.join(repo, "tools"))
            shutil.copytree(COORD, os.path.join(repo, "tools", "coord"), ignore=shutil.ignore_patterns("__pycache__"))
            for name in ("TRUNK", "vcs.py", "session_trailer.py"):  # decisions.py commits through tools/vcs.py
                shutil.copy(os.path.join(ROOT, "tools", name), os.path.join(repo, "tools", name))
            with open(os.path.join(repo, "tools", "cdep_build.py"), "w", encoding="utf-8") as f:
                f.write("")  # regen.sh runs `cdep_build.py recipes`; the table is not under test here
            os.makedirs(os.path.join(repo, "docs", "decisions", "unassigned"))
            files = [("docs/decisions.md", "# Decisions\n\n## D-12\n\nold\n"), ("a.txt", "a\n")]
            if notes:
                files.append(("docs/decisions/unassigned/note.md", "# Title\n\nbody\n"))
            for name, text in files:
                with open(os.path.join(repo, name), "w", encoding="utf-8") as f:
                    f.write(text)
            git(repo, "init", "-q", "-b", "lane")
            git(repo, "add", "-A")
            git(repo, "commit", "-q", "-m", "base")
            if not notes:  # the dir is empty and unknown to git; decisions.md has a change to commit
                with open(os.path.join(repo, "docs", "decisions.md"), "a", encoding="utf-8") as f:
                    f.write("edited\n")
            with open(os.path.join(repo, "a.txt"), "w", encoding="utf-8") as f:
                f.write("changed\n")
            git(repo, "add", "a.txt")  # the lane's staged work
            env = {**os.environ, **GIT_ENV, "L": tmp, "PATH": os.path.dirname(shutil.which("git")) + ":/usr/bin:/bin",
                   "HOME": tmp}
            done = subprocess.run(["sh", os.path.join(repo, "tools", "coord", "regen.sh"), *(["--train"] if train else [])], cwd=repo, env=env,
                                  capture_output=True, text=True, check=False)
            self.assertEqual(done.returncode, 0, done.stderr)
            note = os.path.join(repo, "docs", "decisions", "unassigned", "note.md")
            return (os.path.exists(note), git(repo, "show", "--name-only", "--format=%s", "HEAD").split("\n"),
                    git(repo, "diff", "--cached", "--name-only"))

    def test_a_lane_keeps_its_notes_and_staged_work(self):
        note_kept, head, staged = self.run_regen(train=False)
        self.assertEqual((note_kept, head[0], staged), (True, "base", "a.txt"))

    def test_the_train_numbers_the_notes_and_commits_only_them(self):
        note_kept, head, staged = self.run_regen(train=True)
        self.assertFalse(note_kept)
        self.assertIn("generated test data", head[0])
        self.assertNotIn("a.txt", head)
        self.assertEqual(staged, "a.txt")

    def test_an_empty_notes_dir_is_no_pathspec_error(self):
        for train in (False, True):
            _, head, staged = self.run_regen(train=train, notes=False)
            self.assertEqual(staged, "a.txt")
            self.assertEqual(("generated test data" in head[0]), train)


class QueueDirGuardTest(unittest.TestCase):
    def test_the_live_queue_is_refused_under_unittest(self):
        with mock.patch.dict(os.environ):
            os.environ.pop("CHARMI_QUEUE_DIR", None)
            with self.assertRaises(RuntimeError):
                qr.log("NOTE must not be written")
        with mock.patch.dict(os.environ, {"CHARMI_QUEUE_DIR": "/some/temp"}):
            self.assertEqual(qr.queue_dir(), "/some/temp")


class FullGateTest(unittest.TestCase):
    """needs_full_gate: only the seed and toolchain pins of deps.toml (not the whole file) and the seed-cut tooling."""

    DEPS = '[sqlite]\nrev = "1"\n[seed]\ntag = "s1"\n[llvm]\nrev = "l1"\n'

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = tmp.name
        git(self.repo, "init", "-q", "-b", "master")
        os.makedirs(os.path.join(self.repo, "third_party"))
        self.write("third_party/deps.toml", self.DEPS)
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "base")
        git(self.repo, "update-ref", qr.ORIGIN_TRUNK.replace("origin/", "refs/remotes/origin/"), "HEAD")

    def write(self, name, text):
        os.makedirs(os.path.dirname(os.path.join(self.repo, name)), exist_ok=True)
        with open(os.path.join(self.repo, name), "w", encoding="utf-8") as f:
            f.write(text)

    def change(self, name, text):
        self.write(name, text)
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "change")
        return qr.needs_full_gate(self.repo)

    def test_another_dependency_takes_the_fast_gate(self):
        self.assertFalse(self.change("third_party/deps.toml", self.DEPS.replace('rev = "1"', 'rev = "2"')))

    def test_the_seed_or_llvm_table_takes_the_full_gate(self):
        self.assertTrue(self.change("third_party/deps.toml", self.DEPS.replace('"s1"', '"s2"')))

    def test_llvm_pin_takes_the_full_gate(self):
        self.assertTrue(self.change("third_party/deps.toml", self.DEPS.replace('"l1"', '"l2"')))

    def test_the_seed_cut_tooling_takes_the_full_gate(self):
        self.assertTrue(self.change("tools/wasm_seed.py", "x\n"))

    def test_bootstrap_and_ci_take_the_fast_gate(self):
        self.assertFalse(self.change("bootstrap/x.sh", "x\n"))
        self.assertFalse(self.change("ci.sh", "x\n"))


class PickBatchTest(unittest.TestCase):
    """A gated batch: the 4 oldest gated lanes that do not clash with one already chosen; a priority lane, or a quiet
    oldest one, rides alone; fast lanes are never in a batch."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        env = mock.patch.dict(os.environ, {"CHARMI_QUEUE_DIR": tmp.name})
        env.start()
        self.addCleanup(env.stop)

    @staticmethod
    def lanes(*names):
        """`q!` quiet, `p^` priority, `f~` fast, `o*` optimistic."""
        paths = {"~": lane_class.FAST, "*": lane_class.OPTIMISTIC}
        return [types.SimpleNamespace(lane=n.rstrip("!^~*"), quiet=n.endswith("!"), priority=n.endswith("^"),
                                      lane_path=paths.get(n[-1], lane_class.GATED)) for n in names]

    def picked(self, *names, clashing=()):
        pairs = {frozenset(pair) for pair in clashing}
        return [e.lane for e in qr.pick_batch(self.lanes(*names), lambda a, b: frozenset((a.lane, b.lane)) in pairs)]

    def test_at_most_four_oldest_gated_lanes(self):
        names = [f"l{i}" for i in range(7)]
        self.assertEqual(self.picked(*names), names[:qr.MAX_BATCH])
        self.assertEqual(qr.MAX_BATCH, 4)
        self.assertEqual(self.picked("f~", "a", "g~", "b"), ["a", "b"])
        self.assertEqual(self.picked("o*", "a"), ["a"])  # an optimistic lane lands alone too

    def test_a_lane_that_clashes_with_a_chosen_one_waits_for_the_next_batch(self):
        self.assertEqual(self.picked("a", "b", "c", "d", "e", clashing=[("a", "c")]), ["a", "b", "d", "e"])
        self.assertEqual(self.picked("a", "b", "c", clashing=[("b", "c"), ("a", "b")]), ["a", "c"])

    def test_a_quiet_lane_rides_alone(self):
        self.assertEqual(self.picked("q!", "a", "b"), ["q"])
        self.assertEqual(self.picked("a", "q!", "b"), ["a", "b"])  # the quiet one gets its own, next batch
        self.assertEqual(self.picked("q!"), ["q"])
        self.assertEqual(self.picked(), [])

    def test_priority_lanes_batch_together_and_ahead_of_the_rest(self):
        self.assertEqual(self.picked("a", "b", "p^", "c"), ["p"])
        self.assertEqual(self.picked("q!", "p^"), ["p"])
        self.assertEqual(self.picked("a", "p^", "b", "r^"), ["p", "r"])

    def test_clashing_priority_lanes_are_deferred_to_the_next_batch(self):
        self.assertEqual(self.picked("p^", "r^", "s^", "a", clashing=[("p", "r")]), ["p", "s"])

    def test_add_quiet_and_priority_are_recorded(self):
        path = os.path.join(qr.state("pending"), "1-q.json")
        qr.write_entry(path, {"lane": "q", "quiet": True, "priority": True, "path": "fast"})
        entry = qr.Entry(path)
        self.assertEqual((entry.quiet, entry.priority, entry.lane_path), (True, True, "fast"))


class WaitForWorkTest(unittest.TestCase):
    """wait_for_work must close its inotify watcher after every sleep (no fd leak in --forever)."""

    def test_wait_for_work_does_not_leak_fds(self):
        if not os.path.isdir("/proc/self/fd"):
            self.skipTest("no /proc/self/fd here")
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(os.environ, {"CHARMI_QUEUE_DIR": tmp}):
                qr.wait_for_work(0.0)  # warm imports and pending dir
                before = len(os.listdir("/proc/self/fd"))
                for _ in range(10):
                    qr.wait_for_work(0.0)
                after = len(os.listdir("/proc/self/fd"))
        self.assertEqual(after, before)


class ClassifyTest(QueueRepo, unittest.TestCase):
    """lane_class: gated when the lane touches charmc/, bootstrap/, ci.sh, tests/charmc/, third_party/deps.toml or
    a std module charmc imports (through other std modules too), computed from charmc's imports and cached."""

    def setUp(self):
        super().setUp()
        self.commit("master", "charmc/src/main.charmi", "import std.a\n", branch_from=None)
        self.commit("master", "std/a.charmi", "import std.b.inner\n", branch_from=None)
        self.commit("master", "std/b/inner.charmi", "// imported through std.a\n", branch_from=None)
        self.commit("master", "std/web.charmi", "// charmc never imports it\n", branch_from=None)
        git(self.main, "push", "-q", "origin", "master")
        self.cache = os.path.join(self.top, "cache")

    def classified(self, path):
        self.commit("lane", path, "changed\n")
        git(self.main, "fetch", "-q", "origin")
        return REAL_CLASSIFY(self.main, "origin/master", "origin/lane", self.cache)

    def test_charmc_and_its_build_are_gated(self):
        for path in ("charmc/src/x.charmi", "bootstrap/wasm.c", "ci.sh", "tests/charmc/golden.py",
                     "third_party/deps.toml"):
            self.assertEqual(self.classified(path), (lane_class.GATED, [path]), path)

    def test_the_std_modules_charmc_imports_are_gated_and_the_others_fast(self):
        self.assertEqual(self.classified("std/b/inner.charmi")[0], lane_class.GATED)
        self.assertEqual(self.classified("std/b/data.txt")[0], lane_class.GATED)  # beside a module of charmc's
        self.assertEqual(self.classified("std/web.charmi"), (lane_class.FAST, []))
        self.assertEqual(self.classified("docs/x.md"), (lane_class.FAST, []))
        self.assertEqual(self.classified("tools/coord/queue_runner.py"), (lane_class.FAST, []))

    def test_the_std_set_is_cached_by_the_trees_of_charmc_and_std(self):
        self.classified("docs/x.md")
        with mock.patch.object(lane_class, "charmc_std_modules", side_effect=AssertionError("not cached")):
            self.classified("docs/y.md")
        with open(os.path.join(self.cache, lane_class.CACHE_FILE), encoding="utf-8") as f:
            self.assertEqual(json.load(f)["modules"], ["std/a.charmi", "std/b/inner.charmi"])
        self.commit("master", "charmc/src/main.charmi", "import std.a\nimport std.web\n", branch_from=None)
        git(self.main, "push", "-q", "origin", "master")
        self.assertEqual(self.classified("std/web.charmi")[0], lane_class.GATED)  # a new key: computed again

    def test_charmc_changes_in_the_optimistic_table_are_optimistic(self):
        self.assertEqual(self.classified("charmc/src/lsp/server.charmi"), (lane_class.OPTIMISTIC, ["lsp"]))
        self.assertEqual(self.classified("charmc/src/sema/closures_diag.charmi"),
                         (lane_class.OPTIMISTIC, ["diagnostics"]))
        self.assertEqual(self.classified("charmc/src/backend/codegen.charmi")[0], lane_class.GATED)

    def test_a_demoted_category_is_gated(self):
        os.makedirs(self.cache)
        with open(os.path.join(self.cache, lane_class.QUEUE_LOG), "w", encoding="utf-8") as f:
            f.write("2026-11-25T10:00:00Z DEMOTED lsp (2 of its last 10 optimistic landings reverted)\n")
        self.assertEqual(self.classified("charmc/src/lsp/server.charmi"),
                         (lane_class.GATED, ["(category lsp demoted: ./x queue stats)"]))
        self.assertEqual(self.classified("docs/x.md")[0], lane_class.FAST)  # a demotion gates its category alone

    def test_add_records_the_class_and_list_shows_it(self):
        self.patch(qr.lane_class, "classify", REAL_CLASSIFY)
        self.commit("f", "docs/x.md", "x\n")
        self.commit("g", "charmc/src/y.charmi", "y\n")
        self.add("f")
        self.add("g", "", "--priority")
        self.assertRegex(self.events(), r" ADDED f tip=\w+ path=fast\n")
        self.assertRegex(self.events(), r" ADDED g tip=\w+ path=gated priority\n")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            qr.main(["list"])
        self.assertIn("pending 2: f(fast) g(gated,priority)", out.getvalue())


class OptimisticTableTest(unittest.TestCase):
    """lane_class's optimistic table: which charmc paths land without the full gate, and the small-change limit."""

    def test_the_categories_of_the_table(self):
        for path, category in (("charmc/src/diagnostics/render.charmi", "diagnostics"),
                               ("charmc/src/explain.charmi", "diagnostics"),
                               ("charmc/src/codes.charmi", "diagnostics"),
                               ("charmc/src/sema/methods_report.charmi", "diagnostics"),
                               ("charmc/src/sema/coerce_help.charmi", "diagnostics"),
                               ("charmc/src/lsp/features_hover.charmi", "lsp"),
                               ("charmc/src/fmt/printer.charmi", "fmt"),
                               ("charmc/src/tools/fix/typed.charmi", "tools"),
                               ("charmc/src/cli/flags.charmi", "cli"),
                               ("charmc/src/usage.charmi", "cli"),
                               ("charmc/tests/goldens/a.txt", "tests"),
                               ("tests/charmc/test_fmt_charmc.py", "tests"),
                               ("charmc/src/sema/stmts.charmi", lane_class.SMALL),
                               ("charmc/src/checkers/ranges.charmi", lane_class.SMALL)):
            self.assertEqual(lane_class.optimistic_category(path), category, path)

    def test_the_core_is_never_optimistic(self):
        for path in ("charmc/src/backend/codegen.charmi", "charmc/src/middle/lower.charmi",
                     "charmc/src/build/driver.charmi", "charmc/src/main.charmi", "charmc/src/frontend/parser.charmi",
                     "charmc/src/sema/types.charmi", "charmc/src/sema/coerce.charmi", "charmc/src/sema/ct/eval.charmi",
                     "charmc/src/sema/generics.charmi", "charmc/src/sema/hir.charmi", "charmc/src/sema/state.charmi",
                     "charmc/src/checkers/borrow.charmi", "charmc/src/support/hash.charmi", "charmc/charmi.toml",
                     "tests/charmc/wasm_build.py", "tests/charmc/golden.py", "bootstrap/wasm.c", "ci.sh",
                     "third_party/deps.toml"):
            self.assertEqual(lane_class.optimistic_category(path), "", path)
            self.assertEqual(lane_class.decide([path], {path: 1}, set())[0], lane_class.GATED, path)

    def test_a_small_change_is_optimistic_and_a_larger_one_gated(self):
        files = [f"charmc/src/sema/s{i}.charmi" for i in range(lane_class.SMALL_FILES + 1)]
        self.assertEqual(lane_class.decide(files[:1], {files[0]: lane_class.SMALL_LINES}, set()),
                         (lane_class.OPTIMISTIC, [lane_class.SMALL]))
        self.assertEqual(lane_class.decide(files[:1], {files[0]: lane_class.SMALL_LINES + 1}, set())[0], lane_class.GATED)
        self.assertEqual(lane_class.decide(files, {f: 1 for f in files}, set())[0], lane_class.GATED)
        lsp = "charmc/src/lsp/server.charmi"  # a large change in a table category does not count towards the limit
        self.assertEqual(lane_class.decide([lsp, files[0]], {lsp: 900, files[0]: 5}, set()),
                         (lane_class.OPTIMISTIC, ["lsp", lane_class.SMALL]))

    def test_one_core_path_gates_the_lane(self):
        paths = ["charmc/src/lsp/server.charmi", "charmc/src/backend/codegen.charmi"]
        self.assertEqual(lane_class.decide(paths, {}, set()), (lane_class.GATED, paths[1:]))
        self.assertEqual(lane_class.decide([], {}, {"lsp"}), (lane_class.FAST, []))


class FastPathTest(QueueRepo, unittest.TestCase):
    """A fast lane lands on its own: merged onto master (--no-ff), drift folded in, preflight and its tests, pushed;
    master-ci is started; a master-ci RED that names its merge reverts it and holds the lane for its author."""

    def setUp(self):
        super().setUp()
        self.patch(qr.lane_class, "classify", REAL_CLASSIFY)

    def verdict(self, line):
        with open(os.path.join(self.master_ci, "latest"), "w", encoding="utf-8") as f:
            f.write(line + "\n")

    def first_parent_subjects(self):
        git(self.main, "fetch", "-q", "origin")
        return git(self.main, "log", "--first-parent", "--format=%s", "origin/master").splitlines()

    def test_a_fast_lane_lands_alone_with_its_drift_and_starts_master_ci(self):
        self.commit("f", "docs.txt", "docs\n")  # FakeSteps.regen rewrites GOLDENS: drift the path commits
        self.add("f", "tests.unit.test_f")
        self.run_queue(once=True)
        self.assertEqual(self.lanes("landed"), ["f"])
        self.assertRegex(self.events(), r" LANDED f at [0-9a-f]{9} \(fast, \d+ s\)")
        self.assertEqual(self.fast_steps.calls, ["fix_drift", "regen", "preflight", "spot"])
        self.assertEqual(self.fast_steps.spot_tests, [["tests.unit.test_f"]])
        self.assertEqual(self.steps.calls, [])  # no batch, no gate
        self.assertEqual(self.fast_steps.kicks, 1)
        self.assertEqual(self.first_parent_subjects()[0], "Merge origin/f (fast lane)")  # one commit, drift in it
        self.assertEqual(self.master_text(GOLDENS), "regenerated")
        self.assertEqual(git(self.main, "rev-list", "--count", "--merges", "origin/master"), "1")

    def test_a_master_ci_red_naming_the_merge_reverts_it_and_the_fixed_lane_lands_again(self):
        self.commit("f", "docs.txt", "docs\n")
        self.add("f")
        self.run_queue(once=True)
        merge = git(self.main, "rev-parse", "origin/master")
        self.verdict(f"{merge} GREEN")
        self.run_queue(once=True)
        self.assertIn(f" TRUNK GREEN {merge[:9]}\n", self.events())
        self.verdict(f"{merge} RED bootstrap culprit {merge}")
        self.run_queue(once=True)
        self.assertRegex(self.events(), rf" REVERTED f {merge[:9]} master-ci RED bootstrap at {merge[:9]} \(revert \w+\)")
        self.assertRegex(self.events(), r" NEEDS-AUTHOR f REVERTED master-ci RED bootstrap ")
        self.assertEqual(self.lanes("needs-author"), ["f"])
        self.assertNotIn("docs.txt", self.master_files())
        self.assertTrue(self.first_parent_subjects()[0].startswith("Revert fast lane f: master-ci RED bootstrap"))
        self.run_queue(once=True)  # the same verdict again: acted on once
        self.assertEqual(self.events().count(" REVERTED f "), 1)
        self.assertEqual(self.lanes("needs-author"), ["f"])  # held: its branch has not moved
        self.commit("f", "fix.txt", "fix\n", branch_from="origin/f")
        self.run_queue(once=True)
        self.assertIn(" RETRY f ", self.events())
        self.assertTrue({"docs.txt", "fix.txt"} <= set(self.master_files()))  # the reverted work is back
        self.assertEqual(self.fast_steps.kicks, 3)  # each landing and the revert

    def test_an_optimistic_lane_lands_alone_after_the_quick_tier(self):
        self.commit("o", "charmc/src/lsp/server.charmi", "x\n")
        self.add("o", "tests.unit.test_o")
        self.assertRegex(self.events(), r" ADDED o tip=\w+ path=optimistic ")
        self.run_queue(once=True)
        self.assertEqual(self.lanes("landed"), ["o"])
        self.assertRegex(self.events(), r" LANDED o at [0-9a-f]{9} \(optimistic, \d+ s\) categories=lsp\n")
        self.assertEqual(self.fast_steps.calls, ["fix_drift", "regen", "preflight", "spot", "quick"])
        self.assertEqual(self.steps.calls, [])  # no batch, no full gate
        self.assertEqual(self.first_parent_subjects()[0], "Merge origin/o (optimistic lane)")

    def test_a_red_quick_tier_holds_the_optimistic_lane(self):
        self.commit("o", "charmc/src/lsp/server.charmi", "x\n")
        self.commit("o", "quick-bad", "x", branch_from="origin/o")
        self.add("o")
        self.run_queue(once=True)
        self.assertEqual(self.lanes("needs-author"), ["o"])
        self.assertRegex(self.events(), r" NEEDS-AUTHOR o FAST-RED quick tier: FAIL: corpus quick")

    def test_reverts_demote_the_category_and_its_next_lane_is_gated(self):
        reverted = []
        for lane in ("o1", "o2"):
            self.commit(lane, f"charmc/src/lsp/{lane}.charmi", "x\n")
            self.add(lane)
            self.run_queue(once=True)
            merge = git(self.main, "rev-parse", "origin/master")
            self.verdict(f"{merge} RED bootstrap culprit {merge}")
            self.run_queue(once=True)
            reverted.append(lane)
            self.assertEqual(self.lanes("needs-author"), reverted)
        self.assertEqual(self.events().count(" DEMOTED "), 1)
        self.assertRegex(self.events(), r" DEMOTED lsp \(2 of its last 10 optimistic landings reverted\)")
        self.assertTrue(self.first_parent_subjects()[0].startswith("Revert optimistic lane o2: "))
        self.commit("o3", "charmc/src/lsp/o3.charmi", "x\n")
        self.add("o3")
        self.assertRegex(self.events(), r" ADDED o3 tip=\w+ path=gated")
        self.assertEqual(qr.main(["promote", "lsp"]), 0)
        self.assertIn(" PROMOTED lsp (by hand)\n", self.events())
        self.assertEqual(qr.classify_entry(self.main, "o3", git(self.main, "rev-parse", "origin/o3")), lane_class.OPTIMISTIC)

    def test_a_red_outside_the_revert_stages_is_logged_for_a_fixer_and_reverts_nothing(self):
        self.commit("f", "docs.txt", "docs\n")
        self.add("f")
        self.run_queue(once=True)
        merge = git(self.main, "rev-parse", "origin/master")
        with open(os.path.join(self.master_ci, "culprit"), "w", encoding="utf-8") as f:
            f.write(f"{merge} alice lsp test_foo\n")
        self.verdict(f"{merge} RED lsp culprit {merge}")
        self.run_queue(once=True)
        self.assertIn(f" TRUNK RED {merge[:9]} lsp culprit {merge[:9]} alice first test_foo (fixer)\n", self.events())
        self.assertNotIn(" REVERTED ", self.events())
        self.assertEqual(self.lanes("landed"), ["f"])

    def test_an_infra_verdict_is_logged_and_neither_reverts_nor_clears_the_trunk_red(self):
        self.commit("f", "docs.txt", "docs\n")
        self.add("f")
        self.run_queue(once=True)
        merge = git(self.main, "rev-parse", "origin/master")
        qr.write_entry(os.path.join(qr.queue_dir(), qr.TRUNK_RED_FILE), {"trunk": merge, "stages": {"bootstrap": ["*"]}})
        self.verdict(f"{merge} INFRA bootstrap corpus")
        self.run_queue(once=True)
        self.assertIn(f" TRUNK INFRA {merge[:9]} bootstrap corpus (master-ci ran out of time", self.events())
        self.assertNotIn(" REVERTED ", self.events())
        self.assertNotIn(" TRUNK GREEN ", self.events())
        self.assertEqual(qr.trunk_red()["stages"], {"bootstrap": ["*"]})
        self.assertEqual(self.lanes("landed"), ["f"])

    def test_a_t2_red_is_logged_only(self):
        self.commit("f", "docs.txt", "docs\n")
        self.add("f")
        self.run_queue(once=True)
        merge = git(self.main, "rev-parse", "origin/master")
        with open(os.path.join(self.master_ci, "latest-t2"), "w", encoding="utf-8") as f:
            f.write(f"{merge} RED lsp\n")
        self.run_queue(once=True)
        self.run_queue(once=True)  # acted on once
        self.assertEqual(self.events().count(f" TRUNK T2 RED {merge[:9]} lsp\n"), 1)
        self.assertNotIn(" REVERTED ", self.events())

    def test_a_t1_corpus_red_reverts_the_culprit(self):
        self.commit("f", "docs.txt", "docs\n")
        self.add("f")
        self.run_queue(once=True)
        merge = git(self.main, "rev-parse", "origin/master")
        self.verdict(f"{merge} RED corpus culprit {merge}")
        self.run_queue(once=True)
        self.assertRegex(self.events(), r" NEEDS-AUTHOR f REVERTED master-ci RED corpus ")

    def test_a_bootstrap_red_reverts_a_gated_batch_lane_by_its_recorded_merge(self):
        self.commit("g", "gated.txt", "g\n")
        self.add("g")
        self.run_queue(once=True)
        with open(qr.entries("landed")[0].path, encoding="utf-8") as f:
            merge = json.load(f).get("merge", "")
        self.assertTrue(merge)
        self.verdict(f"{merge} RED bootstrap culprit {merge}")
        self.run_queue(once=True)
        self.assertRegex(self.events(), rf" REVERTED g {merge[:9]} ")
        self.assertNotIn("gated.txt", self.master_files())

    def test_a_culprit_that_is_not_a_fast_lane_is_left_to_a_fixer(self):
        self.verdict(f"{git(self.main, 'rev-parse', 'master')} RED bootstrap culprit {git(self.main, 'rev-parse', 'master')}")
        self.run_queue(once=True)
        self.assertIn("is not a landed lane's merge: a fixer fixes origin/master", self.events())
        self.assertNotIn(" REVERTED ", self.events())

    def test_a_red_check_or_a_conflict_holds_the_lane_for_its_author(self):
        self.commit("r", "lint-bad", "x")
        self.commit("c", "base.txt", "c's version\n")
        self.commit("master", "base.txt", "master moved\n", branch_from=None)
        git(self.main, "push", "-q", "origin", "master")
        self.add("r")
        self.add("c")
        self.run_queue(once=True)
        self.assertEqual(self.lanes("needs-author"), ["c", "r"])
        self.assertRegex(self.events(), r" NEEDS-AUTHOR r FAST-RED preflight: lint: duplicate code X0201 ")
        self.assertRegex(self.events(), r" NEEDS-AUTHOR c CONFLICT with origin/master: base.txt ")
        self.assertNotIn("lint-bad", self.master_files())
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            qr.main(["list"])
        self.assertIn("needs-author: r FAST-RED", out.getvalue())

    def test_a_priority_lane_lands_first_and_a_lane_that_became_gated_is_reclassified(self):
        self.commit("a", "a.txt", "a\n")
        self.commit("p", "p.txt", "p\n")
        self.commit("g", "g.txt", "g\n")
        self.add("a")
        self.add("p", "", "--priority")
        self.add("g")
        self.commit("g", "charmc/src/g.charmi", "g\n", branch_from="origin/g")  # pushed after its add
        self.patch(qr, "next_train", lambda worktree, steps: [])  # the batch path is not under test here
        self.run_queue(once=True)
        landed = [line.split()[2] for line in self.events().splitlines() if " LANDED " in line]
        self.assertEqual(landed, ["p", "a"])
        self.assertIn(" RECLASSIFIED g gated ", self.events())
        self.assertEqual(qr.pending()[0].lane_path, qr.GATED)

    def test_a_restart_between_the_fast_push_and_the_record_keeps_the_merge(self):
        # QueueLife_crash-record.cfg on the fast path: the merge is recorded, not "already on master"
        self.commit("f", "docs.txt", "docs\n")
        self.add("f")

        class Stopped(Exception):
            pass

        real_git = fast_lane.git

        def git_stopping_after_the_trunk_push(worktree, *argv):
            done = real_git(worktree, *argv)
            if argv[:1] == ("push",) and argv[-1] == f"HEAD:{qr.TRUNK}":
                raise Stopped()
            return done

        with mock.patch.object(fast_lane, "git", git_stopping_after_the_trunk_push), self.assertRaises(Stopped):
            self.run_queue(once=True)
        self.assertEqual(self.lanes("pending"), ["f"])
        self.run_queue(once=True)
        merge = git(self.main, "rev-parse", "origin/master")
        self.assertIn(f" LANDED f at {merge[:9]} (pushed before a restart)", self.events())
        self.assertIsNotNone(fast_lane.landed_by_merge(self.worktree, merge))


class GatedBatchTest(QueueRepo, unittest.TestCase):
    """The gated path with the hybrid model's rules: clashing lanes wait for the next batch, a lane that conflicts
    with master goes to needs-author, a priority lane rides first and alone."""

    def setUp(self):
        super().setUp()
        self.set_evict(True)

    def test_a_clash_waits_for_the_next_batch_and_a_conflict_with_master_goes_to_its_author(self):
        self.commit("a", "shared.txt", "a\n")
        self.commit("b", "shared.txt", "b\n")
        self.commit("c", "c.txt", "c\n")
        for lane in "abc":
            self.add(lane)
        self.run_queue(once=True)
        self.assertIn(" CLASH-DEFERRED b (conflicts with a of this batch", self.events())
        self.assertIn(" TRAIN 2 lane(s): a c\n", self.events())
        self.assertEqual((self.lanes("landed"), self.lanes("pending")), (["a", "c"], ["b"]))
        self.run_queue(once=True)  # b now conflicts with master itself
        self.assertRegex(self.events(), r" NEEDS-AUTHOR b CONFLICT with origin/master: shared.txt ")
        self.assertEqual(self.lanes("needs-author"), ["b"])
        self.assertNotIn("wait", self.steps.calls)  # no fixer in the normal path

    def test_a_lane_that_conflicts_with_master_is_set_aside_before_the_batch_is_picked(self):
        for lane in "abcd":
            self.commit(lane, f"{lane}.txt", lane)
        self.commit("x", "base.txt", "x's version\n")
        self.commit("master", "base.txt", "master moved\n", branch_from=None)
        git(self.main, "push", "-q", "origin", "master")
        for lane in "xabcd":  # x is the oldest: without the probe it would take a slot of the batch
            self.add(lane)
        self.run_queue(once=True)
        self.assertRegex(self.events(), r" NEEDS-AUTHOR x CONFLICT with origin/master: base.txt ")
        self.assertIn(" TRAIN 4 lane(s): a b c d\n", self.events())
        self.assertEqual(self.lanes("needs-author"), ["x"])

    def test_decision_drafts_deleted_on_master_are_resolved_not_conflicts(self):
        draft = "docs/decisions/unassigned/draft.md"
        self.commit("master", draft, "draft\n", branch_from=None)
        git(self.main, "push", "-q", "origin", "master")
        self.commit("e", draft, "e's edit\n")
        git(self.main, "rm", "-q", draft)
        git(self.main, "commit", "-q", "-m", "master: renumbered")
        git(self.main, "push", "-q", "origin", "master")
        self.add("e")
        self.run_queue(once=True)
        self.assertIn(" AUTO-RESOLVED e docs/decisions/unassigned/draft.md", self.events())
        self.assertEqual(self.lanes("landed"), ["e"])
        self.assertNotIn(draft, self.master_files())

    def test_priority_lanes_ride_first_together(self):
        for lane in "abpq":
            self.commit(lane, f"{lane}.txt", lane)
        self.add("a")
        self.add("p", "", "--priority")
        self.add("b")
        self.add("q", "", "--priority")
        self.run_queue(once=True)
        self.assertIn(" TRAIN 2 lane(s): p q\n", self.events())
        self.assertEqual(self.lanes("landed"), ["p", "q"])

    def test_the_runner_takes_over_the_state_of_before_the_hybrid_model(self):
        for lane in "abc":
            self.commit(lane, f"{lane}.txt", lane)
        qr.write_entry(os.path.join(qr.state("train"), "1-a.json"), {"lane": "a", "tests": ""})
        qr.write_entry(os.path.join(qr.state("pending"), "2-b.json"), {"lane": "b", "tests": ""})
        tip = git(self.main, "rev-parse", "origin/c")
        qr.write_entry(os.path.join(qr.state("pending"), "3-c.json"), {"lane": "c", "tests": "", "evicted_at": tip})
        git(self.main, "push", "-q", "origin", "origin/b:refs/heads/integ")  # the old train's integ
        qr.migrate(self.worktree)
        self.assertIn(" REBATCHED a ", self.events())
        self.assertEqual((self.lanes("pending"), self.lanes("train"), self.lanes("needs-author")), (["a", "b"], [], ["c"]))
        self.assertTrue(all(e.lane_path == qr.GATED for e in qr.pending()))
        self.run_queue(once=True)
        self.assertEqual(self.lanes("landed"), ["a", "b"])


class StatsTest(unittest.TestCase):
    """./x queue stats: queue-to-land per path, trunk red hours split per UTC day, reverts and evictions."""

    LOG = """2026-11-25T10:00:00Z ADDED f tip=1 path=fast
2026-11-25T10:00:00Z ADDED g tip=2 path=gated TESTS="x"
2026-11-25T10:00:00Z ADDED old tip=3
2026-11-25T10:00:00Z ADDED o tip=4 path=optimistic
2026-11-25T10:30:00Z LANDED f at abc (fast, 1800 s)
2026-11-25T11:00:00Z LANDED o at bcd (optimistic, 600 s) categories=lsp
2026-11-25T12:00:00Z LANDED g old at def (900 s)
2026-11-25T23:00:00Z TRUNK RED abc corpus culprit abc
2026-11-25T23:10:00Z REVERTED f abc master-ci RED corpus at abc (revert 9)
2026-11-25T23:10:00Z NEEDS-AUTHOR f REVERTED master-ci RED corpus
2026-11-26T01:00:00Z TRUNK GREEN 9
2026-11-26T02:00:00Z EVICTED g full gate FAIL
2026-11-26T02:00:00Z NEEDS-AUTHOR g EVICTED full gate
2026-11-26T03:00:00Z NEEDS-AUTHOR h CONFLICT with origin/master: x
2026-11-26T04:00:00Z LANDED x (already on master)
"""

    def test_the_numbers_of_a_log(self):
        numbers = queue_stats.collect(self.LOG.splitlines())
        self.assertEqual(numbers["latency"], {"fast": [0.5], "optimistic": [1.0], "gated": [2.0, 2.0]})
        self.assertEqual({day: round(h, 2) for day, h in numbers["red"].items()}, {"2026-11-25": 1.0, "2026-11-26": 1.0})
        self.assertEqual(dict(numbers["reverts"]), {"2026-11-25": 1})
        self.assertEqual(dict(numbers["evictions"]), {"2026-11-26": 2})

    def test_the_report(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "log")
            with open(path, "w", encoding="utf-8") as f:
                f.write(self.LOG)
            out = io.StringIO()
            self.assertEqual(queue_stats.report(path, out=out), 0)
        self.assertIn("fast       queue-to-land: 1 lanes, median 0.50 h, p90 0.50 h, 1 reverted (100%)", out.getvalue())
        self.assertIn("optimistic queue-to-land: 1 lanes, median 1.00 h, p90 1.00 h, 0 reverted (0%)", out.getvalue())
        self.assertIn("optimistic lsp: 1 landed, 0 reverted (0%); last 1: 0 reverted", out.getvalue())
        self.assertIn("optimistic demoted: none", out.getvalue())
        self.assertIn("2026-11-25     1    1     2    1.0        1          0", out.getvalue())

    def optimistic_log(self, outcomes, category="lsp"):
        """A log of optimistic landings of `category`, each reverted where `outcomes` says True."""
        lines = []
        for i, reverted in enumerate(outcomes):
            lines.append(f"2026-11-25T10:00:{i:02}Z LANDED l{i} at s{i} (optimistic, 60 s) categories={category},tests")
            if reverted:
                lines.append(f"2026-11-25T10:00:{i:02}Z REVERTED l{i} s{i} master-ci RED corpus at s{i} (revert r{i})")
        return lines

    def test_two_reverts_in_the_last_ten_landings_demote_the_category(self):
        self.assertEqual(queue_stats.to_demote(self.optimistic_log([True])), [])  # 1 of 10: within the limit
        self.assertEqual(queue_stats.to_demote(self.optimistic_log([True, False, True])), [("lsp", 2), ("tests", 2)])
        # the first revert has left the window of the last 10
        self.assertEqual(queue_stats.to_demote(self.optimistic_log([True] + [False] * 9 + [True])), [])
        lines = self.optimistic_log([True, True]) + ["2026-11-25T11:00:00Z DEMOTED lsp (2 of ...)"]
        self.assertEqual(queue_stats.demoted(lines), {"lsp"})
        self.assertEqual(queue_stats.to_demote(lines), [("tests", 2)])  # lsp is demoted already
        lines += ["2026-11-25T12:00:00Z PROMOTED lsp (by hand)"]
        self.assertEqual(queue_stats.demoted(lines), set())
        self.assertEqual(queue_stats.to_demote(lines), [("tests", 2)])  # a fresh window for lsp

    def test_a_revert_counts_against_the_last_landing_only(self):
        lines = self.optimistic_log([False]) + [
            "2026-11-25T11:00:00Z LANDED l0 at x (fast, 5 s)",
            "2026-11-25T11:05:00Z REVERTED l0 x master-ci RED corpus at x (revert y)"]
        history, _ = queue_stats.optimistic_history(lines)
        self.assertEqual(history["lsp"], [["l0", False]])  # the revert was of its fast landing
        self.assertEqual(queue_stats.collect(lines)["reverts_by_path"], {"fast": 1})


# The real red outputs of 2026-11-27 (leftovers-tzif-2, app-packager-9), the diff body cut.
FMT_RED = """preflight: no compiler proven to be this tree's; building one (./x dev)
1 of 3448 files would be reformatted
preflight: FAIL: formatting check failed (fix with `./x fmt`)
Diff in std/time/tzif.charmi:
--- std/time/tzif.charmi
+++ std/time/tzif.charmi (formatted)
@@ -636,7 +636,13 @@
     let y = civil.DateTime.from_unix_secs_utc(unix_secs, 0).year

GATE FAILED preflight
"""
STYLE_LINT_RED = """style-lint: cached compiler disagrees with baseline; re-checking with ./x dev
charmc/src/tools/readmetext.charmi:52: style-lint[cognitive-complexity] extract: this function is 26 in cognitive complexity (each branch costs 1 plus its nesting depth) (the limit is 25)
style-lint: FAIL: 1 new finding(s); fix each as its line says (a permanent, reviewed exception goes in tools/style-lint-allow.tsv with its reason; the baseline never grows)
preflight: FAIL: lint (run `./x lint`)
GATE FAILED preflight
"""


class PreflightFailureTest(unittest.TestCase):
    def test_the_real_fmt_red_names_its_file_and_is_autoformattable(self):
        self.assertEqual(qr.preflight_failure(FMT_RED),
                         qr.PreflightFailure("fmt", ["std/time/tzif.charmi"], [], True))

    def test_the_real_style_lint_red_names_its_file(self):
        self.assertEqual(qr.preflight_failure(STYLE_LINT_RED),
                         qr.PreflightFailure("style-lint", ["charmc/src/tools/readmetext.charmi"], [], False))

    def test_a_syntax_error_is_named_but_not_autoformattable(self):
        out = "error: a/b.charmi not formatted: it has syntax errors\npreflight: FAIL: formatting check failed (x)\n"
        self.assertEqual(qr.preflight_failure(out), qr.PreflightFailure("fmt", ["a/b.charmi"], [], False))

    def test_style_lint_baseline_rows_name_their_file(self):
        out = ("style-lint: tools/style-lint-baseline.tsv: `r\tcharmc/src/a.charmi\tx\t3` is stale\n"
               "style-lint: FAIL: 1 new finding(s)\npreflight: FAIL: lint (run `./x lint`)\n")
        self.assertEqual(qr.preflight_failure(out).files, ["charmc/src/a.charmi"])

    def test_ratchet_names_the_decision_citation_file_and_new_offenders(self):
        out = ("ratchet: decision citations: std/x.charmi rose 1 -> 2 (find them)\n"
               "ratchet: files over 900 lines rose 3 -> 4: new charmc/src/big.charmi\n"
               "ratchet: FAIL; lower the counts\npreflight: FAIL: lint (run `./x lint`)\n")
        self.assertEqual(qr.preflight_failure(out),
                         qr.PreflightFailure("ratchet", ["std/x.charmi", "charmc/src/big.charmi"], [], False, True))

    def test_a_lint_test_failure_names_no_file(self):
        out = "lint: FAIL docs: test_x (mod.Class); fix: do it\npreflight: FAIL: lint (run `./x lint`)\n"
        self.assertEqual(qr.preflight_failure(out), qr.PreflightFailure("lint", [], [], False))

    def test_defer_let_scratch_trailer_and_seed(self):
        defer = "preflight: FAIL: unconverted `var x = ..; defer x.deinit()` in std/a.charmi, std/b.charmi\n  fix: x\n"
        self.assertEqual(qr.preflight_failure(defer).files, ["std/a.charmi", "std/b.charmi"])
        scratch = "preflight: FAIL: tracked files under scratch/ (remove with `git rm`):\n  scratch/a.md\n  scratch/b/c\n"
        self.assertEqual(qr.preflight_failure(scratch), qr.PreflightFailure("scratch", ["scratch/a.md", "scratch/b/c"], [], False))
        trailer = "preflight: FAIL: 2 commit(s) carry a Claude-Session trailer (abc1234 def56789): strip it\n"
        self.assertEqual(qr.preflight_failure(trailer).commits, ["abc1234", "def56789"])
        seed = ("error: x\n  --> std/net/q.charmi:12:3\npreflight: FAIL: charmc/ or std/ uses a construct newer than "
                "the frozen Wasm seed\n")
        self.assertEqual(qr.preflight_failure(seed).files, ["std/net/q.charmi"])

    def test_anything_else_is_not_a_preflight_red(self):
        self.assertEqual(qr.preflight_failure("VERIFY full=1\nFAIL: test_x"), qr.PreflightFailure("", [], [], False))

    def test_the_formats_the_checks_print_are_still_parsed(self):
        """A message change in style_lint, lint or session_trailer must break a test here, not silently attribution."""
        import lint
        import session_trailer
        import style_lint
        finding = style_lint.Finding("cognitive-complexity", "charmc/src/x.charmi", 7, "f")
        out = style_lint.describe(finding) + "\nstyle-lint: FAIL: 1 new finding(s)\npreflight: FAIL: lint (run `./x lint`)"
        self.assertEqual(qr.preflight_failure(out).files, ["charmc/src/x.charmi"])
        check = lint.LINT_CHECKS[0]
        failure = lint.failure_line(lint.LintResult(check, False, "test_x (m.C)", []))
        self.assertEqual(qr.preflight_failure(failure + "\npreflight: FAIL: lint (run `./x lint`)").check, "lint")
        trailer = f"preflight: FAIL: {session_trailer.refusal(['abc1234'])}"
        self.assertEqual(qr.preflight_failure(trailer).commits, ["abc1234"])


STYLE_FILE = "tools/style-lint-baseline.tsv"
STYLE_HEAD = "# header\n"


class PreflightAttributionTest(QueueRepo, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.set_evict(True)

    def test_an_fmt_only_red_is_formatted_on_integ_and_the_train_goes_on(self):
        for lane, name, text in (("a", "a.txt", "a"), ("b", "fmt-bad", "unformatted\n"), ("c", "c.txt", "c")):
            self.commit(lane, name, text)
            self.add(lane)
        self.run_queue(once=True)
        self.assertEqual(self.lanes("landed"), ["a", "b", "c"])
        self.assertRegex(self.events(), r" AUTOFMT preflight: reformatted 1 file\(s\) on origin/integ at [0-9a-f]+: fmt-bad \(b\)")
        for word in (" PROBE ", " BISECT ", " EVICTED "):
            self.assertNotIn(word, self.events())
        self.assertEqual(self.steps.calls.count("preflight"), 2)
        self.assertEqual(self.master_text("fmt-bad"), "formatted")
        self.assertIn("integ: charmi fmt", git(self.main, "log", "--format=%s", "origin/master"))
        record = next(n for n in os.listdir(qr.state("landed")) if n.endswith("-b.json"))
        with open(os.path.join(qr.state("landed"), record), encoding="utf-8") as f:
            self.assertEqual(json.load(f)["autofmt"], ["fmt-bad"])

    def commit_ratchet(self, lane, counts):
        self.commit(lane, "tools/ratchet.json", json.dumps(counts))
        self.add(lane)

    def test_a_ratchet_only_red_with_lower_counts_is_recorded_on_integ_and_the_train_goes_on(self):
        self.commit_ratchet("a", {"counts": {"x": 5}, "items": {"k": ["p", "q"]}})
        self.steps.ratchet_now = {"counts": {"x": 3}, "items": {"k": ["p"]}}
        self.run_queue(once=True)
        self.assertEqual(self.lanes("landed"), ["a"])
        self.assertRegex(self.events(), r" AUTORATCHET preflight: counts lowered on origin/integ at [0-9a-f]+ \(a\)")
        self.assertEqual(self.steps.calls.count("preflight"), 2)
        self.assertIn("integ: ratchet counts lowered (a)", git(self.main, "log", "--format=%s", "origin/master"))

    def commit_style(self, lane, text):
        self.commit(lane, STYLE_FILE, text)
        self.add(lane)

    def test_a_style_baseline_only_red_is_lowered_on_integ_and_the_train_goes_on(self):
        self.commit_style("a", STYLE_HEAD + "r\tf.charmi\ti\nlen\tg.charmi\tj\t9\n")
        self.steps.style_now = STYLE_HEAD + "len\tg.charmi\tj\t7\n"
        self.run_queue(once=True)
        self.assertEqual(self.lanes("landed"), ["a"])
        self.assertRegex(self.events(), r" AUTOSTYLE preflight: baseline lowered on origin/integ at [0-9a-f]+ \(a\)")
        self.assertEqual(self.steps.calls.count("preflight"), 2)
        self.assertIn("integ: style-lint baseline lowered (a)", git(self.main, "log", "--format=%s", "origin/master"))

    def refused_style(self, old, new):
        self.commit_style("a", old)
        self.steps.style_now = new
        with self.assertRaises(StillWaiting):
            self.run_queue(once=True)
        self.assertIn(" AUTOSTYLE refused", self.events())
        self.assertNotIn("AUTOSTYLE preflight", self.events())
        self.assertEqual(self.lanes("landed"), [])

    def test_only_decreases(self):
        self.assertTrue(qr.only_decreases({"c": {"x": 5}, "i": ["a", "b"]}, {"c": {"x": 5}, "i": ["a"]}))
        self.assertFalse(qr.only_decreases({"c": {"x": 5}}, {"c": {"x": 6}}))
        self.assertFalse(qr.only_decreases({"i": ["a"]}, {"i": ["a", "b"]}))

    def test_two_lanes_touching_the_file_make_it_ambiguous_and_the_probe_finds_the_culprit(self):
        base = "l1\nl2\nl3\nl4\nl5\n"
        self.commit("master", "style-bad", base, branch_from=None)
        git(self.main, "push", "-q", "origin", "master")
        self.commit("a", "style-bad", "bad\nl2\nl3\nl4\nl5\n")
        self.commit("b", "style-bad", "l1\nl2\nl3\nl4\nl5x\n")
        self.add("a")
        self.add("b")
        self.run_queue(once=True)
        self.assertIn(" ATTRIBUTE preflight[style-lint] ambiguous: style-bad touched by a, b: bisecting\n", self.events())
        self.assertIn(" PROBE preflight[lint] on master + a\n", self.events())
        self.assertRegex(self.events(), r" EVICTED a preflight ")
        self.assertEqual(self.lanes("landed"), ["b"])

    def test_a_lane_changing_the_rules_makes_the_attribution_bisect(self):
        self.commit("b", "style-bad", "bad\n")
        self.commit("c", "charmc/src/fmt/x.charmi", "x")
        self.add("b")
        self.add("c")
        self.run_queue(once=True)
        self.assertIn(" ATTRIBUTE preflight[style-lint] lane c changes the rules: bisecting\n", self.events())
        self.assertRegex(self.events(), r" EVICTED b preflight ")
        self.assertNotRegex(self.events(), r" EVICTED b preflight \(file:")

    def test_probes_after_a_fileless_lint_red_ask_only_the_lint_check(self):
        self.commit("a", "a.txt", "a")
        self.commit("b", "lint-nofile", "x")
        self.add("a")
        self.add("b")
        self.run_queue(once=True)
        self.assertIn(" ATTRIBUTE preflight[lint] red names no file: bisecting\n", self.events())
        self.assertIn(" PROBE preflight[lint] on master + a\n", self.events())
        self.assertGreaterEqual(self.steps.calls.count("preflight:lint"), 2)  # every probe asks --only lint
        self.assertEqual(self.steps.calls.count("preflight"), 2)  # the train's run and its re-run after the eviction
        self.assertEqual((self.lanes("needs-author"), self.lanes("landed")), (["b"], ["a"]))

    def test_more_than_autofmt_max_files_are_the_lanes_to_fix(self):
        self.commit("a", "a.txt", "a")
        for i in range(qr.AUTOFMT_MAX + 1):
            self.commit("a", f"fmt-bad{i}", "unformatted\n", branch_from="a" if i else "master")
        self.add("a")
        self.run_queue(once=True)
        self.assertNotIn("AUTOFMT", self.events())
        self.assertNotIn("fmt", self.steps.calls)


class IsolatedEnvTests(unittest.TestCase):
    """A stage sees only its worktree's artifacts: no inherited CHARMC."""

    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d)
        os.makedirs(os.path.join(self.d, "tools"))

    def env(self):
        with mock.patch.dict(os.environ, {"CHARMC": "/other/tree/charmc", "CHARMI_LLVM_LIBC_CACHE": "/stale/view"}):
            return qr.Steps(self.d).isolated_env()

    def test_another_trees_compiler_and_cache_are_dropped(self):
        env = self.env()
        self.assertNotIn("CHARMC", env)
        self.assertNotIn("CHARMI_LLVM_LIBC_CACHE", env)
