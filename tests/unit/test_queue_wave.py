"""The queue's wave mode (queue_runner.WAVE, 2026-12-07 throughput directive): every pending lane rides one wave,
a lane that conflicts with the trunk gets one resolver per wave through the bug queue (never its author), a
conflicted tree is never pushed, master-ci RED dispatches a fixer, and TTFC is logged and summarized."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from types import SimpleNamespace
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.join(os.path.dirname(os.path.dirname(HERE)), "tools")
sys.path[:0] = [TOOLS, os.path.join(TOOLS, "coord")]
# The runner module the other queue tests load (one module object: fast_lane binds to it); WAVE is patched per test.
from tests.unit.test_queue_runner import fast_lane, qr  # noqa: E402
import vcs  # noqa: E402


def run(cwd, *argv):
    done = subprocess.run(argv, cwd=cwd, capture_output=True, text=True, check=False)
    if done.returncode != 0:
        raise AssertionError(f"{' '.join(argv)}: {done.stderr}")
    return done.stdout


def lane(name, priority=False, quiet=False, path="gated"):
    return SimpleNamespace(lane=name, priority=priority, quiet=quiet, lane_path=path)


class QueueDirTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.top = tmp.name
        env = mock.patch.dict(os.environ, {"CHARMI_QUEUE_DIR": os.path.join(self.top, "queue")})
        env.start()
        self.addCleanup(env.stop)
        self.bugs = os.path.join(self.top, "bugs.jsonl")
        for target, value in (("BUGS_JSONL", self.bugs), ("WAVE", True)):
            patch = mock.patch.object(qr, target, value)
            patch.start()
            self.addCleanup(patch.stop)

    def bug_ids(self):
        with open(self.bugs, encoding="utf-8") as f:
            return [json.loads(line)["id"] for line in f]


class WavePickTest(unittest.TestCase):
    def test_every_lane_rides_the_wave_whatever_its_path_priority_first(self):
        with mock.patch.object(qr, "WAVE", True):
            lanes = [lane("a", path="fast"), lane("b", path="optimistic"), lane("c"), lane("d", priority=True)]
            self.assertEqual([e.lane for e in qr.pick_batch(lanes, lambda *_: True)], ["d", "a", "b", "c"])

    def test_a_quiet_lane_still_rides_alone(self):
        with mock.patch.object(qr, "WAVE", True):
            self.assertEqual([e.lane for e in qr.pick_batch([lane("q", quiet=True), lane("a")], None)], ["q"])
            self.assertEqual([e.lane for e in qr.pick_batch([lane("a"), lane("q", quiet=True)], None)], ["a"])



class SpotCapTest(unittest.TestCase):
    def test_a_timed_out_run_without_failures_is_capped_a_failing_one_is_not(self):
        self.assertTrue(qr.spot_timed_out("x test a: no result in 600 s; still running: ..."))
        self.assertFalse(qr.spot_timed_out("FAIL: test_x (m.C.test_x)\nx test a: no result in 600 s"))
        self.assertFalse(qr.spot_timed_out("FAILED (failures=1)"))


class ResolverTest(QueueDirTest):
    def entry(self, name, **data):
        path = os.path.join(qr.state("pending"), f"0001-{name}.json")
        qr.write_entry(path, {"lane": name, "tests": "", **data})
        return qr.Entry(path)

    def dispatch(self, conflicted, at, tips):
        with mock.patch.object(qr, "rev", lambda _w, ref: tips[ref]), \
             mock.patch.object(qr, "resolve_task", lambda name: f"; resolve task: jj change ch-{name}"):
            return qr.dispatch_resolver("wt", conflicted, at=at)

    def test_one_resolver_for_all_the_waves_conflicts_and_the_lanes_stay_pending(self):
        a, b = self.entry("a"), self.entry("b")
        tips = {"origin/a": "a1" * 20, "origin/b": "b1" * 20}
        bug = self.dispatch([(a, ["x.charmi"]), (b, ["y.py"])], 1000.0, tips)
        self.assertEqual(self.bug_ids(), [bug])
        with open(self.bugs, encoding="utf-8") as f:
            item = json.loads(f.read())
        self.assertEqual(item["lanes"], ["a", "b"])
        self.assertIn("jj change ch-a", item["repro"])
        self.assertIn("y.py", item["repro"])
        self.assertEqual(sorted(os.listdir(qr.state("pending"))), ["0001-a.json", "0001-b.json"])
        self.assertEqual(os.listdir(qr.state(qr.NEEDS_AUTHOR)), [])

    def test_a_resolver_is_sent_again_only_for_a_new_tip_or_after_the_timeout(self):
        a = self.entry("a")
        tips = {"origin/a": "a1" * 20}
        self.assertTrue(self.dispatch([(a, ["x"])], 1000.0, tips))
        a = qr.Entry(a.path)
        self.assertEqual(self.dispatch([(a, ["x"])], 1000.0 + qr.RESOLVE_SECONDS - 1, tips), "")
        self.assertTrue(self.dispatch([(a, ["x"])], 1000.0 + qr.RESOLVE_SECONDS, tips))
        a = qr.Entry(a.path)
        tips["origin/a"] = "a2" * 20  # the resolver pushed, and the new tip conflicts again (the trunk moved)
        self.assertTrue(self.dispatch([(a, ["x"])], 1000.0 + qr.RESOLVE_SECONDS + 5, tips))

    def test_the_bug_queue_takes_an_id_once(self):
        self.assertTrue(qr.append_bug({"id": "x"}))
        self.assertFalse(qr.append_bug({"id": "x"}))
        self.assertEqual(self.bug_ids(), ["x"])

    def close_bug(self, bug):
        with open(os.path.join(os.path.dirname(self.bugs), qr.DISPATCHED_FILE), "a", encoding="utf-8") as f:
            f.write(bug + "\n")

    def test_a_closed_bug_that_goes_red_again_is_filed_anew(self):
        self.assertEqual(qr.append_bug({"id": "x", "n": 1}), "x")
        self.assertEqual(qr.append_bug({"id": "x"}), "")  # open
        self.close_bug("x")
        self.assertEqual(qr.append_bug({"id": "x", "n": 2}), "x-r2")
        self.assertEqual(qr.append_bug({"id": "x"}), "")  # the refile is open
        self.close_bug("x-r2")
        self.assertEqual(qr.append_bug({"id": "x"}), "x-r3")
        self.assertEqual(self.bug_ids(), ["x", "x-r2", "x-r3"])

    def test_closing_one_bug_does_not_close_another(self):
        qr.append_bug({"id": "x"})
        qr.append_bug({"id": "y"})
        self.close_bug("y")
        self.assertEqual(qr.append_bug({"id": "x"}), "")
        self.assertEqual(qr.append_bug({"id": "y"}), "y-r2")

    def test_the_bug_queue_path_never_is_the_live_file_in_a_test(self):
        with mock.patch.object(qr, "BUGS_JSONL", ""):
            self.assertEqual(qr.bugs_path(), os.path.join(self.top, "queue", "bugs.jsonl"))
            with mock.patch.dict(os.environ), mock.patch.dict(sys.modules):
                sys.modules.pop("unittest")  # a subprocess of a test has the env only
                self.assertEqual(qr.bugs_path(), os.path.join(self.top, "queue", "bugs.jsonl"))
            with mock.patch.dict(os.environ):
                os.environ.pop("CHARMI_QUEUE_DIR")
                with self.assertRaises(RuntimeError):
                    qr.bugs_path()


class TrunkFixerTest(QueueDirTest):
    def test_a_red_verdict_dispatches_one_fixer_and_names_the_culprit_lane(self):
        steps = SimpleNamespace(master_ci_dir=self.top)
        culprit = SimpleNamespace(lane="ergo-ops")
        with mock.patch.object(fast_lane, "landed_by_merge", lambda _w, _m: culprit), \
             mock.patch.object(fast_lane, "is_commit", lambda _w, _s: True), \
             mock.patch.object(fast_lane, "revert_culprit", lambda *_: True):
            fast_lane.act_on_verdict("wt", steps, ["abc123def456", "RED", "corpus", "culprit", "fee1dead0000"])
            fast_lane.act_on_verdict("wt", steps, ["abc123def456", "RED", "corpus", "culprit", "fee1dead0000"])
        self.assertEqual(self.bug_ids(), ["mci-red-corpus-ergo-ops"])
        with open(self.bugs, encoding="utf-8") as f:
            self.assertEqual(json.loads(f.read())["lane"], "ergo-ops")

    def test_a_sha_that_is_not_a_commit_dispatches_no_fixer(self):
        self.assertEqual(fast_lane.dispatch_trunk_fixer(os.path.dirname(__file__), "1281dafc0" + "0" * 31, "bootstrap", "", ""), "")
        self.assertFalse(os.path.exists(self.bugs))


    def test_a_culprit_lane_red_on_two_masters_is_one_bug_and_no_lane_keys_by_sha(self):
        with mock.patch.object(fast_lane, "landed_by_merge", lambda _w, _m: SimpleNamespace(lane="ergo-ops")), \
             mock.patch.object(fast_lane, "is_commit", lambda _w, _s: True):
            self.assertEqual(fast_lane.dispatch_trunk_fixer("wt", "a" * 40, "std corpus", "f" * 40, ""), "mci-red-std-ergo-ops")
            self.assertEqual(fast_lane.dispatch_trunk_fixer("wt", "b" * 40, "std", "f" * 40, ""), "")
        with mock.patch.object(fast_lane, "is_commit", lambda _w, _s: True):
            self.assertEqual(fast_lane.dispatch_trunk_fixer("wt", "c" * 40, "std", "", ""), "trunk-red-ccccccccc")
        self.assertEqual(self.bug_ids(), ["mci-red-std-ergo-ops", "trunk-red-ccccccccc"])

    def test_a_t2_red_files_one_bug_per_stage_once(self):
        steps = SimpleNamespace(master_ci_dir=self.top)
        self.assertTrue(fast_lane.log_t2_verdict("wt", steps, ["a" * 40, "RED", "fmt", "lsp"]))
        fast_lane.log_t2_verdict("wt", steps, ["b" * 40, "RED", "lsp"])
        fast_lane.log_t2_verdict("wt", steps, ["c" * 40, "GREEN"])
        self.assertEqual(self.bug_ids(), ["t2-red-fmt", "t2-red-lsp"])


class PrebuildO2Test(QueueDirTest):
    def test_the_wave_head_is_built_by_sha(self):
        with tempfile.TemporaryDirectory() as top:
            subprocess.run(["git", "init", "-q", top], check=True)
            subprocess.run(["git", "-C", top, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q",
                            "--allow-empty", "-m", "x"], check=True)
            script = os.path.join(top, "publish.sh")
            with open(script, "w", encoding="utf-8") as f:
                f.write(f'echo "$1" > {top}/built\n')
            qr.prebuild_o2(top, os.path.join(top, "logs"), script)
            built = os.path.join(top, "built")
            for _ in range(100):  # the build is never waited for: wait for its mark here, bounded
                if os.path.exists(built) and os.path.getsize(built):
                    break
                time.sleep(0.05)
            with open(built, encoding="utf-8") as f:
                self.assertEqual(f.read().strip(), qr.rev(top, "HEAD"))


class MergedLintTest(QueueDirTest):
    """`./x queue add` lints the lane merged onto the trunk: red output when the merge fails the lint, else ""."""

    def test_red_only_when_the_merged_tree_fails(self):
        with tempfile.TemporaryDirectory() as top:
            repo, origin = os.path.join(top, "repo"), os.path.join(top, "origin.git")
            subprocess.run(["git", "init", "-q", "--bare", origin], check=True)
            subprocess.run(["git", "clone", "-q", origin, repo], check=True, capture_output=True)
            g = lambda *a: subprocess.run(["git", "-C", repo, "-c", "user.name=t", "-c", "user.email=t@t", *a],
                                          check=True, capture_output=True)
            with open(os.path.join(repo, "x"), "w", encoding="utf-8") as f:
                f.write('#!/bin/sh\nif [ -e too-long ]; then echo "ratchet: FAIL"; exit 1; fi\n')
            os.chmod(os.path.join(repo, "x"), 0o755)
            g("add", "x"); g("commit", "-qm", "trunk"); g("push", "-q", "origin", f"HEAD:{qr.TRUNK}")
            g("fetch", "-q", "origin")
            g("checkout", "-qb", "good"); open(os.path.join(repo, "fine"), "w").close()
            g("add", "fine"); g("commit", "-qm", "good")
            good = qr.rev(repo, "HEAD")
            g("checkout", "-qb", "bad"); open(os.path.join(repo, "too-long"), "w").close()
            g("add", "too-long"); g("commit", "-qm", "bad")
            bad = qr.rev(repo, "HEAD")
            tree = os.path.join(top, "lint")
            self.assertEqual(qr.merged_lint(repo, good, tree), "")
            self.assertIn("ratchet: FAIL", qr.merged_lint(repo, bad, tree))
            self.assertEqual(qr.merged_lint(repo, good, tree), "")  # the kept worktree starts clean again


class TtfcTest(QueueDirTest):
    def test_the_median_of_the_newest_ten(self):
        lines = [f"2026-12-07T12:00:00Z TTFC l{i} {i * 60}" for i in range(1, 13)] + ["x TTFC bad"]
        self.assertEqual(qr.ttfc_median(lines), (450, 10))
        # a lane added before the waves (12:00 less 9 h) is not counted
        self.assertEqual(qr.ttfc_median(lines + ["2026-12-07T12:00:00Z TTFC old 32400"]), (450, 10))
        self.assertIsNone(qr.ttfc_median(["nothing"]))

    def test_a_landed_lane_is_timed_once_when_the_installed_compiler_contains_it(self):
        path = os.path.join(qr.state("landed"), "0001-a.json")
        qr.write_entry(path, {"lane": "a", "added": "2026-12-07T00:00:00Z", "merge": "m" * 40})
        added = qr.iso_seconds("2026-12-07T00:00:00Z")
        ancestor = SimpleNamespace(returncode=0)
        log = os.path.join(self.top, "autopilot.log")
        with open(log, "w", encoding="utf-8") as f:
            f.write("2026-12-07T00:01:00Z INSTALLED iiiiiiiii (trunk moved), smoke ok\n")
        with mock.patch.object(qr, "installed_sha", lambda: "i" * 40), \
             mock.patch.object(qr, "AUTOPILOT_LOG", log), \
             mock.patch.object(qr, "git", lambda *_: ancestor):
            os.utime(path, (added + 100, added + 100))
            self.assertEqual(qr.ttfc_pass("wt", at=added + 125), [("a", 60)])  # timed to the install's log line
            self.assertEqual(qr.ttfc_pass("wt", at=added + 130), [])


    def test_a_wave_entry_without_a_merge_is_timed_by_its_landing_commit(self):
        self.assertEqual(qr.landed_commit({"merge": "", "landing_merge": "lm", "commit": "c"}), "lm")
        self.assertEqual(qr.landed_commit({"merge": "", "commit": "c"}), "c")
        self.assertEqual(qr.landed_commit({"merge": "m", "landing_merge": "lm"}), "m")

    def test_the_install_time_is_read_from_the_autopilot_log_stamp(self):
        log = os.path.join(self.top, "autopilot.log")
        with open(log, "w", encoding="utf-8") as f:
            f.write("2026-12-07T00:01:00Z SKIPPED install aaaaaaaaa: x\n"
                    "2026-12-07T00:02:00Z INSTALLED aaaaaaaaa (why), smoke ok\n")
        with mock.patch.object(qr, "AUTOPILOT_LOG", log):
            self.assertEqual(qr.installed_at("a" * 40), qr.iso_seconds("2026-12-07T00:02:00Z"))
            self.assertIsNone(qr.installed_at("b" * 40))


@unittest.skipUnless(shutil.which("jj"), "jj is not installed")
class NoConflictedPushTest(unittest.TestCase):
    """The guard of land(): a candidate with a conflicted change in its history is never pushed."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        top = os.path.realpath(tmp.name)
        origin, main = os.path.join(top, "origin.git"), os.path.join(top, "main")
        run(top, "git", "init", "-q", "--bare", "-b", "master", origin)
        run(top, "git", "clone", "-q", origin, main)
        for key, value in (("user.name", "t"), ("user.email", "t@example.com")):
            run(main, "git", "config", key, value)
        self.commit(main, "f.txt", "base\n", "base")
        run(main, "git", "push", "-q", "origin", "HEAD:master")
        for name in ("a", "b"):
            run(main, "git", "checkout", "-q", "-B", name, "origin/master")
            self.commit(main, "f.txt", f"{name}\n", name)
            run(main, "git", "push", "-q", "origin", name)
        self.queue = os.path.join(top, "charmi-queue")
        self.assertTrue(vcs.runner_clone(self.queue, "origin/master", main))
        run(self.queue, "git", "fetch", "-q", "origin")

    @staticmethod
    def commit(root, path, text, message):
        with open(os.path.join(root, path), "w", encoding="utf-8") as f:
            f.write(text)
        run(root, "git", "add", "-A")
        run(root, "git", "commit", "-q", "-m", message)

    def test_a_conflicted_merge_is_refused_a_clean_one_is_not(self):
        run(self.queue, "jj", "new", "a@origin")
        self.assertEqual(qr.unresolved_conflicts(self.queue), [])
        run(self.queue, "jj", "new", "a@origin", "b@origin")
        self.assertEqual(len(qr.unresolved_conflicts(self.queue)), 1)


if __name__ == "__main__":
    unittest.main()


class SpotGateTest(unittest.TestCase):
    def test_a_run_joins_others_only_when_memory_is_available(self):
        free = {"gib": 1.0}
        gate = qr.SpotGate(3, 8, available=lambda: free["gib"], recheck=0.01)
        entered, leave = threading.Event(), threading.Event()

        def second():
            with gate.admitted():
                entered.set()
                leave.wait(5)

        with gate.admitted():  # the first run starts whatever the memory is
            thread = threading.Thread(target=second)
            thread.start()
            self.assertFalse(entered.is_set())
            self.assertEqual(gate.running, 1)
            free["gib"] = 20.0  # memory frees: the second joins while the first still runs
            self.assertTrue(entered.wait(5))
            self.assertEqual(gate.running, 2)
        leave.set()
        thread.join(5)
        self.assertEqual(gate.running, 0)

    def test_the_limit_holds_with_plenty_of_memory(self):
        gate = qr.SpotGate(2, 8, available=lambda: 20.0, recheck=0.01)
        with gate.admitted(), gate.admitted():
            self.assertEqual(gate.running, 2)
        self.assertEqual(gate.running, 0)
