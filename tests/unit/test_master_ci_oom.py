"""master-ci and memory kills (tools/master_ci.sh, tools/coord/master_ci_verdict.py): a part SIGKILLed is retried once,
alone; a second kill is `RED <stage>(oom)` and never bisected; the bootstrap runs beside the shards only with the memory
for both; a SIGTERM before the verdict is INFRA.  Fake parts and fake runners; nothing waits or is timed."""

import os
import re
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "tools", "coord"))
sys.path.insert(0, os.path.join(ROOT, "tools"))
import master_ci_verdict as mcv  # noqa: E402

SCRIPT = os.path.join(ROOT, "tools", "master_ci.sh")
VERDICT = os.path.join(ROOT, "tools", "coord", "master_ci_verdict.py")
STAGE2_KILLED = "stage2: charmc build\nrunning child (pid 4242) exited with signal 9\n"


def part(kind, rc, log, stages=()):
    return mcv.Part(kind, rc, log, tuple(stages))


def function_source(name):
    with open(SCRIPT, encoding="utf-8") as f:
        return re.search(rf"^{name}\(\) \{{.*?^\}}", f.read(), re.M | re.S).group(0)


class OomVerdictTests(unittest.TestCase):
    def test_signal_9_in_the_bootstrap_log_is_oom(self):
        self.assertTrue(mcv.oom_killed("bootstrap", 1, STAGE2_KILLED))
        self.assertTrue(mcv.oom_killed("bootstrap", 137, ""))

    def test_a_plain_failure_and_a_timeout_are_not(self):
        self.assertFalse(mcv.oom_killed("bootstrap", 1, "stage3 differs from stage2\n"))
        self.assertFalse(mcv.oom_killed("bootstrap", 124, STAGE2_KILLED))
        self.assertFalse(mcv.oom_killed("bootstrap", 0, STAGE2_KILLED))

    def test_a_test_that_prints_killed_in_a_table_run_is_a_failure(self):
        log = "Killed\nci.sh stage\n  corpus FAIL 10\n"
        self.assertFalse(mcv.oom_killed("ci", 1, log))
        self.assertTrue(mcv.oom_killed("ci", 137, log))

    def test_second_kill_is_red_oom(self):
        j = mcv.judge([part("bootstrap", 1, STAGE2_KILLED)])
        self.assertEqual(j.line("abc"), "abc RED bootstrap(oom)")

    def test_plain_bootstrap_failure_stays_red(self):
        self.assertEqual(mcv.judge([part("bootstrap", 1, "fixpoint differs")]).line("abc"), "abc RED bootstrap")

    def test_killed_shard_without_a_table_is_oom(self):
        j = mcv.judge([part("ci", 137, "", ["corpus"])])
        self.assertEqual(j.line("abc"), "abc RED corpus(oom)")

    def test_oom_only(self):
        self.assertTrue(mcv.is_oom_only("bootstrap(oom) corpus(oom)"))
        self.assertFalse(mcv.is_oom_only("bootstrap(oom) corpus"))
        self.assertFalse(mcv.is_oom_only(""))

    def test_parallel_needs_memory_for_the_bootstrap_and_two_shards(self):
        self.assertTrue(mcv.run_serially(1.0, 4, mcv.PARALLEL_NEED_GIB - 0.1))
        self.assertFalse(mcv.run_serially(1.0, 4, mcv.PARALLEL_NEED_GIB))
        self.assertTrue(mcv.run_serially(9.0, 4, 64.0))


class ShellTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name

    def sh(self, body):
        script = f'O="{self.dir}"\nsha=abc\nVERDICT="python3 -I {VERDICT}"\nCHARMI_CI_JOBS=4\n{body}'
        return subprocess.run(["sh", "-c", script], capture_output=True, text=True, timeout=60, check=False)

    def retry_script(self, log, first_rc, second_rc):
        with open(os.path.join(self.dir, "bs.log"), "w", encoding="utf-8") as f:
            f.write(log)
        return (f'{function_source("again_if_killed")}\n'
                f'runs="{self.dir}/runs"\n'
                'fake() { echo "$1" >> "$runs"; return ' + str(second_rc) + '; }\n'
                f'again_if_killed bootstrap {first_rc} "{self.dir}/bs.log" fake\necho "rc=$?"\n')

    def runs(self):
        path = os.path.join(self.dir, "runs")
        return open(path, encoding="utf-8").read().split() if os.path.exists(path) else []

    def test_a_killed_part_runs_once_more_alone_with_the_job_count(self):
        r = self.sh(self.retry_script(STAGE2_KILLED, 1, 0))
        self.assertIn("rc=0", r.stdout)
        self.assertEqual(self.runs(), ["4"])

    def test_a_second_kill_is_returned_not_retried_again(self):
        r = self.sh(self.retry_script(STAGE2_KILLED, 137, 137))
        self.assertIn("rc=137", r.stdout)
        self.assertEqual(self.runs(), ["4"])

    def test_a_plain_failure_is_not_retried(self):
        r = self.sh(self.retry_script("fixpoint differs", 1, 0))
        self.assertIn("rc=1", r.stdout)
        self.assertEqual(self.runs(), [])

    def test_sigterm_before_the_verdict_is_infra_and_fails_the_unit(self):
        r = self.sh(f'{function_source("on_term")}\nphase=T1\ntrap on_term TERM\nkill -TERM $$\nsleep 0\n')
        self.assertEqual(r.returncode, 143)
        with open(os.path.join(self.dir, "latest"), encoding="utf-8") as f:
            self.assertEqual(f.read().strip(), "abc INFRA master-ci-stopped(T1)")

    def test_sigterm_in_t2_writes_latest_t2_only(self):
        self.sh(f'{function_source("on_term")}\nphase=T2\ntrap on_term TERM\nkill -TERM $$\nsleep 0\n')
        self.assertFalse(os.path.exists(os.path.join(self.dir, "latest")))
        self.assertTrue(os.path.exists(os.path.join(self.dir, "latest-t2")))

    def test_script_wires_the_retry_the_serialization_and_the_no_bisect(self):
        src = open(SCRIPT, encoding="utf-8").read()
        self.assertIn('again_if_killed bootstrap "$b"', src)
        self.assertIn('$VERDICT serial "$(cut -d\' \' -f1 /proc/loadavg)" "$CHARMI_CI_JOBS" "$avail_gib"', src)
        self.assertIn('$VERDICT oom-only "$fail"', src)
        self.assertIn('$VERDICT oom "ci:', src)


if __name__ == "__main__":
    unittest.main()
