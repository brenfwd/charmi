"""The landing queue end to end on real git repositories (test_queue_runner's QueueRepo and stand-in stages): the
runner acting on queue_policy.  Each test is a way the queue stopped on 2026-11-28; none of them may wait."""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
# by its package name: a second copy of the module would load a second queue_runner, and patches would miss one
import tests.unit.test_queue_runner as base  # noqa: E402
from tests.unit.test_queue_runner import fast_lane, git, lane_class, qr  # noqa: E402


class NeverWaits(base.QueueRepo):
    def setUp(self):
        super().setUp()
        self.set_evict(True)

    def drain(self):
        """Run the queue until it has nothing to do; no stage may have waited for a fixer."""
        self.assertEqual(self.run_queue(), 0)
        self.assertNotIn("wait", self.steps.calls + self.fast_steps.calls)

    def red_master(self, name="spotr-T"):
        self.commit("master", name, "x", branch_from=None)
        git(self.main, "push", "-q", "origin", "master")


class RedTrunkTest(NeverWaits, unittest.TestCase):
    def test_lanes_land_on_a_red_trunk_and_nobody_is_blamed_for_its_test(self):
        self.red_master()
        self.commit("a", "a.txt", "a\n")
        self.commit("b", "b.txt", "b\n")
        self.add("a")
        self.add("b")
        self.drain()
        self.assertEqual((self.lanes("landed"), self.lanes(qr.NEEDS_AUTHOR)), (["a", "b"], []))
        self.assertRegex(self.events(), r" WAIVED spot checks: run/T.charmi red on origin/master \w+ without the candidate")
        self.assertNotIn(" EVICTED ", self.events())
        self.assertEqual(self.events().count(" PROBE spot re-run on master + nothing"), 1)  # asked once, no bisect
        with base.contextlib.redirect_stdout(base.io.StringIO()) as out:
            qr.main(["list"])
        self.assertIn("trunk red since", out.getvalue())

    def test_the_fix_of_a_red_trunk_is_a_lane_and_lands_like_one(self):
        self.red_master()
        git(self.main, "checkout", "-q", "-B", "fix", "master")
        git(self.main, "rm", "-q", "spotr-T")
        git(self.main, "commit", "-q", "-m", "fix: T")
        git(self.main, "push", "-q", "-f", "origin", "fix")
        git(self.main, "checkout", "-q", "master")
        self.commit("a", "a.txt", "a\n")
        self.add("a")
        self.add("fix", "", "--priority")
        self.drain()
        self.assertEqual(self.lanes("landed"), ["a", "fix"])
        self.assertNotIn("spotr-T", self.master_files())
        self.assertLess(self.events().index(" LANDED fix"), self.events().index(" LANDED a"))  # the priority lane first

    def test_a_lane_that_adds_a_failure_to_a_red_trunk_is_evicted_and_the_rest_land(self):
        self.red_master()
        self.commit("a", "a.txt", "a\n")
        self.commit("c", "spotr-C", "x")
        self.add("a")
        self.add("c")
        self.drain()
        self.assertEqual((self.lanes("landed"), self.lanes(qr.NEEDS_AUTHOR)), (["a"], ["c"]))
        self.assertRegex(self.events(), r" EVICTED c spot checks ")

    def test_trunk_green_clears_the_trunk_red_record(self):
        os.makedirs(qr.queue_dir(), exist_ok=True)
        qr.write_entry(os.path.join(qr.queue_dir(), qr.TRUNK_RED_FILE), {"trunk": "abc", "since": "t", "stages": {"spot checks": ["x"]}})
        self.assertEqual(qr.cmd_trunk_green(None), 0)
        self.assertEqual(qr.trunk_red(), {})
        self.assertIn(" TRUNK GREEN by hand", self.events())

    def test_a_green_base_probe_drops_only_the_items_it_ran_from_the_trunk_red_record(self):
        # specs/tla/queue/RedStage.tla RecordKept: a lane red on its own target B, green on the base, said nothing of
        # the trunk's red A; the whole stage's record was dropped
        os.makedirs(qr.queue_dir(), exist_ok=True)
        qr.write_entry(os.path.join(qr.queue_dir(), qr.TRUNK_RED_FILE), {"trunk": "abc", "since": "t", "stages": {"spot checks": ["A", "C"]}})
        qr.drop_green_items("spot checks", frozenset({"B"}))
        self.assertEqual(qr.trunk_red()["stages"], {"spot checks": ["A", "C"]})
        qr.drop_green_items("spot checks", frozenset({"A", "B"}))
        self.assertEqual(qr.trunk_red()["stages"], {"spot checks": ["C"]})
        self.assertIn(" TRUNK GREEN spot checks: A pass on ", self.events())
        qr.drop_green_items("spot checks", frozenset({"C"}))
        self.assertEqual(qr.trunk_red(), {})

    def test_a_fast_lane_lands_on_a_trunk_whose_preflight_is_red(self):
        self.patch(qr.lane_class, "classify", lambda *args: (lane_class.FAST, []))
        self.red_master("lint-bad")
        self.commit("docs", "docs.txt", "d\n")
        self.add("docs")
        self.drain()
        self.assertEqual((self.lanes("landed"), self.lanes(qr.NEEDS_AUTHOR)), (["docs"], []))
        self.assertIn(" WAIVED preflight: ", self.events())
        self.assertIn("preflight", qr.trunk_red()["stages"])
        qr.clear_trunk_red("preflight")  # a batch passed it unwaived, or master-ci turned GREEN
        self.assertEqual(qr.trunk_red(), {})


