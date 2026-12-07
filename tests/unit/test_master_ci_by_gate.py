"""tools/master_ci.sh records a master whose tree a train's full gate passed (queue_runner.record_gated:
$CHARMI_QUEUE_DIR/gated/<tree>) GREEN by that gate, without a run and without the gate slots; any other master, and
once a UTC day the newest one, still gets the full run.  Real git repositories in a temporary HOME; the gate lock is
held by the test, so a run that tried to take the slots would hang (the timeout only stops such a hang)."""

import datetime
import fcntl
import os
import re
import shutil
import subprocess
import tempfile
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
PLAN_PY = os.path.join(ROOT, "tools", "coord", "master_ci_plan.py")
SCRIPT = os.path.join(ROOT, "tools", "master_ci.sh")
GIT_ENV = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com", "GIT_COMMITTER_NAME": "t",
           "GIT_COMMITTER_EMAIL": "t@example.com"}



class ByGateTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = tmp.name
        self.origin = os.path.join(self.home, "origin.git")
        self.repo = os.path.join(self.home, "charmi")
        self.queue = os.path.join(self.home, "queue")
        self.out = os.path.join(self.home, ".cache", "charmi-tmp", "master-ci")
        os.makedirs(self.out)
        self.git(self.home, "init", "-q", "--bare", "-b", "master", self.origin)
        self.git(self.home, "clone", "-q", self.origin, self.repo)
        with open(os.path.join(self.repo, "a.txt"), "w", encoding="utf-8") as f:
            f.write("a\n")
        os.makedirs(os.path.join(self.repo, "tools"))
        shutil.copy(os.path.join(ROOT, "tools", "TRUNK"), os.path.join(self.repo, "tools", "TRUNK"))  # master-ci reads it
        self.git(self.repo, "add", "a.txt", "tools/TRUNK")
        self.git(self.repo, "commit", "-q", "-m", "a")
        self.git(self.repo, "push", "-q", "origin", "master")
        self.sha = self.git(self.repo, "rev-parse", "HEAD")
        self.tree = self.git(self.repo, "rev-parse", "HEAD^{tree}")
        # the gate slot is busy: a by-gate record must not need it
        lock = open(os.path.join(self.home, ".cache", "charmi-tmp", "gate.lock"), "w", encoding="utf-8")
        self.addCleanup(lock.close)
        fcntl.flock(lock, fcntl.LOCK_EX)

    def git(self, cwd, *argv):
        return subprocess.run(["git", *argv], cwd=cwd, capture_output=True, text=True, check=True,
                              env={**os.environ, **GIT_ENV}).stdout.strip()

    def gate_passed(self, tree):
        os.makedirs(os.path.join(self.queue, "gated"), exist_ok=True)
        with open(os.path.join(self.queue, "gated", tree), "w", encoding="utf-8") as f:
            f.write(f"{self.sha} gate 2026-11-21T04:49:40Z (./x why queue)\nVERIFY full=0 bootstrap=0 1300 s\n")

    def full_run_ago(self, sha, seconds):
        path = os.path.join(self.out, "full.stamp")
        with open(path, "w", encoding="utf-8") as f:
            f.write(sha + "\n")
        t = time.time() - seconds
        os.utime(path, (t, t))

    def master_ci(self, *args):
        env = {**os.environ, **GIT_ENV, "HOME": self.home, "CHARMI_QUEUE_DIR": self.queue,
               "CHARMI_MASTER_REPO": self.repo, "CHARMI_MASTER_WORKTREE": os.path.join(self.home, "w"),
               "CHARMI_IRHASH_DIR": os.path.join(self.home, "irhash")}
        return subprocess.run(["sh", SCRIPT, *args], env=env, capture_output=True, text=True, timeout=120, check=False)

    def read(self, name):
        with open(os.path.join(self.out, name), encoding="utf-8") as f:
            return f.read()

    def test_a_gated_master_is_green_by_gate_without_the_slots(self):
        self.gate_passed(self.tree)
        self.full_run_ago(self.sha, 60)  # the full tier is not due
        done = self.master_ci()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(self.read("latest"), f"{self.sha} GREEN\n")  # `./x wait --master-ci` reads this line
        summary = self.read(f"{self.sha}.out")
        self.assertIn(f"green-by-gate {self.sha} gate ", summary)
        self.assertIn("VERIFY full=0 bootstrap=0 1300 s", summary)
        self.assertTrue(summary.endswith(f"{self.sha} GREEN\n"))
        self.assertEqual(self.git(self.origin, "rev-parse", "green"), self.sha)
        # a second look has its verdict already
        self.assertEqual(self.master_ci().returncode, 0)

    def test_a_master_no_gate_passed_is_not_recorded(self):
        self.gate_passed("0" * 40)
        done = self.master_ci("--record-only")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertFalse(os.path.exists(os.path.join(self.out, f"{self.sha}.out")))
        self.assertFalse(os.path.exists(os.path.join(self.out, "latest")))

    def skip_run(self, sha):
        with open(SCRIPT, encoding="utf-8") as f:
            text = f.read()
        functions = re.search(r"^# full_due SHA:.*?^skip_run\(\) .*?$", text, re.M | re.S).group(0)
        script = f'O="{self.out}"\nPLAN="python3 -I {PLAN_PY}"\n{functions}\nskip_run {sha}'
        env = {**os.environ, "CHARMI_QUEUE_DIR": self.queue}
        return subprocess.run(["sh", "-c", script], env=env, check=False, timeout=30).returncode == 0

    def test_the_due_full_run_is_not_skipped_for_a_by_gate_verdict(self):
        self.gate_passed(self.tree)
        self.full_run_ago("old", 3 * 3600)
        self.assertEqual(self.master_ci("--record-only").returncode, 0)
        self.assertIn("green-by-gate", self.read(f"{self.sha}.out"))
        self.assertFalse(self.skip_run(self.sha))  # the 2 h cadence is due: the full tier runs on this master
        self.full_run_ago(self.sha, 60)
        self.assertTrue(self.skip_run(self.sha))
        with open(os.path.join(self.out, "run.out"), "w", encoding="utf-8") as f:
            f.write("master-ci run, 1900 s\ntier: full\nrun GREEN\n")
        self.full_run_ago("old", 3 * 3600)
        self.assertTrue(self.skip_run("run"))  # a master that had its full run is not run again
        self.assertFalse(self.skip_run("none"))  # nor is one with no verdict skipped


if __name__ == "__main__":
    unittest.main()
