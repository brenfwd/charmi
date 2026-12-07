"""The queue's wave mode (queue_runner.WAVE, 2026-12-07 throughput directive): every pending lane rides one wave,
a lane that conflicts with the trunk gets one resolver per wave through the bug queue (never its author), a
conflicted tree is never pushed, master-ci RED dispatches a fixer, and TTFC is logged and summarized."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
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
        with open(os.path.join(os.path.dirname(self.bugs), "bugs-dispatched.txt"), "a", encoding="utf-8") as f:
            f.write(bug + "\n")

    def test_a_closed_bug_that_goes_red_again_is_filed_anew(self):
        self.assertTrue(qr.append_bug({"id": "x"}))
        self.assertFalse(qr.append_bug({"id": "x"}))  # open
        self.close_bug("x")
        self.assertTrue(qr.append_bug({"id": "x"}))
        self.assertFalse(qr.append_bug({"id": "x"}))  # the refiling is open
        self.close_bug("x-r2")
        self.assertTrue(qr.append_bug({"id": "x"}))
        self.assertEqual(self.bug_ids(), ["x", "x-r2", "x-r3"])

    def test_closing_one_bug_does_not_close_another(self):
        qr.append_bug({"id": "x", "area": "a"})
        qr.append_bug({"id": "xy", "area": "b"})
        self.close_bug("xy")
        self.assertFalse(qr.append_bug({"id": "x", "area": "a"}))
        self.assertTrue(qr.append_bug({"id": "xy", "area": "b"}))
        self.assertEqual(self.bug_ids(), ["x", "xy", "xy-r2"])

    def test_the_bug_queue_does_not_re_append_an_open_bug_of_the_same_kind_and_lane(self):
        self.assertTrue(qr.append_bug({"id": "w1", "area": "queue: wave merge conflict", "lanes": ["a", "b"]}))
        self.assertFalse(qr.append_bug({"id": "w2", "area": "queue: wave merge conflict", "lanes": ["b", "a"]}))
        self.assertTrue(qr.append_bug({"id": "w3", "area": "queue: wave merge conflict", "lanes": ["c"]}))
        self.assertTrue(qr.append_bug({"id": "t1", "area": "trunk", "lane": "a", "stages": "corpus"}))
        self.assertFalse(qr.append_bug({"id": "t2", "area": "trunk", "lane": "a", "stages": "corpus"}))
        self.assertTrue(qr.append_bug({"id": "t3", "area": "trunk", "lane": "a", "stages": "perf"}))
        with open(os.path.join(os.path.dirname(self.bugs), "bugs-dispatched.txt"), "w", encoding="utf-8") as f:
            f.write("w1\n")  # the fixer for w1 was started: the bug is no longer open
        self.assertTrue(qr.append_bug({"id": "w4", "area": "queue: wave merge conflict", "lanes": ["a", "b"]}))
        self.assertEqual(self.bug_ids(), ["w1", "w3", "t1", "t3", "w4"])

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
        with mock.patch.object(fast_lane, "landed_by_merge", lambda _w, _m: culprit), \
             mock.patch.object(fast_lane, "is_commit", lambda _w, _s: True), \
             mock.patch.object(fast_lane, "revert_culprit", lambda *_: True):
            fast_lane.act_on_verdict("wt", steps, ["bbb123def456", "RED", "corpus", "culprit", "fee1dead0000"])
        self.assertEqual(self.bug_ids(), ["mci-red-corpus-ergo-ops"])  # the same open red on another master (id and bug_key)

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


class MergedPrecheckTest(QueueDirTest):
    """`./x queue add` refuses a lane whose merge onto the trunk conflicts or fails preflight or regen, or whose own
    tests are red: the check's message, else "" (the wave runs none of these)."""

    def setUp(self):
        super().setUp()
        top = os.path.realpath(self.top)
        self.repo, origin = os.path.join(top, "repo"), os.path.join(top, "origin.git")
        subprocess.run(["git", "init", "-q", "--bare", origin], check=True)
        subprocess.run(["git", "clone", "-q", origin, self.repo], check=True, capture_output=True)
        self.tree = os.path.join(top, "lint")
        os.makedirs(os.path.join(self.repo, "tools", "coord"))
        self.write("x", '#!/bin/sh\nif [ "$1" = preflight ] && [ -e too-long ]; then echo "ratchet: FAIL"; exit 1; fi\n'
                        'if [ "$1" = test ] && [ -e bad-test ]; then echo "FAIL: bad"; exit 1; fi\n', 0o755)
        self.write("tools/coord/regen.sh", "[ -e stale ] && echo changed > editors_snapshot\nexit 0\n")
        self.write("f.txt", "base\n")
        self.git("add", "-A")
        self.git("commit", "-qm", "trunk")
        self.git("push", "-q", "origin", f"HEAD:{qr.TRUNK}")
        self.git("fetch", "-q", "origin")

    def git(self, *a):
        subprocess.run(["git", "-C", self.repo, "-c", "user.name=t", "-c", "user.email=t@t", *a], check=True, capture_output=True)

    def write(self, name, text, mode=0o644):
        with open(os.path.join(self.repo, name), "w", encoding="utf-8") as f:
            f.write(text)
        os.chmod(os.path.join(self.repo, name), mode)

    def lane(self, name, **files):
        self.git("checkout", "-qb", name, f"origin/{qr.TRUNK}")
        for path, text in files.items():
            self.write(path, text)
        self.git("add", "-A")
        self.git("commit", "-qm", name)
        return qr.rev(self.repo, "HEAD")

    def test_green_and_red_merges(self):
        good = self.lane("good", fine="")
        self.assertEqual(qr.merged_precheck(self.repo, good, self.tree), "")
        self.assertIn("ratchet: FAIL", qr.merged_precheck(self.repo, self.lane("bad", **{"too-long": ""}), self.tree))
        self.assertEqual(qr.merged_precheck(self.repo, good, self.tree), "")  # the kept worktree starts clean again

    def test_a_source_conflict_is_refused_naming_the_file(self):
        lane = self.lane("c", **{"f.txt": "lane\n"})  # forked from the trunk as it is
        self.git("checkout", "-q", "-B", "advance", f"origin/{qr.TRUNK}")
        self.write("f.txt", "trunk\n")
        self.git("commit", "-qam", "t2")
        self.git("push", "-q", "origin", f"HEAD:{qr.TRUNK}")
        self.git("fetch", "-q", "origin")
        self.assertIn("source conflict in f.txt", qr.merged_precheck(self.repo, lane, self.tree))

    def test_regen_drift_is_refused(self):
        drift = self.lane("d", stale="")
        self.write("editors_snapshot", "")
        with mock.patch.object(qr, "GENERATED_OUTPUTS", ("editors_snapshot",)):
            self.assertIn("regen drift", qr.merged_precheck(self.repo, drift, self.tree))

    def test_a_lane_whose_tests_are_red_is_refused_a_pass_is_recorded_a_timeout_is_red(self):
        good, bad = self.lane("good", fine=""), self.lane("bad", **{"bad-test": ""})
        self.assertIn("FAIL: bad", qr.run_lane_tests(self.repo, bad, "tests.unit.test_a", self.tree))
        self.assertEqual(qr.run_lane_tests(self.repo, good, "tests.unit.test_a", self.tree), "")
        self.write("x", "#!/bin/sh\nexit 1\n", 0o755)  # a second add of the same tip and tests runs nothing
        self.assertEqual(qr.run_lane_tests(self.repo, good, "tests.unit.test_a", self.tree), "")
        self.assertEqual(qr.run_lane_tests(self.repo, bad, "", self.tree), "")  # no tests named, none run
        with mock.patch.object(qr, "TEST_TIMEOUT", 0.01):
            self.write("x", "#!/bin/sh\nsleep 5\n", 0o755)
            self.git("commit", "-qam", "slow")
            slow = qr.rev(self.repo, "HEAD")
            self.assertIn("timed out", qr.run_lane_tests(self.repo, slow, "tests.unit.test_a", self.tree))