class InfrastructureTest(NeverWaits, unittest.TestCase):
    def test_a_preflight_timeout_under_load_leaves_the_fast_lane_pending(self):
        self.patch(qr.lane_class, "classify", lambda *args: (lane_class.FAST, []))
        self.fast_steps.preflight = lambda only=None, train_charmc=False: (False, "x preflight: no result in 900 s")
        self.commit("docs", "docs.txt", "d\n")
        self.add("docs")
        self.assertEqual(self.run_queue(once=True), 0)
        self.assertEqual((self.lanes("pending"), self.lanes(qr.NEEDS_AUTHOR)), (["docs"], []))
        self.assertRegex(self.events(), r" INFRA docs preflight: .*not the lane's failure")
        self.assertTrue(qr.backed_off(qr.pending()[0]))

    def test_a_batch_whose_stage_times_out_on_the_trunk_too_goes_back_to_pending(self):
        self.steps.gate = lambda call="gate": (False, "gate.sh bootstrap: no result in 7200 s")
        self.commit("a", "a.txt", "a\n")
        self.add("a")
        self.assertEqual(self.run_queue(once=True), 0)
        self.assertEqual((self.lanes("pending"), self.lanes(qr.NEEDS_AUTHOR), self.lanes("train")), (["a"], [], []))
        self.assertIn(" INFRA bootstrap fails on origin/master alone for infrastructure too", self.events())


