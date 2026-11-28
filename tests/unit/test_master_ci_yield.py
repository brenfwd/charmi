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

    def test_a_fast_lane_does_not_hold_the_run(self):
        with open(os.path.join(self.queue, "pending", "0001-fast.json"), "w", encoding="utf-8") as f:
            f.write('{\n "lane": "fast",\n "path": "fast"\n}')  # json.dump(indent=1), as queue_runner writes it
        self.verdict(600)
        self.assertFalse(self.waiting())  # its checks take no gate slot; master-ci is its gate
        with open(os.path.join(self.queue, "pending", "0002-optimistic.json"), "w", encoding="utf-8") as f:
            f.write('{\n "lane": "o",\n "path": "optimistic"\n}')
        self.assertFalse(self.waiting())  # nor does an optimistic one: its quick tier runs in its own scope
        self.add_lane()
        self.assertTrue(self.waiting())

    def test_an_old_verdict_ends_the_yield(self):
        self.add_lane()
        self.verdict(7 * 3600)
        self.assertFalse(self.waiting())

    def test_a_wanted_run_does_not_yield(self):
        self.add_lane()
        self.verdict(600)
        open(os.path.join(self.verdicts, "wanted"), "w", encoding="utf-8").close()
        self.assertFalse(self.waiting())


def function_source(name):
    with open(os.path.join(ROOT, "tools", "master_ci.sh"), encoding="utf-8") as f:
        return re.search(rf"^{name}\(\) \{{.*?^\}}", f.read(), re.M | re.S).group(0)


