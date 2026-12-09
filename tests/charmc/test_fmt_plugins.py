"""fmt plugins (decision fmt-plugins; docs/tooling.md "fmt plugins"): `charmc fmt --rule FILE` and the
`[fmt] plugins` of charmi.toml -- lint, forbid and rewrite rules, suppression comments, exit codes and
determinism.  The example plugin is tests/fmt_plugins/rules.charmi.

    uv run python -m unittest tests.charmc.test_fmt_plugins   (CHARMC=path overrides the binary)
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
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
    "a.charmi:6:23: warning[unwrap]: `unwrap` panics on `None`\n"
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
        self.assertEqual(r.stderr, "a.charmi:2:7: warning[unwrap]: `unwrap` panics on `None`\n"
                                   "  help: match the option, or use `??`\n")

    def test_a_module_path_call_is_not_a_method(self) -> None:
        rules = self.write("r.charmi", 'import std.syntax.Rule\n\npub const rules = [\n'
                                       '    Rule { name: "page", on: .Method("page"), action: .Lint, message: "m" },\n]\n')
        self.write("a.charmi", "import std.heap\n\nfn f() void {\n    let a = heap.page()\n    let b = x.page()\n}\n")
        r = run(["--rule", rules, "--check", "a.charmi"], self.dir)
        self.assertEqual(r.stderr, "a.charmi:5:15: warning[page]: m\n")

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
        self.assertEqual(r.stderr, "a.charmi:7:15: warning[unwrap]: `unwrap` panics on `None`\n"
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
                         "  help: plugins are read as constant data: write the text itself (a `const` or `++` is not followed)\n"
                         f"{rules}:6:66: error: `Rule` has no field `colour`\n"
                         "  help: its fields: name, on, action, message, help, rewrite, args, skip_tests, where, fix, examples\n")

    def test_rewrite_template_needs_its_arguments(self) -> None:
        rules = self.write("r.charmi", 'import std.syntax.Rule\n\npub const rules = [\n'
                                       '    Rule { name: "r", on: .Call("f"), action: .Rewrite, message: "m", rewrite: "g($2)" },\n]\n')
        p = self.write("a.charmi", "fn h() void {\n    f(1)\n}\n")
        r = run(["--rule", rules, "a.charmi"], self.dir)
        self.assertEqual(r.returncode, 1)
        self.assertIn("a.charmi:2:5: note[r]: m (not rewritten: its `rewrite` uses `$2`, and this call has fewer arguments)\n", r.stderr)
        self.assertEqual(read(p), "fn h() void {\n    f(1)\n}\n")

    def test_usage(self) -> None:
        r = run(["--rule"], self.dir)
        self.assertEqual(r.returncode, 2)
        self.assertTrue(r.stderr.startswith("error: `--rule` needs a FILE, a fmt plugin\n"), r.stderr)

    def test_the_example_plugin_type_checks(self) -> None:
        p = subprocess.run([charmc(), "check", RULES, "--stdlib", os.path.join(ROOT, "std")],
                           capture_output=True, text=True, timeout=300)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)


def plugin(*rules: str) -> str:
    """A plugin source with these `Rule { ... }` lines."""
    return "import std.syntax.Rule\n\npub const rules = [\n" + "".join(f"    {r},\n" for r in rules) + "]\n"


UNWRAP = 'Rule { name: "unwrap", on: .Method("unwrap"), action: .Lint, message: "m" }'
PAGE = 'Rule { name: "page", on: .Call("std.heap.page"), action: .Forbid, message: "m" }'


class ReviewRegressionTests(Tmp):
    """Findings of the unit-1 correctness and ergonomics reviews."""

    def check(self, rules: str, src: str, write: bool = False) -> subprocess.CompletedProcess:
        r = self.write("r.charmi", rules)
        self.write("a.charmi", src)
        return run(["--rule", r, *([] if write else ["--check"]), "a.charmi"], self.dir)

    def test_a_method_is_reported_at_its_name_and_suppressed_on_that_line(self) -> None:
        chain = "fn f(x: ?i32) i32 {\n    x\n        .unwrap()\n}\n"
        self.assertEqual(self.check(plugin(UNWRAP), chain).stderr, "a.charmi:3:10: warning[unwrap]: m\n")
        allowed = chain.replace("        .unwrap()", "        // fmt-allow: unwrap\n        .unwrap()")
        self.assertEqual(self.check(plugin(UNWRAP), allowed).stderr, "")

    def test_suppression_with_crlf_and_on_a_member(self) -> None:
        crlf = "fn f(x: ?i32) i32 {\r\n    x.unwrap()  // fmt-allow: unwrap\r\n}\r\n"
        self.assertEqual(self.check(plugin(UNWRAP), crlf).stderr, "")
        member = ("const S = struct {\n    v: i32,\n\n    // fmt-allow: unwrap\n"
                  "    fn g(x: ?i32) i32 {\n        x.unwrap()\n    }\n}\n")
        self.assertEqual(self.check(plugin(UNWRAP), member).stderr, "")

    def test_an_allow_inside_a_string_silences_nothing(self) -> None:
        src = 'fn f(x: ?i32) void {\n    g(x.unwrap(), "// fmt-allow: unwrap")\n}\n'
        self.assertEqual(self.check(plugin(UNWRAP), src).stderr, "a.charmi:2:9: warning[unwrap]: m\n")

    def test_calls_through_an_alias_or_an_item_import_but_not_an_unimported_name(self) -> None:
        src = ("import std.heap as h\nimport std.heap.page\n\nfn f() void {\n"
               "    let a = h.page()\n    let b = page()\n}\n")
        r = self.check(plugin(PAGE), src)
        self.assertEqual(r.stderr, "a.charmi:5:13: error[page]: m\na.charmi:6:13: error[page]: m\n")
        self.assertEqual(self.check(plugin(PAGE), "fn f() void {\n    let a = heap.page()\n}\n").stderr, "")

    def test_a_compound_receiver_is_parenthesized(self) -> None:
        rule = 'Rule { name: "r", on: .Call("f"), args: 2, action: .Rewrite, message: "m", rewrite: "$1.g($2)" }'
        r = self.check(plugin(rule), "fn h() void {\n    f(a + b, 1)\n}\n", write=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(read(os.path.join(self.dir, "a.charmi")), "fn h() void {\n    (a + b).g(1)\n}\n")

    def test_overlapping_rewrites_apply_the_outer_one(self) -> None:
        rule = 'Rule { name: "r", on: .Call("f"), action: .Rewrite, message: "m", rewrite: "g($1)" }'
        r = self.check(plugin(rule), "fn h() void {\n    f(f(1))\n}\n")
        self.assertEqual(r.stderr, "a.charmi:2:5: note[r]: m\n  rewrite: g(f(1))\n"
                                   "a.charmi:2:7: note[r]: m (not rewritten: inside another rewrite; run again)\n"
                                   "1 of 1 files would be rewritten\n")

    def test_a_rewrite_that_does_not_parse_names_its_rule(self) -> None:
        rule = 'Rule { name: "r", on: .Call("f"), action: .Rewrite, message: "m", rewrite: "$1 +" }'
        r = self.check(plugin(rule), "fn h() void {\n    f(1)\n}\n", write=True)
        self.assertEqual(r.returncode, 1)
        self.assertIn("a.charmi: the rewrites of `r` give code that does not parse; the file is left unchanged",
                      r.stderr)
        self.assertEqual(read(os.path.join(self.dir, "a.charmi")), "fn h() void {\n    f(1)\n}\n")

    def test_an_ignored_file_is_left_to_itself(self) -> None:
        r = self.check(plugin(PAGE), "// fmt: ignore-file\nimport std.heap\n\nfn f() void {\n    let a = heap.page()\n}\n")
        self.assertEqual((r.returncode, r.stderr), (0, ""))

    def test_template_placeholders_are_checked_when_loading(self) -> None:
        for tmpl, msg in (("g($10)", "names an argument past `$9`"), ("g($)", "unknown `$` placeholder"),
                          ("g($argsx)", "uses `$argsx`, and its matcher binds no hole of that name"),
                          ("g($x)", "uses `$x`, and its matcher binds no hole of that name")):
            rule = 'Rule { name: "r", on: .Call("f"), action: .Rewrite, message: "m", rewrite: "%s" }' % tmpl
            r = self.check(plugin(rule), "fn h() void {}\n")
            self.assertEqual(r.returncode, 2, tmpl)
            self.assertIn(msg, r.stderr)

    def test_plugin_shape_mistakes(self) -> None:
        cases = (
            (plugin(UNWRAP).replace("import std.syntax.Rule\n", ""), "does not import `std.syntax.Rule`"),
            (plugin(UNWRAP.replace('"unwrap", on', '"Bad_Name", on')), "a rule's name is not kebab-case"),
            (plugin(UNWRAP.replace('message: "m"', 'message: "m", message: "n"')), "this field is given twice"),
            ("import std.syntax.Rule\n\nconst R = " + UNWRAP + "\n\npub const rules = [R]\n",
             "each rule must be a `Rule { ... }` literal"),
        )
        for rules, msg in cases:
            r = self.check(rules, "fn h() void {}\n")
            self.assertEqual(r.returncode, 2, rules)
            self.assertIn(msg, r.stderr)

    def test_rule_flag_mistakes(self) -> None:
        self.write("a.charmi", "fn h() void {}\n")
        r = run(["--rule", "--check", "a.charmi"], self.dir)
        self.assertEqual(r.returncode, 2)
        self.assertIn("`--rule` needs a FILE, a fmt plugin (not the option `--check`)", r.stderr)
        r = run(["--rule", "nope.charmi", "--check", "a.charmi"], self.dir)
        self.assertEqual(r.returncode, 2)
        self.assertIn("error: cannot read the fmt plugin `nope.charmi`", r.stderr)
        one = self.write("one.charmi", plugin(UNWRAP))
        two = self.write("two.charmi", plugin(UNWRAP))
        r = run(["--rule", one, "--rule", two, "--check", "a.charmi"], self.dir)
        self.assertEqual(r.returncode, 2)
        self.assertIn("two rules have this name", r.stderr)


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
        self.assertIn("1 of 1 files would be reformatted\n", r.stderr)

    def test_rule_levels_are_overridden(self) -> None:
        pkg = self.package('[fmt]\nplugins = ["tools/fmt/rules.charmi"]\n\n'
                           '[lints]\nno-page-alloc = "allow"\nunwrap = "forbid"\nprintln-method = "lint"\n')
        r = run(["--check", "src"], pkg)
        self.assertEqual((r.returncode, r.stdout), (1, ""))
        self.assertNotIn("no-page-alloc", r.stderr)
        self.assertIn("error[unwrap]", r.stderr)
        self.assertIn("warning[println-method]", r.stderr)

    def test_config_mistakes(self) -> None:
        pkg = self.package('[fmt]\nplugins = ["dep:other/rules.charmi"]\nsevere = true\n')
        r = run(["--check", "src"], pkg)
        self.assertEqual(r.returncode, 2)
        self.assertIn("charmi.toml:6: error: `fmt.severe` is not known\n", r.stderr)
        self.assertIn("charmi.toml:5: error: the fmt plugin `dep:other` names no dependency of this package\n"
                      "  help: add `other` to `[dependencies]`\n", r.stderr)

    def test_unknown_rule_level(self) -> None:
        pkg = self.package('[fmt]\nplugins = ["tools/fmt/rules.charmi"]\n\n[lints]\nnope = "lint"\nunwrap = "loud"\n')
        r = run(["--check", "src"], pkg)
        self.assertEqual(r.returncode, 2)
        self.assertEqual(r.stderr, "charmi.toml:8: error: `[lints]` names `nope`, which no built-in rule or fmt plugin defines\n"
                                   "  help: the rules of the fmt plugins: no-page-alloc, unwrap, println-method\n"
                                   "  help: `charmi fmt --list` lists the built-in rules too\n"
                                   "charmi.toml:9: error: `lints.unwrap` is \"loud\"\n"
                                   "  help: write \"allow\" (off), \"lint\" (a warning; or \"warn\"), \"forbid\" (an error; or \"deny\") "
                                   "or \"fix\" (`charmi fmt` applies its fix)\n")

    def test_every_unknown_name_is_reported_with_the_known_ones(self) -> None:
        pkg = self.package('[fmt]\nplugins = ["tools/fmt/rules.charmi"]\n\n[lints]\nunwrapp = "lint"\nnope = "loud"\nother = "lint"\n')
        r = run(["--check", "src"], pkg)
        self.assertEqual(r.returncode, 2)
        known = ("  help: the rules of the fmt plugins: no-page-alloc, unwrap, println-method\n"
                 "  help: `charmi fmt --list` lists the built-in rules too\n")
        self.assertEqual(r.stderr, "charmi.toml:8: error: `[lints]` names `unwrapp`, which no built-in rule or fmt plugin defines\n"
                         "  help: did you mean `unwrap`?\n" + known +
                         "charmi.toml:9: error: `lints.nope` is \"loud\"\n"
                         "  help: write \"allow\" (off), \"lint\" (a warning; or \"warn\"), \"forbid\" (an error; or \"deny\") "
                                   "or \"fix\" (`charmi fmt` applies its fix)\n"
                         "charmi.toml:10: error: `[lints]` names `other`, which no built-in rule or fmt plugin defines\n" + known)

    def test_a_misspelt_allow_is_a_warning(self) -> None:
        pkg = self.package('[fmt]\nplugins = ["tools/fmt/rules.charmi"]\n\n[lints]\nno-page-alloc = "allow"\n'
                           'println-method = "allow"\n')
        self.write("pkg/src/main.charmi", "fn main() void {}\n\nfn f(x: ?i32) i32 {\n    x.unwrap()  // fmt-allow: unwrapp\n}\n")
        r = run(["--check", "src"], pkg)
        self.assertEqual(r.returncode, 0)
        self.assertIn("src/main.charmi:4:7: warning[unwrap]", r.stderr)
        self.assertIn("src/main.charmi:4:31: warning[fmt-allow]: `// fmt-allow:` names `unwrapp`, which no built-in rule or fmt plugin defines\n"
                      "  help: did you mean `unwrap`?\n", r.stderr)

    def test_allowed_code_rules_build_nothing(self) -> None:
        # Gap 4: with every rule with code `allow`ed, the program is not built (this one would not compile).
        self.write("pkg/charmi.toml", '[package]\nname = "p"\n\n[fmt]\nplugins = ["r.charmi"]\n\n'
                   '[lints]\nbad = "allow"\n')
        self.write("pkg/r.charmi", plugin('Rule { name: "bad", on: .Call("f"), where: fn (n) { n.nope }, '
                                          'action: .Lint, message: "m" }'))
        self.write("pkg/src/main.charmi", "fn f() void {}\n\nfn main() void {\n    f()\n}\n")
        cache = os.path.join(self.dir, "cache")
        r = run(["--check", "src"], os.path.join(self.dir, "pkg"), env_extra={"XDG_CACHE_HOME": cache})
        self.assertEqual((r.returncode, r.stderr), (0, ""))
        self.assertFalse(os.path.isdir(os.path.join(cache, "charmi", "fmt-plugin")))

    def test_without_fmt_nothing_changes(self) -> None:
        pkg = self.package("")
        r = run(["--check", "src"], pkg)
        self.assertEqual((r.returncode, r.stdout, r.stderr), (0, "", ""))


LIB_RULES = plugin('Rule { name: "lib-unwrap", on: .MethodOn("Option", "unwrap"), action: .Forbid, message: "no unwrap" }')


class DependencyPluginTests(Tmp):
    """`dep:NAME` and `dep:NAME/path` in `[fmt] plugins`: a dependency's rules (unit 2)."""

    def workspace(self, plugins: str, export: str = '["fmt/rules.charmi"]') -> str:
        self.write("lintlib/charmi.toml", f'[package]\nname = "lintlib"\n\n[fmt]\nexport = {export}\n')
        self.write("lintlib/src/lintlib.charmi", "pub fn one() u32 { 1 }\n")
        self.write("lintlib/fmt/rules.charmi", LIB_RULES)
        self.write("app/charmi.toml", '[package]\nname = "app"\n\n[dependencies]\nlintlib = { path = "../lintlib" }\n\n'
                   f'[fmt]\nplugins = [{plugins}]\n')
        self.write("app/src/main.charmi", "pub fn main() void {}\n\nfn f(x: ?i32) i32 {\n    x.unwrap()\n}\n")
        return os.path.join(self.dir, "app")

    def test_exported_rules_of_a_dependency_run(self) -> None:
        r = run(["--check", "src"], self.workspace('"dep:lintlib"'))
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertEqual(r.stderr, "src/main.charmi:4:7: error[lib-unwrap]: no unwrap\n")

    def test_a_file_of_a_dependency(self) -> None:
        r = run(["--check", "src"], self.workspace('"dep:lintlib/fmt/rules.charmi"', export="[]"))
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn("error[lib-unwrap]", r.stderr)

    def test_dependency_mistakes(self) -> None:
        r = run(["--check", "src"], self.workspace('"dep:nope"'))
        self.assertEqual(r.returncode, 2)
        self.assertIn("charmi.toml:8: error: the fmt plugin `dep:nope` names no dependency of this package\n"
                      "  help: add `nope` to `[dependencies]`; the dependencies: lintlib\n", r.stderr)
        r = run(["--check", "src"], self.workspace('"dep:lintlib"', export="[]"))
        self.assertIn("error: the dependency `lintlib` exports no fmt plugins\n", r.stderr)
        r = run(["--check", "src"], self.workspace('"dep:lintlib/../x.charmi"'))
        self.assertIn("is not `dep:NAME` or `dep:NAME/path.charmi`", r.stderr)


