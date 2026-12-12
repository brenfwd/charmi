"""The `charmi code fix` rules, tools/fix/rules.charmi: every rule declares an example, and the harness
(tests/charmc/fix_harness.py) checks each one: the rewrite, idempotence, comments kept, `before` and `after` type-check.

    uv run python -m unittest tests.charmc.test_fix_port   (CHARMC=path overrides the binary)
"""

from __future__ import annotations

import os
import re
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from fix_harness import expect_rewrite, list_examples  # noqa: E402
from test_fmt_charmc import ROOT, Tmp  # noqa: E402

RULES = os.path.join(ROOT, "tools", "fix", "rules.charmi")
RULE_ARGS = ["--rule", RULES]


def declared_rules() -> list[str]:
    with open(RULES, encoding="utf-8") as f:
        return re.findall(r'^\s+name: "([a-z0-9-]+)",$', f.read(), re.M)


class PortedRules(Tmp):
    def test_every_rule_has_an_example(self) -> None:
        have = {e.rule for e in list_examples(RULE_ARGS, self.dir)}
        self.assertEqual(sorted(set(declared_rules()) - have), [])

    def test_examples(self) -> None:
        examples = list_examples(RULE_ARGS, self.dir)
        self.assertTrue(examples)
        for e in examples:
            with self.subTest(rule=e.rule):
                expect_rewrite(self, RULE_ARGS, e.before, e.after)


if __name__ == "__main__":
    unittest.main()