@unittest.skipUnless(os.path.isdir("/proc/self"), "master-ci reads /proc (Linux host only)")
class BisectYieldTest(unittest.TestCase):
    """A full gate.sh waiting in the queue worktree (`sh <worktree>/tools/coord/gate.sh full`, as queue_runner starts
    it) is seen by blocking(), and a bisect step boundary then releases the slots and takes them again."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = tmp.name
        os.makedirs(os.path.join(self.tmp, "queue-wt", "tools", "coord"))
        self.script = os.path.join(self.tmp, "queue-wt", "tools", "coord", "gate.sh")

    def start_gate(self, mode):
        with open(self.script, "w", encoding="utf-8") as f:
            f.write("read _\n")  # blocks on stdin until the test closes it: no sleeping
        gate = subprocess.Popen(["sh", self.script, mode], stdin=subprocess.PIPE)
        self.addCleanup(gate.wait)
        self.addCleanup(gate.stdin.close)
        return gate

    def run_sh(self, body):
        script = "\n".join([function_source("blocking"), function_source("yield_between_steps"), body])
        env = {**os.environ, "O": self.tmp}
        return subprocess.run(["sh", "-c", script], env=env, capture_output=True, text=True, timeout=60, check=False)

    def test_a_waiting_full_gate_from_the_queue_worktree_blocks_a_bisect(self):
        gate = self.start_gate("full")
        out = self.run_sh("blocking bisect").stdout.split()
        self.assertIn(str(gate.pid), out)

    def test_a_smoke_gate_does_not_block_a_bisect(self):
        gate = self.start_gate("smoke")
        out = self.run_sh("blocking bisect").stdout.split()
        self.assertNotIn(str(gate.pid), out)

    def test_a_step_boundary_releases_and_retakes_the_slots_for_a_waiting_gate(self):
        self.start_gate("full")
        body = "queue_waiting() { return 1; }\nrelease_slots() { echo released; }\ntake_slots() { echo taken $1; }\nyield_between_steps"
        self.assertEqual(self.run_sh(body).stdout.split(), ["released", "taken", "bisect"])

    def test_a_step_boundary_keeps_the_slots_when_nothing_waits(self):
        body = ("blocking() { :; }\nqueue_waiting() { return 1; }\nrelease_slots() { echo released; }\n"
                "take_slots() { echo taken; }\nyield_between_steps")
        self.assertEqual(self.run_sh(body).stdout.split(), [])


@unittest.skipUnless(os.path.isdir("/proc/self"), "master-ci reads /proc (Linux host only)")
class NoStarveTest(unittest.TestCase):
    """A busy queue (a gate.sh waiting for its lock, a lane pending) does not starve a full master-ci run: it takes
    the slots as soon as the locks are free, and announces itself in `waiting` for gate.sh to defer to."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = tmp.name
        self.verdicts = os.path.join(self.tmp, "master-ci")
        self.queue = os.path.join(self.tmp, "queue")
        os.makedirs(os.path.join(self.queue, "pending"))
        os.makedirs(self.verdicts)
        os.makedirs(os.path.join(self.tmp, "queue-wt", "tools", "coord"))
        self.gate_script = os.path.join(self.tmp, "queue-wt", "tools", "coord", "gate.sh")

    def take(self, mode):
        script = "\n".join([function_source("blocking"), function_source("queue_waiting"),
                            function_source("take_slots"), f"take_slots {mode} && echo taken"])
        env = {**os.environ, "O": self.verdicts, "T": self.tmp, "CHARMI_QUEUE_DIR": self.queue}
        return subprocess.run(["sh", "-c", script], env=env, capture_output=True, text=True, timeout=60, check=False)

    def test_a_run_takes_free_slots_despite_a_waiting_gate_and_a_pending_lane(self):
        with open(self.gate_script, "w", encoding="utf-8") as f:
            f.write("read _\n")
        gate = subprocess.Popen(["sh", self.gate_script, "full"], stdin=subprocess.PIPE)
        self.addCleanup(gate.wait)
        self.addCleanup(gate.stdin.close)
        with open(os.path.join(self.queue, "pending", "lane.json"), "w", encoding="utf-8") as f:
            f.write("{}")
        out = self.take("run")
        self.assertEqual(out.stdout.split(), ["taken"], out.stderr)
        self.assertFalse(os.path.exists(os.path.join(self.verdicts, "waiting")))

    def test_a_run_does_not_wait_for_a_gate_that_holds_the_gate_lock(self):
        import fcntl
        with open(os.path.join(self.tmp, "gate.lock"), "w", encoding="utf-8") as held:
            fcntl.flock(held, fcntl.LOCK_EX)  # a queue gate is running
            out = self.take("run")
        self.assertEqual(out.stdout.split(), ["taken"], out.stderr)

    def test_a_bisect_still_takes_the_gate_lock(self):
        with open(os.path.join(ROOT, "tools", "master_ci.sh"), encoding="utf-8") as f:
            body = re.search(r"^take_slots\(\) \{.*?^\}", f.read(), re.M | re.S).group(0)
        self.assertIn('flock -n 9', body)
        self.assertIn('gate.lock', body)


class LowPriorityTest(unittest.TestCase):
    """A full run is the long pole and must not slow a queue gate: lower weights, fewer jobs, reserved slots."""

    def setUp(self):
        with open(os.path.join(ROOT, "tools", "master_ci.sh"), encoding="utf-8") as f:
            self.text = f.read()

    def test_the_scope_weight_is_below_a_gates(self):
        self.assertRegex(self.text, r"MASTER_CI_CPU_WEIGHT=\$\{MASTER_CI_CPU_WEIGHT:-(\d+)\}")
        weight = int(re.search(r"MASTER_CI_CPU_WEIGHT:-(\d+)", self.text).group(1))
        self.assertLess(weight, 100)  # gates' scopes: tools/coord/lib.sh default 100
        self.assertIn("-p CPUWeight=$MASTER_CI_CPU_WEIGHT -p IOWeight=$MASTER_CI_CPU_WEIGHT", self.text)
        self.assertNotIn("CPUWeight=100", self.text)

    def test_fewer_jobs_than_a_gate_and_reserved_build_slots(self):
        jobs = int(re.search(r"CHARMI_CI_JOBS=\$\{CHARMI_CI_JOBS:-(\d+)\}", self.text).group(1))
        self.assertLessEqual(jobs, 6)  # gate.sh: 8
        self.assertRegex(self.text, r"export CHARMC_SLOT_RESERVE=\$\{CHARMC_SLOT_RESERVE:-[1-9]")


