"""./x map | outline | sym | d | doc | q | why (.agents/skills/charmi-nav/scripts/ctx.py): the output stays small
and names the right line ranges."""

import contextlib
import importlib.util
import io
import os
import tempfile
import textwrap
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SCRIPT = os.path.join(ROOT, ".agents", "skills", "charmi-nav", "scripts", "ctx.py")

spec = importlib.util.spec_from_file_location("agent_ctx", SCRIPT)
ctx = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ctx)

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
        self.assertIn("1 done, 2 open", out)
        self.assertIn("4\t- [ ] 2. open thing", out)
        self.assertIn("with a second line", out)
        self.assertIn("## Docs", out)
        self.assertNotIn("done thing", out)
        _, out = self.run_ctx("todo")
        self.assertIn("1 done    2 open  docs/checklists/phase9z-demo.md", out)

    def test_enclosing_names_the_innermost_declaration(self):
        entries = ctx.entries_of("demo.charmi", SOURCE.split("\n"), consts=True)
        self.assertEqual(ctx.enclosing(entries, 8), "norm")
        self.assertEqual(ctx.enclosing(entries, 5), "Point")
        self.assertEqual(ctx.enclosing(entries, 14), "helper")
        self.assertEqual(ctx.enclosing(entries, 11), "")

    def test_failure_lines_are_deduplicated(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            ctx.print_failures([f"FAIL test_{i}" for i in range(50)] + ["error: other"], 5, "log")
        self.assertEqual(out.getvalue(), "1\tFAIL test_0\n51\terror: other\n")


if __name__ == "__main__":
    unittest.main()
