"""The built-in lint rules of charmc (decision builtin-lints; docs/tooling.md "Built-in rules").

Each rule has a fixture tests/fmt_builtin/NAME.charmi (matches, then `// Not:` cases) with two goldens:
NAME.findings (`charmc fmt --rule builtin --check`: only NAME's findings) and NAME.fixed (after `charmi code fix` until
nothing changes; the fixture itself for a report-only rule).  A second `code fix` changes nothing and nothing
fixable is left.  The other tests cover the package settings: on by default, `[lints]`, groups, "fix",
`--list`, `charmc check` and suppression.

    uv run python -m unittest tests.charmc.test_builtin_lints   (CHARMC=path overrides the binary;
    CHARMI_UPDATE_GOLDENS=1 rewrites the goldens: review the diff)
"""

from __future__ import annotations

import glob
import os
import re
import shutil
import subprocess
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from test_fmt_charmc import ROOT, Tmp, charmc, read, run, write  # noqa: E402

FIXTURES = os.path.join(ROOT, "tests", "fmt_builtin")
UPDATE = os.environ.get("CHARMI_UPDATE_GOLDENS") == "1"

# The opt-in group of each opt-in rule (the others are on by default).
OPT_IN = {
    "if-not-else": "pedantic",
    "missing-docs": "pedantic",
    "throwaway-name": "pedantic",
    "allocator-first": "pedantic",
    "needless-ok": "pedantic",
    "manual-let-else": "pedantic",
    "heap-page": "restriction",
    "too-long-file": "restriction",
    "todo-owner": "restriction",
    "process-in-library": "restriction",
    "undocumented-unsafe-deref": "restriction",
}

FINDING = re.compile(r"^\S+:\d+:\d+: (?:warning|error|note)\[([a-z0-9-]+)\]")


def rule_of(fixture: str) -> str:
    name = os.path.basename(fixture)[: -len(".charmi")]
    return "process-in-library" if name == "process-in-library-main" else name


def rule_arg(rule: str) -> str:
    """The default groups and the rule's own."""
    return "--rule=builtin:correctness,style,complexity" + ("," + OPT_IN[rule] if rule in OPT_IN else "")


def run_fix(args: list[str], cwd: str) -> subprocess.CompletedProcess:
    """`charmi code fix ARGS` (what `charmc fmt --fix` was)."""
    p = subprocess.run([charmc(), "code", "fix"] + args, cwd=cwd, capture_output=True, text=True, timeout=300)
    return p


def fixes_left(stderr: str, rule: str) -> list[str]:
    """The findings of `rule` that still offer a fix (other rules' fixes are not this fixture's business)."""
    left, current = [], ""
    for line in stderr.splitlines():
        m = FINDING.match(line)
        if m:
            current = m.group(1)
        elif line.startswith("  fix: ") and current == rule:
            left.append(line)
    return left


def finding_rules(stderr: str) -> list[str]:
    return [m.group(1) for m in (FINDING.match(line) for line in stderr.splitlines()) if m]


def golden(path: str, actual: str, test: unittest.TestCase) -> None:
    if UPDATE:
        write(path, actual)
        return
    test.assertEqual(actual, read(path), path)


class FixtureTests(Tmp):
    def test_every_rule_has_a_fixture(self) -> None:
        r = run(["--rule", "builtin", "--list"], self.dir)
        names = [line.split()[0] for line in r.stdout.splitlines()[1:]]
        have = {rule_of(p) for p in glob.glob(os.path.join(FIXTURES, "*.charmi"))}
        self.assertEqual(sorted(set(names) - have), [])
        self.assertTrue(names)

    def test_fixtures(self) -> None:
        for fixture in sorted(glob.glob(os.path.join(FIXTURES, "*.charmi"))):
            with self.subTest(fixture=os.path.basename(fixture)):
                self.check_fixture(fixture)

    def check_fixture(self, fixture: str) -> None:
        rule = rule_of(fixture)
        base = fixture[: -len(".charmi")]
        f = self.write(os.path.basename(fixture), read(fixture))
        name = os.path.basename(f)
        r = run([rule_arg(rule), "--check", name], self.dir)
        self.assertEqual(r.returncode, 0, r.stderr)
        # A fixture matches its own rule only: the other rules have no false positives on it.
        self.assertEqual(sorted(set(finding_rules(r.stderr)) - {rule}), [], r.stderr)
        golden(base + ".findings", r.stderr, self)
        # Fixed until nothing changes (an outer fix leaves an inner one for the next run), then stable.
        for _ in range(3):
            before = read(f)
            fixed = run_fix(["--rule", "builtin:" + rule, name], self.dir)
            self.assertEqual(fixed.returncode, 0, fixed.stderr)
            self.assertNotIn("does not parse", fixed.stderr)
            run([rule_arg(rule), name], self.dir)  # the formatter, as `fmt --fix` was
            if read(f) == before:
                break
        stable = read(f)
        self.assertEqual(run_fix(["--rule", "builtin:" + rule, name], self.dir).returncode, 0)
        self.assertEqual(read(f), stable)
        again = run([rule_arg(rule), "--check", name], self.dir)
        self.assertEqual(fixes_left(again.stderr, rule), [], again.stderr)
        golden(base + ".fixed", read(f), self)


