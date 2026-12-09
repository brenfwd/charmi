"""``charmi code`` read verbs, one-shot (docs/design/agent-lsp-cli.md): target grammar, round trip (every printed
`path` + `LINE` is a target again), compact text, versioned NDJSON, and token budgets asserted as output bytes.
Nothing here measures time.

    uv run python -m unittest tests.lsp.test_code_cli
"""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
import textwrap
import unittest

from tests.lsp.lsp_client import server_argv

TIMEOUT = 240
FILES = {
    "charmi.toml": '[package]\nname = "codecli"\n',
    "src/main.charmi": """\
        import util

        pub fn main() i32 {
            util.helper(1) +% util.helper(2)
        }
        """,
    "src/util.charmi": """\
        /// Doubles `n`.
        pub fn helper(n: i32) i32 { n *% 2 }

        pub const Point = struct {
            pub x: i32,
            pub y: i32,
        }
        """,
    "src/bad.charmi": """\
        pub fn broken() i32 { "text" }
        """,
}
# Bytes a verb may print per answered name (the table in the design: tokens x 4 bytes).
HOVER_BUDGET = 60 * 4 * 3
REFS_BUDGET = 25 * 4 * 20


class CodeCli(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        for name, text in FILES.items():
            path = os.path.join(cls.tmp.name, name)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w", encoding="utf-8") as f:
                f.write(textwrap.dedent(text))

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def code(self, *args: str, stdin: str | None = None) -> subprocess.CompletedProcess:
        argv = server_argv()[:-1] + ["code", *args]
        return subprocess.run(argv, cwd=self.tmp.name, input=stdin, capture_output=True, text=True, timeout=TIMEOUT,
                              check=False)

    def test_hover_names_the_word_and_stays_in_budget(self):
        r = self.code("hover", "src/util.charmi:2:helper")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(r.stdout.startswith("src/util.charmi\n  2 [helper 2-2] "), r.stdout)
        self.assertIn("pub fn helper(n: i32) i32", r.stdout)
        self.assertLessEqual(len(r.stdout.encode()), HOVER_BUDGET)

    def test_every_form_of_target_reaches_the_same_name(self):
        forms = ["src/util.charmi:2:helper", "src/util.charmi:helper", "src/main.charmi:4:'util.helper(1)'",
                 "src/main.charmi:4:helper#2"]
        for form in forms:
            r = self.code("hover", form)
            self.assertEqual(r.returncode, 0, (form, r.stderr))
            self.assertIn("fn helper", r.stdout, form)

    def test_printed_locations_are_targets(self):
        r = self.code("refs", "src/util.charmi:helper")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertLessEqual(len(r.stdout.encode()), REFS_BUDGET)
        path, rows = None, 0
        for line in r.stdout.splitlines():
            if not line.startswith(" "):
                path = line
            elif line.strip()[0].isdigit():
                number = line.split()[0]
                again = self.code("hover", f"{path}:{number}")
                self.assertIn(again.returncode, (0, 5), (path, number, again.stderr))
                rows += 1
        self.assertEqual(rows, 3)  # the declaration and two uses

    def test_json_is_versioned_ndjson_with_a_summary(self):
        r = self.code("refs", "src/util.charmi:helper", "--json")
        records = [json.loads(line) for line in r.stdout.splitlines()]
        self.assertTrue(all(rec["v"] == 1 for rec in records))
        self.assertEqual(records[-1]["t"], "summary")
        self.assertEqual(records[-1]["records"], len(records) - 1)
        refs = [rec for rec in records if rec["t"] == "ref"]
        self.assertTrue(all(rec["at"].startswith(rec["path"]) for rec in refs))

    def test_outline_lists_declarations_with_ranges(self):
        r = self.code("outline", "src/util.charmi")
        self.assertIn("  2 fn helper", r.stdout)
        self.assertIn("  4-7 struct Point", r.stdout)

    def test_diag_exits_one_on_errors_and_ambiguous_names_exit_two(self):
        self.assertEqual(self.code("diag", "src/bad.charmi").returncode, 1)
        self.assertEqual(self.code("hover", "src/util.charmi:2:nothere").returncode, 2)
        self.assertEqual(self.code("hover", "src/main.charmi:4:'util'").returncode, 2)  # twice on the line

    def test_a_query_script_answers_each_line_and_counts_work(self):
        r = self.code("q", "--stats", stdin="hover src/util.charmi:2:helper\noutline src/util.charmi\n")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("== hover src/util.charmi:2:helper", r.stdout)
        self.assertIn("== outline src/util.charmi", r.stdout)
        self.assertIn("analyses=1", r.stderr)  # one document, analyzed once for both answers


if __name__ == "__main__":
    unittest.main()
