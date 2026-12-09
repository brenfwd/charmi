"""tools/coord/precheck_run.py: memory admission and the stall timeout of `queue add` prechecks (fake clock, fake memory)."""
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "tools", "coord"))
import precheck_run as pr  # noqa: E402

GIB_KB = 1024 * 1024


class FakeClock:
    """`sleep` advances `now`; `step` is how far one poll moves it."""

    def __init__(self):
        self.now, self.sleeps = 0.0, []

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds


class AdmissionTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.peak = os.path.join(self._tmp.name, "preflight-peak-kb")

    def test_unmeasured_needs_the_default_peak_plus_margin(self):
        self.assertEqual(pr.needed_gib(self.peak), pr.DEFAULT_PEAK_GIB + pr.MARGIN_GIB)

    def test_waits_without_a_deadline_until_memory_covers_the_peak(self):
        pr.write_peak_kb(self.peak, 3 * GIB_KB)
        avail, notes, clock = iter([1.0] * 500 + [4.0]), [], FakeClock()
        pr.wait_for_memory(self.peak, lambda: next(avail), clock.sleep, notes.append)
        self.assertEqual(len(clock.sleeps), 500)
        self.assertEqual(len(notes), 1)  # said once

    def test_starts_at_once_when_memory_is_enough(self):
        clock = FakeClock()
        pr.wait_for_memory(self.peak, lambda: 100.0, clock.sleep)
        self.assertEqual(clock.sleeps, [])

    def test_only_the_largest_peak_is_kept(self):
        pr.write_peak_kb(self.peak, 3 * GIB_KB)
        pr.write_peak_kb(self.peak, GIB_KB)
        self.assertEqual(pr.read_peak_gib(self.peak), 3.0)
        pr.write_peak_kb(self.peak, 5 * GIB_KB)
        self.assertEqual(pr.read_peak_gib(self.peak), 5.0)

    def test_the_stall_window_starts_after_admission(self):
        clock = FakeClock()
        avail = iter([0.0] * 1000 + [100.0])
        ran = pr.run_admitted(["true"], self._tmp.name, 60, self.peak, lambda: next(avail), sleep=clock.sleep,
                              clock=lambda: clock.now)
        self.assertTrue(ran.ok)
        self.assertFalse(ran.stalled)


class StallTest(unittest.TestCase):
    def test_output_or_cpu_growth_is_progress(self):
        watch = pr.StallWatch(100, 0.0)
        self.assertFalse(watch.stalled(0.0, 0, 0.0))
        self.assertFalse(watch.stalled(90.0, 10, 0.0))  # output grew
        self.assertFalse(watch.stalled(180.0, 10, 1.0))  # cpu grew
        self.assertFalse(watch.stalled(279.0, 10, 1.0))
        self.assertTrue(watch.stalled(280.0, 10, 1.0))

    def test_a_slow_command_that_keeps_progressing_is_never_killed(self):
        watch = pr.StallWatch(100, 0.0)
        for t in range(0, 100_000, 50):  # far past any wall limit
            self.assertFalse(watch.stalled(float(t), 0, t / 10))

    def test_a_silent_idle_command_is_killed(self):
        clock = FakeClock()
        ran = pr.run_stalled(["sleep", "300"], ".", 100, clock=lambda: clock.now, sleep=clock.sleep, cpu=lambda _: 0.0)
        self.assertTrue(ran.stalled)
        self.assertFalse(ran.ok)

    def test_a_command_is_run_and_its_output_and_status_returned(self):
        clock = FakeClock()
        ran = pr.run_stalled(["sh", "-c", "echo hi; exit 3"], ".", 100, clock=lambda: clock.now, sleep=lambda _: None)
        self.assertEqual((ran.ok, ran.output.strip(), ran.stalled), (False, "hi", False))
        ran = pr.run_stalled(["echo", "fine"], ".", 100, clock=lambda: clock.now, sleep=lambda _: None)
        self.assertTrue(ran.ok)

    def test_the_cpu_probe_counts_this_process_session(self):
        self.assertGreaterEqual(pr.session_cpu_seconds(os.getsid(0)), 0.0)


if __name__ == "__main__":
    unittest.main()