class SettingsTests(Tmp):
    SRC = ("fn f(a: u32) u32 {\n"
           "    var b = a\n"
           "    b = b +% 1\n"
           "    return b\n"
           "}\n\n"
           "pub fn main() void {}\n")

    def package(self, toml: str = "", src: str = SRC) -> str:
        self.write("pkg/charmi.toml", '[package]\nname = "p"\n\n' + toml)
        self.write("pkg/src/main.charmi", src)
        return os.path.join(self.dir, "pkg")

    def test_on_by_default_in_a_package_and_not_outside_one(self) -> None:
        r = run(["--check", "src"], self.package())
        self.assertEqual(finding_rules(r.stderr), ["compound-assign", "needless-return"])
        self.assertIn("src/main.charmi:3:5: warning[compound-assign]: `x = x OP y` is `x OP= y`\n"
                      "  help: write the compound assignment (`x += y`, `x +%= y`, ..)\n"
                      "  fix: b +%= 1 (`charmi code fix` applies it)\n", r.stderr)
        self.write("lone/a.charmi", self.SRC)
        self.assertEqual(finding_rules(run(["--check", "a.charmi"], os.path.join(self.dir, "lone")).stderr), [])

    def test_fix_applies_and_formats(self) -> None:
        pkg = self.package()
        r = run_fix([], pkg)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(read(os.path.join(pkg, "src/main.charmi")),
                         "fn f(a: u32) u32 {\n    var b = a\n    b +%= 1\n    b\n}\n\npub fn main() void {}\n")
        self.assertEqual(finding_rules(run(["--check"], pkg).stderr), [])

    def test_fix_twice_changes_nothing_the_second_time(self) -> None:
        pkg = self.package()
        path = os.path.join(pkg, "src/main.charmi")
        self.assertEqual(run_fix([], pkg).returncode, 0)
        once = read(path)
        second = run_fix([], pkg)
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertEqual(read(path), once)

    NESTED = ("pub fn main() void {\n"
              "    var a: i32 = 0\n"
              "    while a < 2 {\n"
              "        var b: i32 = 0\n"
              "        while b < 3 {\n"
              "            var c: i32 = 0\n"
              "            while c < 4 {\n"
              "                c +%= 1\n"
              "            }\n"
              "            b +%= 1\n"
              "        }\n"
              "        a +%= 1\n"
              "    }\n"
              "}\n")

    def test_one_fix_run_fixes_nested_findings_to_a_fixpoint(self) -> None:
        # The loops nest, so each round's fix leaves the inner loop for the next (one `code fix` run, no more).
        pkg = self.package(src=self.NESTED)
        r = run_fix([], pkg)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(finding_rules(run(["--check"], pkg).stderr), [])
        self.assertNotIn("while", read(os.path.join(pkg, "src/main.charmi")))

    def test_fix_with_one_rule_leaves_the_other_findings(self) -> None:
        pkg = self.package()
        r = run_fix(["--rule", "builtin:compound-assign"], pkg)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(read(os.path.join(pkg, "src/main.charmi")),
                         "fn f(a: u32) u32 {\n    var b = a\n    b +%= 1\n    return b\n}\n\npub fn main() void {}\n")

    def test_rule_and_group_levels(self) -> None:
        pkg = self.package('[lints]\nstyle = "allow"\ncompound-assign = "forbid"\n')
        r = run(["--check", "src"], pkg)
        self.assertEqual(r.returncode, 1)
        self.assertEqual(finding_rules(r.stderr), ["compound-assign"])
        self.assertIn("error[compound-assign]", r.stderr)

    def test_fix_level_rewrites_with_the_formatter(self) -> None:
        pkg = self.package('[lints]\ncompound-assign = "fix"\n')
        r = run([], pkg)
        self.assertIn("note[compound-assign]", r.stderr)
        self.assertIn("    b +%= 1\n", read(os.path.join(pkg, "src/main.charmi")))

    def test_opt_in_groups(self) -> None:
        src = "pub fn area(w: u32) u32 { w * w }\n\npub fn main() void {}\n"
        self.assertEqual(finding_rules(run(["--check", "src"], self.package("", src)).stderr), [])
        pkg = self.package('[fmt]\ngroups = ["pedantic"]\n', src)
        self.assertEqual(finding_rules(run(["--check", "src"], pkg).stderr), ["missing-docs"])
        pkg = self.package('[fmt]\ngroups = ["pedantic"]\n\n[lints]\nmissing-docs = "allow"\n', src)
        self.assertEqual(finding_rules(run(["--check", "src"], pkg).stderr), [])

    def test_mistakes(self) -> None:
        pkg = self.package('[fmt]\ngroups = ["pedantc"]\n\n[lints]\ntoo-long-fn = "fix"\n')
        r = run(["--check", "src"], pkg)
        self.assertEqual(r.returncode, 2)
        self.assertIn("charmi.toml:5: error: `fmt.groups` names `pedantc`, which is no group of built-in rules\n"
                      "  help: did you mean `pedantic`?\n", r.stderr)
        self.assertIn("charmi.toml:8: error: `too-long-fn` has no fix for `\"fix\"` to apply\n", r.stderr)
        r = run(["--rule", "builtin:nope", "--check", "src"], pkg)
        self.assertEqual(r.returncode, 2)
        self.assertIn("`nope` is no built-in rule or group", r.stderr)
        r = run(["--rule", "builtin:manual-try", "--check", "src"], pkg)
        self.assertEqual(finding_rules(r.stderr), [])

    def test_list(self) -> None:
        r = run(["--list"], self.package('[fmt]\ngroups = ["restriction"]\n\n[lints]\nneedless-return = "allow"\n'))
        self.assertEqual(r.returncode, 0)
        rows = {line.split()[0]: line.split()[1:4] for line in r.stdout.splitlines()[1:]}
        self.assertEqual(rows["self-assign"], ["lint", "correctness", "yes"])
        self.assertEqual(rows["needless-return"], ["allow", "style", "yes"])
        self.assertEqual(rows["missing-docs"], ["allow", "pedantic", "-"])
        self.assertEqual(rows["heap-page"], ["lint", "restriction", "-"])

    def test_suppression(self) -> None:
        src = self.SRC.replace("    b = b +% 1\n", "    // fmt-allow: compound-assign counted on purpose\n    b = b +% 1\n")
        r = run(["--check", "src"], self.package("", src))
        self.assertEqual(finding_rules(r.stderr), ["needless-return"])

    def test_limits_are_per_package_and_the_message_measures(self) -> None:
        body = "    g()\n" * 6
        src = "fn g() void {}\n\nfn long() void {\n" + body + "}\n\npub fn main() void {}\n"
        self.assertEqual(finding_rules(run(["--check", "src"], self.package("", src)).stderr), [])
        r = run(["--check", "src"], self.package("[fmt.limits]\nfn-lines = 5\n", src))
        self.assertIn("src/main.charmi:3:4: warning[too-long-fn]: this function is 8 lines long (blank and comment "
                      "lines not counted; a dispatch `match` counts 3) (the limit is 5)\n", r.stderr)
        bad = run(["--check", "src"], self.package("[fmt.limits]\nfn-lines = 0\nnope = 3\n", src))
        self.assertEqual(bad.returncode, 2)
        self.assertIn("`fmt.limits.fn-lines` must be a whole number from 1", bad.stderr)
        self.assertIn("`fmt.limits.nope` is not known", bad.stderr)

    def test_a_size_allow_needs_a_reason(self) -> None:
        src = "fn g() void {{}}\n\n{}fn long() void {{\n" + "    g()\n" * 6 + "}}\n\npub fn main() void {{}}\n"
        limits = "[fmt.limits]\nfn-lines = 5\n"
        bare = run(["--check", "src"], self.package(limits, src.format("// fmt-allow: too-long-fn\n")))
        self.assertEqual(finding_rules(bare.stderr), ["too-long-fn"])
        reasoned = run(["--check", "src"], self.package(limits, src.format("// fmt-allow: too-long-fn a table\n")))
        self.assertEqual(finding_rules(reasoned.stderr), [])

    def test_a_plugin_rule_takes_a_builtin_name(self) -> None:
        pkg = self.package('[fmt]\nplugins = ["rules.charmi"]\n')
        self.write("pkg/rules.charmi", 'import std.syntax.Rule\n\npub const rules = [\n'
                   '    Rule { name: "needless-return", on: .Fn("main"), action: .Lint, message: "mine" },\n]\n')
        r = run(["--check", "src"], pkg)
        self.assertIn("warning[needless-return]: mine\n", r.stderr)
        self.assertEqual(finding_rules(r.stderr), ["compound-assign", "needless-return"])

    def test_charmc_check_reports_them(self) -> None:
        pkg = self.package()
        p = subprocess.run([charmc(), "check", "src/main.charmi"], cwd=pkg, capture_output=True, text=True,
                           timeout=300)
        self.assertIn("warning[X0102]: `x = x OP y` is `x OP= y`\n --> src/main.charmi:3:5\n", p.stderr)
        self.assertIn("= note: built-in rule `compound-assign` (style), fixed by `charmi code fix` or the "
                      "editor's quick fix; `// fmt-allow: compound-assign` silences it here", p.stderr)


if __name__ == "__main__":
    unittest.main()