def lint_positions(case: Tmp, on: str, src: str) -> str:
    """The `LINE:COL`s where a `.Lint` rule matching `on` reports in `src`."""
    case.write("r.charmi", plugin(f'Rule {{ name: "x", on: {on}, action: .Lint, message: "m" }}'))
    case.write("a.charmi", src)
    r = run(["--rule", "r.charmi", "--check", "a.charmi"], case.dir)
    case.assertEqual(r.returncode, 0, r.stderr)
    return "".join(line.split(": warning")[0].removeprefix("a.charmi:") + " " for line in r.stderr.splitlines())


class MatcherTests(Tmp):
    """The unit-2 matchers and combinators."""

    def lint(self, on: str, src: str) -> str:
        return lint_positions(self, on, src)

    def test_method_on_a_declared_type(self) -> None:
        src = ("import std.collections.List\n\nconst Box = struct { pub v: ?i32 }\n\n"
               "fn f(x: ?i32, l: List(u8), b: Box) void {\n    x.unwrap()\n    l.unwrap()\n"
               "    let y: Option(u8) = None\n    y.unwrap()\n    let z = Some(1)\n    z.unwrap()\n"
               "    var w = Box { v: None }\n    w.unwrap()\n    q.unwrap()\n}\n")
        self.assertEqual(self.lint('.MethodOn("Option", "unwrap")', src), "6:7 9:7 11:7 ")
        self.assertEqual(self.lint('.MethodOn("std.collections.List", "unwrap")', src), "7:7 ")
        self.assertEqual(self.lint('.MethodOn("Box", "unwrap")', src), "13:7 ")

    def test_a_local_hides_an_import(self) -> None:
        src = "import std.heap\n\nfn f(heap: H) void {\n    heap.page()\n}\n\nfn g() void {\n    heap.page()\n}\n"
        self.assertEqual(self.lint('.Call("std.heap.page")', src), "8:5 ")
        self.assertEqual(self.lint('.Method("page")', src), "4:10 ")

    def test_struct_literal_field_and_match(self) -> None:
        src = ("const P = struct { pub x: i32 }\n\nconst S = enum { A, B }\n\n"
               "fn f(p: P, s: S, o: ?i32) i32 {\n    let q = P { x: p.x }\n    let n = p.x()\n"
               "    match s {\n        S.A => 1,\n        _ => 2,\n    }\n    match o {\n        Some(v) => v,\n        None => 0,\n    }\n}\n")
        self.assertEqual(self.lint('.StructLit("P")', src), "6:13 ")
        self.assertEqual(self.lint('.Field("x")', src), "6:22 ")
        self.assertEqual(self.lint('.MatchOn("S")', src), "8:5 ")
        self.assertEqual(self.lint('.MatchOn("Option")', src), "12:5 ")

    def test_loop_shapes(self) -> None:
        src = ("fn f(xs: []u8) void {\n    for i in 0..xs.len {}\n    for i in 0..10 {}\n    for x in xs {}\n}\n")
        self.assertEqual(self.lint(".For(.Index)", src), "2:5 ")
        self.assertEqual(self.lint(".For(.Range)", src), "2:5 3:5 ")
        self.assertEqual(self.lint(".For(.Each)", src), "4:5 ")
        self.assertEqual(self.lint(".For(.Any)", src), "2:5 3:5 4:5 ")

    def test_attributes_functions_and_combinators(self) -> None:
        src = ("@inline\nfn f(x: ?i32) i32 {\n    x.unwrap()\n}\n\npub fn main() void {\n    let a: ?i32 = None\n"
               "    a.unwrap()\n}\n\ntest \"t\" {\n    let b: ?i32 = None\n    b.unwrap()\n}\n")
        self.assertEqual(self.lint('.Attr("inline")', src), "1:1 ")
        self.assertEqual(self.lint('.Fn("main")', src), "6:1 ")
        self.assertEqual(self.lint('.All(&[.Method("unwrap"), .Inside(&.Fn("main"))])', src), "8:7 ")
        self.assertEqual(self.lint('.All(&[.Method("unwrap"), .Not(&.InTest)])', src), "3:7 8:7 ")
        self.assertEqual(self.lint('.All(&[.Method("unwrap"), .InTest])', src), "13:7 ")
        self.assertEqual(self.lint('.Any(&[.Fn("main"), .Attr("inline")])', src), "1:1 6:1 ")

    def test_matcher_mistakes(self) -> None:
        self.write("r.charmi", plugin('Rule { name: "x", on: .Methd("unwrap"), action: .Lint, message: "m" }',
                                      'Rule { name: "y", on: .MethodOn("unwrap"), action: .Lint, message: "m" }',
                                      'Rule { name: "z", on: .All(&[]), action: .Lint, message: "m" }',
                                      'Rule { name: "w", on: .For(.Loop), action: .Lint, message: "m" }'))
        self.write("a.charmi", "fn f() void {}\n")
        r = run(["--rule", "r.charmi", "--check", "a.charmi"], self.dir)
        self.assertEqual(r.returncode, 2)
        self.assertIn("r.charmi:4:27: error: unknown matcher `.Methd`\n  help: did you mean `.Method`?", r.stderr)
        self.assertIn("r.charmi:5:27: error: `.MethodOn` takes the receiver's type and the method's name", r.stderr)
        self.assertIn("r.charmi:6:32: error: `.All` and `.Any` need at least one matcher", r.stderr)
        self.assertIn("r.charmi:7:32: error: `.For` takes a loop shape", r.stderr)


