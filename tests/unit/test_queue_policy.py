"""tools/coord/queue_policy.py: the landing queue's decisions, driven against simulated trunks and lanes.  Each
scenario is one of the queue's failures of 2026-11-28; the properties at the end hold for every reachable input."""

import itertools
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "tools", "coord"))
import queue_policy as policy  # noqa: E402
from queue_policy import Action, Red  # noqa: E402


class World:
    """A simulated trunk and candidate: `base` the tests red on the trunk alone, `breaks` lane -> tests it breaks,
    `pairs` tests red only when both lanes are in, `flaky` tests red once, `slow` True when the machine times out."""

    def __init__(self, base=(), breaks=None, pairs=None, flaky=(), slow_candidate=0, slow_base=False):
        self.base, self.breaks, self.pairs = set(base), breaks or {}, pairs or {}
        self.flaky, self.slow_candidate, self.slow_base = set(flaky), slow_candidate, slow_base
        self.steps = []

    def failing(self, lanes):
        red = set(self.base)
        for lane in lanes:
            red |= set(self.breaks.get(lane, ()))
        red |= {test for (a, b), test in self.pairs.items() if a in lanes and b in lanes}
        return red

    def settle(self, lanes):
        """A red stage of the candidate `lanes` (in order), settled: (action, culprit or None)."""
        culprit = []
        items = frozenset(self.failing(lanes) | self.flaky)

        def do(action, red):
            self.steps.append(action)
            if action == Action.RETRY:
                self.slow_candidate -= 1
                return red._replace(tries=red.tries + 1, infra=self.slow_candidate > 0)
            if action == Action.RERUN:
                return red._replace(rerun_red=bool(self.failing(lanes)))
            if action == Action.PROBE_BASE:
                return red._replace(base_red=bool(self.base) and not self.slow_base, base_infra=self.slow_base,
                                    base_items=frozenset(self.base))
            for size in range(1, len(lanes) + 1):  # the bisect: the shortest prefix that fails something new
                if self.failing(lanes[:size]) - self.base:
                    alone = self.failing([lanes[size - 1]]) - self.base
                    culprit.append(lanes[size - 1] if alone or size > 1 else None)
                    break
            found = bool(culprit) and culprit[0] is not None and bool(self.failing([culprit[0]]) - self.base)
            return red._replace(culprit=found)

        first = Red(len(lanes), items, infra=self.slow_candidate > 0)
        action, _ = policy.settle(first, do)
        return action, (culprit[0] if action == Action.EVICT else None)


class ScenarioTest(unittest.TestCase):
    def test_a_target_missing_on_the_base_is_never_waived(self):
        # 2026-12-05: the base run said "no test matched" for the batch's own new tests; every item was waived
        red = Red(2, frozenset({"pkg/web", "const_nested_slice"}), rerun_red=True, base_red=True,
                  base_items=frozenset({"pkg/web", "const_nested_slice"}), base_unmatched=True)
        self.assertNotEqual(policy.decide(red), Action.WAIVE)
        self.assertTrue(policy.names_missing_target("x test: FAILED: no test matched -k const_nested_slice"))
        self.assertTrue(policy.names_missing_target("x test: no unittest test matched: tests.sqlite"))
        self.assertFalse(policy.names_missing_target("test result: FAILED. 40 passed; 1 failed"))

    def test_a_test_red_on_the_base_is_waived_and_no_lane_is_blamed(self):
        # 2026-11-28: test_overview was red on master; the runner bisected for 90 min and blamed masterci-fix-dd36
        world = World(base={"test_overview"})
        self.assertEqual(world.settle(["a", "b", "c", "fix"]), (Action.WAIVE, None))
        self.assertNotIn(Action.BISECT, world.steps)
        self.assertLess(world.steps.index(Action.PROBE_BASE), len(world.steps))

    def test_a_red_trunk_blocks_neither_its_fix_nor_the_lanes_behind_it(self):
        # the fix sat in pending while the train waited on it: now the train does not wait, and the fix is a lane
        world = World(base={"t"})
        for candidate in (["a"], ["a", "b"], ["fix"]):
            self.assertEqual(world.settle(candidate)[0], Action.WAIVE)

    def test_a_lane_that_adds_a_failure_to_a_red_trunk_is_still_evicted(self):
        world = World(base={"t"}, breaks={"c": {"u"}})
        self.assertEqual(world.settle(["a", "c", "b"]), (Action.EVICT, "c"))

    def test_a_timeout_under_load_is_never_the_lanes(self):
        # fast lanes went FAST-RED on preflight's 900 s timeout while the machine was at load 50-90
        world = World(slow_candidate=5, slow_base=True)
        self.assertEqual(world.settle(["docs"]), (Action.REQUEUE, None))
        self.assertEqual(world.steps, [Action.RETRY, Action.PROBE_BASE])

    def test_a_timeout_that_goes_away_is_a_flake(self):
        self.assertEqual(World(slow_candidate=1).settle(["a"]), (Action.FLAKE, None))

    def test_a_lane_that_hangs_where_the_base_does_not_is_held_alone_and_split_from_a_batch(self):
        self.assertEqual(World(slow_candidate=5).settle(["hang"])[0], Action.HOLD)
        self.assertEqual(World(slow_candidate=5).settle(["a", "hang"])[0], Action.SPLIT)

    def test_one_broken_lane_leaves_the_batch_and_the_rest_go_on(self):
        self.assertEqual(World(breaks={"b": {"t"}}).settle(["a", "b", "c", "d"]), (Action.EVICT, "b"))

    def test_a_red_no_lane_shows_alone_or_in_a_prefix_splits_the_batch(self):
        world = World()
        world.failing = lambda lanes: {"stage"} if len(lanes) == 4 else set()  # red only with all four in
        self.assertEqual(world.settle(["a", "b", "c", "d"]), (Action.SPLIT, None))
        self.assertEqual(world.settle(["a"])[0], Action.FLAKE)  # ... and each lane alone is green

    def test_a_flaky_test_costs_one_re_run(self):
        world = World(flaky={"flaky"})
        self.assertEqual(world.settle(["a", "b"]), (Action.FLAKE, None))
        self.assertEqual(world.steps, [Action.RERUN])

    def test_one_lane_with_a_new_failure_is_held_without_a_bisect(self):
        world = World(breaks={"a": {"t"}})
        self.assertEqual(world.settle(["a"])[0], Action.HOLD)
        self.assertNotIn(Action.BISECT, world.steps)


