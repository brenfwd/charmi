"""tools/master_ci.sh's run lock (take_run_lock): a live run keeps it; a lock still held by an orphan of a dead run
(its run.pid gone) is taken over.  The function is taken out of the script and run alone."""

import os
import re
import subprocess
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def take_run_lock_source():
    with open(os.path.join(ROOT, "tools", "master_ci.sh"), encoding="utf-8") as f:
        text = f.read()
    return re.search(r"^take_run_lock\(\) \{.*?^\}", text, re.M | re.S).group(0)


class RunLockTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name
        # the orphan: a process holding run.lock's flock until its stdin closes
        self.holder = subprocess.Popen(["flock", os.path.join(self.dir, "run.lock"), "sh", "-c", "echo held; cat"],
                                       stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        self.addCleanup(self.release)
        self.assertEqual(self.holder.stdout.readline(), b"held\n")
        with open(os.path.join(self.dir, "running"), "w", encoding="utf-8") as f:
            f.write("abc bisect\n")

    def release(self):
        self.holder.stdin.close()
        self.holder.wait(timeout=10)

    def take(self, owner):
        if owner is not None:
            with open(os.path.join(self.dir, "run.pid"), "w", encoding="utf-8") as f:
                f.write(f"{owner}\n")
        script = f'O="{self.dir}"\n{take_run_lock_source()}\ntake_run_lock'
        return subprocess.run(["bash", "-c", script], capture_output=True, text=True, check=False, timeout=30)

    def dead_pid(self):
        proc = subprocess.Popen(["true"])
        proc.wait()
        return proc.pid

    def test_a_live_owner_keeps_the_lock(self):
        result = self.take(os.getpid())
        self.assertEqual(result.returncode, 1)
        self.assertIn("a run is in progress (abc bisect)", result.stdout)

    def test_the_lock_of_a_dead_owner_is_taken_over(self):
        result = self.take(self.dead_pid())
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn("taking over the lock of a dead run", result.stdout)
        with open(os.path.join(self.dir, "run.pid"), encoding="utf-8") as f:
            self.assertNotEqual(f.read().strip(), "")

    def test_a_free_lock_is_taken(self):
        self.release()
        self.holder.stdin = open(os.devnull, "wb")  # release() runs again at cleanup
        self.assertEqual(self.take(None).returncode, 0)


if __name__ == "__main__":
    unittest.main()
