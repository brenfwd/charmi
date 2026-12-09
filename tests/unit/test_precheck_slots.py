"""tools/coord/precheck_slots.py: parallel `queue add` prechecks, admission by line, slots and memory."""
import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "tools", "coord"))
import precheck_slots as ps  # noqa: E402
import queue_runner as qr  # noqa: E402

OTHER = 1  # a pid that is alive and not ours


class SlotsTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = self._tmp.name
        self.addCleanup(self._tmp.cleanup)

    def other(self, lane, state, index=-1, priority=False, since=1.0, stage="tests", stage_since=0.0, pid=OTHER):
        with open(os.path.join(self.dir, f"{pid}-{lane}.json"), "w", encoding="utf-8") as f:
            json.dump({"lane": lane, "pid": pid, "priority": priority, "since": since, "state": state, "index": index,
                       "stage": stage, "stage_since": stage_since}, f)

    def drop(self, lane):
        os.remove(os.path.join(self.dir, f"{OTHER}-{lane}.json"))

    def test_a_lone_add_starts_even_when_memory_is_low(self):
        with ps.acquire(self.dir, "a", False, lambda: 0.0) as slot:
            self.assertEqual(slot.index, 0)
        self.assertEqual(os.listdir(self.dir), [".admit.lock"])

    def test_a_second_add_runs_in_another_slot_when_memory_allows(self):
        self.other("a", ps.RUNNING, index=0)
        with ps.acquire(self.dir, "b", False, lambda: 16.0) as slot:
            self.assertEqual(slot.index, 1)

    def test_a_second_add_waits_for_memory(self):
        self.other("a", ps.RUNNING, index=0)
        mem, notes = [15.9, 16.0], []

        def sleep(_):
            self.assertEqual(len(notes), 1)

        with ps.acquire(self.dir, "b", False, lambda: mem.pop(0), sleep=sleep, note=notes.append) as slot:
            self.assertEqual(slot.index, 1)
        self.assertIn("waiting for a precheck slot", notes[0])

    def test_a_priority_add_jumps_the_line_even_when_it_came_later(self):
        self.other("a", ps.RUNNING, index=0)
        self.other("old", ps.WAITING, since=2.0)
        waits = []

        def sleep(_):
            waits.append(1)
            self.assertTrue(os.path.exists(os.path.join(self.dir, f"{OTHER}-old.json")))

        with ps.acquire(self.dir, "fix", True, lambda: 100.0, sleep=sleep) as slot:
            self.assertEqual((slot.index, waits), (1, []))

    def test_a_plain_add_waits_behind_an_older_one(self):
        self.other("old", ps.WAITING, since=1.0)
        calls = []

        def sleep(_):
            calls.append(1)
            self.drop("old")

        with ps.acquire(self.dir, "new", False, lambda: 100.0, sleep=sleep):
            self.assertEqual(calls, [1])

    def test_no_slot_is_free_at_the_maximum(self):
        for i in range(ps.MAX_SLOTS):
            self.other(f"r{i}", ps.RUNNING, index=i)
        freed = []

        def sleep(_):
            freed.append(1)
            self.drop("r2")

        with ps.acquire(self.dir, "x", False, lambda: 100.0, sleep=sleep) as slot:
            self.assertEqual((slot.index, freed), (2, [1]))

    def test_a_dead_adds_record_is_dropped(self):
        self.other("ghost", ps.RUNNING, index=0, pid=2 ** 22 + 12345)
        self.assertEqual(ps.records(self.dir), [])
        self.assertEqual(os.listdir(self.dir), [])

    def test_describe_lists_stage_and_minutes(self):
        self.other("wasm-libc", ps.RUNNING, index=0, stage="tests", stage_since=0.0, since=1.0)
        self.other("trunk-green-4", ps.WAITING, priority=True, since=2.0, pid=os.getpid())
        self.assertEqual(ps.describe(self.dir, now=34 * 60 + 5.0),
                         "wasm-libc (tests, 34m), trunk-green-4 (waiting, 34m, priority)")


class WarmSlotTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = tmp.name
        patch = mock.patch.object(qr, "PRECHECK_TREE", os.path.join(self.root, "queue-add-lint-{}"))
        patch.start()
        self.addCleanup(patch.stop)

    def tree(self, name, cache=None):
        path = os.path.join(self.root, name)
        os.makedirs(os.path.join(path, "build"))
        if cache:
            with open(os.path.join(path, "build", "cache"), "w", encoding="utf-8") as f:
                f.write(cache)
        return path

    def test_a_new_slot_copies_the_build_cache_of_the_old_shared_dir(self):
        self.tree("queue-add-lint", cache="old")
        new = os.path.join(self.root, "queue-add-lint-1")
        os.makedirs(new)
        self.assertEqual(qr.seed_from_sibling(new), os.path.join(self.root, "queue-add-lint"))
        with open(os.path.join(new, "build", "cache"), encoding="utf-8") as f:
            self.assertEqual(f.read(), "old")

    def test_the_warmest_sibling_seeds_and_the_slot_itself_does_not(self):
        old = self.tree("queue-add-lint", cache="old")
        warm = self.tree("queue-add-lint-0", cache="warm")
        os.utime(os.path.join(old, "build"), (1, 1))
        new = self.tree("queue-add-lint-1")
        os.rmdir(os.path.join(new, "build"))
        self.assertEqual(qr.seed_from_sibling(new), warm)

    def test_no_donor_gives_no_seed(self):
        new = os.path.join(self.root, "queue-add-lint-2")
        os.makedirs(new)
        self.assertEqual(qr.seed_from_sibling(new), "")

    def test_a_slot_never_green_gets_the_long_timeout_until_marked(self):
        new = self.tree("queue-add-lint-3")
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(qr.precheck_timeout(new), qr.COLD_PRECHECK_TIMEOUT)
        self.assertIn("caches are cold", out.getvalue())
        qr.mark_warm(new)
        self.assertEqual(qr.precheck_timeout(new), qr.PRECHECK_TIMEOUT)

    def test_the_seed_step_raises_the_timeout_and_load_scales_it(self):
        new = self.tree("queue-add-lint-4")
        qr.mark_warm(new)
        with mock.patch.object(qr, "load_factor", return_value=1.0):
            self.assertEqual(qr.precheck_timeout(new, seed_step=True), qr.SEED_PRECHECK_TIMEOUT)
        with mock.patch.object(qr, "load_factor", return_value=2.0):
            self.assertEqual(qr.precheck_timeout(new, seed_step=True), 2 * qr.SEED_PRECHECK_TIMEOUT)
        with mock.patch.object(qr, "load_factor", return_value=100.0):
            self.assertEqual(qr.precheck_timeout(new, seed_step=True), qr.MAX_PRECHECK_TIMEOUT)

    def test_a_timeout_names_its_step_and_is_not_a_lane_failure(self):
        why = qr.precheck_timeout_why("./x preflight", 900)
        self.assertTrue(why.startswith(qr.PRECHECK_TIMED_OUT))
        self.assertIn("./x preflight", why)
        self.assertIn("add again", why)
        with mock.patch.object(qr, "merged_tree", return_value=""), \
                mock.patch.object(qr, "seed_step_changed", return_value=True), \
                mock.patch.object(qr, "run_precheck_step", return_value=(False, qr.timed_out(900))), \
                mock.patch.object(qr, "precheck_timeout", return_value=900):
            self.assertTrue(qr.merged_precheck("top", "tip", "tree").startswith(qr.PRECHECK_TIMED_OUT))


if __name__ == "__main__":
    unittest.main()
