"""./x next gate / selfhost / corpus (tools/xcli/next_gate.py, next.py): summary line, push guard, corpus checks and diff."""

import contextlib
import io
import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "tools"))
from xcli import next as xnext  # noqa: E402
from xcli import next_gate as gate  # noqa: E402

ZERO = {s: 0 for s in (*gate.STAGES, "WARM", "SELFHOST")}
GOOD_LINE = "Gate: CHECK=0 FMT=0 DRIFT=0 LINT=0 PRE=0 TEST=0 (1102 passed, 0 failed, 1 skipped) WARM=0 SELFHOST=0"


class SummaryTest(unittest.TestCase):
    def test_counts_are_summed_over_test_result_lines(self):
        log = "test result: ok. 10 passed; 0 failed; 1 skipped; 0 filtered\nnoise\ntest result: FAILED. 5 passed; 2 failed; 0 skipped\n"
        self.assertEqual(gate.parse_test_counts(log), (15, 2, 1))

    def test_no_result_line_counts_zero(self):
        self.assertEqual(gate.parse_test_counts("error: boom\n"), (0, 0, 0))

    def test_line_has_the_exact_form(self):
        self.assertEqual(gate.summary_line(ZERO, (1102, 0, 1)), GOOD_LINE)

    def test_line_round_trips(self):
        codes = {**ZERO, "TEST": 1, "SELFHOST": 3}
        self.assertEqual(gate.parse_summary(gate.summary_line(codes, (4, 5, 6))), codes)

    def test_malformed_line_is_none(self):
        self.assertIsNone(gate.parse_summary("Gate: CHECK=0 FMT=0"))


class FirstPartyTest(unittest.TestCase):
    def test_the_gate_verifies_every_package_directory_with_a_manifest(self):
        with tempfile.TemporaryDirectory() as root:
            for name, manifest in (("web", True), ("pdf", True), ("notes", False)):
                os.makedirs(os.path.join(root, name))
                if manifest:
                    open(os.path.join(root, name, "charmi.toml"), "w").close()
            with mock.patch.object(gate, "FIRST_PARTY", root):
                found = [os.path.basename(p) for p in gate.first_party_packages()]
        self.assertEqual(found, ["pdf", "web"])


def fake_git(tree="T", message=GOOD_LINE + "\n", ancestor=True):
    """A git runner answering rev-parse, log, fetch, merge-base and push; the calls are recorded in `.calls`."""
    calls = []

    def runner(*args):
        calls.append(args)
        out, code = "", 0
        if args[0] == "rev-parse":
            out = tree + "\n"
        elif args[0] == "log":
            out = message
        elif args[0] == "merge-base":
            code = 0 if ancestor else 1
        return subprocess.CompletedProcess(args, code, out, "")

    runner.calls = calls
    return runner


class PushGuardTest(unittest.TestCase):
    def refusal(self, line=GOOD_LINE, **kw):
        return gate.push_refusal(line, "T", fake_git(**kw))

    def test_all_green_may_push(self):
        self.assertIsNone(self.refusal())

    def test_nonzero_stage_refuses(self):
        bad = gate.summary_line({**ZERO, "LINT": 1}, (1, 0, 0))
        self.assertIn("LINT", self.refusal(bad, message=bad + "\n"))

    def test_missing_gate_line_in_message_refuses(self):
        self.assertIn("commit message", self.refusal(message="lane: do things\n"))

    def test_changed_tree_refuses(self):
        self.assertIn("tree changed", self.refusal(tree="OTHER"))

    def test_non_fast_forward_refuses(self):
        self.assertIn("not an ancestor", self.refusal(ancestor=False))

    def test_push_is_fast_forward_only(self):
        runner = fake_git()
        self.assertEqual(gate.push(GOOD_LINE, "T", runner), 0)
        pushes = [c for c in runner.calls if c[0] == "push"]
        self.assertEqual(pushes, [("push", "origin", "HEAD:rewrite")])

    def test_refused_push_runs_no_push(self):
        runner = fake_git(ancestor=False)
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(gate.push(GOOD_LINE, "T", runner), 1)
        self.assertFalse([c for c in runner.calls if c[0] == "push"])


class CorpusTest(unittest.TestCase):
    def run_corpus(self, argv, problem="", lines=()):
        out, err = io.StringIO(), io.StringIO()
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(xnext, "binary_problem", return_value=problem), \
                mock.patch.object(xnext, "runner_lines", return_value=list(lines)), \
                mock.patch.object(xnext, "RESULTS", os.path.join(tmp, "corpus.json")), \
                mock.patch.object(xnext, "OUT_DIR", tmp), \
                mock.patch.object(xnext, "REASONS", os.path.join(tmp, "corpus.jsonl")), \
                mock.patch.object(xnext, "CORPUS_DIR", os.path.join(tmp, "corpus")), \
                mock.patch.object(xnext, "LAST_LOG", os.path.join(tmp, "corpus", "last.log")), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            status = xnext.cmd_corpus(argv)
            last = os.path.join(tmp, "corpus", "last.log")
            log = open(last, encoding="utf-8").read() if os.path.exists(last) else None
        return status, out.getvalue(), err.getvalue(), log

    def test_missing_or_stale_binary_fails(self):
        status, _, err, log = self.run_corpus([], problem="no build/next/charmc (run `./x next build`)")
        self.assertEqual(status, 1)
        self.assertIn("run `./x next build`", err)
        self.assertIsNone(log)

    def test_binary_problem_names_a_missing_binary(self):
        with mock.patch.object(xnext, "BINARY", "/nonexistent/charmc"):
            self.assertIn("no ", xnext.binary_problem())

    def test_binary_older_than_sources_is_stale(self):
        with tempfile.TemporaryDirectory() as tmp:
            binary, source = os.path.join(tmp, "charmc"), os.path.join(tmp, "a.charmi")
            for path, mtime in ((binary, 100), (source, 200)):
                open(path, "w").close()
                os.utime(path, (mtime, mtime))
            os.chmod(binary, 0o755)
            with mock.patch.object(xnext, "BINARY", binary), mock.patch.object(xnext, "SOURCES", tmp):
                self.assertIn("older than", xnext.binary_problem())
                os.utime(binary, (300, 300))
                self.assertEqual(xnext.binary_problem(), "")

    def test_diff_names_new_failures_and_passes(self):
        old = {"a": "pass", "b": "fail", "c": "pass", "d": "not yet supported"}
        new = {"a": "fail", "b": "pass", "c": "pass", "d": "not yet supported", "e": "pass"}
        self.assertEqual(xnext.diff_logs(old, new), (["a"], ["b", "e"]))

    def test_log_round_trips(self):
        results = {"x/y": "pass", "z": "not yet supported"}
        with tempfile.NamedTemporaryFile("w", suffix=".log") as f:
            f.write(xnext.format_log(results))
            f.flush()
            self.assertEqual(xnext.read_log(f.name), results)

    def test_run_writes_last_log_and_prints_diff(self):
        with tempfile.NamedTemporaryFile("w", suffix=".log") as old:
            old.write("pass\tt1\npass\tt2\n")
            old.flush()
            status, out, _, log = self.run_corpus(["--diff", old.name], lines=["PASS t1", "FAIL t2", "    boom"])
        self.assertEqual(status, 1)
        self.assertIn("newly failing: 1\n  t2", out)
        self.assertEqual(log, "pass\tt1\nfail\tt2\n")


if __name__ == "__main__":
    unittest.main()