class BatchTest(NeverWaits, unittest.TestCase):
    def test_a_red_no_probe_reproduces_splits_the_batch_and_each_lane_lands_alone(self):
        reds = iter([True])
        real = self.steps.gate
        self.steps.gate = lambda call="gate": (False, "stage2 != stage3") if next(reds, False) else real(call)
        self.commit("a", "a.txt", "a\n")
        self.commit("b", "b.txt", "b\n")
        self.add("a")
        self.add("b")
        self.drain()
        self.assertIn(" SPLIT a b: bootstrap red", self.events())
        self.assertEqual(self.lanes("landed"), ["a", "b"])
        self.assertEqual(self.events().count(" TRAIN 1 lane(s)"), 2)

    def test_one_lane_red_alone_is_held_after_one_look_at_the_trunk(self):
        self.commit("a", "gate-bad", "x")
        self.add("a")
        self.drain()
        self.assertEqual(self.lanes(qr.NEEDS_AUTHOR), ["a"])
        self.assertRegex(self.events(), r" EVICTED a bootstrap \(alone on origin/master; fails bootstrap\)")
        self.assertEqual(self.steps.probe_count, 1)

    def test_a_priority_lane_joins_the_batch_before_its_spot_checks(self):
        self.commit("a", "a.txt", "a\n")
        self.commit("p", "p.txt", "p\n")
        self.add("a")
        real = self.steps.regen

        def regen():
            if not self.lanes("landed") and "p" not in self.lanes("train"):
                self.add("p", "", "--priority")
            return real()

        self.steps.regen = regen
        self.drain()
        self.assertIn(" PRIORITY p join the train", self.events())
        self.assertEqual(self.events().count(" LANDED a p at "), 1)

    def test_a_priority_lane_added_during_the_spot_checks_rides_the_next_batch(self):
        # Joining after green spot checks threw them away (2026-12-06): the lane waits instead.
        self.commit("a", "a.txt", "a\n")
        self.commit("p", "p.txt", "p\n")
        self.add("a")
        real = self.steps.spot

        def spot(tests):
            if not self.lanes("landed") and not self.lanes("pending") and "p" not in self.lanes("train"):
                self.add("p", "", "--priority")
            return real(tests)

        self.steps.spot = spot
        self.drain()
        self.assertNotIn(" PRIORITY p join the train", self.events())
        self.assertIn(" LANDED a at ", self.events())
        self.assertIn(" LANDED p at ", self.events())

    def test_a_held_lane_is_released_by_the_release_pass_without_a_fast_pass(self):
        self.commit("a", "a.txt", "a\n")
        self.add("a")
        qr.hold_for_author(qr.pending()[0], "EVICTED", "x", self.steps.worktree)
        self.assertEqual(fast_lane.release_pass(self.main), 0)
        self.commit("a", "a2.txt", "y\n", branch_from="a")
        self.patch(qr.lane_class, "classify", lambda *args: (lane_class.GATED, []))
        self.assertEqual(fast_lane.release_pass(self.main), 1)
        self.assertEqual(self.states_of("a"), ["pending"])

    def test_a_held_lane_whose_branch_moves_during_a_land_is_released_before_the_next_land(self):
        self.patch(qr.lane_class, "classify", lambda *args: (lane_class.FAST, []))
        for lane in "abh":
            self.commit(lane, f"{lane}.txt", "x\n")
        for lane in "abh":
            self.add(lane)
        held = [e for e in qr.pending() if e.lane == "h"][0]
        qr.hold_for_author(held, "CONFLICT", "x")
        held_when_landing = []

        def land(worktree, steps, entry, main):
            held_when_landing.append(self.lanes(qr.NEEDS_AUTHOR))
            if len(held_when_landing) == 1:
                self.commit("h", "h2.txt", "y\n", branch_from="h")  # the author pushes while the first lane lands
            return False

        self.patch(fast_lane, "land", land)
        fast_lane.run_pass(self.fast_steps.worktree, self.fast_steps, self.main)
        self.assertEqual(held_when_landing, [["h"], []])

    def test_a_fast_red_hold_is_released_when_the_branch_moved_during_the_check(self):
        self.commit("a", "a.txt", "a\n")
        self.add("a")
        entry = qr.pending()[0]
        checked = qr.rev(self.fast_steps.worktree, entry.ref)
        self.commit("a", "a2.txt", "y\n", branch_from="a")  # the author pushes while the check runs
        fast_lane.hold(self.fast_steps.worktree, entry, ("FAST-RED", "preflight"), checked)
        self.assertEqual(self.states_of("a"), [qr.NEEDS_AUTHOR])
        self.patch(qr.lane_class, "classify", lambda *args: (lane_class.FAST, []))
        qr.release_moved(self.fast_steps.worktree)
        self.assertEqual(self.states_of("a"), ["pending"])

    def test_a_batch_eviction_holds_the_lane_at_the_tip_the_batch_merged(self):
        self.patch(qr.lane_class, "classify", lambda *args: (lane_class.GATED, []))
        self.commit("a", "a.txt", "a\n")
        self.add("a")
        train = qr.pending()
        qr.start_train(self.steps.worktree, train, self.steps)
        self.commit("a", "a2.txt", "y\n", branch_from="a")  # the author pushes while the batch runs
        qr.hold_for_author(train[0], "EVICTED", "x", self.steps.worktree)
        qr.release_moved(self.steps.worktree)
        self.assertEqual(self.states_of("a"), ["pending"])

    def test_a_conflict_hold_is_at_the_tip_that_was_tested(self):
        self.patch(qr.lane_class, "classify", lambda *args: (lane_class.GATED, []))
        self.commit("a", "a.txt", "a\n")
        self.add("a")
        moved = []

        def conflicting_files(*args):
            moved.append(self.commit("a", "a2.txt", "y\n", branch_from="a"))  # pushed during the test merge
            return ["f.txt"]

        self.patch(qr.merge_queue, "conflicting_files", conflicting_files)
        self.patch(qr.merge_queue, "auto_resolved_files", lambda *args: [])
        self.assertFalse(qr.premerge_check(self.steps.worktree, qr.pending()[0]))
        qr.release_moved(self.steps.worktree)
        self.assertEqual(self.states_of("a"), ["pending"])

    def test_an_illegal_move_is_logged_not_fatal(self):
        self.commit("a", "a.txt", "a\n")
        self.add("a")
        entry = qr.pending()[0]
        entry.move(qr.NEEDS_AUTHOR, reason="EVICTED", held_at="x")
        entry.move("landed")
        self.assertIn("NOTE a: needs-author -> landed is not a move of the lane state machine", self.events())

    # specs/tla/queue/EntryFiles.tla: each actor holds an Entry read earlier, whose file another may have moved.
    def states_of(self, lane):
        return [kind for kind in ("pending", "train", qr.NEEDS_AUTHOR, "landed", "removed") if lane in self.lanes(kind)]

    def test_a_stale_entry_moves_nothing_and_the_landing_keeps_its_merge(self):
        self.commit("a", "a.txt", "a\n")
        self.add("a")
        fast_view, gated_view = qr.pending()[0], qr.pending()[0]
        self.assertTrue(fast_view.move("landed", commit="c", merge="m"))
        self.assertFalse(gated_view.move("landed", commit="already on master"))  # next_train's stale listing
        self.assertEqual(self.states_of("a"), ["landed"])
        with open(fast_view.path, encoding="utf-8") as f:
            self.assertEqual(base.json.load(f)["merge"], "m")  # master-ci's revert finds the lane by it

    def test_a_precheck_hold_of_a_lane_the_batch_took_leaves_it_in_the_batch_only(self):
        self.commit("a", "a.txt", "a\n")
        self.add("a")
        precheck_view = qr.pending()[0]
        qr.start_train(self.steps.worktree, qr.pending(), self.steps)
        qr.hold_for_author(precheck_view, "FAST-RED", "x")
        self.assertEqual(self.states_of("a"), ["train"])

    def test_a_lane_the_precheck_held_first_is_not_taken_into_the_batch(self):
        self.commit("a", "a.txt", "a\n")
        self.add("a")
        train = qr.pending()
        qr.hold_for_author(qr.pending()[0], "FAST-RED", "x")
        qr.start_train(self.steps.worktree, train, self.steps)
        self.assertEqual((train, self.states_of("a")), ([], [qr.NEEDS_AUTHOR]))

    def test_next_train_leaves_a_fast_lane_to_the_fast_path(self):
        self.patch(qr.lane_class, "classify", lambda *args: (lane_class.FAST, []))
        self.commit("a", "a.txt", "a\n")
        self.add("a")
        git(self.main, "fetch", "-q", "origin")
        git(self.main, "push", "-q", "origin", "origin/a:refs/heads/master")  # the fast thread pushed it, not yet recorded
        qr.fetch_or_log(self.steps.worktree)
        self.assertEqual(qr.next_train(self.steps.worktree, self.steps), [])
        self.assertEqual(self.states_of("a"), ["pending"])  # fast_lane.land records it, with its merge