class TtfcTest(QueueDirTest):
    def test_the_median_of_the_newest_ten(self):
        lines = [f"2026-12-07T12:00:00Z TTFC l{i} {i * 60}" for i in range(1, 13)] + ["x TTFC bad"]
        self.assertEqual(qr.ttfc_median(lines), (450, 10))
        # a lane added before the waves (12:00 less 9 h) is not counted
        self.assertEqual(qr.ttfc_median(lines + ["2026-12-07T12:00:00Z TTFC old 32400"]), (450, 10))
        self.assertIsNone(qr.ttfc_median(["nothing"]))

    def test_a_landed_lane_is_timed_once_when_the_installed_compiler_contains_it(self):
        path = os.path.join(qr.state("landed"), "0001-a.json")
        qr.write_entry(path, {"lane": "a", "added": "2026-12-07T05:00:00Z", "merge": "m" * 40})
        added = qr.iso_seconds("2026-12-07T05:00:00Z")
        ancestor = SimpleNamespace(returncode=0)
        log = os.path.join(self.top, "autopilot.log")
        with open(log, "w", encoding="utf-8") as f:
            f.write("2026-12-07T05:01:00Z INSTALLED iiiiiiiii (trunk moved), smoke ok\n")
        with mock.patch.object(qr, "installed_sha", lambda: "i" * 40), \
             mock.patch.object(qr, "AUTOPILOT_LOG", log), \
             mock.patch.object(qr, "git", lambda *_: ancestor):
            os.utime(path, (added + 100, added + 100))
            self.assertEqual(qr.ttfc_pass("wt", at=added + 125), [("a", 60)])  # timed to the install's log line
            self.assertEqual(qr.ttfc_pass("wt", at=added + 130), [])
            old = os.path.join(qr.state("landed"), "0000-old.json")  # queued before the waves: no backfill
            qr.write_entry(old, {"lane": "old", "added": "2026-12-07T01:00:00Z", "merge": "m" * 40})
            os.utime(old, (added + 100, added + 100))
            self.assertEqual(qr.ttfc_pass("wt", at=added + 131), [])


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
