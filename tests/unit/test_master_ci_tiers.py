"""master-ci's tiers (tools/master_ci.sh, tools/coord/master_ci_verdict.py) and the base-results cache it shares with
the queue (tools/coord/base_results.py): a timeout is INFRA, never RED; what failed is RED; each finished stage's items
are recorded; the queue reads them instead of probing the trunk.  Logs are fixtures; nothing waits or is timed."""

import os
import re
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "tools", "coord"))
sys.path.insert(0, os.path.join(ROOT, "tools"))
import base_results  # noqa: E402
import master_ci_verdict as mcv  # noqa: E402
import queue_runner as qr  # noqa: E402

SCRIPT = os.path.join(ROOT, "tools", "master_ci.sh")
SHA = "d182ff04a0000000000000000000000000000000"

# master-ci d2597a8f7 (2026-11-28): ci.sh stopped by its 4 h cap, no table, every running stage UNFINISHED
TIMED_OUT = """ci.sh: charmc from the wasm route (1 s)
==== ci.sh: UNFINISHED corpus + variants + unit (stopped; the end of its log) ====
PASS     run/arrays.charmi
"""
CORPUS_RED = """FAIL     run/arrays.charmi
ci.sh stage                result  seconds
  corpus + variants + unit FAIL    5439
"""
GREEN_CORPUS = """ci.sh stage                result  seconds
  corpus + variants + unit PASS    900
"""
GREEN_TABLE = """ci.sh stage                result  seconds
  std -O0                  PASS    28
  lsp                      PASS    2724
"""


def part(kind, rc, log="", stages=()):
    return mcv.Part(kind, rc, log, tuple(stages))


class JudgeTest(unittest.TestCase):
    def test_a_timeout_is_infra_naming_the_stage_that_ran_out(self):
        j = mcv.judge([part("ci", 124, TIMED_OUT, ["corpus"]), part("bootstrap", 0)])
        self.assertEqual(j.line(SHA), f"{SHA} INFRA corpus")
        self.assertNotIn("corpus", j.finished)  # a timeout says nothing about the code: not recorded
        self.assertEqual(j.finished["bootstrap"], [])

    def test_a_head_build_out_of_time_is_infra_not_red(self):  # 9f9c5ec0c: 3983 s at load 65
        self.assertEqual(mcv.judge([part("build", 124)]).line(SHA), f"{SHA} INFRA charmc-build")

    def test_a_bootstrap_timeout_is_infra(self):
        self.assertEqual(mcv.judge([part("bootstrap", 124)]).line(SHA), f"{SHA} INFRA bootstrap")

    def test_a_failure_is_red_even_beside_a_timeout(self):
        j = mcv.judge([part("ci", 1, CORPUS_RED, ["corpus"]), part("bootstrap", 124)])
        self.assertEqual(j.line(SHA), f"{SHA} RED corpus")
        self.assertEqual(j.finished["corpus"], ["run/arrays.charmi"])

    def test_a_kill_before_the_table_is_red_not_infra(self):
        self.assertEqual(mcv.judge([part("ci", 137, "", ["corpus"])]).line(SHA), f"{SHA} RED corpus(oom)")  # a second memory kill

    def test_a_red_bootstrap_names_its_tests_or_the_whole_stage(self):
        self.assertEqual(mcv.judge([part("bootstrap", 1, "FAIL     run/x.charmi\n")]).finished["bootstrap"], ["run/x.charmi"])
        self.assertEqual(mcv.judge([part("bootstrap", 1, "stage2 != stage3\n")]).finished["bootstrap"], [base_results.WHOLE])

    def test_green_records_every_stage_of_the_table(self):
        j = mcv.judge([part("ci", 0, GREEN_TABLE, ["std", "lsp"]), part("build", 0), part("audit", 0)])
        self.assertEqual(j.line(SHA), f"{SHA} GREEN")
        self.assertEqual(j.finished, {"std": [], "lsp": [], "charmc-build": [], "interp-audit": []})

    def test_a_stage_run_as_shards_fails_if_any_shard_fails(self):
        j = mcv.judge([part("ci", 0, GREEN_CORPUS, ["corpus"]), part("ci", 1, CORPUS_RED, ["corpus"]),
                       part("ci", 0, GREEN_CORPUS, ["corpus"])])
        self.assertEqual(j.line(SHA), f"{SHA} RED corpus")
        self.assertEqual(j.finished["corpus"], ["run/arrays.charmi"])  # a later green shard does not clear it

    def test_a_stage_with_a_shard_out_of_time_is_not_recorded_green(self):
        j = mcv.judge([part("ci", 0, GREEN_CORPUS, ["corpus"]), part("ci", 124, TIMED_OUT, ["corpus"])])
        self.assertEqual(j.line(SHA), f"{SHA} INFRA corpus")
        self.assertNotIn("corpus", j.finished)

    def test_the_tiers_split_ci_sh_s_stages(self):
        self.assertEqual(mcv.T1_CI_STAGES, ("corpus",))
        self.assertNotIn("corpus", mcv.T2_CI_STAGES)
        self.assertIn("lsp", mcv.T2_CI_STAGES)


class BaseResultsTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name

    def stages(self):
        return base_results.load(SHA, os.path.join(self.dir, "base-results"))

    def test_a_whole_run_answers_every_item(self):
        base_results.record(SHA, "bootstrap", ["run/a.charmi"], whole=True, directory=os.path.join(self.dir, "base-results"))
        self.assertEqual(base_results.lookup(self.stages(), "bootstrap", {"run/a.charmi", "run/b.charmi"}),
                         (True, frozenset({"run/a.charmi"})))
        self.assertEqual(base_results.lookup(self.stages(), "bootstrap", {"run/b.charmi"}), (False, frozenset()))
        self.assertIsNone(base_results.lookup(self.stages(), "smoke", {"x"}))

    def test_a_stage_failed_as_a_whole_fails_every_item(self):
        base_results.record(SHA, "charmc-build", [base_results.WHOLE], whole=True, directory=os.path.join(self.dir, "base-results"))
        self.assertEqual(base_results.lookup(self.stages(), "charmc-build", {"q"}), (True, frozenset({"q"})))

    def test_a_partial_probe_knows_only_what_it_ran(self):
        base_results.record(SHA, "spot", [], checked=["t1"], directory=os.path.join(self.dir, "base-results"))
        self.assertEqual(base_results.lookup(self.stages(), "spot", {"t1"}), (False, frozenset()))
        self.assertIsNone(base_results.lookup(self.stages(), "spot", {"t1", "t2"}))
        base_results.record(SHA, "spot", ["t2"], checked=["t2"], directory=os.path.join(self.dir, "base-results"))  # the second writer merges
        self.assertEqual(base_results.lookup(self.stages(), "spot", {"t1", "t2"}), (True, frozenset({"t2"})))

    def test_the_cli_records_and_lists_the_failing_items(self):
        with tempfile.NamedTemporaryFile("w", suffix=".log", delete=False) as f:
            f.write(CORPUS_RED)
        self.addCleanup(os.remove, f.name)
        env = {**os.environ, "CHARMI_QUEUE_DIR": self.dir}
        run = lambda *a: subprocess.run([sys.executable, "-I", os.path.join(ROOT, "tools", "coord", "master_ci_verdict.py"), *a],
                                        env=env, capture_output=True, text=True, timeout=60, check=True).stdout
        self.assertEqual(run("judge", SHA, "--record", f"ci:1:{f.name}:corpus").strip(), f"{SHA} RED corpus")
        self.assertEqual(run("items", SHA, "corpus").strip(), "run/arrays.charmi")


