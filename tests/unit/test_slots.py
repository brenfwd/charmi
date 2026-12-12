"""tests/slots.py: the machine-wide job budget (fake slot dir, real flock, concurrency)."""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest import mock

from tests import slots

PROBE_PREFIX = "import sys; from tests import slots; slots.SLOT_DIR = sys.argv[1]; "
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


class SlotsTests(unittest.TestCase):
    def setUp(self) -> None:
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        for patcher in (mock.patch.object(slots, "SLOT_DIR", self.dir.name),
                        mock.patch.dict(os.environ, {slots.ENV: "4"})):
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_budget(self) -> None:
        self.assertEqual(slots.total(), 4)
        with mock.patch.dict(os.environ, {slots.ENV: "8"}):
            self.assertEqual(slots.total(), 8)

    def test_budget_off_takes_nothing(self) -> None:
        with mock.patch.dict(os.environ, {slots.ENV: "0"}):
            slots.acquire()
        self.assertEqual(os.listdir(self.dir.name), [])

    def test_children_run_under_the_parents_slot(self) -> None:
        self.assertEqual(slots.child_env({"A": "b"}), {"A": "b", slots.ENV: "0"})

    def test_total_jobs_never_exceed_the_budget(self) -> None:
        running, peak, lock = 0, 0, threading.Lock()

        def job() -> None:
            nonlocal running, peak
            with slots.hold():
                with lock:
                    running += 1
                    peak = max(peak, running)
                threading.Event().wait(0.02)
                with lock:
                    running -= 1

        threads = [threading.Thread(target=job) for _ in range(12)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(30)
        self.assertEqual(running, 0)
        self.assertLessEqual(peak, 4)
        self.assertGreaterEqual(peak, 2)  # the slots really run jobs side by side

    def test_other_process_sees_taken_slots(self) -> None:
        for _ in range(4):
            slots.acquire()
        probe = PROBE_PREFIX + "print(slots._try_take([0, 1, 2, 3]))"
        out = subprocess.run([sys.executable, "-c", probe, self.dir.name], cwd=ROOT, capture_output=True, text=True, check=True)
        self.assertEqual(out.stdout.strip(), "None")
        slots.release()
        out = subprocess.run([sys.executable, "-c", probe, self.dir.name], cwd=ROOT, capture_output=True, text=True, check=True)
        self.assertNotEqual(out.stdout.strip(), "None")
        for _ in range(3):
            slots.release()


if __name__ == "__main__":
    unittest.main()
