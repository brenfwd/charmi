"""fmt plugins (decision fmt-plugins; docs/tooling.md "fmt plugins"): `charmc fmt --rule FILE` and the
`[fmt] plugins` of charmi.toml -- lint, forbid and rewrite rules, suppression comments, exit codes and
determinism.  The example plugin is tests/fmt_plugins/rules.charmi.

    uv run python -m unittest tests.charmc.test_fmt_plugins   (CHARMC=path overrides the binary)
"""

from __future__ import annotations

import os
import subprocess
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from test_fmt_charmc import ROOT, Tmp, charmc, read, run  # noqa: E402

RULES = os.path.join(ROOT, "tests", "fmt_plugins", "rules.charmi")

# Formatted already, so only the rules change it.
SRC = """import std.heap
import std.io

fn f(out: Out, x: ?i32) void {
    let a = heap.page()
    io.println(out, x.unwrap())
}

test "page" {
    let a = heap.page()
}
"""

FINDINGS = (
    "a.charmi:5:13: error[no-page-alloc]: the page allocator outside tests\n"
    "  help: take an `Allocator` parameter\n"
    "a.charmi:6:5: note[println-method]: call `println` on the writer\n"
    "  rewrite: out.println(x.unwrap())\n"
    "a.charmi:6:21: warning[unwrap]: `unwrap` panics on `None`\n"
    "  help: match the option, or use `??`\n"
)

REWRITTEN = SRC.replace("io.println(out, x.unwrap())", "out.println(x.unwrap())")


class RuleFlagTests(Tmp):
    def test_check_reports_every_action_and_writes_nothing(self) -> None:
        p = self.write("a.charmi", SRC)
        r = run(["--rule", RULES, "--check", "a.charmi"], self.dir)
        self.assertEqual(r.returncode, 1)
        self.assertEqual(r.stderr, FINDINGS + "1 of 1 files would be rewritten\n")
        self.assertIn("-    io.println(out, x.unwrap())\n+    out.println(x.unwrap())\n", r.stdout)
        self.assertEqual(read(p), SRC)

    def test_rewrite_writes_and_is_then_clean_but_forbid_still_fails(self) -> None:
        p = self.write("a.charmi", SRC)
        r = run(["--rule=" + RULES, "a.charmi"], self.dir)
        self.assertEqual((r.returncode, r.stdout), (1, ""))
        self.assertEqual(read(p), REWRITTEN)
        again = run(["--rule", RULES, "--check", "a.charmi"], self.dir)
        self.assertEqual(again.returncode, 1)  # the forbid finding remains
        self.assertEqual(again.stdout, "")
        self.assertNotIn("println-method", again.stderr)

    def test_lint_alone_exits_zero(self) -> None:
        self.write("a.charmi", "fn f(x: ?i32) i32 {\n    x.unwrap()\n}\n")
        r = run(["--rule", RULES, "--check", "a.charmi"], self.dir)
        self.assertEqual((r.returncode, r.stdout), (0, ""))
        self.assertEqual(r.stderr, "a.charmi:2:5: warning[unwrap]: `unwrap` panics on `None`\n"
                                   "  help: match the option, or use `??`\n")

    def test_a_module_path_call_is_not_a_method(self) -> None:
        rules = self.write("r.charmi", 'import std.syntax.Rule\n\npub const rules = [\n'
                                       '    Rule { name: "page", on: .Method("page"), action: .Lint, message: "m" },\n]\n')
        self.write("a.charmi", "import std.heap\n\nfn f() void {\n    let a = heap.page()\n    let b = x.page()\n}\n")
        r = run(["--rule", rules, "--check", "a.charmi"], self.dir)
        self.assertEqual(r.stderr, "a.charmi:5:13: warning[page]: m\n")

    def test_literal_and_import_matchers(self) -> None:
        rules = self.write("r.charmi", 'import std.syntax.Rule\n\npub const rules = [\n'
                                       '    Rule { name: "no-null", on: .Literal(.Null), action: .Lint, message: "null" },\n'
                                       '    Rule { name: "no-process", on: .Import("std.process"), action: .Forbid, message: "p" },\n]\n')
        self.write("a.charmi", "import std.process.exit\nimport std.processx\n\nfn f() ?*u8 {\n    null\n}\n")
        r = run(["--rule", rules, "--check", "a.charmi"], self.dir)
        self.assertEqual(r.returncode, 1)
        self.assertEqual(r.stderr, "a.charmi:1:1: error[no-process]: p\na.charmi:5:5: warning[no-null]: null\n")

    def test_suppression_comments(self) -> None:
        self.write("a.charmi", """import std.heap

fn f(x: ?i32) void {
    let a = x.unwrap()  // fmt-allow: unwrap
    // fmt-allow: no-page-alloc, unwrap
    let b = heap.page().unwrap()
    let c = x.unwrap()
}

// fmt-allow: unwrap
fn g(x: ?i32) void {
    let a = x.unwrap()
}
""")
        r = run(["--rule", RULES, "--check", "a.charmi"], self.dir)
        self.assertEqual((r.returncode, r.stdout), (0, ""))
        self.assertEqual(r.stderr, "a.charmi:7:13: warning[unwrap]: `unwrap` panics on `None`\n"
                                   "  help: match the option, or use `??`\n")

    def test_same_output_twice(self) -> None:
        self.write("a.charmi", SRC)
        self.write("b.charmi", SRC)
        first = run(["--rule", RULES, "--check", "."], self.dir)
        second = run(["--rule", RULES, "--check", "."], self.dir)
        self.assertEqual((first.returncode, first.stdout, first.stderr),
                         (second.returncode, second.stdout, second.stderr))
        self.assertLess(first.stderr.index("./a.charmi"), first.stderr.index("./b.charmi"))

    def test_plugin_mistakes_are_usage_errors(self) -> None:
        rules = self.write("r.charmi", 'import std.syntax.Rule\n\nconst N: []u8 = "x"\n\npub const rules = [\n'
                                       '    Rule { name: N, on: .Call("f"), action: .Lint, message: "m", colour: 1 },\n]\n')
        self.write("a.charmi", "fn f() void {}\n")
        r = run(["--rule", rules, "--check", "a.charmi"], self.dir)
        self.assertEqual(r.returncode, 2)
        self.assertEqual(r.stderr,
                         f"{rules}:6:18: error: this field must be a string literal\n"
                         "  help: plugins are read as constant data: write the text itself\n"
                         f"{rules}:6:70: error: `Rule` has no field `colour`\n"
                         "  help: its fields: name, on, action, message, help, rewrite, args, skip_tests\n")

    def test_rewrite_template_needs_its_arguments(self) -> None:
        rules = self.write("r.charmi", 'import std.syntax.Rule\n\npub const rules = [\n'
                                       '    Rule { name: "r", on: .Call("f"), action: .Rewrite, message: "m", rewrite: "g($2)" },\n]\n')
        p = self.write("a.charmi", "fn h() void {\n    f(1)\n}\n")
        r = run(["--rule", rules, "a.charmi"], self.dir)
        self.assertEqual(r.returncode, 1)
        self.assertIn("a.charmi:2:5: note[r]: m (not rewritten: its `rewrite` names", r.stderr)
        self.assertEqual(read(p), "fn h() void {\n    f(1)\n}\n")

    def test_usage(self) -> None:
        r = run(["--rule"], self.dir)
        self.assertEqual(r.returncode, 2)
        self.assertTrue(r.stderr.startswith("error: `--rule` needs a FILE, a fmt plugin\n"), r.stderr)

    def test_the_example_plugin_type_checks(self) -> None:
        p = subprocess.run([charmc(), "check", RULES, "--stdlib", os.path.join(ROOT, "std")],
                           capture_output=True, text=True, timeout=300)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)