class CodePatternTests(Tmp):
    """`.Code` patterns with holes, statement sequences, `.Has`, `.HasParent`, `.Bind` (decision fx-pattern)."""

    def fmt(self, rule: str, src: str, write: bool = True) -> subprocess.CompletedProcess:
        r = self.write("r.charmi", plugin(rule))
        self.write("a.charmi", src)
        return run(["--rule", r, *([] if write else ["--check"]), "a.charmi"], self.dir)

    def rewrite(self, on: str, tmpl: str, src: str) -> str:
        rule = 'Rule { name: "r", on: %s, action: .Rewrite, message: "m", rewrite: "%s" }' % (on, tmpl)
        r = self.fmt(rule, src)
        self.assertEqual(r.returncode, 0, r.stderr)
        return read(os.path.join(self.dir, "a.charmi"))

    def test_a_hole_is_any_expression(self) -> None:
        src = "fn f(xs: List(u8)) usize {\n    xs.size() + (a + b).size()\n}\n"
        self.assertEqual(self.rewrite('.Code("$xs.size()")', "$xs.len()", src),
                         "fn f(xs: List(u8)) usize {\n    xs.len() + (a + b).len()\n}\n")

    def test_a_statement_sequence_moves_a_defer(self) -> None:
        src = ("fn f(a: Alloc) void {\n    var b = Buf.init(a)\n    b.push(1)\n    // keep\n    b.push(2)\n"
               "    defer b.deinit()\n    var c = Buf.init(a)\n    defer c.deinit()\n    c.push(3)\n}\n")
        out = self.rewrite('.Code("var $x = $init; $..between; defer $x.deinit()")',
                           "defer let $x = $init; $..between", src)
        self.assertEqual(out, "fn f(a: Alloc) void {\n    defer let b = Buf.init(a)\n    b.push(1)\n    // keep\n"
                              "    b.push(2)\n    defer let c = Buf.init(a)\n    c.push(3)\n}\n")
        again = self.fmt('Rule { name: "r", on: .Code("var $x = $init; $..between; defer $x.deinit()"), '
                         'action: .Lint, message: "m" }', out, write=False)
        self.assertEqual((again.returncode, again.stderr), (0, ""))

    def test_a_typed_hole(self) -> None:
        src = "fn f(xs: List(u8), s: Str) usize {\n    xs.size() + s.size()\n}\n"
        self.assertEqual(self.rewrite('.Code("($xs: List(_)).size()")', "$xs.len()", src),
                         "fn f(xs: List(u8), s: Str) usize {\n    xs.len() + s.size()\n}\n")

    def test_has_has_parent_and_bind(self) -> None:
        src = ("fn f(x: ?i32) i32 {\n    x.unwrap()\n}\n\nfn g() void {\n    h(1)\n}\n\n"
               "fn k(y: ?i32) void {\n    defer y.unwrap()\n}\n")
        lint = lambda on: lint_positions(self, on, src)
        self.assertEqual(lint('.All(&[.Fn("f"), .Has(&.Method("unwrap"))])'), "1:1 ")
        self.assertEqual(lint('.All(&[.Method("unwrap"), .HasParent(&.Code("defer $e"))])'), "10:13 ")
        self.assertEqual(self.rewrite('.Bind("call", &.Code("h($n)"))', "g2($call)", src).count("g2(h(1))"), 1)

    def test_pattern_mistakes_are_reported_at_the_pattern(self) -> None:
        cases = (('.Code("f($)")', "a `$` in a pattern is followed by a hole's name"),
                 ('.Code("f(")', "this pattern is not Charmi code"),
                 ('.Code("$..a; f()")', "a statement sequence starts and ends with a statement"),
                 ('.Code("f($..a, $..a)")', "a run `$..` is named once"),
                 ('.Bind("1x", &.Method("m"))', "`.Bind` takes a name"),
                 ('.Has(.Method("m"))', "`.Has` takes a reference to a matcher"))
        for on, msg in cases:
            r = self.fmt('Rule { name: "r", on: %s, action: .Lint, message: "m" }' % on, "fn f() void {}\n")
            self.assertEqual(r.returncode, 2, on)
            self.assertIn(msg, r.stderr, on)
        r = self.fmt('Rule { name: "r", on: .Code("$xs.size()"), action: .Rewrite, message: "m", rewrite: "$ys.len()" }',
                     "fn f() void {}\n")
        self.assertIn("this `rewrite` uses `$ys`, and its matcher binds no hole of that name\n  help: its holes: `$xs`",
                      r.stderr)


