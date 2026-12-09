"""./x map | outline | sym | d | doc | q | why (tools/xcli): the output stays small
and names the right line ranges."""

import contextlib
import io
import os
import subprocess
import sys
import tempfile
import textwrap
import unittest
import unittest.mock

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

sys.path.insert(0, os.path.join(ROOT, "tools"))
from xcli import common, docs, run as xrun  # noqa: E402
from xcore import docs as core_docs, nav, q, text  # noqa: E402
from xcli.__main__ import main as xmain  # noqa: E402

MODULES = (common, nav, core_docs, q, text, docs, xrun)


class Ctx:
    """The split ./x modules as one namespace: attributes are found in any of them, ROOT is set in all."""

    main = staticmethod(xmain)

    def __getattr__(self, name):
        for module in MODULES:
            if hasattr(module, name):
                return getattr(module, name)
        raise AttributeError(name)

    def __setattr__(self, name, value):
        for module in MODULES:
            if hasattr(module, name):
                setattr(module, name, value)


ctx = Ctx()

SOURCE = """\
// demo: a file for the outline test.
pub const LIMIT: u32 = 4

pub const Point = struct {
    x: i32,

    pub fn norm(self: &Self) i32 {
        self.x
    }
}

fn helper(a: i32) i32 {
    if a > 0 {
        return a
    }
    0
}

test "helper works" {
    assert(helper(1) == 1)
}
"""

DECISIONS = """\
# Design decisions

## D-001 First
one

## D-010..D-012 A range
ten to twelve

## Later notes
* **D-020 Bullet form.** twenty
* **D-021 Another.** twenty-one
"""


class CtxTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = tmp.name
        os.makedirs(os.path.join(self.root, "docs"))
        os.makedirs(os.path.join(self.root, "src"))
        self.write("src/demo.charmi", SOURCE)
        self.write("docs/decisions.md", DECISIONS)
        self.write("docs/guide.md", "# Guide\n\n## Alpha\na\n\n```\n## not a heading\n```\n\n## Beta\nb1\nb2\n")
        old = ctx.ROOT
        ctx.ROOT = self.root
        self.addCleanup(setattr, ctx, "ROOT", old)

    def write(self, rel, text):
        with open(os.path.join(self.root, rel), "w", encoding="utf-8") as f:
            f.write(text)

    def run_ctx(self, *argv):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = ctx.main(list(argv))
        return code, out.getvalue()

    def test_outline_gives_ranges_of_declarations(self):
        code, out = self.run_ctx("outline", "src/demo.charmi")
        self.assertEqual(code, 0)
        self.assertIn("4-10\tpub const Point = struct {", out)
        self.assertIn("7-9\t  pub fn norm(self: &Self) i32 {", out)
        self.assertIn("12-17\tfn helper(a: i32) i32 {", out)
        self.assertIn('19-21\ttest "helper works" {', out)
        self.assertNotIn("LIMIT", out)

    def test_outline_filter_and_constants(self):
        _, out = self.run_ctx("outline", "src/demo.charmi", "-k", "helper")
        self.assertEqual(len(out.strip().split("\n")), 3)
        _, out = self.run_ctx("outline", "src/demo.charmi", "--all")
        self.assertIn("2-2\tpub const LIMIT: u32 = 4", out)

    def test_markdown_outline_skips_fenced_headings(self):
        _, out = self.run_ctx("doc", "guide")
        self.assertIn("## Alpha", out)
        self.assertIn("## Beta", out)
        self.assertNotIn("not a heading", out)

    def test_doc_prints_one_section(self):
        code, out = self.run_ctx("doc", "guide", "beta")
        self.assertEqual(code, 0)
        self.assertIn("b1", out)
        self.assertNotIn("Alpha", out)
        code, out = self.run_ctx("doc", "guide", "missing")
        self.assertEqual(code, 1)
        self.assertIn("no heading", out)

    def test_doc_caps_a_long_section_and_names_the_rest(self):
        self.write("docs/long.md", "# Long\n" + "".join(f"line {i}\n" for i in range(50)))
        _, out = self.run_ctx("doc", "long", "long", "-n", "10")
        self.assertIn("read docs/long.md:11-", out)
        self.assertNotIn("line 20", out)

    def test_decision_by_heading_range_and_bullet(self):
        _, out = self.run_ctx("d", "D-001")
        self.assertIn("## D-001 First", out)
        self.assertNotIn("range", out)
        _, out = self.run_ctx("d", "11")
        self.assertIn("ten to twelve", out)
        _, out = self.run_ctx("d", "D-021")
        self.assertIn("twenty-one", out)
        self.assertNotIn("Bullet form", out)
        code, out = self.run_ctx("d", "999")
        self.assertEqual(code, 1)
        self.assertIn("not in docs/decisions.md", out)

    def test_decision_title_search(self):
        _, out = self.run_ctx("d", "-k", "bullet")
        self.assertIn("D-020", out)
        self.assertNotIn("D-021", out)

    def test_map_lists_files_with_their_header_line(self):
        _, out = self.run_ctx("map", "src")
        self.assertIn("src/demo.charmi\tdemo: a file for the outline test.", out)

    def test_why_finds_the_fast_lane_logs(self):
        base = os.path.join(self.root, "logs")
        fast = os.path.join(base, "queue-fast")
        os.makedirs(os.path.join(base, "queue"))
        os.makedirs(fast)
        self.write("logs/queue-fast/train-quick-tier.out", "FAIL: test_x (m.C.test_x)\nGATE FAILED quick tier\n")
        with unittest.mock.patch.dict(os.environ, {"CHARMI_GATE_LOG_DIR": base}):
            _, queue = self.run_ctx("why", "queue")
        self.assertIn("-- queue-fast/train-quick-tier.out", queue)
        self.assertIn("GATE FAILED quick tier", queue)

    def test_why_shows_only_the_failed_log(self):
        logs = os.path.join(self.root, "lane")
        os.makedirs(logs)
        self.write("lane/g-bs.log", "bootstrap: PASS (1 s)\n")
        self.write("lane/gp1.out", textwrap.dedent("""\
            FAIL     test_x: 1 failure
            ci.sh stage                result  seconds
              corpus + variants + unit FAIL    10
              fmt --check              PASS    1
            VERIFY full=1 bootstrap=0 12 s
            """))
        _, out = self.run_ctx("why", logs)
        self.assertIn("-- gp1.out", out)
        self.assertNotIn("-- g-bs.log", out)
        self.assertIn("corpus + variants + unit FAIL", out)
        self.assertIn("1\tFAIL     test_x: 1 failure", out)
        self.assertIn("latest verdict: gp1.out: VERIFY full=1", out)

    def test_todo_prints_only_open_items_under_their_heading(self):
        os.makedirs(os.path.join(self.root, "docs", "checklists"))
        self.write("docs/checklists/phase9z-demo.md", textwrap.dedent("""\
            # Demo
            ## Parser
            - [x] 1. done thing
            - [ ] 2. open thing
              with a second line
            ## Docs
            - [~] 3. partly done
            """))
        code, out = self.run_ctx("todo", "9z")
        self.assertEqual(code, 0)
        self.assertIn("2 done, 1 open", out)
        self.assertIn("4\t- [ ] 2. open thing", out)
        self.assertIn("with a second line", out)
        self.assertNotIn("partly done", out)  # `[~]` is resolved, not open
        self.assertNotIn("done thing", out)
        _, out = self.run_ctx("todo")
        self.assertIn("2 done    1 open  docs/checklists/phase9z-demo.md", out)

    def test_todo_skips_the_archive_but_finds_its_files_by_name(self):
        os.makedirs(os.path.join(self.root, "docs", "checklists", "archive"))
        self.write("docs/checklists/archive/phase8q-old.md", "# Old\n- [ ] 1. superseded\n")
        self.write("docs/checklists/phase9z-demo.md", "# Demo\n- [ ] 1. open\n")
        _, out = self.run_ctx("todo")
        self.assertNotIn("phase8q", out)
        self.assertIn("phase9z-demo.md", out)
        _, out = self.run_ctx("todo", "8q")
        self.assertIn("docs/checklists/archive/phase8q-old.md: 0 done, 1 open", out)

    def names_fixture(self):
        self.write("src/names.py", "def alpha():\n    pass\n\n\ndef beta():\n    alpha()\n\n\nclass Gamma:\n    pass\n")
        self.git("init", "-q")
        self.commit_all("init")

    def test_sym_and_uses_take_several_names_then_paths(self):
        self.names_fixture()
        code, out = self.run_ctx("sym", "alpha", "beta", "Gamma", "src/names.py")
        self.assertEqual(code, 0)
        self.assertEqual([line for line in out.splitlines() if line in ("== alpha", "== beta", "== Gamma")],
                         ["== alpha", "== beta", "== Gamma"])
        self.assertLess(out.index("def alpha"), out.index("def beta"))
        self.assertLess(out.index("def beta"), out.index("class Gamma"))
        _, out = self.run_ctx("uses", "alpha", "beta", "src/names.py")
        self.assertIn("== alpha", out)
        self.assertIn("== beta", out)

    def test_a_name_equal_to_no_file_is_a_name_and_a_missing_path_is_still_an_error(self):
        self.names_fixture()
        code, out = self.run_ctx("sym", "alpha", "nosuchthing")
        self.assertEqual(code, 1)
        self.assertIn("def alpha", out)
        self.assertIn("no definition of `nosuchthing`", out)
        with self.assertRaises(SystemExit):
            self.run_ctx("sym", "alpha", "src/missing.py")

    def test_a_single_name_prints_no_block_header(self):
        self.names_fixture()
        _, out = self.run_ctx("sym", "alpha", "src/names.py")
        self.assertNotIn("== alpha", out)

    def test_todo_k_matches_headings_and_prints_their_open_items(self):
        os.makedirs(os.path.join(self.root, "docs", "checklists"))
        self.write("docs/checklists/w9-lanes.md", textwrap.dedent("""\
            # Plan
            ## lane-one
            - [ ] 1. first open
            - [x] 2. done
            ### sub part
            - [ ] 3. nested open
            ## lane-two
            - [ ] 4. second open
            """))
        _, out = self.run_ctx("todo", "w9", "-k", "lane-one")
        self.assertIn("first open", out)
        self.assertIn("nested open", out)
        self.assertNotIn("second open", out)
        self.assertNotIn("done", out.split("\n", 1)[1])
        _, out = self.run_ctx("todo", "w9", "-k", "second")
        self.assertNotIn("first open", out)

    def test_todo_without_k_counts_per_heading_over_the_threshold(self):
        os.makedirs(os.path.join(self.root, "docs", "checklists"))
        rows = "".join(f"- [ ] item {n}\n" for n in range(docs.TODO_LISTING_LIMIT))
        self.write("docs/checklists/w9-big.md", f"# Plan\n## lane-a\n{rows}## lane-b\n- [ ] one more\n")
        _, out = self.run_ctx("todo", "w9-big")
        self.assertNotIn("item 3", out)
        self.assertIn(f"{docs.TODO_LISTING_LIMIT:4} open  2-{docs.TODO_LISTING_LIMIT + 2}\t## lane-a", out)
        self.assertIn("   1 open", out)
        self.assertTrue(out.rstrip().endswith("narrow with -k HEADING"))
        _, out = self.run_ctx("todo", "w9-big", "-k", "lane-b")
        self.assertIn("one more", out)

    def test_enclosing_names_the_innermost_declaration(self):
        entries = ctx.entries_of("demo.charmi", SOURCE.split("\n"), consts=True)
        self.assertEqual(ctx.enclosing_label(entries, 8), "[norm 7-9] ")
        self.assertEqual(ctx.enclosing_label(entries, 5), "[Point 4-10] ")
        self.assertEqual(ctx.enclosing_label(entries, 14), "[helper 12-17] ")
        self.assertEqual(ctx.enclosing_label(entries, 11), "")

    def rev_fixture(self):
        """A repository whose HEAD~1 (tagged old) differs from the working tree: the --rev options must see the old one."""
        self.names_fixture()
        self.write("docs/decisions.md", "# Decisions\n\n* **D-7. Old choice.**\n  body line\n")
        os.makedirs(os.path.join(self.root, "docs", "decisions", "unassigned"))
        self.write("docs/decisions/unassigned/note.md", "# note\nrelates to D-9 pending\n")
        self.commit_all("old")
        self.git("tag", "old")
        self.write("src/names.py", "def renamed():\n    pass\n")
        self.write("docs/decisions.md", "# Decisions\n\n* **D-8. New choice.**\n")
        self.commit_all("new")

    def test_rev_reads_the_object_store_in_grep_outline_at_and_d(self):
        self.rev_fixture()
        _, out = self.run_ctx("grep", "alpha", "src", "--rev", "old")
        self.assertIn("src/names.py (2)", out)
        self.assertIn("def alpha", out)
        code, out = self.run_ctx("grep", "alpha", "src")
        self.assertEqual(code, 1)
        _, out = self.run_ctx("outline", "src/names.py", "--rev", "old")
        self.assertIn("== src/names.py@old", out)
        self.assertIn("def beta", out)
        _, out = self.run_ctx("at", "src/names.py:6", "--rev", "old")
        self.assertIn("src/names.py@old", out)
        self.assertIn("alpha()", out)
        _, out = self.run_ctx("at", "src/names.py@HEAD:1", "--rev", "old")  # an explicit @REV wins
        self.assertIn("renamed", out)
        code, out = self.run_ctx("d", "D-7", "--rev", "old")
        self.assertEqual(code, 0)
        self.assertIn("== docs/decisions.md@old:3-3", out)
        self.assertIn("Old choice", out)
        self.assertEqual(self.run_ctx("d", "D-7")[0], 1)
        _, out = self.run_ctx("d", "-k", "Old", "--rev", "old")
        self.assertIn("Old choice", out)
        code, out = self.run_ctx("d", "D-9", "--rev", "old")  # only an unassigned note mentions it
        self.assertEqual(code, 1)
        self.assertIn("docs/decisions/unassigned/note.md:2:", out)

    def test_rev_with_an_unknown_revision_or_file_is_one_error_line(self):
        self.rev_fixture()
        with self.assertRaises(SystemExit) as raised:
            self.run_ctx("outline", "src/names.py", "--rev", "nope")
        self.assertIn("nope", str(raised.exception))

    def test_failure_lines_are_deduplicated(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            ctx.print_failures([f"FAIL test_{i}" for i in range(50)] + ["error: other"], 5, "log")
        self.assertEqual(out.getvalue(), "1\tFAIL test_0\n51\terror: other\n")

    def test_an_x_test_refusal_is_a_failure_line(self):
        # train 14's spot checks failed on `x test: no std module ...` alone, and `./x why` showed nothing
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            ctx.print_failures(["$ ./x test std.diagnostics", "x test: no std module std.diagnostics", "x test: unittest passed"], 5, "log")
        self.assertEqual(out.getvalue(), "2\tx test: no std module std.diagnostics\n")

    def git(self, *argv):
        subprocess.run(["git", "-C", self.root, "-c", "user.name=t", "-c", "user.email=t@t", *argv], check=True,
                       capture_output=True)

    def commit_all(self, message):
        self.git("add", "-A")
        self.git("commit", "-q", "-m", message)

    def set_env(self, name, value):
        old = os.environ.get(name)
        if value is None:
            os.environ.pop(name, None)
        else:
            os.environ[name] = value
        self.addCleanup(lambda: os.environ.pop(name, None) if old is None else os.environ.__setitem__(name, old))

    def test_q_logs_go_to_the_repository_root_from_any_directory(self):
        self.set_env("CHARMI_Q_DIR", None)
        cwd = os.getcwd()
        self.addCleanup(os.chdir, cwd)
        os.chdir(os.path.join(self.root, "src"))
        self.assertEqual(os.path.realpath(ctx.q_log_dir()), os.path.realpath(os.path.join(self.root, "build", "q")))

    def test_q_failure_block_lines_are_capped_like_other_output(self):
        log = ["noise"] * 50 + ["FAIL: test_a (m.T)", "- " + "x" * 700, "+ " + "y" * 700, "AssertionError: differ"]
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            ctx.print_log_report(log, 1, "x.log")
        self.assertLessEqual(max(len(row) for row in out.getvalue().splitlines()), ctx.TEXT_WIDTH + 8)
        self.assertIn("AssertionError: differ", out.getvalue())

    def test_q_prints_the_first_failure_block(self):
        log = ["noise"] * 50 + ["=" * 70, "FAIL: test_a (m.T)", "Traceback (most recent call last):",
                                "  File x, line 1", "AssertionError: 1 != 2", "=" * 70, "FAIL: test_b (m.T)", "later"]
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            ctx.print_log_report(log, 1, "x.log")
        text = out.getvalue()
        self.assertIn("-- first failure (line 52)", text)
        self.assertIn("\n  File x, line 1\n", text)
        block = text.split("-- first failure")[1].split("-- last")[0]
        self.assertNotIn("test_b", block)

    def test_q_first_failure_block_for_a_compiler_diagnostic(self):
        log = ["ok"] * 30 + ["error[E0100]: bad thing", " --> a.charmi:3:4", "  |", "3 | let x", "  |     ^ here"] + ["ok"] * 30
        self.assertEqual(ctx.failure_block(log, 30, 3), log[30:33])
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            ctx.print_first_failure(log)
        self.assertIn("3 | let x", out.getvalue())

    def test_q_last_shows_the_newest_log_and_a_matching_block(self):
        logs = os.path.join(self.root, "qlogs")
        os.makedirs(logs)
        self.set_env("CHARMI_Q_DIR", logs)
        for name, text in (("1-old.log", "old\n"), ("2-new.log", "a\nneedle here\nafter\n")):
            with open(os.path.join(logs, name), "w", encoding="utf-8") as f:
                f.write(text)
        os.utime(os.path.join(logs, "1-old.log"), (1, 1))
        code, out = self.run_ctx("q", "--last")
        self.assertEqual(code, 0)
        self.assertIn("2-new.log", out)
        code, out = self.run_ctx("q", "--last", "-k", "NEEDLE")
        self.assertIn("-- first match (line 2)\nneedle here\nafter", out)
        code, out = self.run_ctx("q", "--last", "-k", "absent")
        self.assertEqual(code, 1)

    def test_q_last_k_lists_every_matching_line(self):
        logs = os.path.join(self.root, "qlogs")
        os.makedirs(logs)
        self.set_env("CHARMI_Q_DIR", logs)
        with open(os.path.join(logs, "1-a.log"), "w", encoding="utf-8") as f:
            f.write("a\nneedle one\nb\nneedle two\nc\n")
        code, out = self.run_ctx("q", "--last", "-k", "needle")
        self.assertEqual(code, 0)
        self.assertIn("-- 2 matching lines\n2: needle one\n4: needle two\n-- first match (line 2)", out)

    def test_grep_groups_hits_by_file_with_their_declaration(self):
        self.write("src/other.charmi", "fn other() i32 {\n    helper(2)\n}\n")
        self.git("init", "-q")
        self.commit_all("init")
        code, out = self.run_ctx("grep", "helper\\(", "src")
        self.assertEqual(code, 0)
        self.assertIn("3 hits in 2 files", out)
        self.assertIn("[other 1-3] ", out)
        self.assertIn("[helper 12-17] ", out)
        self.assertIn("[helper works 19-21] ", out)
        code, out = self.run_ctx("grep", "nomatchanywhere", "src")
        self.assertEqual(code, 1)

    def calls_fixture(self):
        self.write("src/names.py", "def alpha():\n    pass\n\n\ndef beta():\n    alpha()\n\n\ndef gamma():\n    alpha()\n    beta()\n")
        self.git("init", "-q")
        self.commit_all("init")

    def test_grep_at_prints_the_first_declarations_hit(self):
        self.calls_fixture()
        code, out = self.run_ctx("grep", "alpha\\(", "src/names.py", "--at", "1")
        self.assertEqual(code, 0)
        self.assertIn("== src/names.py:1-2", out)
        self.assertNotIn("== src/names.py:5-6", out)
        _, out = self.run_ctx("grep", "--at", "alpha\\(", "src/names.py")  # a bare --at takes the default, 3
        self.assertIn("== src/names.py:5-6", out)
        self.assertIn("== src/names.py:9-11", out)

    def test_grep_repeated_e_gives_one_block_per_pattern(self):
        self.calls_fixture()
        for argv in (("-e", "alpha\\(", "-e", "beta\\(", "src"), ("alpha\\(", "-e", "beta\\(", "src")):
            code, out = self.run_ctx("grep", *argv)
            self.assertEqual(code, 0)
            self.assertIn("== alpha\\(\n3 hits in 1 files", out)
            self.assertIn("== beta\\(\n2 hits in 1 files", out)
        code, out = self.run_ctx("grep", "-e", "alpha\\(", "-e", "nothingmatches", "src")
        self.assertEqual(code, 0)  # fails only when every pattern misses
        self.assertIn("no match of `nothingmatches`", out)

    def test_grep_no_match_names_the_closest_identifiers(self):
        self.calls_fixture()
        code, out = self.run_ctx("grep", "alpah", "src")
        self.assertEqual(code, 1)
        self.assertIn("closest names: alpha", out)

    def test_find_gives_definition_and_uses_per_name(self):
        self.calls_fixture()
        with unittest.mock.patch("xcli.code.pick_compiler", return_value=("", False)):
            code, out = self.run_ctx("find", "alpha", "beta", "src")
        self.assertEqual(code, 0)
        self.assertLess(out.index("== alpha"), out.index("== beta"))
        self.assertIn("src/names.py:1-2\n  def alpha():", out)
        self.assertIn("(declaration text only", out)
        self.assertIn("-- uses\n3 hits in 1 files", out)
        self.assertIn("[gamma 9-11] alpha()", out)

    def test_grep_k_keeps_hits_whose_line_or_declaration_matches(self):
        self.write("src/k.charmi", "fn alpha() {\n    marker(1)\n}\nfn beta() {\n    marker(2)\n    other\n}\n")
        self.git("init", "-q")
        self.commit_all("init")
        code, out = self.run_ctx("grep", "marker", "src/k.charmi", "-k", "beta")
        self.assertEqual(code, 0)
        self.assertIn("1 hits in 1 files", out)
        self.assertIn("marker(2)", out)
        self.assertNotIn("marker(1)", out)
        _, out = self.run_ctx("grep", "marker", "src/k.charmi", "-k", r"\(1\)")
        self.assertIn("marker(1)", out)
        self.assertNotIn("marker(2)", out)
        code, out = self.run_ctx("grep", "marker", "src/k.charmi", "-k", "zzz")
        self.assertEqual(code, 1)

    def test_grep_caps_hits_and_counts_the_rest(self):
        self.write("src/many.charmi", "".join(f"fn f{i}() {{\n    marker\n}}\n" for i in range(ctx.MAX_USES + 20)))
        self.write("src/few.charmi", "fn g() {\n    marker\n}\n")
        self.git("init", "-q")
        self.commit_all("init")
        _, out = self.run_ctx("grep", "marker", "src")
        self.assertIn(f"{ctx.MAX_USES + 21} hits in 2 files", out)
        self.assertIn("more in: src/few.charmi (1)", out)
        self.assertLessEqual(len(out.splitlines()), ctx.MAX_USES + 5)

    def grep_fixture(self):
        self.write("src/a.charmi", "fn a() {\n    foo.bar(1)\n    foobar\n    FOO\n}\n")
        self.write("src/b.charmi", "fn b() {\n    foo\n}\n")
        self.git("init", "-q")
        self.commit_all("init")

    def test_grep_fixed_string_does_not_treat_regex_characters_specially(self):
        self.grep_fixture()
        code, out = self.run_ctx("grep", "-F", "foo.bar(", "src")
        self.assertEqual(code, 0)
        self.assertIn("1 hits in 1 files", out)

    def test_grep_names_and_files_are_aliases_of_l(self):
        self.grep_fixture()
        _, listed = self.run_ctx("grep", "-l", "foo", "src")
        for alias in ("--names", "--files"):
            self.assertEqual(self.run_ctx("grep", "foo", "src", alias)[1], listed)

    def test_an_unknown_grep_flag_is_one_line_ending_with_the_flag_list(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err), self.assertRaises(SystemExit):
            ctx.main(["grep", "foo", "src", "--bogus"])
        text = err.getvalue()
        self.assertEqual(len(text.splitlines()), 1)
        self.assertNotIn("usage:", text)
        self.assertIn("unrecognized arguments: --bogus", text)
        self.assertIn("flags: ", text)
        self.assertIn("-l/--files-only/--files/--names", text.rsplit("flags: ", 1)[1])

    def test_d_full_lifts_the_line_cap_and_the_tail_names_it(self):
        body = "".join(f"line {n}\n" for n in range(60))
        self.write("docs/decisions.md", "# Design decisions\n\n## D-001 Long\n" + body)
        _, capped = self.run_ctx("d", "D-001")
        self.assertIn("more lines: read docs/decisions.md:", capped)
        self.assertIn("--full", capped)
        _, full = self.run_ctx("d", "D-001", "--full")
        self.assertIn("line 59", full)
        self.assertNotIn("more lines", full)

    def test_grep_ignore_case_matches_other_cases(self):
        self.grep_fixture()
        _, out = self.run_ctx("grep", "-i", "-w", "foo", "src")
        self.assertIn("3 hits", out)

    def test_grep_word_skips_longer_identifiers(self):
        self.grep_fixture()
        _, out = self.run_ctx("grep", "foo", "src")
        self.assertIn("3 hits", out)
        _, out = self.run_ctx("grep", "-w", "foo", "src")
        self.assertIn("2 hits", out)

    def test_grep_files_only_prints_names_without_hit_text(self):
        self.grep_fixture()
        code, out = self.run_ctx("grep", "-l", "foo", "src")
        self.assertEqual(code, 0)
        self.assertEqual(out.splitlines(), ["src/a.charmi", "src/b.charmi"])

    def test_grep_count_prints_names_with_hit_counts(self):
        self.grep_fixture()
        code, out = self.run_ctx("grep", "-c", "foo", "src")
        self.assertEqual(code, 0)
        self.assertEqual(out.splitlines(), ["src/a.charmi\t2", "src/b.charmi\t1"])
        code, _ = self.run_ctx("grep", "-c", "absent", "src")
        self.assertEqual(code, 1)

    def test_grep_files_only_with_no_hits_says_no_match_and_fails(self):
        self.grep_fixture()
        code, out = self.run_ctx("grep", "-l", "absent", "src")
        self.assertEqual(code, 1)
        self.assertEqual(out, "no match of `absent` under src\n")

    def test_grep_files_only_and_count_together_mean_count(self):
        self.grep_fixture()
        both = self.run_ctx("grep", "-l", "-c", "foo", "src")
        self.assertEqual(both, self.run_ctx("grep", "-c", "foo", "src"))
        self.assertEqual(both[0], 0)

    def test_grep_max_caps_the_hits_and_counts_the_rest(self):
        self.grep_fixture()
        self.write("src/notes.md", "foo notes\n")
        self.git("add", ".")
        self.commit_all("more")
        _, out = self.run_ctx("grep", "foo", "src", "-m", "1")
        self.assertIn("4 hits in 3 files", out)
        self.assertIn("+1 more in src/a.charmi", out)
        self.assertIn("(2 more in: ", out)
        _, out = self.run_ctx("grep", "foo", "src", "--max", "50")
        self.assertNotIn("more in", out)
        _, out = self.run_ctx("grep", "foo", "src", "-m", "1", "--include", "*.charmi")
        self.assertIn("3 hits in 2 files", out)
        self.assertIn("+1 more in src/a.charmi", out)
        self.assertIn("(1 more in: src/b.charmi (1)", out)

    def test_grep_include_and_exclude_globs_narrow_the_paths(self):
        self.grep_fixture()
        self.write("src/notes.md", "foo notes\n")
        os.makedirs(os.path.join(self.root, "src", "sub"))
        self.write("src/sub/c.charmi", "fn c() {\n    foo\n}\n")
        self.git("add", ".")
        self.commit_all("more")
        _, out = self.run_ctx("grep", "-l", "foo", "src", "--include", "*.md")
        self.assertEqual(out.splitlines(), ["src/notes.md"])
        _, out = self.run_ctx("grep", "-l", "foo", "src", "--include=*.charmi", "--exclude=b.*")
        self.assertEqual(out.splitlines(), ["src/a.charmi", "src/sub/c.charmi"])
        _, out = self.run_ctx("grep", "-l", "foo", "src", "--exclude", "*.md", "--exclude", "sub/*")
        self.assertEqual(out.splitlines(), ["src/a.charmi", "src/b.charmi"])
        _, out = self.run_ctx("grep", "-l", "foo", "src", "--exclude", "sub")
        self.assertEqual(out.splitlines(), ["src/a.charmi", "src/b.charmi", "src/notes.md"])
        _, out = self.run_ctx("grep", "-l", "foo", "src/a.charmi", "--include", "*.md")
        self.assertEqual(out.splitlines(), ["src/a.charmi"])
        _, out = self.run_ctx("grep", "-l", "foo", ":(glob)src/*.charmi", "--include", "*.md")
        self.assertEqual(out.splitlines(), ["src/a.charmi", "src/b.charmi"])
        code, _ = self.run_ctx("grep", "-l", "foo", "src", "--include", "*.rs")
        self.assertEqual(code, 1)

    def test_grep_accepts_flags_that_are_already_its_behaviour(self):
        self.grep_fixture()
        plain = self.run_ctx("grep", "foo", "src")
        self.assertEqual(plain[0], 0)
        for flag in ("-n", "-r", "-R", "-E", "-H"):
            with self.subTest(flag=flag):
                self.assertEqual(self.run_ctx("grep", flag, "foo", "src"), plain)

    def test_sym_and_uses_default_to_every_tracked_source_file(self):
        os.makedirs(os.path.join(self.root, "tools", "x"))
        os.makedirs(os.path.join(self.root, "scripts", "deep"))
        self.write("tools/x/helper.py", "def special_helper(a):\n    return a\n")
        self.write("scripts/deep/tool.charmi", "fn special_helper2() {\n    special_helper(1)\n}\n")
        self.git("init", "-q")
        self.commit_all("init")
        code, out = self.run_ctx("sym", "special_helper")
        self.assertEqual(code, 0)
        self.assertIn("def special_helper(a)", out)
        code, out = self.run_ctx("sym", "special_helper2")
        self.assertEqual(code, 0)
        self.assertIn("scripts/deep/tool.charmi", out)
        _, out = self.run_ctx("uses", "special_helper")
        self.assertIn("tools/x/helper.py", out)
        self.assertIn("scripts/deep/tool.charmi", out)
        code, out = self.run_ctx("sym", "special_helper", "scripts")
        self.assertEqual(code, 1)
        self.assertIn("no definition", out)

    def test_why_prints_the_blocks_of_the_first_two_distinct_failures(self):
        logs = os.path.join(self.root, "lane")
        os.makedirs(logs)
        self.write("lane/gp2.out", textwrap.dedent("""\
            FAIL: test_alpha (tests.unit.test_a.A)
            ----------------------------------------------------------------------
            Traceback (most recent call last):
              File "t.py", line 3, in test_alpha
            AssertionError: 1 != 2
            ======================================================================
            FAIL: test_beta (tests.unit.test_b.B)
            ----------------------------------------------------------------------
            Traceback (most recent call last):
              File "t.py", line 9, in test_beta
            AssertionError: beta broke
            ======================================================================
            FAIL: test_gamma (tests.unit.test_c.C)
            AssertionError: gamma broke
            VERIFY full=1 bootstrap=0 12 s
            """))
        _, out = self.run_ctx("why", logs)
        self.assertIn("AssertionError: 1 != 2", out)
        self.assertIn("AssertionError: beta broke", out)
        self.assertEqual(out.count("-- failure (line"), 2)

    GATE_LOG = textwrap.dedent("""\
        ==== ci.sh: alpha (5 s, exit 1) ====
        FAIL: test_one (tests.unit.test_a.A)
        AssertionError: 12 != 2
        ==== ci.sh: beta (6 s, exit 1) ====
        FAIL: test_one (tests.unit.test_a.A)
        AssertionError: 99 != 2
        ==== ci.sh: gamma (7 s, exit 1) ====
        FAIL: test_other (tests.unit.test_g.G)
        AssertionError: gamma only
        ==== ci.sh: delta (1 s, exit 0) ====
        all fine
        ci.sh stage   result  seconds
          alpha       FAIL    5
          beta        FAIL    6
          gamma       FAIL    7
          delta       PASS    1
        """)

    def why_gate_log(self, *args):
        os.makedirs(os.path.join(self.root, "lane"), exist_ok=True)
        self.write("lane/g.log", self.GATE_LOG)
        return self.run_ctx("why", os.path.join(self.root, "lane"), *args)[1]

    def test_why_groups_failures_by_stage_and_prints_a_shared_first_error_once(self):
        out = self.why_gate_log()
        self.assertIn("-- alpha (lines 1-3)", out)
        self.assertIn("-- gamma (lines 7-9)", out)
        self.assertNotIn("-- delta", out)
        self.assertEqual(out.count("AssertionError: 12 != 2"), 1)
        self.assertIn("also the first error of: beta", out)
        self.assertIn("same as in alpha", out)
        self.assertIn("AssertionError: gamma only", out)

    def test_why_k_finds_compiler_diagnostic_blocks_next_to_unittest_failures(self):
        os.makedirs(os.path.join(self.root, "lane"))
        self.write("lane/g.log", "==== ci.sh: only (3 s, exit 1) ====\nerror[T0404]: missing field `zork`\n  --> a.charmi:1\nFAIL: test_x (m.C)\nboom\nci.sh stage  result  seconds\n  only  FAIL  3\n")
        out = self.run_ctx("why", os.path.join(self.root, "lane"), "-k", "zork")[1]
        self.assertIn("-- match (line 2)", out)
        self.assertEqual(out.count("-- match"), 1)
        self.assertIn("no failure block matches", self.run_ctx("why", os.path.join(self.root, "lane"), "-k", "qqq")[1])

    def test_why_keeps_the_summary_table_out_of_the_last_stage_and_reads_suffixed_rows(self):
        os.makedirs(os.path.join(self.root, "lane"))
        self.write("lane/g.log", "==== ci.sh: only (3 s, exit 1) ====\nFAIL: test_x (m.C)\nboom\n\nci.sh stage  result  seconds\n"
                   "  only        FAIL    3 host1\n  fine        PASS    ?\n")
        out = self.run_ctx("why", os.path.join(self.root, "lane"))[1]
        self.assertIn("-- only (lines 1-4)", out)

    def test_why_stage_prints_one_stage_and_k_selects_blocks(self):
        out = self.why_gate_log("--stage", "gamma")
        self.assertIn("-- gamma (lines 7-9)", out)
        self.assertIn("AssertionError: gamma only", out)
        self.assertNotIn("-- alpha (", out)
        out = self.why_gate_log("-k", "gamma only")
        self.assertEqual(out.count("-- match"), 1)
        self.assertIn("test_other", out)
        out = self.why_gate_log("--stage", "alpha", "-k", "gamma")
        self.assertNotIn("-- match", out)
        self.assertIn("no stage name contains", self.why_gate_log("--stage", "zzz"))

    def test_grep_files_only_lists_the_file_with_most_hits_first(self):
        self.write("src/few.charmi", "foo\n")
        self.write("src/many.charmi", "foo\nfoo\nfoo\n")
        self.git("init", "-q")
        self.commit_all("init")
        _, out = self.run_ctx("grep", "-l", "foo", "src")
        self.assertEqual(out.splitlines(), ["src/many.charmi", "src/few.charmi"])

    def test_changed_lists_files_counts_and_touched_declarations(self):
        self.git("init", "-q")
        self.commit_all("base")
        base = subprocess.run(["git", "-C", self.root, "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
        self.write("src/demo.charmi", SOURCE.replace("self.x\n", "self.x + 1\n"))
        self.write("docs/new.md", "# New\n\nbody\n")
        self.commit_all("edit")
        code, out = self.run_ctx("changed", base)
        self.assertEqual(code, 0)
        self.assertIn("2 files changed since", out)
        self.assertIn("src/demo.charmi\t+1 -1", out)
        self.assertIn("  7-9\tpub fn norm(self: &Self) i32 {", out)
        self.assertNotIn("12-17", out)
        self.assertIn("docs/new.md\t+3 -0", out)
        code, out = self.run_ctx("changed", "deadbeef00")
        self.assertEqual(code, 1)
        self.assertIn("no base commit", out)

    def head(self):
        return subprocess.run(["git", "-C", self.root, "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()

    def test_changed_diff_groups_hunks_by_declaration_and_k_filters(self):
        self.git("init", "-q")
        self.commit_all("base")
        base = self.head()
        self.write("src/demo.charmi", SOURCE.replace("self.x\n", "self.x + 1\n").replace("a > 0", "a > 1"))
        self.commit_all("edit")
        code, out = self.run_ctx("changed", base, "--diff")
        self.assertEqual(code, 0)
        self.assertIn("== src/demo.charmi:7-9\tpub fn norm(self: &Self) i32 {", out)
        self.assertIn("-        self.x\n+        self.x + 1", out)
        self.assertIn("@@ -8 +8 @@", out)
        self.assertIn("== src/demo.charmi:12-17\tfn helper(a: i32) i32 {", out)
        _, out = self.run_ctx("changed", base, "src", "--diff", "-k", "helper")
        self.assertIn("a > 1", out)
        self.assertNotIn("self.x + 1", out)
        _, out = self.run_ctx("changed", base, "--diff", "-k", "nothing")
        self.assertIn("no changed declarations", out)

    def test_changed_diff_caps_declarations_and_names_the_rest(self):
        funcs = "".join(f"fn f{i}() i32 {{\n    {i}\n}}\n\n" for i in range(40))
        self.write("src/many.charmi", funcs)
        self.git("init", "-q")
        self.commit_all("base")
        base = self.head()
        self.write("src/many.charmi", funcs.replace("\n    ", "\n    1 + "))
        self.commit_all("edit")
        _, out = self.run_ctx("changed", base, "--diff")
        self.assertLess(len(out.splitlines()), 160)
        self.assertRegex(out, r"\(\d+ more declarations: narrow with -k")

    def test_at_reads_a_file_as_of_a_revision(self):
        self.git("init", "-q")
        self.commit_all("base")
        base = self.head()
        self.write("src/demo.charmi", SOURCE.replace("self.x\n", "self.x + 1\n"))
        self.commit_all("edit")
        code, out = self.run_ctx("at", f"src/demo.charmi@{base}:8", f"src/demo.charmi@{base}:7-8")
        self.assertEqual(code, 0)
        self.assertIn(f"== src/demo.charmi@{base}:7-9\n7\t    pub fn norm", out)
        self.assertIn("8\t        self.x\n", out)
        self.assertNotIn("self.x + 1", out)
        self.assertIn(f"== src/demo.charmi@{base}:7-8", out)
        with self.assertRaises(SystemExit):
            self.run_ctx("at", "src/demo.charmi@deadbeef00:3")
        with self.assertRaises(SystemExit):
            self.run_ctx("at", f"src/none.charmi@{base}:3")

    def test_changed_follows_renames_and_paths_with_spaces(self):
        self.write("src/old name.charmi", SOURCE)
        self.git("init", "-q")
        self.commit_all("base")
        base = subprocess.run(["git", "-C", self.root, "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
        self.git("mv", "src/old name.charmi", "src/new name.charmi")
        self.write("src/new name.charmi", SOURCE.replace("a > 0", "a > 1"))
        self.commit_all("rename")
        _, out = self.run_ctx("changed", base)
        self.assertIn("src/new name.charmi\t+21 -0", out)
        self.assertIn("12-17\tfn helper(a: i32) i32 {", out)

    def test_q_first_failure_prefers_a_test_header_over_an_earlier_traceback(self):
        log = ["ok"] * 45 + ["Traceback (most recent call last):", "x"] + ["ok"] * 5 + ["FAIL: test_real (m.T)", "boom"] + ["ok"] * 20
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            ctx.print_first_failure(log)
        self.assertIn("(line 53)\nFAIL: test_real", out.getvalue())

    BACKLOG = (
        "- stray preamble item\n"            # 1
        "\n"
        "# Backlog\n"                        # 3
        "\n"
        "## Parser\n"                        # 5
        "- first item, short\n"              # 6
        "  continued here\n"                 # 7
        "\n"
        "  more continuation\n"             # 9
        "* second item\n"                    # 10
        "```\n"
        "- not an item in a fence\n"
        "```\n"
        "1. numbered item\n"                 # 14
        "\n"
        "## Empty\n"                         # 16
        "prose only\n"
        "\n"
        "## Sema\n"                          # 19
        "- " + "long " * 40 + "\n"           # 20
    )

    def test_fence_closes_only_with_its_own_marker_and_length(self):
        text = "# T\n\n````\n```\n## in four\n~~~\n## in tilde\n````\n\n~~~\n```\n## in tilde two\n~~~\n\n## Real\n"
        self.write("docs/fences.md", text)
        _, out = self.run_ctx("doc", "fences")
        self.assertIn("## Real", out)
        for hidden in ("in four", "in tilde"):
            self.assertNotIn(hidden, out)

    def test_doc_items_lists_top_level_items_under_their_headings(self):
        self.write("docs/backlog.md", self.BACKLOG)
        code, out = self.run_ctx("doc", "backlog", "--items")
        rows = out.splitlines()
        self.assertEqual(code, 0)
        self.assertEqual(rows[1], "1-1\t- stray preamble item")
        self.assertIn("5-15\t  ## Parser", rows)
        self.assertIn("6-9\t    - first item, short", rows)
        self.assertIn("10-10\t    * second item", rows)
        self.assertIn("14-14\t    1. numbered item", rows)
        self.assertNotIn("fence", out)
        self.assertNotIn("Empty", out)
        long_row = next(r for r in rows if r.startswith("20-20"))
        self.assertTrue(long_row.endswith("..."))
        code, out = self.run_ctx("doc", "backlog", "sema", "--items")
        self.assertEqual(code, 0)
        self.assertNotIn("first item", out)
        self.assertIn("20-20", out)

    def test_doc_k_filters_the_heading_listing_and_the_items(self):
        self.write("docs/backlog.md", self.BACKLOG)
        code, out = self.run_ctx("doc", "backlog", "-k", "^pars|SEMA")
        self.assertEqual(code, 0)
        self.assertIn("5-15\t  ## Parser", out.splitlines())
        self.assertNotIn("Empty", out)
        code, out = self.run_ctx("doc", "backlog", "-k", "numbered", "--items")
        self.assertEqual(code, 0)
        self.assertEqual(out.splitlines()[1:], ["5-15\t  ## Parser", "14-14\t    1. numbered item"])
        self.assertEqual(self.run_ctx("doc", "backlog", "-k", "nothing matches")[0], 1)
        with self.assertRaises(SystemExit):
            self.run_ctx("doc", "backlog", "-k", "")
        self.assertEqual(self.run_ctx("doc", "backlog", "-k", "nothing", "--items")[0], 1)

    def test_doc_lead_prints_each_heading_with_its_first_lines(self):
        self.write("docs/backlog.md", self.BACKLOG)
        _, out = self.run_ctx("doc", "backlog", "--lead", "1")
        self.assertIn("5-15\t  ## Parser\n6-6\t    - first item, short\n", out)
        self.assertIn("17-17\t    prose only", out)
        self.assertNotIn("continued here", out)
        _, out = self.run_ctx("doc", "backlog", "parser", "--lead", "2")
        self.assertIn("continued here", out)
        self.assertNotIn("Sema", out)

    def test_decision_default_cap_names_the_rest(self):
        body = "".join(f"line {i}\n" for i in range(60))
        self.write("docs/decisions.md", "# D\n\n## D-001 Long\n" + body)
        _, out = self.run_ctx("d", "1")
        self.assertIn("(22 more lines: read docs/decisions.md:43-64; or rerun with --full)", out)
        self.assertNotIn("line 50", out)
        _, out = self.run_ctx("d", "1", "-n", "100")
        self.assertIn("line 59", out)

    def test_try_accepts_a_file_with_or_without_a_mode(self):
        seen = []
        self.addCleanup(setattr, ctx, "cmd_try", ctx.cmd_try)
        ctx.cmd_try = lambda args: seen.append((args.mode, args.file)) or 0
        for argv in (["a.charmi"], ["check", "a.charmi"], [], ["check"], ["-"]):
            self.run_ctx("try", *argv)
        self.assertEqual(seen, [("run", "a.charmi"), ("check", "a.charmi"), ("run", None), ("check", None), ("run", "-")])

    def test_decision_range_prints_a_shared_heading_once_and_skips_unassigned_ids(self):
        code, out = self.run_ctx("d", "D-010..D-012")
        self.assertEqual(code, 0)
        self.assertEqual(out.count("## D-010..D-012 A range"), 1)
        self.assertIn("ten to twelve", out)
        code, out = self.run_ctx("d", "1..21")
        self.assertEqual(code, 0)
        self.assertNotIn("not in docs/decisions.md", out)
        self.assertIn("## D-001 First", out)
        self.assertIn("D-021 Another", out)
        code, out = self.run_ctx("d", "500..502")
        self.assertEqual(code, 1)
        self.assertIn("no decision in", out)
        code, out = self.run_ctx("d", "1", "999")
        self.assertEqual(code, 1)  # a missing explicit id fails, whatever else was found
        self.assertIn("D-999: not in docs/decisions.md", out)

    def test_decision_summary_shows_three_lines_and_full_text_with_n(self):
        self.write("docs/decisions.md", "# D\n\n## D-001 First\na\nb\nc\nd\ne\n\n## D-002 Second\nx\n")
        _, out = self.run_ctx("d", "1..2", "D-1", "D-2")
        self.assertIn("## D-001 First\n4\ta\n5\tb\n6\tc\n(", out)
        self.assertIn("more lines: read docs/decisions.md:7-", out)
        self.assertNotIn("\te\n", out)
        _, out = self.run_ctx("d", "1..2", "D-1", "D-2", "-n", "20")
        self.assertIn("\te\n", out)
        _, out = self.run_ctx("d", "1", "2")
        self.assertIn("\te\n", out)

    def test_grep_in_markdown_shows_the_nearest_heading(self):
        self.write("docs/spec.md", "# Spec\n\n## 4.6 Defer\ntext marker here\n\n### 4.6.1 Inner\nmarker deeper\n")
        self.git("init", "-q")
        self.commit_all("init")
        _, out = self.run_ctx("grep", "marker", "docs")
        self.assertIn("[4.6 Defer 3-8] text marker here", out)
        self.assertIn("[4.6.1 Inner 6-8] marker deeper", out)

    def test_doc_over_a_split_document_searches_all_its_files(self):
        os.makedirs(os.path.join(self.root, "docs", "spec"))
        self.write("docs/spec/index.md", "# Spec\n\nintro\n")
        self.write("docs/spec/01-types.md", "## 1. Types\n\nints\n\n### Defer\nin types\n")
        self.write("docs/spec/02-flow.md", "## 2. Flow\n\nloops\n\n### Defer later\nin flow\n")
        _, out = self.run_ctx("doc", "spec")
        self.assertIn("== docs/spec/index.md", out)
        self.assertIn("== docs/spec/02-flow.md (7 lines)", out)
        _, out = self.run_ctx("doc", "spec", "Flow")
        self.assertIn("== docs/spec/02-flow.md:1-7", out)
        _, out = self.run_ctx("doc", "spec", "defer")  # an exact heading wins over a longer one
        self.assertIn("== docs/spec/01-types.md:5-7", out)
        _, out = self.run_ctx("doc", "spec", "def")
        self.assertIn("2 headings match in 2 files", out)
        self.assertIn("docs/spec/01-types.md:5-7\t### Defer", out)
        _, out = self.run_ctx("doc", "spec", "defer later")
        self.assertIn("in flow", out)
        _, out = self.run_ctx("doc", "spec", "-k", "Types")
        self.assertIn("docs/spec/01-types.md", out)
        self.assertNotIn("02-flow.md", out)

    def test_uses_name_the_declaration_with_its_range(self):
        self.git("init", "-q")
        self.commit_all("init")
        _, out = self.run_ctx("uses", "helper", "src")
        self.assertIn("[helper 12-17] fn helper(a: i32) i32 {", out)

    def test_outline_with_a_line_range_lists_only_declarations_starting_in_it(self):
        _, out = self.run_ctx("outline", "src/demo.charmi", "11-18")
        self.assertIn("12-17\tfn helper", out)
        self.assertNotIn("Point", out)
        self.assertNotIn("helper works", out)
        with self.assertRaises(SystemExit):
            self.run_ctx("outline", "src/demo.charmi", "banana")

    def test_grep_falls_back_to_basic_regex_then_to_a_fixed_string(self):
        self.write("src/fb.charmi", "struct HIndex {\nfn f() { ConstDecl(1) }\nlet k = Kind.Let(1)\n"
                                    "pub fn eval_type(a) {\nx(\"T0001\")\ninterface {\nlet q = (z\nlet w = [z\n")
        self.git("init", "-q")
        self.commit_all("init")
        for pattern, hit_line in (("HIndex {", "1"), ("ConstDecl(", "2"), ("Kind.Let\\b\\|Kind.Let(", "3"),
                                  ("pub fn eval_type\\b\\|pub fn eval_type(", "4"), ('("T[0-9]*"', "5"),
                                  ("interface {", "6")):
            code, out = self.run_ctx("grep", pattern, "src/fb.charmi")
            self.assertEqual(code, 0, pattern)
            self.assertRegex(out, rf"\n  {hit_line}\t", pattern)
        _, out = self.run_ctx("grep", "ConstDecl(", "src/fb.charmi")
        self.assertIn("(pattern read as basic regex", out)
        _, out = self.run_ctx("grep", "[z", "src/fb.charmi")  # an unclosed bracket is bad in both regex forms
        self.assertIn("(pattern read as fixed string)", out)
        self.assertRegex(out, r"\n  8\t")

    def test_grep_context_lines_are_marked_and_capped(self):
        self.git("init", "-q")
        self.commit_all("init")
        _, out = self.run_ctx("grep", "-C", "1", "-F", "return a", "src")
        self.assertIn("  13-\tif a > 0 {", out)
        self.assertIn("  14\t[helper 12-17] return a", out)
        self.assertIn("  15-\t}", out)
        self.assertIn("./x at FILE:LINE", out)

    def test_grep_after_and_before_are_one_sided_and_gaps_are_marked(self):
        self.git("init", "-q")
        self.commit_all("init")
        _, out = self.run_ctx("grep", "-A", "1", "-F", "return a", "src")
        self.assertIn("  15-\t}", out)
        self.assertNotIn("  13-", out)
        _, out = self.run_ctx("grep", "-B", "1", "-F", "return a", "src")
        self.assertIn("  13-\tif a > 0 {", out)
        self.assertNotIn("  15-", out)

    def test_gaps_between_context_groups_get_a_separator(self):
        self.write("src/gap.charmi", "fn g() {\n    mark\n    a\n    b\n    c\n    d\n    mark\n}\n")
        self.git("init", "-q")
        self.commit_all("init")
        _, out = self.run_ctx("grep", "-C", "1", "mark", "src/gap.charmi")
        self.assertIn("  3-\ta\n  --\n  6-\td\n", out)
        _, out = self.run_ctx("grep", "-C", "2", "mark", "src/gap.charmi")  # the groups touch: no separator
        self.assertNotIn("  --", out)

    def test_try_and_lsp_pick_build_dev_charmc_even_when_stale(self):
        os.makedirs(os.path.join(self.root, "charmc", "src"))
        os.makedirs(os.path.join(self.root, "build", "dev"))
        source = os.path.join(self.root, "charmc", "src", "a.charmi")
        dev = os.path.join(self.root, "build", "dev", "charmc")
        for path in (source, dev):
            self.write(os.path.relpath(path, self.root), "x")
        saved = os.environ.pop("CHARMC", None)
        self.addCleanup(lambda: saved is None or os.environ.__setitem__("CHARMC", saved))
        os.utime(source, (1000, 1000))
        os.utime(dev, (2000, 2000))
        self.assertEqual(ctx.pick_compiler(self.root), (dev, False))
        os.utime(source, (3000, 3000))  # a source newer than the compiler: still it, flagged
        self.assertEqual(ctx.pick_compiler(self.root), (dev, True))
        os.environ["CHARMC"] = source  # $CHARMC wins
        self.assertEqual(ctx.pick_compiler(self.root), (source, False))

    def test_doc_finds_a_file_by_basename_or_lists_matching_headings(self):
        os.makedirs(os.path.join(self.root, "docs", "by-example"))
        self.write("docs/by-example/24-macros.md", "# 24. Macros\n\n## Hygiene rules\ntext\n")
        self.git("init", "-q")
        self.commit_all("init")
        _, out = self.run_ctx("doc", "24-macros")
        self.assertIn("== docs/by-example/24-macros.md", out)
        code, out = self.run_ctx("doc", "hygiene")
        self.assertEqual(code, 0)
        self.assertIn("docs/by-example/24-macros.md:3-5\t## Hygiene rules", out)

    def test_missing_files_suggest_the_closest_tracked_ones(self):
        self.write("src/collections.charmi", "fn c() {}\n")
        self.git("init", "-q")
        self.commit_all("init")
        for argv in (("outline", "src/collections/map.charmi"), ("at", "src/collections/map.charmi:3"),
                     ("sym", "c", "src/collections/map.charmi"), ("doc", "no-such-thing-zz")):
            with self.assertRaises(SystemExit) as raised:
                self.run_ctx(*argv)
            self.assertIn("no such file", str(raised.exception.code))
            if argv[0] != "doc":
                self.assertIn("did you mean: src/collections.charmi", str(raised.exception.code))

    def test_at_prints_a_short_declaration_whole_for_each_target(self):
        code, out = self.run_ctx("at", "src/demo.charmi:8", "src/demo.charmi:20")
        self.assertEqual(code, 0)
        self.assertIn("== src/demo.charmi:7-9\n7\t    pub fn norm", out)
        self.assertIn("9\t    }", out)
        self.assertIn("== src/demo.charmi:19-21\n19\ttest \"helper works\" {", out)
        self.assertNotIn("helper(a: i32)", out)

    def test_at_a_long_declaration_gives_the_signature_and_a_window(self):
        body = "".join(f"    step{i}()\n" for i in range(1, 200))
        self.write("src/long.charmi", "fn long() {\n" + body + "}\n")
        _, out = self.run_ctx("at", "src/long.charmi:100")
        lines = out.splitlines()
        self.assertEqual(lines[0], "== src/long.charmi:1-201 (around line 100: 75-125)")
        self.assertEqual(lines[1], "1\tfn long() {")
        self.assertEqual(lines[2], "...")
        self.assertEqual(lines[3], "75\t    step74()")
        self.assertIn("100\t    step99()", lines)
        self.assertTrue(lines[-1].startswith("... (76 more lines: read src/long.charmi:126-201)"))
        _, out = self.run_ctx("at", "src/long.charmi:3")  # near the top: no gap after the signature
        self.assertEqual(out.splitlines()[1:3], ["1\tfn long() {", "2\t    step1()"])

    def test_at_outside_a_declaration_shows_the_line_and_a_bad_target_is_an_error(self):
        _, out = self.run_ctx("at", "src/demo.charmi:11")
        self.assertEqual(out, "== src/demo.charmi:11-11\n11\t\n")
        with self.assertRaises(SystemExit):
            self.run_ctx("at", "src/demo.charmi")
        with self.assertRaises(SystemExit):
            self.run_ctx("at", "src/demo.charmi:999")

    def test_at_ranges_inside_one_declaration_and_across_several(self):
        _, out = self.run_ctx("at", "src/demo.charmi:7-8")
        self.assertEqual(out.splitlines()[0], "== src/demo.charmi:7-8")
        self.assertEqual(len(out.splitlines()), 3)
        _, out = self.run_ctx("at", "src/demo.charmi:4-19")
        self.assertIn("4\tpub const Point", out)
        self.assertIn("19\ttest \"helper works\" {", out)
        self.assertNotIn("more lines", out)

    def test_at_range_over_the_cap_prints_200_lines_then_outlines_the_rest(self):
        body = "".join(f"fn f{i}() {{}}\n" for i in range(1, 301))
        self.write("src/many.charmi", body)
        code, out = self.run_ctx("at", "src/many.charmi:11-300")
        lines = out.splitlines()
        self.assertEqual(code, 0)
        self.assertEqual(lines[0], "== src/many.charmi:11-210")
        self.assertEqual(lines[200], "210\tfn f210() {}")
        self.assertIn("211-211\tfn f211() {}", out)
        self.assertEqual(lines[-1], "read src/many.charmi:211-300")

    def test_at_bad_ranges_are_error_lines_and_other_targets_still_print(self):
        for rng in ("5-3", "0-2", "999-1000"):
            code, out = self.run_ctx("at", f"src/demo.charmi:{rng}", "src/demo.charmi:8")
            self.assertEqual(code, 1)
            self.assertIn(f"x at: bad range src/demo.charmi:{rng}", out)
            self.assertIn("== src/demo.charmi:7-9", out)

    def test_at_an_end_past_the_file_is_clamped(self):
        code, out = self.run_ctx("at", "src/demo.charmi:2-999")
        self.assertEqual(code, 0)
        self.assertRegex(out, r"^== src/demo.charmi:2-2\d\n")
        self.assertNotIn("bad range", out)

    def test_at_mixed_line_and_range_targets_in_markdown_and_charmi(self):
        code, out = self.run_ctx("at", "docs/guide.md:10-11", "src/demo.charmi:20", "docs/guide.md:1-2")
        self.assertEqual(code, 0)
        self.assertEqual(sum(line.startswith("== ") for line in out.splitlines()), 3)
        self.assertIn("== docs/guide.md:10-11\n10\t## Beta\n11\tb1", out)
        self.assertIn("== src/demo.charmi:19-21", out)


class KPatternTest(unittest.TestCase):
    def test_a_bad_regex_is_matched_literally_with_a_note(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            pat = common.k_pattern(r"\{\}(")
        self.assertTrue(pat.search(r"see \{\}( here"))
        self.assertFalse(pat.search("{}"))
        self.assertIn("matching it literally", err.getvalue())

    def test_a_good_regex_is_case_insensitive(self):
        self.assertTrue(common.k_pattern("a|B").search("b"))


class UniquePathTest(unittest.TestCase):
    def test_two_probes_in_the_same_second_get_different_files(self):
        with tempfile.TemporaryDirectory() as folder:
            first = xrun.unique_path(folder, "t061500", ".charmi")
            second = xrun.unique_path(folder, "t061500", ".charmi")
            self.assertEqual([os.path.basename(p) for p in (first, second)], ["t061500.charmi", "t061500-2.charmi"])
            self.assertTrue(os.path.exists(first) and os.path.exists(second))


class PortableDefinitionGrepTest(unittest.TestCase):
    def test_definition_pattern_avoids_gnu_only_word_boundary(self):
        # BSD regcomp (macOS git grep -E) treats `\b` as literal `b`; word boundaries come from `git grep -w`.
        pat = nav.definition_pattern("helper")
        self.assertNotIn(r"\b", pat)
        with unittest.mock.patch.object(nav.subprocess, "run",
                                        return_value=subprocess.CompletedProcess([], 0, "", "")) as run:
            nav.definition_hits(ROOT, pat, [])
        argv = run.call_args.args[0]
        self.assertIn("-nEw", argv)


if __name__ == "__main__":
    unittest.main()
