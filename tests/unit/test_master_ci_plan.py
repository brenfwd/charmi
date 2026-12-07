"""tools/coord/master_ci_plan.py (master-ci's fast and full tiers) and the parts of tools/master_ci.sh that use it:
which tier a trunk gets, the fast tier's shards, the memory gate, the summary `./x st` and `./x queue list` print,
and the fast run's shards and skip decisions with fakes for ci.sh and the memory check."""

import os
import re
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "tools", "coord"))
import master_ci_plan as plan  # noqa: E402

CORPUS = [[f"corpus@{k}/{plan.CORPUS_SHARDS}"] for k in range(1, plan.CORPUS_SHARDS + 1)]
SCRIPT = os.path.join(ROOT, "tools", "master_ci.sh")


def source(*names):
    with open(SCRIPT, encoding="utf-8") as f:
        text = f.read()
    return "\n".join(re.search(rf"^{name}\(\) \{{.*?^\}}", text, re.M | re.S).group(0) for name in names)


class Tmp(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = os.path.join(tmp.name, "master-ci")
        self.queue = os.path.join(tmp.name, "queue")
        os.makedirs(self.dir)
        for d in ("pending", "train", "gating"):
            os.makedirs(os.path.join(self.queue, d))

    def write(self, name, text, age=0):
        path = os.path.join(self.dir, name)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
        if age:
            t = time.time() - age
            os.utime(path, (t, t))


class TierTest(Tmp):
    def busy(self):
        with open(os.path.join(self.queue, "pending", "0001-a.json"), "w", encoding="utf-8") as f:
            f.write("{}")

    def test_no_full_run_yet_is_full(self):
        self.busy()
        self.assertEqual(plan.tier(self.dir, "b", self.queue), "full")

    def test_a_busy_trunk_gets_the_fast_tier_until_the_cadence_is_due(self):
        self.busy()
        self.write(plan.FULL_STAMP, "a\n", age=60)
        self.assertEqual(plan.tier(self.dir, "b", self.queue), "fast")
        self.write(plan.FULL_STAMP, "a\n", age=plan.FULL_EVERY)
        self.assertEqual(plan.tier(self.dir, "b", self.queue), "full")

    def test_an_idle_queue_runs_the_full_tier_once_on_the_newest_trunk(self):
        self.write(plan.FULL_STAMP, "a\n", age=60)
        self.assertEqual(plan.tier(self.dir, "b", self.queue), "full")
        self.assertEqual(plan.tier(self.dir, "a", self.queue), "fast")


class ShardTest(unittest.TestCase):
    def test_the_corpus_runs_alone_first_and_slow_stages_stay_in_the_full_tier(self):
        self.assertEqual(plan.shards(["std", "corpus", "fmt", "lsp", "performance", "pkg", "llvm", "std_opt", "std"]),
                         CORPUS + [["std", "fmt", "pkg"], ["llvm", "std_opt"]])

    def test_nothing_affected_is_the_corpus(self):
        self.assertEqual(plan.shards([]), CORPUS)


class MemoryTest(unittest.TestCase):
    def test_mem_available_is_read_in_gib(self):
        with tempfile.NamedTemporaryFile("w", suffix=".meminfo", delete=False) as f:
            f.write("MemTotal: 32000000 kB\nMemAvailable: 9437184 kB\n")
        self.addCleanup(os.remove, f.name)
        self.assertEqual(plan.mem_available_gib(f.name), 9.0)


class SummaryTest(Tmp):
    def test_both_tiers_and_the_last_full_run_are_shown(self):
        self.write("latest", "aaaa RED std culprit bbbb\n")
        self.write("aaaa.out", "master-ci aaaa, 9 s\ntier: fast\naaaa RED std\n")
        self.write("latest-t2", "cccc RED fmt lsp\n")
        self.write(plan.FULL_STAMP, "cccc\n", age=600)
        rows = plan.summary(self.dir)
        self.assertEqual(rows[:2], ["T1 (fast) aaaa RED std culprit bbbb", "T2 cccc RED fmt lsp"])
        self.assertRegex(rows[2], r"^last full run cccc, 1[01] min ago$")

    def test_nothing_run_is_empty(self):
        self.assertEqual(plan.summary(self.dir), [])


def sh(script, **env):
    return subprocess.run(["sh", "-c", script], cwd=ROOT, env={**os.environ, **env}, capture_output=True, text=True,
                          timeout=60, check=False)


class FastRunTest(Tmp):
    """fast_run with a fake ci.sh scope (exit 1 for the std shard), a fake affected.py and memory that is never
    available for the second shard."""

    def run_fast(self, mem):
        fake = (f'O="{self.dir}"\nsha=s1\nMASTER_CI_FAST_TIMEOUT=60\nSCOPE=""\nsleep() {{ :; }}\n'
                f'PLAN="python3 -I {ROOT}/tools/coord/master_ci_plan.py"\n'
                f'python3() {{ case "$*" in *affected.py*) echo "std lsp";; *) command python3 "$@";; esac; }}\n'
                f'n_mem=0\nmem_wait() {{ n_mem=$((n_mem + 1)); [ "$n_mem" -le {mem} ]; }}\n'
                'timeout() { shift; shift; case "$*" in *only=std*) echo "ci.sh stage"; return 1;; esac; echo "ok $*"; }\n'
                f"{source('fast_run', 'shard_run')}\nfast_run base")
        out = sh(fake)
        self.assertEqual(out.returncode, 0, out.stderr)
        return out.stdout.split()

    def test_each_shard_is_a_judge_part(self):
        parts = self.run_fast(mem=99)
        n = plan.CORPUS_SHARDS
        self.assertEqual(parts[:n], [f"ci:0:{self.dir}/s1.fast-{k}.log:corpus" for k in range(1, n + 1)])
        self.assertEqual(parts[n], f"ci:1:{self.dir}/s1.fast-{n + 1}.log:std")

    def test_a_corpus_shard_gets_its_shard_argument(self):
        self.run_fast(mem=99)
        with open(f"{self.dir}/s1.fast-2.log", encoding="utf-8") as f:
            self.assertIn("--shard=2/", f.read())

    def test_the_fast_tier_skips_the_variants_the_full_tier_covers(self):
        self.run_fast(mem=99)
        with open(f"{self.dir}/s1.fast-1.log", encoding="utf-8") as f:
            self.assertIn("--no-variants", f.read())

    def test_the_full_tier_runs_only_the_corpus_shards_with_the_variants(self):
        fake = (f'O="{self.dir}"\nsha=s1\nSCOPE=""\nsleep() {{ :; }}\nmem_wait() {{ :; }}\n'
                f'PLAN="python3 -I {ROOT}/tools/coord/master_ci_plan.py"\n'
                'timeout() { shift; echo "ok $*"; }\n'
                f"{source('shard_run')}\nshard_run '' 5400")
        parts = sh(fake).stdout.split()
        self.assertEqual(len(parts), plan.CORPUS_SHARDS)
        with open(f"{self.dir}/s1.fast-1.log", encoding="utf-8") as f:
            text = f.read()
        self.assertNotIn("--no-variants", text)
        self.assertIn("--only=corpus --shard=1/", text)

    def test_a_shard_without_memory_is_a_timeout_not_a_failure(self):
        parts = self.run_fast(mem=plan.CORPUS_SHARDS)
        last = plan.CORPUS_SHARDS + 1
        self.assertEqual(parts[-1], f"ci:124:{self.dir}/s1.fast-{last}.log:std")
        with open(f"{self.dir}/s1.fast-{last}.log", encoding="utf-8") as f:
            self.assertIn("UNFINISHED std", f.read())


class SkipTest(Tmp):
    def skip(self, tier):
        with open(SCRIPT, encoding="utf-8") as f:
            functions = re.search(r"^full_due\(\) .*?^skip_run\(\) .*?$", f.read(), re.M | re.S).group(0)
        out = sh(f'O="{self.dir}"\nPLAN=plan_fake\nplan_fake() {{ echo {tier}; }}\n{functions}\nskip_run s1')
        return out.returncode == 0

    def test_a_fast_verdict_is_run_again_when_the_full_tier_is_due(self):
        self.assertFalse(self.skip("fast"))  # no verdict yet
        self.write("s1.out", "master-ci s1\ntier: fast\ns1 GREEN\n")
        self.assertTrue(self.skip("fast"))
        self.assertFalse(self.skip("full"))
        self.write("s1.out", "master-ci s1\ntier: full\ns1 GREEN\n")
        self.assertTrue(self.skip("full"))


if __name__ == "__main__":
    unittest.main()
