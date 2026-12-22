"""./x gate / selfhost / corpus (tools/xcli/gate.py, next.py): summary line, push guard, corpus checks and diff."""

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
from xcli import compiler as xcompiler  # noqa: E402
from xcli import compiler_gate as gate  # noqa: E402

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


BORROW_ERROR = "error[B0001]: cannot mutably borrow `plant` while it is mutably borrowed\n"


class SelfbuildTest(unittest.TestCase):
    """`./x selfbuild`: stage 1 passes only on exit 0, no diagnostic and a written binary."""

    def run_selfbuild(self, argv, status=0, log_text="", writes=True):
        with tempfile.TemporaryDirectory() as tmp:
            out = os.path.join(tmp, "selfbuild-native")
            built = []

            def fake_build(compiler, path, backend, log):
                built.append((compiler, path, backend))
                with open(log, "w", encoding="utf-8") as f:
                    f.write(log_text)
                if writes:
                    open(path, "wb").close()
                return status, 1.0

            with mock.patch.object(gate, "SELFHOST_DIR", tmp), mock.patch.object(gate, "SELFBUILD_OUT", out), \
                    mock.patch.object(gate, "build_stage", side_effect=fake_build), \
                    mock.patch.object(gate.stage0, "embed_std") as embed, \
                    mock.patch("xcli.compiler.current_binary", return_value=True), \
                    contextlib.redirect_stdout(io.StringIO()) as shown:
                code = gate.cmd_selfbuild(argv)
            return code, built, embed.called, shown.getvalue()

    def test_a_clean_build_passes(self):
        code, built, embedded, shown = self.run_selfbuild([])
        self.assertEqual(code, 0)
        self.assertEqual(built[0][0], gate.STAGE0)
        self.assertTrue(embedded)
        self.assertIn("x selfbuild: ok", shown)

    def test_a_diagnostic_on_compiler_own_code_fails_even_with_exit_zero(self):
        code, _, _, shown = self.run_selfbuild([], log_text=BORROW_ERROR)
        self.assertEqual(code, 1)
        self.assertIn(BORROW_ERROR, shown)
        self.assertIn("1 diagnostic(s)", shown)

    def test_a_warning_fails(self):
        self.assertEqual(self.run_selfbuild([], log_text="warning[X0102]: unused\n")[0], 1)

    def test_a_failed_exit_or_a_missing_binary_fails(self):
        self.assertEqual(self.run_selfbuild([], status=1)[0], 1)
        code, _, _, shown = self.run_selfbuild([], writes=False)
        self.assertEqual(code, 1)
        self.assertIn("no binary written", shown)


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
    def test_no_regressions_fails_only_for_a_case_that_passed_before(self):
        with tempfile.NamedTemporaryFile("w", suffix=".log") as old:
            old.write("pass\trun/a\nfail\trun/b\n")
            old.flush()
            still_red = self.run_corpus(["--no-regressions", old.name], lines=["PASS run/a", "FAIL run/b", "FAIL run/new"])
            regressed = self.run_corpus(["--no-regressions", old.name], lines=["FAIL run/a", "PASS run/b"])
            crashed = self.run_corpus(["--no-regressions", old.name])
        self.assertEqual((still_red[0], regressed[0], crashed[0]), (0, 1, 1))
        self.assertIn("newly failing: 1\n  run/a\n", regressed[1])

    def test_only_a_timed_out_case_gets_a_second_run(self):
        first = ["FAIL run/slow", "    program timed out after 10s", "FAIL run/hang", "    program timed out after 10s",
                 "FAIL run/wrong", "    stdout differs"]
        second = ["PASS run/slow", "FAIL run/hang", "    program timed out after 10s", "PASS run/wrong"]
        cases = xcompiler.split_cases(first)
        old = {"run/slow": "pass", "run/hang": "pass", "run/wrong": "pass"}
        with mock.patch.object(xcompiler, "runner_lines", return_value=second) as run, \
                contextlib.redirect_stdout(io.StringIO()):
            xcompiler.rerun_timeouts(cases, old, {})
        self.assertEqual(run.call_args.args[0][2:], ["-j", "1", "-k", "run/hang", "-k", "run/slow"])
        self.assertEqual(xcompiler.classify(cases), {"run/slow": "pass", "run/hang": "fail", "run/wrong": "fail"})

    def run_corpus(self, argv, problem="", lines=()):
        out, err = io.StringIO(), io.StringIO()
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(xcompiler, "binary_problem", return_value=problem), \
                mock.patch.object(xcompiler, "runner_lines", return_value=list(lines)), \
                mock.patch.object(xcompiler, "RESULTS", os.path.join(tmp, "corpus.json")), \
                mock.patch.object(xcompiler, "OUT_DIR", tmp), \
                mock.patch.object(xcompiler, "REASONS", os.path.join(tmp, "corpus.jsonl")), \
                mock.patch.object(xcompiler, "CORPUS_DIR", os.path.join(tmp, "corpus")), \
                mock.patch.object(xcompiler, "LAST_LOG", os.path.join(tmp, "corpus", "last.log")), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            status = xcompiler.cmd_corpus(argv)
            last = os.path.join(tmp, "corpus", "last.log")
            log = open(last, encoding="utf-8").read() if os.path.exists(last) else None
        return status, out.getvalue(), err.getvalue(), log

    def test_missing_or_stale_binary_fails(self):
        status, _, err, log = self.run_corpus([], problem="no build/bin/charmi (run `./x build`)")
        self.assertEqual(status, 1)
        self.assertIn("run `./x build`", err)
        self.assertIsNone(log)

    def test_binary_problem_names_a_missing_binary(self):
        with mock.patch.object(xcompiler, "BINARY", "/nonexistent/charmi"):
            self.assertIn("no ", xcompiler.binary_problem())

    def test_binary_older_than_sources_is_stale(self):
        with tempfile.TemporaryDirectory() as tmp:
            binary, source = os.path.join(tmp, "charmi"), os.path.join(tmp, "a.charmi")
            for path, mtime in ((binary, 100), (source, 200)):
                open(path, "w").close()
                os.utime(path, (mtime, mtime))
            os.chmod(binary, 0o755)
            with mock.patch.object(xcompiler, "BINARY", binary), mock.patch.object(xcompiler, "SOURCES", tmp):
                self.assertIn("older than", xcompiler.binary_problem())
                os.utime(binary, (300, 300))
                self.assertEqual(xcompiler.binary_problem(), "")

    def test_diff_names_new_failures_and_passes(self):
        old = {"a": "pass", "b": "fail", "c": "pass", "d": "not yet supported"}
        new = {"a": "fail", "b": "pass", "c": "pass", "d": "not yet supported", "e": "pass"}
        self.assertEqual(xcompiler.diff_logs(old, new), (["a"], ["b", "e"]))

    def test_log_round_trips(self):
        results = {"x/y": "pass", "z": "not yet supported"}
        with tempfile.NamedTemporaryFile("w", suffix=".log") as f:
            f.write(xcompiler.format_log(results))
            f.flush()
            self.assertEqual(xcompiler.read_log(f.name), results)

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
