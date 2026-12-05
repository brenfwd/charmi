"""./x wait (tools/xcli/wait.py): wake on a matching line, a non-empty file, a process exit or a master-ci verdict;
read only what was appended; a timeout is exit 124 and never a result.  (The clock and the watcher are passed in;
the one test with the real inotify watcher synchronizes on an event and counts wake-ups.)"""

import contextlib
import io
import os
import re
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "tools"))
from xcli import wait


class FakeWatcher:
    """Each wait runs the next scripted step (the "something changed") and advances the fake clock."""

    polling = False

    def __init__(self, steps, clock):
        self.steps = list(steps)
        self.clock = clock
        self.waits = 0

    def wait(self, seconds):
        self.waits += 1
        self.clock.now += min(seconds, 10)
        if self.steps:
            self.steps.pop(0)()


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


class WaitTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name
        self.log = os.path.join(self.dir, "gate.out")
        self.clock = Clock()

    def append(self, text, path=None):
        with open(path or self.log, "a", encoding="utf-8") as f:
            f.write(text)

    def test_a_line_that_arrives_later_is_found_with_its_number(self):
        self.append("BASE abc\nbuilding\n")
        cond = wait.FileCondition(self.log, re.compile(r"^VERIFY "))
        watcher = FakeWatcher([lambda: self.append("still building\n"),
                               lambda: self.append("VERIFY full=0 bootstrap=0 612 s\nPUSHED abc\n")], self.clock)
        met = wait.wait_for([cond], watcher, 3600, clock=self.clock)
        self.assertEqual(met, [cond])
        self.assertEqual(cond.found, f"{self.log}:4: VERIFY full=0 bootstrap=0 612 s")
        self.assertEqual(watcher.waits, 2)

    def since(self, stamp):
        return wait.FileCondition(self.log, re.compile("LANDED|CONFLICT"), since=stamp)

    def test_since_matches_an_already_present_later_line(self):
        self.append("2026-11-16T06:18:05Z LANDED a\n2026-11-16T06:18:11Z CONFLICT b x.py\n")
        cond = self.since("2026-11-16T06:18:05Z")
        self.assertTrue(cond.met())
        self.assertEqual(cond.found, f"{self.log}:2: 2026-11-16T06:18:11Z CONFLICT b x.py")

    def test_since_ignores_equal_earlier_and_unstamped_lines(self):
        self.append("2026-11-16T06:18:05Z LANDED a\n2026-11-16T06:00:00Z LANDED old\nLANDED no stamp\n")
        self.assertFalse(self.since("2026-11-16T06:18:05Z").met())

    def test_since_matches_a_line_appended_later(self):
        self.append("2026-11-16T06:18:05Z LANDED a\n")
        cond = self.since("2026-11-16T06:18:05Z")
        watcher = FakeWatcher([lambda: self.append("2026-11-16T06:18:11Z RED lint\n"),
                               lambda: self.append("2026-11-16T06:19:00Z CONFLICT b\n")], self.clock)
        self.assertEqual(wait.wait_for([cond], watcher, 3600, clock=self.clock), [cond])
        self.assertIn("2026-11-16T06:19:00Z CONFLICT b", cond.found)

    def test_only_appended_text_is_read_and_a_split_line_is_joined(self):
        cond = wait.FileCondition(self.log, re.compile("exit=0"))
        self.append("a\nb\nex")
        self.assertFalse(cond.met())
        self.assertEqual((cond.offset, cond.line_no, cond.partial), (6, 2, "ex"))
        self.append("it=0 lines=3\n")
        self.assertTrue(cond.met())
        self.assertIn(":3: exit=0 lines=3", cond.found)

    def test_a_replaced_or_truncated_file_is_read_again_from_the_start(self):
        cond = wait.FileCondition(self.log, re.compile("^deadbeef"))
        self.append("0123456 GREEN corpus unit\n")
        self.assertFalse(cond.met())
        other = os.path.join(self.dir, "new")
        self.append("deadbeef RED game_server_load\n", other)
        os.replace(other, self.log)  # the way master-ci writes its verdict
        self.assertTrue(cond.met())
        self.assertIn(":1: deadbeef RED", cond.found)

    def test_without_a_pattern_the_file_must_exist_and_not_be_empty(self):
        cond = wait.FileCondition(self.log, None)
        watcher = FakeWatcher([lambda: self.append(""), lambda: self.append("x")], self.clock)
        self.assertEqual(wait.wait_for([cond], watcher, 3600, clock=self.clock), [cond])
        self.assertEqual(watcher.waits, 2)

    def test_a_timeout_returns_nothing(self):
        cond = wait.FileCondition(self.log, re.compile("never"))
        watcher = FakeWatcher([], self.clock)
        self.assertEqual(wait.wait_for([cond], watcher, 25, clock=self.clock), [])
        self.assertEqual(watcher.waits, 3)  # 10 + 10 + 5 fake seconds
        self.assertIn("does not exist", cond.describe())

    def test_all_waits_for_every_condition(self):
        other = os.path.join(self.dir, "b.out")
        conds = [wait.FileCondition(self.log, re.compile("done")), wait.FileCondition(other, re.compile("done"))]
        watcher = FakeWatcher([lambda: self.append("done\n"), lambda: self.append("done\n", other)], self.clock)
        self.assertEqual(len(wait.wait_for(conds, watcher, 3600, clock=self.clock, need_all=True)), 2)
        self.assertEqual(watcher.waits, 2)

    def test_a_process_that_has_exited(self):
        proc = subprocess.Popen([sys.executable, "-c", "pass"])
        proc.wait(timeout=30)
        cond = wait.PidCondition(proc.pid)
        self.assertTrue(cond.met())
        self.assertEqual(cond.found, f"pid {proc.pid}: exited")
        self.assertFalse(wait.PidCondition(os.getpid()).met())

    def run_cmd(self, *argv):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = wait.main("wait", list(argv))
        return code, out.getvalue()

    def test_master_ci_verdict_sets_the_exit_status(self):
        verdict = os.path.join(self.dir, "latest")
        with mock.patch.object(wait, "MASTER_CI", verdict):
            self.append("64d46d1ba0c1 GREEN corpus unit\n", verdict)
            self.assertEqual(self.run_cmd("--master-ci", "64d46d1b", "-t", "5")[0], 0)
            os.remove(verdict)
            self.append("64d46d1ba0c1 RED game_server_load culprit 64d46d1ba0c1\n", verdict)
            code, out = self.run_cmd("--master-ci", "64d46d1b", "-t", "5")
            self.assertEqual(code, 1)
            self.assertIn("RED game_server_load", out)
            os.remove(verdict)
            self.append("64d46d1ba0c1 INFRA bootstrap\n", verdict)
            self.assertEqual(self.run_cmd("--master-ci", "64d46d1b", "-t", "5")[0], 2)  # out of time: not RED

    def test_a_timeout_says_it_is_not_a_result(self):
        self.append("f6bcd24b GREEN\n")
        with mock.patch.object(wait.core, "wait_for", lambda *a, **k: []):  # the core's command loop
            code, out = self.run_cmd(self.log, "-k", "^64d46d1b")
        self.assertEqual(code, 124)
        self.assertIn("nothing matched", out)
        self.assertIn("NOT a result", out)
        self.assertNotIn("f6bcd24b GREEN", out)

    def test_the_real_watcher_wakes_on_a_write_without_polling(self):
        with wait.Watcher([self.dir], []) as watcher:
            if watcher.polling:
                self.skipTest("no inotify here")
            armed = threading.Event()
            waits = []
            real_wait = watcher.wait

            def counted(seconds):
                waits.append(seconds)
                armed.set()
                real_wait(seconds)

            watcher.wait = counted
            cond = wait.FileCondition(self.log, re.compile("^done"))
            result = []
            thread = threading.Thread(target=lambda: result.extend(wait.wait_for([cond], watcher, 60)))
            thread.start()
            self.assertTrue(armed.wait(30))  # the waiter is inside (or about to enter) its first wait
            self.append("done ok\n")
            thread.join(30)  # stops a hung test; the assertion is on the wake-ups, not on time
            self.assertFalse(thread.is_alive())
            self.assertEqual(result, [cond])
            self.assertLessEqual(len(waits), 3)

    def test_watcher_closes_inotify_fd_on_exit(self):
        r, w = os.pipe()
        os.close(w)
        with mock.patch.object(wait.Watcher, "open_inotify", return_value=r):
            with wait.Watcher([self.dir], []) as watcher:
                self.assertEqual(watcher.inotify, r)
                os.fstat(r)  # valid while open
        self.assertEqual(watcher.inotify, -1)
        with self.assertRaises(OSError):
            os.fstat(r)  # closed on context exit (no leak across repeated waits)

    def test_pid_condition_close_releases_pidfd(self):
        cond = wait.PidCondition(os.getpid())
        fd = cond.fd
        if fd < 0:
            self.skipTest("no pidfd_open here")
        os.fstat(fd)
        cond.close()
        self.assertEqual(cond.fd, -1)
        with self.assertRaises(OSError):
            os.fstat(fd)


if __name__ == "__main__":
    unittest.main()
