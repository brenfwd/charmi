"""tools/coord/queue_status_server.py: log, plan and page parsing/rendering from fixture text."""

import datetime
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "tools", "coord"))
import queue_status_server as qss  # noqa: E402

LOG = ["2026-11-28T12:35:47Z ADDED json-fixes-2 tip=abbdaf1e path=gated",
       "garbage line",
       "2026-11-28T12:40:00Z RED spot checks at cb5732a68",
       "2026-11-28T12:41:00Z LANDED sort-with"]
PLAN = """# Plan
# PRIORITY QUEUE (user)
P0
 1. [infra] runner fix
P1
 2. [tuff] G33
# Next section
P0
 not included
"""


class StatusServerTest(unittest.TestCase):
    def test_events_newest_first_skip_garbage(self):
        events = qss.recent_events(LOG, 2)
        self.assertEqual([e["kind"] for e in events], ["LANDED", "RED"])
        self.assertEqual(len(qss.recent_events(LOG)), 3)

    def test_elapsed(self):
        at = datetime.datetime(2026, 11, 28, 12, 41, 5, tzinfo=datetime.timezone.utc)
        self.assertEqual(qss.elapsed("2026-11-28T12:40:00Z", at), "1 min 5 s")
        self.assertEqual(qss.elapsed("2026-11-28T10:30:00Z", at), "2 h 11 min")
        self.assertEqual(qss.elapsed("bad", at), "?")

    def test_plan_levels(self):
        plan = qss.parse_priority_queue(PLAN)
        self.assertEqual([l["level"] for l in plan], ["P0", "P1"])
        self.assertEqual(plan[0]["items"], ["1. [infra] runner fix"])
        self.assertEqual(qss.parse_priority_queue("# nothing"), [])

    def test_pacific_time_with_utc_title(self):
        out = qss.pacific("2026-11-28T12:35:47Z")
        self.assertIn("04:35:47 PST", out)
        self.assertIn('title="2026-11-28T12:35:47Z UTC"', out)

    def test_page_renders_and_escapes(self):
        snap = {"now": "2026-11-28T12:41:05Z",
                "runner": {"service": "active", "lock_held": True, "train": ["a"], "stage": qss.parse_event(LOG[2]),
                           "stage_elapsed": "1 min"},
                "pending": [{"lane": "<x>", "path": "fast", "priority": True, "tip": "abc", "tests": "t"}],
                "needs_author": [{"lane": "n", "reason": "conflict", "tip": "def"}],
                "events": qss.recent_events(LOG), "master_ci": "d3c8 RED ci.sh", "plan": qss.parse_priority_queue(PLAN)}
        page = qss.render_page(snap)
        self.assertIn('http-equiv="refresh" content="15"', page)
        self.assertIn("&lt;x&gt;", page)
        self.assertIn('class="red"', page)
        self.assertIn('class="green"', page)
        self.assertIn("<h3>P1</h3>", page)


if __name__ == "__main__":
    unittest.main()
