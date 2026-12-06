"""./x tla (tools/xcli/tla.py): the registry wiring, config discovery, the checker command lines, and reading TLC's
verdict and counterexample trace.  No JVM runs here; a real check is `./x tla check specs/tla/sync/MCChannel.tla`."""

import os
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "tools"))

from xcli import registry, tla  # noqa: E402

TLC_OK = """TLC2 Version 2.19
Model checking completed. No error has been found.
1297 states generated, 1297 distinct states found, 0 states left on queue.
The depth of the complete state graph search is 13.
"""

TLC_VIOLATION = """TLC2 Version 2.19
Error: Invariant RecordKept is violated.
Error: The behavior up to this point is:
State 1: <Initial predicate>
/\\ record = {"a"}
/\\ red = [ items |-> {"b"},
  infra |-> FALSE ]
/\\ steps = 0

State 2: <Step line 96, col 5 to line 109, col 25 of module RedStage>
/\\ record = {}
/\\ red = [ items |-> {"b"},
  infra |-> FALSE ]
/\\ steps = 1

20993 states generated, 5102 distinct states found, 4552 states left on queue.
"""

TLC_PARSE_ERROR = """***Parse Error***
Error: Parsing or semantic analysis failed.
"""


class TlaTest(unittest.TestCase):
    def test_registered_in_the_slice(self):
        cmd = registry.lookup("tla")
        self.assertIsNotNone(cmd)
        self.assertTrue(cmd.needs_slice)
        self.assertEqual(cmd.module, "tla")

    def test_every_model_config_next_to_the_spec_is_checked(self):
        with tempfile.TemporaryDirectory() as d:
            for name in ("MCChan.tla", "MCChan_a.cfg", "MCChan_b.cfg", "MCChan_deep.cfg", "Other_c.cfg"):
                open(os.path.join(d, name), "w").close()
            spec = os.path.join(d, "MCChan.tla")
            self.assertEqual([os.path.basename(c) for c in tla.configs_for(spec, None)], ["MCChan_a.cfg", "MCChan_b.cfg"])
            self.assertEqual(tla.configs_for(spec, "x.cfg"), ["x.cfg"])
            self.assertEqual([os.path.basename(c) for c in tla.configs_for(spec, None, deep=True)], ["MCChan_deep.cfg"])

    def test_a_spec_without_a_config_is_a_usage_error(self):
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaises(SystemExit):
                tla.configs_for(os.path.join(d, "Lone.tla"), None)

    def test_tlc_runs_with_the_heap_cap_and_workers(self):
        cmd = tla.tlc_command("java", "t.jar", "/s/Spec.tla", "/s/Spec.cfg", 4, "4g", "/m")
        self.assertIn("-Xmx4g", cmd)
        self.assertEqual(cmd[cmd.index("-workers") + 1], "4")
        self.assertEqual(cmd[-1], "Spec.tla")

    def test_defaults_are_four_workers_and_a_4g_heap(self):
        args = tla.parser().parse_args(["check", "S.tla"])
        self.assertEqual((args.workers, args.heap, args.apalache), (4, "4g", False))

    def test_ok_verdict_carries_the_state_counts(self):
        ok, lines = tla.tlc_verdict(TLC_OK)
        self.assertTrue(ok)
        self.assertIn("1297 distinct states", lines[0])

    def test_violation_prints_the_invariant_and_only_changed_variables(self):
        ok, lines = tla.tlc_verdict(TLC_VIOLATION)
        self.assertFalse(ok)
        self.assertEqual(lines[0], "VIOLATION: Invariant RecordKept is violated.")
        text = "\n".join(lines)
        self.assertIn("Trace (2 states):", text)
        self.assertIn('  red = [ items |-> {"b"}, infra |-> FALSE ]', text)  # joined across lines
        second = text[text.index("State 2"):]
        self.assertIn("  record = {}", second)
        self.assertNotIn("red =", second)  # unchanged: not repeated

    def test_a_parse_error_is_a_spec_error_not_a_violation(self):
        ok, lines = tla.tlc_verdict(TLC_PARSE_ERROR)
        self.assertFalse(ok)
        self.assertTrue(lines[0].startswith("SPEC ERROR"))

    def test_apalache_counterexample_exit_is_a_violation(self):
        ok, lines = tla.apalache_verdict("State 0\nEXITCODE: ERROR (12)\n", "/nonexistent")
        self.assertFalse(ok)
        self.assertEqual(lines[0], "VIOLATION:")
        ok, lines = tla.apalache_verdict("type input error\nEXITCODE: ERROR (255)\n", "/nonexistent")
        self.assertEqual(lines[0], "SPEC ERROR:")


if __name__ == "__main__":
    unittest.main()
