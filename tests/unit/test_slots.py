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

    def test_budget_and_reserve(self) -> None:
        self.assertEqual(slots.total(), 4)
        self.assertEqual(slots.job_class(), "lane")
        with mock.patch.dict(os.environ, {slots.ENV: "8,gate"}):
            self.assertEqual((slots.total(), slots.job_class()), (8, slots.GATE))
        self.assertEqual(slots.reserved(4), 2)
        self.assertEqual(slots.candidates(4, "lane", gate_running=False), [0, 1, 2, 3])
        self.assertEqual(slots.candidates(4, "lane", gate_running=True), [2, 3])
        self.assertEqual(slots.candidates(4, slots.GATE, gate_running=True), [0, 1, 2, 3])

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

    def test_lane_jobs_leave_the_reserve_to_a_running_gate(self) -> None:
        gate_env = {slots.ENV: "4,gate"}
        probe = PROBE_PREFIX + "slots.acquire(); import time; print('up', flush=True); time.sleep(30)"
        gate = subprocess.Popen([sys.executable, "-c", probe, self.dir.name], cwd=ROOT, env={**os.environ, **gate_env},
                                stdout=subprocess.PIPE, text=True)
        self.addCleanup(gate.kill)
        self.assertEqual(gate.stdout.readline().strip(), "up")
        self.assertTrue(slots._gate_running())
        taken = [slots._try_take(slots.candidates(4, "lane", True)) for _ in range(3)]
        self.assertEqual(sum(fd is not None for fd in taken), 2)  # slots 2 and 3; 0 and 1 are the gate's
        for fd in taken:
            if fd is not None:
                os.close(fd)


if __name__ == "__main__":
    unittest.main()