class ManifestTests(Tmp):
    def package(self, fmt: str) -> str:
        self.write("pkg/charmi.toml", '[package]\nname = "p"\n\n' + fmt)
        with open(RULES, encoding="utf-8") as f:
            self.write("pkg/tools/fmt/rules.charmi", f.read())
        self.write("pkg/src/main.charmi", SRC.replace("\n\ntest", "\n\nfn main() void {}\n\ntest"))
        return os.path.join(self.dir, "pkg")

    def test_plugins_run_with_the_formatter(self) -> None:
        pkg = self.package('[fmt]\nplugins = ["tools/fmt/rules.charmi"]\n')
        r = run(["--check"], pkg)
        self.assertEqual(r.returncode, 1)
        self.assertIn("src/main.charmi:5:13: error[no-page-alloc]", r.stderr)
        self.assertIn("+    out.println(x.unwrap())\n", r.stdout)
        self.assertIn("1 of 4 files would be reformatted\n", r.stderr)

    def test_rule_levels_are_overridden(self) -> None:
        pkg = self.package('[fmt]\nplugins = ["tools/fmt/rules.charmi"]\n\n'
                           '[fmt.rules]\nno-page-alloc = "allow"\nunwrap = "forbid"\nprintln-method = "lint"\n')
        r = run(["--check", "src"], pkg)
        self.assertEqual((r.returncode, r.stdout), (1, ""))
        self.assertNotIn("no-page-alloc", r.stderr)
        self.assertIn("error[unwrap]", r.stderr)
        self.assertIn("warning[println-method]", r.stderr)

    def test_config_mistakes(self) -> None:
        pkg = self.package('[fmt]\nplugins = ["dep:other/rules.charmi"]\nsevere = true\n')
        r = run(["--check", "src"], pkg)
        self.assertEqual(r.returncode, 2)
        self.assertIn("`fmt.severe` in", r.stderr)
        self.assertIn("comes from a dependency, which charmc cannot load yet", r.stderr)

    def test_unknown_rule_level(self) -> None:
        pkg = self.package('[fmt]\nplugins = ["tools/fmt/rules.charmi"]\n\n[fmt.rules]\nnope = "lint"\nunwrap = "loud"\n')
        r = run(["--check", "src"], pkg)
        self.assertEqual(r.returncode, 2)
        self.assertEqual(r.stderr, "error: `[fmt.rules]` names `nope`, which no fmt plugin defines\n"
                                   "error: `fmt.rules.unwrap` must be \"allow\", \"lint\" or \"forbid\"\n")

    def test_without_fmt_nothing_changes(self) -> None:
        pkg = self.package("")
        r = run(["--check", "src"], pkg)
        self.assertEqual((r.returncode, r.stdout, r.stderr), (0, "", ""))


if __name__ == "__main__":
    unittest.main()