class LeftoverTests(Tmp):
    """Unit-1 review leftovers: `charmi.toml:LINE`, did-you-mean, `fmt-allow` by the lexer's comments."""

    def test_an_allow_in_a_string_after_a_blank_silences_nothing(self) -> None:
        self.write("r.charmi", plugin(UNWRAP))
        self.write("a.charmi", 'fn f(x: ?i32) void {\n    g(" // fmt-allow: unwrap", x.unwrap())\n}\n')
        r = run(["--rule", "r.charmi", "--check", "a.charmi"], self.dir)
        self.assertEqual(r.stderr, "a.charmi:2:34: warning[unwrap]: m\n")
        self.write("a.charmi", 'fn f(x: ?i32) void {\n    g(x.unwrap())//fmt-allow: unwrap\n}\n')
        r = run(["--rule", "r.charmi", "--check", "a.charmi"], self.dir)
        self.assertEqual(r.stderr, "")


class ReviewTwoTests(Tmp):
    """Findings of the unit-2 correctness and ergonomics reviews."""

    def lint(self, on: str, src: str) -> str:
        return lint_positions(self, on, src)

    def mistakes(self, *rules: str) -> str:
        self.write("r.charmi", plugin(*rules))
        self.write("a.charmi", "fn f() void {}\n")
        r = run(["--rule", "r.charmi", "--check", "a.charmi"], self.dir)
        self.assertEqual(r.returncode, 2, r.stderr)
        return r.stderr

    def test_shadowing_by_itself_resolves_to_the_earlier_binding(self) -> None:
        src = ("fn f(x: ?i32, y: Box) i32 {\n    let x = x\n    var y = (y)\n    let z = &z\n"
               "    x.unwrap()\n    y.unwrap()\n    z.unwrap()\n}\n")
        self.assertEqual(self.lint('.MethodOn("Option", "unwrap")', src), "5:7 ")

    def test_a_binding_ends_with_its_block(self) -> None:
        src = ("fn f(x: Box, c: bool) void {\n    if c {\n        let x: ?i32 = None\n        x.unwrap()\n    }\n"
               "    x.unwrap()\n    match c {\n        true => { let heap = 1 },\n        _ => {},\n    }\n"
               "    heap.page()\n}\n")
        self.assertEqual(self.lint('.MethodOn("Option", "unwrap")', src), "4:11 ")
        self.assertEqual(self.lint('.Call("heap.page")', src), "11:5 ")

    def test_self_is_the_innermost_type(self) -> None:
        src = ("pub const A = struct {\n    pub const B = struct {\n        o: ?i32,\n\n"
               "        fn f(self: &Self) void {\n            self.g()\n        }\n    }\n}\n")
        self.assertEqual(self.lint('.MethodOn("A", "g")', src), "")
        self.assertEqual(self.lint('.MethodOn("B", "g")', src), "6:18 ")

    def test_a_reference_receiver(self) -> None:
        src = "const C = struct { v: i32 }\n\nfn h(s: C, t: &C, u: &mut C) void {\n    s.g()\n    t.g()\n    u.g()\n}\n"
        self.assertEqual(self.lint('.MethodOn("C", "g")', src), "4:7 5:7 6:7 ")

    def test_an_index_loop_starts_at_zero(self) -> None:
        src = "fn f(xs: []u8) void {\n    for i in 1..xs.len {}\n    for i in 0..xs.len() {}\n}\n"
        self.assertEqual(self.lint(".For(.Index)", src), "3:5 ")

    def test_report_position_does_not_depend_on_operand_order(self) -> None:
        src = "fn f(x: ?i32) void {\n    x.unwrap()\n    x.expect()\n}\n"
        self.assertEqual(self.lint('.All(&[.Not(&.InTest), .Method("unwrap")])', src), "2:7 ")
        self.assertEqual(self.lint('.Any(&[.Method("unwrap"), .Method("expect")])', src), "2:7 3:7 ")

    def test_a_field_rewrite_has_a_receiver(self) -> None:
        self.write("r.charmi", plugin('Rule { name: "k", on: .Field("len"), action: .Rewrite, message: "m", rewrite: "$recv.size" }'))
        p = self.write("a.charmi", "fn f(xs: []u8) usize {\n    xs.len\n}\n")
        r = run(["--rule", "r.charmi", "a.charmi"], self.dir)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(read(p), "fn f(xs: []u8) usize {\n    xs.size\n}\n")

    def test_matchers_that_match_every_node_are_refused(self) -> None:
        err = self.mistakes('Rule { name: "a", on: .Not(&.InTest), action: .Lint, message: "m" }',
                            'Rule { name: "b", on: .All(&[.InTest, .Inside(&.Fn("main"))]), action: .Lint, message: "m" }',
                            'Rule { name: "c", on: .Any(&[.Method("x"), .InTest]), action: .Lint, message: "m" }')
        self.assertEqual(err.count("error: this matcher matches every node"), 3, err)
        self.assertIn("r.charmi:4:27: error: this matcher matches every node", err)

    def test_combinators_take_references(self) -> None:
        err = self.mistakes('Rule { name: "a", on: .All(&[.Method("x"), .Not(.InTest)]), action: .Lint, message: "m" }',
                            'Rule { name: "b", on: .All(&[.Method("x"), .Inside(.Fn("main"))]), action: .Lint, message: "m" }',
                            'Rule { name: "c", on: .All([.Method("x")]), action: .Lint, message: "m" }')
        self.assertIn("error: `.Not` takes a reference to a matcher, `.Not(&..)`", err)
        self.assertIn("error: `.Inside` takes a reference to a matcher, `.Inside(&..)`", err)
        self.assertIn("r.charmi:6:32: error: `.All` and `.Any` take a reference to the list, `&[..]`", err)

    def test_args_only_with_a_call_matcher(self) -> None:
        err = self.mistakes('Rule { name: "a", on: .Field("len"), args: 1, action: .Lint, message: "m" }',
                            'Rule { name: "b", on: .All(&[.Method("x"), .Not(&.InTest)]), args: 1, action: .Lint, message: "m" }')
        self.assertIn("r.charmi:4:48: error: `args` counts a call's arguments", err)
        self.assertNotIn("r.charmi:5:", err)

    def test_did_you_mean_for_kinds_and_actions(self) -> None:
        err = self.mistakes('Rule { name: "a", on: .For(.Indx), action: .Lint, message: "m" }',
                            'Rule { name: "b", on: .Literal(.Strr), action: .Lint, message: "m" }',
                            'Rule { name: "c", on: .Method("x"), action: .Warn, message: "m" }')
        self.assertIn("help: did you mean `.Index`?", err)
        self.assertIn("help: did you mean `.Str`?", err)
        self.assertIn("help: did you mean `.Lint`?", err)

    def test_allow_names_end_before_a_reason(self) -> None:
        self.write("r.charmi", plugin(UNWRAP))
        self.write("charmi.toml", '[package]\nname = "p"\n\n[fmt]\nplugins = ["r.charmi"]\n')
        self.write("src/main.charmi", "fn main() void {}\n\nfn f(x: ?i32) i32 {\n"
                   "    x.unwrap()  // fmt-allow: unwrap the list is never empty\n"
                   "    x.unwrap()  // fmt-allow: unwrapp, unwrap\n}\n")
        r = run(["--check", "src"], self.dir)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stderr, "src/main.charmi:5:31: warning[fmt-allow]: `// fmt-allow:` names `unwrapp`, "
                                   "which no built-in rule or fmt plugin defines\n  help: did you mean `unwrap`?\n"
                                   "  help: the rules of the fmt plugins: unwrap\n"
                         "  help: `charmi fmt --list` lists the built-in rules too\n")

    def test_messages_are_in_position_order(self) -> None:
        self.write("r.charmi", plugin(UNWRAP))
        self.write("charmi.toml", '[package]\nname = "p"\n\n[fmt]\nplugins = ["r.charmi"]\n')
        self.write("src/main.charmi", "fn main() void {}\n\n// fmt-allow: nope\nfn f(x: ?i32) i32 {\n    x.unwrap()\n}\n")
        r = run(["--check", "src"], self.dir)
        lines = [l for l in r.stderr.splitlines() if not l.startswith("  ")]
        self.assertEqual(lines, ["src/main.charmi:3:15: warning[fmt-allow]: `// fmt-allow:` names `nope`, which no built-in rule or fmt plugin defines",
                                 "src/main.charmi:5:7: warning[unwrap]: m"])

    def test_manifest_mistakes_name_their_line(self) -> None:
        toml = '[package]\nname = "p"\n\n[fmt]\nplugins = [\n    "r.charmi",\n    "tools/missing.charmi",\n]\n'
        self.write("r.charmi", plugin(UNWRAP))
        self.write("charmi.toml", toml)
        r = run(["--check"], self.dir)
        self.assertEqual(r.returncode, 2)
        self.assertTrue(r.stderr.startswith("charmi.toml:7: error: cannot read the fmt plugin `tools/missing.charmi`\n"
                                            "  help: looked for `"), r.stderr)
        self.assertIn("paths in `[fmt] plugins` are relative to charmi.toml\n", r.stderr)
        self.assertNotIn("Errno", r.stderr)
        for bad, msg in [('plugins = "r.charmi"', "`fmt.plugins` must be a list of strings"),
                         ('plugins = ["r.charmi", 3]', "`fmt.plugins` must be a list of strings"),
                         ('export = "r.charmi"', "`fmt.export` must be a list of strings"),
                         ('rules = 3', "`fmt.rules` is not known")]:
            self.write("charmi.toml", '[package]\nname = "p"\n\n[fmt]\n' + bad + "\n")
            r = run(["--check"], self.dir)
            self.assertEqual(r.returncode, 2, bad)
            self.assertIn("charmi.toml:5: error: " + msg + "\n", r.stderr)
            if "rules" not in bad:
                self.assertNotIn("is not known", r.stderr)
        self.write("charmi.toml", 'lints = 3\n\n[package]\nname = "p"\n')
        r = run(["--check"], self.dir)
        self.assertIn("charmi.toml:1: error: `lints` must be a table", r.stderr)
        self.write("charmi.toml", 'fmt = 3\n\n[package]\nname = "p"\n')
        r = run(["--check"], self.dir)
        self.assertIn("charmi.toml:1: error: `fmt` must be a table", r.stderr)

    def test_warn_and_deny_are_levels(self) -> None:
        self.write("r.charmi", plugin(UNWRAP))
        self.write("charmi.toml", '[package]\nname = "p"\n\n[fmt]\nplugins = ["r.charmi"]\n\n[lints]\nunwrap = "deny"\n')
        self.write("src/main.charmi", "fn main() void {}\n\nfn f(x: ?i32) i32 {\n    x.unwrap()\n}\n")
        r = run(["--check", "src"], self.dir)
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn("error[unwrap]", r.stderr)

    def test_a_long_function(self) -> None:
        body = "".join(f"    let a{i} = heap.page()\n    a{i}.unwrap()\n" for i in range(1000))
        self.write("a.charmi", "import std.heap\n\nfn f() void {\n" + body + "}\n")
        self.write("r.charmi", plugin(PAGE, UNWRAP, 'Rule { name: "q", on: .All(&[.MethodOn("Option", "x"), .Inside(&.Fn("f"))]), action: .Lint, message: "m" }'))
        r = run(["--rule", "r.charmi", "--check", "a.charmi"], self.dir)
        self.assertEqual(r.returncode, 1, r.stderr[-500:])
        self.assertEqual(r.stderr.count("error[page]"), 1000)


