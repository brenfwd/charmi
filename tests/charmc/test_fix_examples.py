"""The rule harness (tests/charmc/fix_harness.py) over every rule that declares `examples`: the built-in rules,
the plugin of tests/fix_harness/, its fixture pairs; and the harness itself, on rules that break each promise.

    uv run python -m unittest tests.charmc.test_fix_examples   (CHARMC=path overrides the binary)
"""

from __future__ import annotations

import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from fix_harness import REJECTED_BEFORE, check_example, check_fixtures, expect_rewrite, list_examples  # noqa: E402
from test_fmt_charmc import ROOT, Tmp  # noqa: E402

PLUGIN_DIR = os.path.join(ROOT, "tests", "fix_harness")
PLUGIN = os.path.join(PLUGIN_DIR, "rules.charmi")
BUILTIN = "--rule=builtin"


def builtin_args(rule: str) -> list[str]:
    return [f"--rule=builtin:{rule}"]


def fixing_rules(cwd: str) -> list[str]:
    from test_fmt_charmc import run
    rows = run(["--rule", "builtin", "--list"], cwd).stdout.splitlines()[1:]
    return [r.split()[0] for r in rows if r.split()[4:5] == ["yes"] or r.split()[3:4] == ["yes"]]


class BuiltinExamples(Tmp):
    def test_every_fixing_rule_has_an_example(self) -> None:
        have = {e.rule for e in list_examples([BUILTIN], self.dir)}
        self.assertEqual(sorted(set(fixing_rules(self.dir)) - have), [])

    def test_examples(self) -> None:
        for e in list_examples([BUILTIN], self.dir):
            with self.subTest(rule=e.rule):
                expect_rewrite(self, builtin_args(e.rule), e.before, e.after, REJECTED_BEFORE.get(e.rule))


class PluginExamples(Tmp):
    def test_examples(self) -> None:
        examples = list_examples(["--rule", PLUGIN], self.dir)
        self.assertEqual([e.rule for e in examples], ["size-is-len"])
        for e in examples:
            expect_rewrite(self, ["--rule", PLUGIN], e.before, e.after)

    def test_fixture_pairs(self) -> None:
        self.assertEqual(check_fixtures(["--rule", PLUGIN], PLUGIN_DIR), {})


class HarnessCatchesBrokenRules(Tmp):
    """Each promise fails on a rule that breaks it."""

    PRELUDE = "import std.syntax.Rule\n\npub const rules = [\n"
    BAG = ("const Bag = struct {\n    n: usize,\n\n    fn len(self: &Self) usize { self.n }\n"
           "    fn size(self: &Self) usize { self.n }\n}\n\nfn f(b: &Bag) usize {\n    BODY\n}\n\npub fn main() void {}\n")

    def problems(self, rewrite: str, body: str, after_body: str, rule_on: str = '.Method("size")',
                 args: str = "args: 0, ") -> list[str]:
        rule = self.write("rule.charmi", self.PRELUDE + f'    Rule {{ name: "r", on: {rule_on}, {args}action: .Rewrite, '
                          f'message: "m", rewrite: "{rewrite}" }},\n]\n')
        return check_example(["--rule", rule], self.BAG.replace("BODY", body), self.BAG.replace("BODY", after_body))

    def test_a_rule_that_works_has_no_problem(self) -> None:
        self.assertEqual(self.problems("$recv.len()", "b.size()", "b.len()"), [])

    def test_wrong_rewrite(self) -> None:
        self.assertIn("rewrite is not `after`", "\n".join(self.problems("$recv.len()", "b.size()", "b.n")))

    def test_not_idempotent(self) -> None:
        # The result still matches: `b.size().size()` grows on every run.
        got = "\n".join(self.problems("$recv.size().size()", "b.size()", "b.size().size()"))
        self.assertIn("a second run changes the result", got)

    def test_dropped_comment(self) -> None:
        # The rule rewrites the whole function, so the comment inside it goes.
        whole = "fn f(b: &Bag) usize {\\n    b.len()\\n}"
        got = "\n".join(self.problems(whole, "b.size()  // how many", "b.len()", '.Fn("f")', ""))
        self.assertIn("comments dropped", got)

    def test_result_does_not_type_check(self) -> None:
        got = "\n".join(self.problems("$recv.length()", "b.size()", "b.length()"))
        self.assertIn("`after` does not type-check", got)


if __name__ == "__main__":
    unittest.main()
