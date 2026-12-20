"""``charmi code`` edit verbs on a small package (docs/tooling.md "Renames and moves", "`charmi code`"): rename,
imports, move, compiler fixes and actions, each one transaction that ``charmi code undo`` reverts, previews that write
nothing, refusals that write nothing, and the q and apply scripts.  Each test starts from a fresh copy of the package.

    uv run python -m unittest tests.lsp.test_code_edit
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import textwrap
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "tests"))
import compiler  # noqa: E402

TIMEOUT = 240
FILES = {
    "charmi.toml": '[package]\nname = "edits"\n',
    "src/main.charmi": """\
        import util
        import util.Point

        pub fn main() i32 {
            let p: Point = util.origin()
            let x = 5
            let q = Point { x, y: 2 }
            util.helper(p.x) +% q.y
        }
        """,
    "src/util.charmi": """\
        // util: helpers.

        /// Doubles `n`.
        pub fn helper(n: i32) i32 { n *% 2 }

        pub const Point = struct {
            pub x: i32,
            pub y: i32,
        }

        pub fn origin() Point { Point { x: 0, y: 0 } }
        """,
    "src/shapes.charmi": """\
        // shapes: figures.
        """,
}


class CodeEdit(unittest.TestCase):
    def setUp(self) -> None:
        self.dir = tempfile.TemporaryDirectory()
        self.root = self.dir.name
        for name, text in FILES.items():
            path = os.path.join(self.root, name)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w", encoding="utf-8") as f:
                f.write(textwrap.dedent(text))

    def tearDown(self) -> None:
        self.dir.cleanup()

    def code(self, *args: str, stdin: str | None = None) -> subprocess.CompletedProcess:
        return subprocess.run([compiler.charmi_binary(), "code", *args], cwd=self.root, input=stdin,
                              capture_output=True, text=True, timeout=TIMEOUT, check=False)

    def read(self, name: str) -> str:
        with open(os.path.join(self.root, name), encoding="utf-8") as f:
            return f.read()

    def snapshot(self) -> dict[str, str]:
        return {name: self.read(name) for name in FILES}

    def assert_checks(self) -> None:
        r = self.code("diag")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    # ---- rename ----

    def test_rename_edits_every_use_and_undo_restores(self) -> None:
        before = self.snapshot()
        r = self.code("rename", "util.Point", "Pt")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("rename `Point` to `Pt`", r.stdout)
        self.assertIn("transaction 1", r.stderr)
        self.assertIn("errors 0 -> 0", r.stderr)
        main = self.read("src/main.charmi")
        self.assertIn("import util.Pt\n", main)
        self.assertIn("let p: Pt = util.origin()", main)
        self.assertIn("Pt { x, y: 2 }", main)
        self.assertIn("pub fn origin() Pt { Pt { x: 0, y: 0 } }", self.read("src/util.charmi"))
        self.assert_checks()
        u = self.code("undo")
        self.assertEqual(u.returncode, 0, u.stderr)
        self.assertEqual(self.snapshot(), before)

    def test_rename_of_a_field_expands_a_shorthand_field(self) -> None:
        r = self.code("rename", "src/util.charmi:Point.x", "px")
        self.assertEqual(r.returncode, 0, r.stderr)
        main = self.read("src/main.charmi")
        self.assertIn("Point { px: x, y: 2 }", main)
        self.assertIn("util.helper(p.px)", main)
        self.assertIn("Point { px: 0, y: 0 }", self.read("src/util.charmi"))
        self.assert_checks()

    def test_rename_at_a_position_and_its_dry_run(self) -> None:
        before = self.snapshot()
        d = self.code("rename", "src/main.charmi:8:helper", "twice", "--dry-run")
        self.assertEqual(d.returncode, 0, d.stderr)
        self.assertIn("+pub fn twice(n: i32) i32", d.stdout)
        self.assertIn("+    util.twice(p.x) +% q.y", d.stdout)
        self.assertEqual(self.snapshot(), before)
        c = self.code("rename", "util.helper", "twice", "--check")
        self.assertEqual(c.returncode, 1, c.stderr)
        self.assertEqual(self.snapshot(), before)

    def test_rename_refuses_a_clash_and_a_bad_name(self) -> None:
        before = self.snapshot()
        clash = self.code("rename", "util.helper", "origin")
        self.assertEqual(clash.returncode, 1, clash.stderr)
        self.assertIn("refused: `util.origin` is declared already", clash.stderr)
        keyword = self.code("rename", "util.helper", "fn")
        self.assertEqual(keyword.returncode, 1, keyword.stderr)
        self.assertIn("the new name is a keyword", keyword.stderr)
        hidden = self.code("rename", "util.helper", "util")
        self.assertEqual(hidden.returncode, 1, hidden.stderr)
        self.assertIn("already means something", hidden.stderr)
        outside = self.code("rename", "std.mem.index_of", "find")
        self.assertNotEqual(outside.returncode, 0, outside.stderr)
        self.assertEqual(self.snapshot(), before)

    # ---- imports ----

    def test_imports_adds_the_missing_import_and_sorts(self) -> None:
        with open(os.path.join(self.root, "src/use.charmi"), "w", encoding="utf-8") as f:
            f.write("// use: a user.\n\nimport util\n\npub fn twice() i32 { helper(1) +% util.helper(2) }\n")
        r = self.code("imports", "src")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("import util\nimport util.helper\n", self.read("src/use.charmi"))
        self.assert_checks()
        u = self.code("undo")
        self.assertEqual(u.returncode, 0, u.stderr)
        self.assertNotIn("import util.helper", self.read("src/use.charmi"))

    # ---- move ----

    def test_move_rewrites_imports_and_qualified_uses(self) -> None:
        before = self.snapshot()
        r = self.code("move", "util.Point", "src/shapes.charmi")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("errors 0 -> 0", r.stderr)
        shapes = self.read("src/shapes.charmi")
        self.assertIn("pub const Point = struct {", shapes)
        util = self.read("src/util.charmi")
        self.assertNotIn("pub const Point", util)
        self.assertIn("import shapes.Point", util)
        self.assertIn("import shapes.Point", self.read("src/main.charmi"))
        self.assert_checks()
        self.assertEqual(self.code("undo").returncode, 0)
        self.assertEqual(self.snapshot(), before)

    def test_move_refuses_a_destination_that_declares_the_name(self) -> None:
        with open(os.path.join(self.root, "src/shapes.charmi"), "a", encoding="utf-8") as f:
            f.write("\npub fn helper() i32 { 1 }\n")
        r = self.code("move", "util.helper", "src/shapes.charmi")
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn("is declared already", r.stderr)
        self.assertIn("pub fn helper(n: i32)", self.read("src/util.charmi"))

    # ---- fix, actions ----

    def test_fix_with_an_inline_rule_reads_standard_input_and_undo_reverts(self) -> None:
        rule = textwrap.dedent("""\
            import std.syntax.Rule

            pub const rules = [
                Rule { name: "helper", on: .Code("p.x"), action: .Rewrite, message: "m", rewrite: "q.x" },
            ]
            """)
        r = self.code("fix", "--rule", "-", "src", stdin=rule)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("util.helper(q.x)", self.read("src/main.charmi"))
        self.assertEqual(self.code("undo").returncode, 0)
        self.assertIn("util.helper(p.x)", self.read("src/main.charmi"))

    def test_fix_without_rules_applies_compiler_fixes_only(self) -> None:
        r = self.code("fix", "--dry-run")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("compiler fixes", r.stdout)

    def test_actions_offer_rename_and_move_in_text_and_json(self) -> None:
        r = self.code("actions", "src/util.charmi:4:helper")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("rename: charmi code rename src/util.charmi:4:helper NEW", r.stdout)
        self.assertIn("move: charmi code move src/util.charmi:4:helper DEST.charmi", r.stdout)
        j = self.code("actions", "src/util.charmi:4:helper", "--json")
        records = [json.loads(line) for line in j.stdout.splitlines()]
        self.assertEqual(records[-1]["t"], "summary")
        self.assertEqual(len([rec for rec in records if rec["t"] == "action"]), 2)

    # ---- scripts ----

    def test_apply_runs_each_line_as_its_own_transaction(self) -> None:
        r = self.code("apply", stdin="# renames\nrename util.helper twice\nrename util.origin zero\n")
        self.assertEqual(r.returncode, 0, r.stderr)
        main = self.read("src/main.charmi")
        self.assertIn("util.twice(p.x)", main)
        self.assertIn("util.zero()", main)
        self.assertIn("transaction 2", r.stderr)
        self.assert_checks()

    def test_apply_refuses_a_script_with_another_verb_before_running(self) -> None:
        before = self.snapshot()
        r = self.code("apply", stdin="rename util.helper twice\nhover util.helper\n")
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertEqual(self.snapshot(), before)

    def test_q_answers_each_line_after_its_header(self) -> None:
        r = self.code("q", "--stats", stdin="find util.helper\nrefs util.Point --json\n")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("== find util.helper\nsrc/util.charmi\n", r.stdout)
        self.assertIn('== refs util.Point --json\n{"v":1,', r.stdout)
        self.assertIn("analyses=2", r.stderr)


if __name__ == "__main__":
    unittest.main()