def check(args: list[str], cwd: str) -> subprocess.CompletedProcess:
    """`charmc check ARGS` in `cwd`."""
    p = subprocess.run([charmc(), "check"] + args, cwd=cwd, capture_output=True, text=True,
                       timeout=300 * max(1.0, float(os.environ.get("CHARMI_TIMEOUT_SCALE", "1") or "1")))
    return p


SEMA_RULES = plugin(
    'Rule { name: "opt-unwrap", on: .MethodOn("Option", "is_some"), action: .Lint, message: "is_some on an option" }',
    'Rule { name: "no-go", on: .Call("util.Thing.go"), action: .Forbid, message: "no go", help: "call stop" }',
)

UTIL = """pub const Thing = struct {
    pub v: ?i32,

    pub fn go(self: &Self) i32 { 1 }

    pub fn is_some(self: &Self) bool { true }
}

pub fn maybe() ?i32 { Some(1) }

pub fn thing() Thing { Thing { v: Some(3) } }
"""

# Receivers whose type the file does not write: a call's result, a field of a
# struct of another module; a method of another type named `is_some`.
MAIN = """import util

pub fn main() void {
    let a = util.maybe().is_some()
    let t = util.thing()
    let b = t.v.is_some()
    let c = t.is_some()
    let d = t.go()
}
"""