class QueueReadsTheCacheTest(unittest.TestCase):
    """queue_runner.base_verdict: the base-results answer instead of a probe; a probe's answer recorded for the next."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        for patch in (mock.patch.dict(os.environ, {"CHARMI_QUEUE_DIR": tmp.name}),
                      mock.patch.object(qr, "rev", lambda worktree, ref: SHA), mock.patch.object(qr, "log", lambda line: None)):
            patch.start()
            self.addCleanup(patch.stop)
        self.probes = []

    def kit(self, red, text):
        def probe(lanes):
            self.probes.append(lanes)
            return red, text
        return qr.RedKit(frozenset({"run/a.charmi"}), None, probe, lambda t: frozenset(re.findall(r"run/\S+", t)), "")

    def test_a_master_ci_record_answers_without_a_probe(self):
        base_results.record(SHA, "bootstrap", ["run/a.charmi"], whole=True)
        self.assertEqual(qr.base_verdict("wt", "bootstrap", self.kit(False, ""))[::2], (True, frozenset({"run/a.charmi"})))
        self.assertEqual(self.probes, [])

    def test_a_probe_is_recorded_once_and_an_infra_probe_never(self):
        self.assertEqual(qr.base_verdict("wt", "bootstrap", self.kit(True, "exit-124"))[0], True)
        self.assertEqual(qr.base_verdict("wt", "bootstrap", self.kit(False, ""))[0], False)  # infra: asked again
        self.assertEqual(qr.base_verdict("wt", "bootstrap", self.kit(True, "FAIL run/a.charmi"))[0], False)  # recorded
        self.assertEqual(len(self.probes), 2)


def function_source(*names):
    with open(SCRIPT, encoding="utf-8") as f:
        text = f.read()
    return "\n".join(re.search(rf"^{name}\(\) \{{.*?^\}}", text, re.M | re.S).group(0) for name in names)


class ScriptTest(unittest.TestCase):
    def sh(self, body):
        return subprocess.run(["sh", "-c", body], capture_output=True, text=True, timeout=60, check=False)

    def test_a_timeout_runs_the_part_once_more_at_half_the_jobs(self):
        body = (f"sha=s; HALF_JOBS=2\n{function_source('again_if_late')}\nfake() {{ echo \"ran at $1\"; return 0; }}\n"
                "again_if_late bootstrap 124 fake; echo rc=$?; again_if_late bootstrap 1 fake; echo rc=$?")
        out = self.sh(body).stdout
        self.assertEqual(out.count("ran at 2"), 1)
        self.assertIn("rc=0", out)
        self.assertIn("rc=1", out)

    def test_t2_yields_to_a_newer_master_until_its_last_verdict_is_old(self):
        with tempfile.TemporaryDirectory() as o:
            pre = f'O="{o}"; sha=a; MASTER_CI_T2_MAX_AGE=3600\nnewest() {{ echo b; }}\n{function_source("t2_due")}\n'
            self.assertEqual(self.sh(pre + "t2_due").returncode, 0)  # no T2 verdict yet
            open(os.path.join(o, "latest-t2"), "w").close()
            self.assertEqual(self.sh(pre + "t2_due").returncode, 1)  # recent: the newer master's T1 first
            os.utime(os.path.join(o, "latest-t2"), (0, 0))
            self.assertEqual(self.sh(pre + "t2_due").returncode, 0)  # never starved
            open(os.path.join(o, "b.out"), "w").close()
            os.utime(os.path.join(o, "latest-t2"))
            self.assertEqual(self.sh(pre + "t2_due").returncode, 0)  # the newer master has its verdict

    def test_the_t1_verdict_is_written_before_t2_runs(self):
        with open(SCRIPT, encoding="utf-8") as f:
            text = f.read()
        self.assertLess(text.index('echo "$line" > "$O/latest"'), text.index('t2_run "$CHARMI_CI_JOBS"'))
        self.assertIn('echo "$line2" > "$O/latest-t2"', text)

    def test_the_tiers_are_read_from_the_tree_after_its_checkout(self):  # f3a710ab5: read from the previous master
        with open(SCRIPT, encoding="utf-8") as f:
            text = f.read()
        self.assertLess(text.index('again_if_late "HEAD build"'), text.index("T2_STAGES=$($VERDICT tiers"))


if __name__ == "__main__":
    unittest.main()