class PrecheckTest(NeverWaits, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.patch(qr, "PRECHECK", True)

    def test_a_gated_lane_red_alone_is_held_by_its_own_check_before_any_batch(self):
        self.commit("bad", "lint-bad", "x")
        self.commit("good", "good.txt", "g\n")
        self.add("bad")
        self.add("good")
        worktree = self.fast_steps.worktree
        self.assertEqual(fast_lane.run_pass(worktree, self.fast_steps, self.main), 0)  # a pass lands; it never checks
        self.assertEqual(fast_lane.precheck_one(worktree, self.fast_steps), 1)
        self.assertEqual(fast_lane.precheck_one(worktree, self.fast_steps), 1)
        self.assertEqual((self.lanes("pending"), self.lanes(qr.NEEDS_AUTHOR)), (["good"], ["bad"]))
        self.assertRegex(self.events(), r" CHECKED good tip=\w+ \(gated, \d+ s\)")
        self.assertNotIn(" TRAIN ", self.events())
        self.drain()
        self.assertEqual(self.lanes("landed"), ["good"])
        self.assertNotIn(" BISECT ", self.events())

    def test_a_waiting_fast_lane_does_not_drop_a_precheck(self):
        self.patch(qr.lane_class, "classify", lambda lane_dir, old, new, *args: (
            lane_class.FAST if "fast" in lane_dir or "fast" in new else lane_class.GATED, []))
        self.commit("g", "g.txt", "g\n")
        self.commit("f", "f.txt", "f\n")
        self.add("g")
        self.patch(qr, "classified", lambda *args: (lane_class.FAST, []))
        self.add("f")  # a fast lane is pending while g is checked
        worktree = self.fast_steps.worktree
        self.fast_steps.preempt = qr.HEAVY.is_set  # the runner's wiring: only a batch's heavy stage preempts
        self.assertTrue(fast_lane.landable(worktree))
        self.assertEqual(fast_lane.precheck_one(worktree, self.fast_steps), 1)
        self.assertRegex(self.events(), r" CHECKED g tip=\w+")
        self.assertNotIn(" dropped", self.events())

    def test_a_precheck_runs_the_smoke_its_diff_touches_alone(self):
        self.commit("s", "std/x.charmi", "x\n")
        self.commit("t", "tools/t.py", "x\n")
        self.add("s")
        self.add("t")
        worktree = self.fast_steps.worktree
        self.assertEqual(fast_lane.precheck_one(worktree, self.fast_steps), 1)
        self.assertEqual(fast_lane.precheck_one(worktree, self.fast_steps), 1)
        smokes = [c for c in self.fast_steps.calls if c.startswith("smoke")]
        self.assertEqual(len(smokes), 1)

    def test_a_gated_batch_mid_gate_lets_a_fast_lane_land_then_spots_again_on_the_moved_master(self):
        self.commit("g", "g.txt", "g\n")
        self.add("g")
        landed_fast = []
        real = self.steps.spot

        def spot(tests):
            if not landed_fast:  # the batch's first spot run: a fast lane lands on master meanwhile
                self.patch(qr, "classified", lambda *args: (lane_class.FAST, []))
                self.patch(qr.lane_class, "classify", lambda *args: (lane_class.GATED, ["(charmc moved)"]))
                self.commit("f", "f.txt", "f\n")
                self.add("f")
                landed_fast.append(fast_lane.run_pass(self.fast_steps.worktree, self.fast_steps, self.main))
            return real(tests)

        self.steps.spot = spot
        self.drain()
        self.assertEqual(landed_fast, [1])
        self.assertEqual(self.lanes("landed"), ["f", "g"])
        self.assertIn(" MASTER moved: merging origin/master into integ", self.events())
        self.assertEqual(self.steps.calls.count("spot"), 2)  # once on the batch, once on the moved master

    def test_an_unprechecked_lane_is_never_batched(self):
        self.commit("a", "a.txt", "a\n")
        self.add("a")
        self.patch(fast_lane, "precheck_one", lambda worktree, steps: 0)  # no precheck has run for it
        self.drain()
        self.assertEqual(self.lanes("landed"), [])
        self.assertEqual(self.lanes("pending"), ["a"])
        self.assertNotIn(" TRAIN ", self.events())

    def test_a_failed_precheck_holds_the_lane_for_its_author_and_never_batches_it(self):
        self.commit("bad", "lint-bad", "x")
        self.add("bad")
        self.assertEqual(fast_lane.precheck_one(self.fast_steps.worktree, self.fast_steps), 1)
        self.assertEqual(self.lanes(qr.NEEDS_AUTHOR), ["bad"])
        self.drain()
        self.assertEqual(self.lanes("landed"), [])
        self.assertNotIn(" TRAIN ", self.events())


if __name__ == "__main__":
    unittest.main()