class SemaTests(Tmp):
    """Unit 3: matching over sema's types and callees (`charmc check`), decision fmt-plugins."""

    def package(self, rules_toml: str = "") -> str:
        self.write("pkg/charmi.toml", '[package]\nname = "p"\n\n[fmt]\nplugins = ["rules.charmi"]\n' + rules_toml)
        self.write("pkg/rules.charmi", SEMA_RULES)
        self.write("pkg/src/util.charmi", UTIL)
        self.write("pkg/src/main.charmi", MAIN)
        return os.path.join(self.dir, "pkg")

    def test_check_matches_any_receiver_and_resolves_callees_across_modules(self) -> None:
        r = check(["src/main.charmi"], self.package())
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertEqual(r.stderr.count("warning[X0102]: is_some on an option"), 2, r.stderr)
        self.assertIn("src/main.charmi:4:26", r.stderr)
        self.assertIn("src/main.charmi:6:17", r.stderr)
        self.assertNotIn("src/main.charmi:7:", r.stderr)  # `Thing.is_some` is not an option's
        self.assertIn("error[X0101]: no go", r.stderr)
        self.assertIn("src/main.charmi:8:13", r.stderr)
        self.assertIn("help: call stop", r.stderr)
        self.assertIn("fmt plugin rule `no-go`", r.stderr)

    def test_levels_and_allow_comments_apply(self) -> None:
        pkg = self.package('\n[lints]\nno-go = "allow"\n')
        self.write("pkg/src/main.charmi", MAIN.replace("let b = t.v.is_some()", "let b = t.v.is_some()  // fmt-allow: opt-unwrap"))
        r = check(["src/main.charmi"], pkg)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stderr.count("warning[X0102]"), 1, r.stderr)
        self.assertNotIn("X0101", r.stderr)

    def test_fmt_stays_syntactic(self) -> None:
        # Without sema the receivers' types are unknown and `t.go()` is no call of `util.Thing.go`.
        r = run(["--check", "src"], self.package())
        self.assertNotIn("opt-unwrap", r.stderr)
        self.assertNotIn("no-go", r.stderr)

    def test_too_many_errors_are_printed_with_plugins_on(self) -> None:
        # The plugins' own analysis of a program with MAX_ERRORS errors stops early (`TooManyErrors`): charmc check
        # used to end in I0001 with no diagnostic printed (w23 r-split-3).
        pkg = self.package()
        self.write("pkg/src/main.charmi",
                   "pub fn main() void {\n" + "".join(f'    let x{i}: u8 = "s"\n' for i in range(60)) + "}\n")
        r = check(["src/main.charmi"], pkg)
        self.assertNotIn("I0001", r.stderr)
        self.assertEqual(r.stderr.count("error[T0001]"), 50, r.stderr[-2000:])
        self.assertIn("error: aborting due to 50 previous errors", r.stderr)
        self.assertNotEqual(r.returncode, 0)

    def test_without_plugins_check_is_unchanged(self) -> None:
        pkg = self.package()
        self.write("pkg/charmi.toml", '[package]\nname = "p"\n')
        r = check(["src/main.charmi"], pkg)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("X0102", r.stderr)


class EditorParityTests(Tmp):
    """The language server shows what `charmc fmt --check` prints (tests/lsp/test_fmt_plugins.py)."""

    package = ManifestTests.package

    def test_the_server_reports_the_findings_charmc_fmt_prints(self) -> None:
        sys.path.insert(0, os.path.join(ROOT, "tests", "lsp"))
        from lsp_client import LspClient  # noqa: E402
        pkg = self.package('[fmt]\nplugins = ["tools/fmt/rules.charmi"]\n\n[lints]\nunwrap = "deny"\n')
        r = run(["--check"], pkg)
        printed = [ln.split(": ", 2)[:2] for ln in r.stderr.splitlines() if ln.startswith("src/main.charmi:")]
        self.assertEqual(len(printed), 3, r.stderr)
        path = os.path.join(pkg, "src", "main.charmi")
        c = LspClient(env={"XDG_CACHE_HOME": os.path.join(self.dir, "xdg")}, cwd=pkg)
        try:
            c.initialize()
            diags = [d for d in c.open("file://" + path, read(path)) if d.get("source") == "charmi-fmt"]
        finally:
            c.close()
        kinds = {1: "error", 2: "warning", 3: "note"}
        shown = [[f"src/main.charmi:{d['range']['start']['line'] + 1}:{d['range']['start']['character'] + 1}",
                  f"{kinds[d['severity']]}[{d['code']}]"] for d in diags]
        self.assertEqual(shown, printed)


