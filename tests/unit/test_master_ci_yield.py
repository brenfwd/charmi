"""tools/master_ci.sh yields to an integration train that has lanes pending or under way (queue_waiting), but not
for ever: once the newest verdict is older than MASTER_CI_MAX_YIELD it runs.  The function is taken out of the script and run alone;
the verdict's age is set with utime, nothing waits."""

import os
import re
import subprocess
import tempfile
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def queue_waiting_source():
    with open(os.path.join(ROOT, "tools", "master_ci.sh"), encoding="utf-8") as f:
        text = f.read()
    return re.search(r"^MASTER_CI_MAX_YIELD=.*?^queue_waiting\(\) \{.*?^\}", text, re.M | re.S).group(0)


class QueueWaitingTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.queue = os.path.join(tmp.name, "queue")
        self.verdicts = os.path.join(tmp.name, "master-ci")
        os.makedirs(os.path.join(self.queue, "pending"))
        os.makedirs(self.verdicts)

    def waiting(self):
        script = f'O="{self.verdicts}"\n{queue_waiting_source()}\nqueue_waiting'
        env = {**os.environ, "CHARMI_QUEUE_DIR": self.queue}
        return subprocess.run(["sh", "-c", script], env=env, check=False, timeout=30).returncode == 0

    def add_lane(self):
        with open(os.path.join(self.queue, "pending", "0001-lane.json"), "w", encoding="utf-8") as f:
            f.write("{}")

    def verdict(self, age_seconds):
        path = os.path.join(self.verdicts, "latest")
        with open(path, "w", encoding="utf-8") as f:
            f.write("abc GREEN\n")
        then = time.time() - age_seconds
        os.utime(path, (then, then))

    def test_an_empty_or_missing_queue_does_not_hold_the_run(self):
        self.verdict(60)
        self.assertFalse(self.waiting())
        os.rmdir(os.path.join(self.queue, "pending"))
        self.assertFalse(self.waiting())

    def test_a_pending_lane_holds_the_run_while_the_verdict_is_recent(self):
        self.add_lane()
        self.assertTrue(self.waiting())  # no verdict yet
        self.verdict(600)
        self.assertTrue(self.waiting())
        self.verdict(3 * 3600)  # the queue's own full gates have checked what landed meanwhile
        self.assertTrue(self.waiting())

    def test_a_train_under_way_holds_the_run(self):
        os.makedirs(os.path.join(self.queue, "train"))
        self.verdict(600)
        self.assertFalse(self.waiting())
        with open(os.path.join(self.queue, "train", "0001-lane.json"), "w", encoding="utf-8") as f:
            f.write("{}")
        self.assertTrue(self.waiting())  # a red train waiting for its fixer runs no gate.sh, but holds the slots

    def test_an_old_verdict_ends_the_yield(self):
        self.add_lane()
        self.verdict(7 * 3600)
        self.assertFalse(self.waiting())

    def test_a_wanted_run_does_not_yield(self):
        self.add_lane()
        self.verdict(600)
        open(os.path.join(self.verdicts, "wanted"), "w", encoding="utf-8").close()
        self.assertFalse(self.waiting())


if __name__ == "__main__":
    unittest.main()