def every_red():
    flags = (None, False, True)
    for lanes, infra, tries, rerun, can, base, base_infra, shared, culprit in itertools.product(
            (1, 2, 4), (False, True), (0, 1), flags, (False, True), flags, (False, True), (False, True), flags):
        items = frozenset(["t", "u"])
        yield Red(lanes, items, infra, tries, rerun, can, base, base_infra, items if shared else frozenset(["t"]), culprit)


class PropertyTest(unittest.TestCase):
    def test_no_action_waits_for_a_person(self):
        names = {value for key, value in vars(Action).items() if key.isupper() and isinstance(value, str)}
        self.assertFalse({n for n in names if "wait" in n or "fix" in n})
        for red in every_red():
            self.assertIn(policy.decide(red), names)

    def test_a_lane_is_blamed_only_for_a_failure_the_base_was_shown_not_to_have(self):
        for red in every_red():
            if policy.decide(red) in Action.BLAMES:
                self.assertIsNotNone(red.base_red, red)
                self.assertFalse(red.base_infra, red)
                self.assertTrue(red.new_items or red.base_unmatched, red)  # a missing target on the base proves nothing

    def test_infrastructure_is_blamed_on_a_lane_only_after_the_base_passed_the_same_stage(self):
        for red in every_red():
            if red.infra and policy.decide(red) in Action.BLAMES:
                self.assertEqual((red.base_red is not None, red.base_infra, red.lanes), (True, False, 1), red)

    def test_every_red_settles_in_a_bounded_number_of_steps(self):
        fills = {Action.RETRY: lambda r: r._replace(tries=r.tries + 1), Action.RERUN: lambda r: r._replace(rerun_red=True),
                 Action.PROBE_BASE: lambda r: r._replace(base_red=False), Action.BISECT: lambda r: r._replace(culprit=False)}
        for red in every_red():
            action, _ = policy.settle(red, lambda step, r: fills[step](r))
            self.assertIn(action, Action.TERMINAL)


class StateMachineTest(unittest.TestCase):
    def test_every_state_a_lane_can_wait_in_has_an_exit_that_needs_no_operator(self):
        waiting = {s for s, moves in policy.TRANSITIONS.items() if moves and s != policy.LANDED}
        self.assertEqual(waiting, set(policy.EXITS))

    def test_the_moves(self):
        self.assertTrue(policy.legal(policy.PENDING, policy.TRAIN))
        self.assertTrue(policy.legal(policy.TRAIN, policy.PENDING))  # split, requeued
        self.assertTrue(policy.legal(policy.LANDED, policy.HELD))  # reverted
        self.assertFalse(policy.legal(policy.HELD, policy.LANDED))  # a held lane lands only through pending
        self.assertFalse(policy.legal(policy.REMOVED, policy.PENDING))


if __name__ == "__main__":
    unittest.main()
