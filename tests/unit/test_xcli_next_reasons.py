"""./x next corpus reasons (tools/xcli/next_reasons.py and the runner side in next.py): every case that does not pass keeps its reason."""

import contextlib
import io
import os
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "tools"))
from xcli import next as xnext  # noqa: E402
from xcli import next_reasons  # noqa: E402

RUNNER_OUTPUT = """\
PASS     run/ok.charmi
FAIL     run/stubbed.charmi
    compile failed (exit status 70)
    $ charmc build run/stubbed.charmi -o a.out
    charmc: while compiling stubbed::main
    charmc: not implemented: this pattern in a `for` over a sequence
FAIL     run/ice.charmi
    compile failed (exit status 101)
    charmc: internal error (internal compiler error): the recovery of a cycle asked for a member of the cycle
FAIL     reject/missing.charmi
    expected:   T0903 at line 16, T0001 at line 20
    reported:   T0001 at line 20
    missing:    T0903 at line 16
    $ charmc check reject/missing.charmi --error-format=short  (exit status 1)
FAIL     reject/silent.charmi
    expected:   T0903 at line 16
    reported:   (none)
    missing:    T0903 at line 16
FAIL     reject/extra.charmi
    expected:   T0001 at line 20
    reported:   T0001 at line 20, T0002 at line 39
    unexpected: T0002 at line 39
FAIL     run/diag.charmi
    compile failed (exit status 1)
    $ charmc build run/diag.charmi -o a.out
    run/diag.charmi:10:19: error[T0602]: cannot borrow `xs` as mutable
FAIL     run/output.charmi
    stdout differs:
    - 1
    + 2
FAIL     run/slow.charmi
    program timed out after 10s
    stdout so far:
FAIL     run/status.charmi
    expected exit status 0, got exit status 3
"""

EXPECTED_GROUPS = {
    "run/stubbed.charmi": "stub: this pattern in a `for` over a sequence",
    "run/ice.charmi": "ICE: the recovery of a cycle asked for a member of the cycle",
    "reject/missing.charmi": "missing T0903",
    "reject/silent.charmi": "missing T0903 (nothing reported)",
    "reject/extra.charmi": "unexpected T0002",
    "run/diag.charmi": "diagnostic T0602",
    "run/output.charmi": "output differs",
    "run/slow.charmi": "timeout: program",
    "run/status.charmi": "exit status differs",
}


class ReasonTest(unittest.TestCase):
    def test_each_case_gets_its_group(self):
        cases = xnext.split_cases(RUNNER_OUTPUT.splitlines())
        for name, group in EXPECTED_GROUPS.items():
            with self.subTest(case=name):
                self.assertEqual(next_reasons.reason(cases[name][1]).group, group)

    def test_the_text_is_the_telling_line(self):
        cases = xnext.split_cases(RUNNER_OUTPUT.splitlines())
        self.assertEqual(next_reasons.reason(cases["run/diag.charmi"][1]).text,
                         "error[T0602]: cannot borrow `xs` as mutable")
        self.assertTrue(next_reasons.reason(cases["run/output.charmi"][1]).text.startswith("stdout differs:\n- 1"))

    def test_passing_cases_have_no_record(self):
        cases = xnext.split_cases(RUNNER_OUTPUT.splitlines())
        records = xnext.reason_records(cases, xnext.classify(cases))
        self.assertNotIn("run/ok.charmi", [r["case"] for r in records])

    def test_a_stub_at_exit_70_is_not_yet_and_keeps_its_reason(self):
        cases = xnext.split_cases(RUNNER_OUTPUT.splitlines())
        records = {r["case"]: r for r in xnext.reason_records(cases, xnext.classify(cases))}
        self.assertEqual(records["run/stubbed.charmi"]["verdict"], xnext.NOT_YET)
        self.assertEqual(records["run/ice.charmi"]["verdict"], xnext.FAIL)

    def test_histogram_groups_and_orders_by_count(self):
        records = [{"case": f"c{i}", "verdict": "fail", "group": g, "text": ""}
                   for i, g in enumerate(["missing T1", "diagnostic T2", "missing T1", "missing T1", "ICE: x"])]
        rows = next_reasons.histogram(records, 2)
        self.assertEqual(rows[0], "    3  missing T1  [c0, c2, c3]")
        self.assertEqual(len(rows), 3)
        self.assertEqual(rows[2], "    1  (1 more groups)")


class StoreTest(unittest.TestCase):
    def test_a_partial_run_keeps_the_reasons_of_cases_not_run_and_drops_those_now_passing(self):
        cases = xnext.split_cases(RUNNER_OUTPUT.splitlines())
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(xnext, "OUT_DIR", tmp), \
                mock.patch.object(xnext, "REASONS", os.path.join(tmp, "corpus.jsonl")):
            xnext.store_reasons(cases, xnext.classify(cases))
            later = {"run/diag.charmi": ("PASS", ""), "run/ice.charmi": ("FAIL", "    charmc: not implemented: a thing")}
            xnext.store_reasons(later, xnext.classify(later))
            by_case = {r["case"]: r["group"] for r in xnext.load_reasons()}
        self.assertNotIn("run/diag.charmi", by_case)
        self.assertEqual(by_case["run/ice.charmi"], "stub: a thing")
        self.assertEqual(by_case["reject/missing.charmi"], "missing T0903")

    def test_no_file_reads_as_no_reasons(self):
        with mock.patch.object(xnext, "REASONS", "/nonexistent/corpus.jsonl"):
            self.assertEqual(xnext.load_reasons(), [])


class ArgsTest(unittest.TestCase):
    def test_reasons_alone_prints_the_stored_histogram_without_running(self):
        out = io.StringIO()
        with mock.patch.object(xnext, "load_reasons", return_value=[{"case": "a", "verdict": "fail", "group": "g", "text": ""}]), \
                mock.patch.object(xnext, "runner_lines", side_effect=AssertionError("ran the corpus")), \
                contextlib.redirect_stdout(out):
            status = xnext.cmd_corpus(["--reasons", "-n", "5"])
        self.assertEqual(status, 0)
        self.assertIn("1 cases did not pass", out.getvalue())
        self.assertIn("    1  g  [a]", out.getvalue())

    def test_n_takes_a_positive_number(self):
        with self.assertRaises(SystemExit):
            xnext.parse_corpus_args(["--reasons", "-n", "0"])
        args = xnext.parse_corpus_args(["-k", "run/x", "--reasons", "-n", "7"])
        self.assertEqual((args.forwarded, args.reasons, args.top), (["-k", "run/x"], True, 7))


if __name__ == "__main__":
    unittest.main()