class SlotReserveTest(unittest.TestCase):
    """charmc-slot with CHARMC_SLOT_RESERVE uses only the first N-R slots, so a gate's build always finds one free."""

    def run_slot(self, reserve, hold_first):
        import fcntl
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        env = {**os.environ, "CHARMC_SLOTS": "3", "CHARMC_SLOT_DIR": tmp.name, "CHARMC_SLOT_RESERVE": str(reserve)}
        which = ["sh", "-c", "readlink /proc/self/fd/9"]  # the slot file the command holds
        with open(os.path.join(tmp.name, "build1"), "w", encoding="utf-8") as held:
            if hold_first:
                fcntl.flock(held, fcntl.LOCK_EX)
            proc = subprocess.Popen([os.path.join(ROOT, "tools", "coord", "charmc-slot")] + which, env=env,
                                    stdout=subprocess.PIPE, text=True)
            self.addCleanup(proc.wait)
            if reserve:
                fcntl.flock(held, fcntl.LOCK_UN)  # reserved: the only slot is the busy one, so it queues for it
            out = proc.communicate(timeout=60)[0]
        return os.path.basename(out.strip())

    def test_without_a_reserve_a_busy_first_slot_falls_through(self):
        self.assertEqual(self.run_slot(0, True), "build2")

    def test_a_reserve_keeps_the_last_slots_free(self):
        self.assertEqual(self.run_slot(2, True), "build1")

    def test_the_job_budget_slots_do_not_take_the_build_slots(self):
        # tests/slots.py's `slotK` files share the directory: test jobs holding them must not block a build
        import fcntl
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        env = {**os.environ, "CHARMC_SLOTS": "3", "CHARMC_SLOT_DIR": tmp.name, "CHARMC_SLOT_RESERVE": "0"}
        jobs = [open(os.path.join(tmp.name, f"slot{k}"), "w", encoding="utf-8") for k in range(4)]
        for job in jobs:
            self.addCleanup(job.close)
            fcntl.flock(job, fcntl.LOCK_EX)
        out = subprocess.run([os.path.join(ROOT, "tools", "coord", "charmc-slot"), "sh", "-c", "readlink /proc/self/fd/9"],
                             env=env, capture_output=True, text=True, timeout=60).stdout
        self.assertEqual(os.path.basename(out.strip()), "build1")


class SlotScopeTest(unittest.TestCase):
    """A full run holds the gate slots only around the heavy stages: checkout, HEAD build, vendored libraries and
    preflight run unslotted (2026-11-25: a run held both slots 100+ minutes, 50 of them in preflight)."""

    def setUp(self):
        with open(os.path.join(ROOT, "tools", "master_ci.sh"), encoding="utf-8") as f:
            self.main = f.read().split("trap 'rm -f", 1)[1]  # the main flow, after the function definitions

    def at(self, needle):
        self.assertIn(needle, self.main)
        return self.main.index(needle)

    def test_the_slots_are_taken_after_the_build_and_before_the_heavy_stages(self):
        slots = self.at("take_slots run")
        self.assertLess(self.at('if ! checkout "$sha"'), slots)
        self.assertLess(self.at("tools/vendored.py"), slots)
        self.assertLess(slots, self.at("./ci.sh --no-preflight --bootstrap"))
        self.assertLess(slots, self.at('./ci.sh --no-preflight --cache-rotate > "$O/$sha.main.log"'))

    def test_no_slot_is_held_while_deciding_to_skip_a_sha(self):
        self.assertLess(self.at("skip_run"), self.at("take_slots run"))
        self.assertNotIn("release_slots; exit", self.main[:self.at("take_slots run")])

    def test_the_unslotted_build_is_niced(self):
        self.assertRegex(self.main.split("take_slots run")[0] + self.main, r"nice -n 10 \$SCOPE timeout 7200 uv run")
        with open(os.path.join(ROOT, "tools", "master_ci.sh"), encoding="utf-8") as f:
            self.assertIn('nice -n 10 "$HOME/.local/bin/charmc-slot"', f.read())


if __name__ == "__main__":
    unittest.main()