class CodeTests(Tmp):
    """`where` and `fix` code (unit 3): the plugin is built into a program that charmc asks about each match over a
    pipe (std.syntax `serve`, decision fmt-plugins "the wire").  One build cache for the class, so that the same
    plugin text is built once."""

    cache = ""

    @classmethod
    def setUpClass(cls) -> None:
        cls.cache = tempfile.mkdtemp(prefix="charmc-fmt-code-")

    @classmethod
    def tearDownClass(cls) -> None:
        shutil.rmtree(cls.cache, ignore_errors=True)

    def fmt(self, rules: str, src: str, write: bool = False, **env: str) -> subprocess.CompletedProcess:
        self.write("r.charmi", rules)
        self.write("a.charmi", src)
        extra = {"XDG_CACHE_HOME": self.cache, **env}
        return run(["--rule", "r.charmi", *([] if write else ["--check"]), "a.charmi"], self.dir, env_extra=extra)

    def programs(self) -> list[str]:
        d = os.path.join(self.cache, "charmi", "fmt-plugin")
        return sorted(os.listdir(d)) if os.path.isdir(d) else []

    SRC = "fn f(a: i32, b: i32) i32 { a }\n\nfn g(xs: List(u8)) void {\n    f(1, 2)\n    f(3)\n    xs.size()\n}\n"

    def test_where_keeps_the_matches_it_accepts(self) -> None:
        rule = ('Rule { name: "two", on: .Call("f"), where: fn (n) { n.arg_count() == 2 and n.arg(1).text == "2" }, '
                'action: .Lint, message: "two arguments" }')
        r = self.fmt(plugin(rule), self.SRC)
        self.assertEqual((r.returncode, r.stderr), (0, "a.charmi:4:5: warning[two]: two arguments\n"))

    def test_fix_writes_the_replacement(self) -> None:
        rule = ('Rule {\n        name: "size",\n        on: .Method("size"),\n        action: .Rewrite,\n'
                '        message: "`len`",\n        fix: fn (n, out) {\n            out.add(n.recv().text)\n'
                '            out.add(".len()")\n        },\n    }')
        r = self.fmt(plugin(rule), self.SRC, write=True)
        self.assertEqual((r.returncode, r.stderr), (0, "a.charmi:6:8: note[size]: `len`\n  rewrite: xs.len()\n"))
        self.assertEqual(read(os.path.join(self.dir, "a.charmi")), self.SRC.replace("xs.size()", "xs.len()"))

    def test_a_named_function_and_a_module_of_the_plugin(self) -> None:
        self.write("helpers.charmi", "import std.syntax.Node\n\npub fn small(n: &Node) bool { n.arg(0).text == \"3\" }\n")
        rules = ('import helpers\nimport std.syntax.Rule\n\npub const rules = [\n'
                 '    Rule { name: "small", on: .Call("f"), where: helpers.small, action: .Forbid, message: "m" },\n]\n')
        r = self.fmt(rules, self.SRC)
        self.assertEqual((r.returncode, r.stderr), (1, "a.charmi:5:5: error[small]: m\n"))
        # The cache key holds the texts of the plugin's modules, also of one its module imports: a change is built
        # again, not answered by the old program.
        self.write("digits.charmi", "pub const SMALL: []u8 = \"1\"\n")
        self.write("helpers.charmi", "import digits\nimport std.syntax.Node\n\npub fn small(n: &Node) bool { n.arg(0).text == digits.SMALL }\n")
        r = self.fmt(rules, self.SRC)
        self.assertEqual((r.returncode, r.stderr), (1, "a.charmi:4:5: error[small]: m\n"))
        self.write("digits.charmi", "pub const SMALL: []u8 = \"3\"\n")
        r = self.fmt(rules, self.SRC)
        self.assertEqual((r.returncode, r.stderr), (1, "a.charmi:5:5: error[small]: m\n"))
        self.write("helpers.charmi", "import std.syntax.Node\n\npub fn small(n: &Node) bool { n.arg(0).text == \"1\" }\n")
        r = self.fmt(rules, self.SRC)
        self.assertEqual((r.returncode, r.stderr), (1, "a.charmi:4:5: error[small]: m\n"))

    def test_a_program_is_built_once_per_text(self) -> None:
        rule = 'Rule { name: "any", on: .Call("f"), where: fn (n) { n.kind == .Call }, action: .Lint, message: "m" }'
        before = set(self.programs())
        self.fmt(plugin(rule), self.SRC)
        built = set(self.programs()) - before
        self.assertEqual(len(built), 1)
        exe = os.path.join(self.cache, "charmi", "fmt-plugin", built.pop(), "plugin")
        stamp = os.stat(exe).st_ino
        r = self.fmt(plugin(rule), self.SRC)
        self.assertEqual(r.stderr.count("warning[any]"), 2)
        self.assertEqual(os.stat(exe).st_ino, stamp)  # reused, not rebuilt

    def test_a_crash_names_the_rule_and_the_match(self) -> None:
        rules = plugin('Rule { name: "boom", on: .Call("f"), where: fn (n) { process.exit(3) }, action: .Lint, '
                       'message: "m" }').replace("import std.syntax.Rule\n", "import std.process\nimport std.syntax.Rule\n")
        r = self.fmt(rules, self.SRC)
        self.assertEqual(r.returncode, 1)
        self.assertEqual(r.stderr, "a.charmi:4:5: error[boom]: the plugin's code failed on this match: it exited with "
                                   "status 3\n  help: its own message, if any, is above; the rules with code are "
                                   "skipped for the rest of the run\n")

    def test_a_program_that_does_not_answer_is_stopped(self) -> None:
        spin = 'fn (n) { var i: u64 = 1\n while i > 0 { i = i | 1 }\n false }'
        r = self.fmt(plugin(f'Rule {{ name: "spin", on: .Call("f"), where: {spin}, action: .Lint, message: "m" }}'),
                     self.SRC, CHARMI_FMT_PLUGIN_TIMEOUT="1")
        self.assertEqual(r.returncode, 1)
        self.assertIn("a.charmi:4:5: error[spin]: the plugin's code did not answer about this match within 1 s\n",
                      r.stderr)
        self.assertEqual(r.stderr.count("error[spin]"), 1)

    def test_a_plugin_that_does_not_build_points_at_itself(self) -> None:
        r = self.fmt(plugin('Rule { name: "bad", on: .Call("f"), where: fn (n) { n.nope }, action: .Lint, '
                            'message: "m" }'), self.SRC)
        self.assertEqual(r.returncode, 2)
        self.assertIn("error: cannot build the program of the fmt plugin's `where` / `fix` code:\n", r.stderr)
        self.assertIn("r.charmi:4:", r.stderr)
        self.assertNotIn("plugin_0", r.stderr)

    def test_the_tooling_example(self) -> None:
        doc = read(os.path.join(ROOT, "docs", "tooling.md"))
        section = doc[doc.index("### Code: `where` and `fix`"):]
        example = section[section.index("```\n") + 4:]
        example = example[:example.index("```\n")]
        src = ("fn g(xs: List(u8)) void {\n    xs.reserve(0)\n    xs.reserve(8)\n    xs.size()\n    xs.push(1)\n"
               "    for x in xs {\n        if x > 0 { xs.push(x) }\n    }\n}\n")
        r = self.fmt(example, src)
        self.assertEqual(r.returncode, 1)  # the rewrite is pending under --check
        self.assertEqual(r.stderr, "a.charmi:2:8: warning[reserve-zero]: reserves nothing\n"
                                   "a.charmi:4:8: note[size-is-len]: `size()` is `len()`\n  rewrite: xs.len()\n"
                                   "a.charmi:7:23: warning[push-in-loop]: reserve before the loop\n"
                                   "1 of 1 files would be rewritten\n")

    def test_parent_goes_up_to_the_function(self) -> None:
        # Gap 5: `parent()` walks from the match up to its function, then `.Absent`.
        where = ('fn (n) {\n        var last = n.parent()\n        var p = last.parent()\n'
                 '        while p.kind != .Absent {\n            last = p\n            p = p.parent()\n        }\n'
                 '        last.kind == .Fn and last.name == "g" and n.arg(0).parent().text == n.text\n    }')
        r = self.fmt(plugin(f'Rule {{ name: "up", on: .Call("f"), where: {where}, action: .Lint, message: "m" }}'),
                     self.SRC)
        self.assertEqual((r.returncode, r.stderr), (0, "a.charmi:4:5: warning[up]: m\na.charmi:5:5: warning[up]: m\n"))

    def test_a_std_change_builds_the_program_again(self) -> None:
        # Gap 1: std is part of the key, so an edited std does not reuse a program built against the old one.
        std = os.path.join(self.dir, "std")
        shutil.copytree(os.path.join(ROOT, "std"), std)
        rule = plugin('Rule { name: "one", on: .Call("f"), where: fn (n) { n.arg_count() == 1 }, action: .Lint, '
                      'message: "m" }')
        before = set(self.programs())
        r = self.fmt(rule, self.SRC, CHARMI_STDLIB=std)
        self.assertEqual((r.returncode, r.stderr), (0, "a.charmi:5:5: warning[one]: m\n"))
        self.assertEqual(len(set(self.programs()) - before), 1)
        self.fmt(rule, self.SRC, CHARMI_STDLIB=std)
        self.assertEqual(len(set(self.programs()) - before), 1, "the same std reuses the program")
        with open(os.path.join(std, "syntax.charmi"), "a", encoding="utf-8") as f:
            f.write("\n// edited\n")
        r = self.fmt(rule, self.SRC, CHARMI_STDLIB=std)
        self.assertEqual((r.returncode, r.stderr), (0, "a.charmi:5:5: warning[one]: m\n"))
        self.assertEqual(len(set(self.programs()) - before), 2)

    def test_a_standard_library_found_from_the_working_directory_builds_the_program(self) -> None:
        # A charmc with no std above its executable (a cached compiler) finds std from the working directory; the
        # program's build runs in the cache directory, so it is handed that std, absolute (lane style-lint: the
        # build failed with N0201 "cannot find module `std.syntax`").
        bin_dir = tempfile.mkdtemp(prefix="charmc-bin-")  # not below the `std` of the working directory
        self.addCleanup(shutil.rmtree, bin_dir, True)
        exe = os.path.join(bin_dir, "charmc")
        try:
            os.link(charmc(), exe)  # /proc/self/exe names the link, not the tree's charmc
        except OSError:
            shutil.copy2(charmc(), exe)
        os.symlink(os.path.join(ROOT, "std"), os.path.join(self.dir, "std"))
        # A message of its own: a program cached by an earlier run is not reused.
        tag = os.path.basename(self.dir).replace("-", "_")
        self.write("r.charmi", plugin('Rule { name: "one", on: .Call("f"), where: fn (n) { n.arg_count() == 1 }, '
                                      f'action: .Lint, message: "{tag}" }}'))
        self.write("a.charmi", self.SRC)
        env = {k: v for k, v in os.environ.items() if k != "CHARMI_STDLIB"}
        p = subprocess.run([exe, "fmt", "--rule", "r.charmi", "--check", "a.charmi"], cwd=self.dir,
                           capture_output=True, text=True, env=env, timeout=600)
        self.assertEqual((p.returncode, p.stderr), (0, f"a.charmi:5:5: warning[one]: {tag}\n"))

    def test_a_syntax_error_in_a_rule_is_reported_where_it_is(self) -> None:
        # Gap 2: a `;` inside a closure is the parser's error at its position, not a shape mistake.
        r = self.fmt(plugin('Rule { name: "two", on: .Call("f"), where: fn (n) { let k = 2; n.arg_count() == k }, '
                            'action: .Lint, message: "m" }'), self.SRC)
        self.assertEqual(r.returncode, 2)
        self.assertIn("unexpected `;` (Charmi does not use semicolons)", r.stderr)
        self.assertIn("r.charmi:4:66", r.stderr)
        self.assertIn("error: fmt plugin `r.charmi` has syntax errors\n", r.stderr)
        self.assertNotIn("literal", r.stderr)

    def test_rules_skipped_after_a_crash_are_named(self) -> None:
        # Gap 3: after the crash in a.charmi, b.charmi's matches are skipped with one note; the status stays 1.
        rules = plugin('Rule { name: "boom", on: .Call("f"), where: fn (n) { process.exit(3) }, action: .Lint, '
                       'message: "m" }').replace("import std.syntax.Rule\n", "import std.process\nimport std.syntax.Rule\n")
        self.write("b.charmi", self.SRC)
        self.write("c.charmi", "fn h() void {}\n")
        self.write("r.charmi", rules)
        self.write("a.charmi", self.SRC)
        r = run(["--rule", "r.charmi", "--check", "a.charmi", "b.charmi", "c.charmi"], self.dir,
                env_extra={"XDG_CACHE_HOME": self.cache})
        self.assertEqual(r.returncode, 1)
        self.assertTrue(r.stderr.endswith(
            "note: the rules with code (`boom`) were skipped in 1 later file, `b.charmi`, after the plugin's code "
            "failed\n  help: fix the failure reported above and run again\n"), r.stderr)
        self.assertEqual(r.stderr.count("error[boom]"), 1)

    def test_code_mistakes(self) -> None:
        r = self.fmt(plugin('Rule { name: "a", on: .Call("f"), where: 3, action: .Lint, message: "m" }',
                            'Rule { name: "b", on: .Call("f"), fix: fn (n, out) { out.add("x") }, action: .Lint, message: "m" }',
                            'Rule { name: "c", on: .Call("f"), action: .Rewrite, rewrite: "x", fix: fn (n, out) { out.add("x") }, message: "m" }'),
                     self.SRC)
        self.assertEqual(r.returncode, 2)
        self.assertIn("r.charmi:4:46: error: `where` must be a function or a closure\n"
                      "  help: e.g. `where: fn (n) { n.arg_count() == 2 }` (`n` is a `std.syntax.Node`)\n", r.stderr)
        self.assertIn("error: `fix` writes a replacement, and this rule does not rewrite\n", r.stderr)
        self.assertIn("error: this rule has both `rewrite` and `fix`\n", r.stderr)


if __name__ == "__main__":
    unittest.main()
