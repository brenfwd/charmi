"""cli.charmi's LONG_FLAGS (what `unknown_option` suggests from) names every long flag of the FLAGS table (FT1).

`parse_args` looks flags up in FLAGS; LONG_FLAGS is a separate string, so this keeps the two from drifting."""

from __future__ import annotations

import os
import re
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def cli_text() -> str:
    with open(os.path.join(ROOT, "charmc", "src", "cli.charmi"), encoding="utf-8") as f:
        return f.read()


def long_flags(text: str) -> set[str]:
    m = re.search(r'const LONG_FLAGS: \[\]u8 =\s*"([^"]*)"', text)
    assert m, "LONG_FLAGS not found"
    return set(m.group(1).split(","))


def parser_flags(text: str) -> set[str]:
    start = text.index("const FLAGS: [_]Flag = [")
    end = text.index("\n]\n", start)
    return set(re.findall(r'name: "(--[a-z0-9][a-z0-9-]*)', text[start:end]))


class LongFlagsTests(unittest.TestCase):
    def test_every_flag_of_the_parser_is_suggested(self) -> None:
        text = cli_text()
        self.assertEqual(sorted(parser_flags(text) - long_flags(text)), [])

    def test_the_list_names_no_flag_the_parser_lacks(self) -> None:
        text = cli_text()
        self.assertEqual(sorted(long_flags(text) - parser_flags(text)), [])

    def test_the_list_is_sorted(self) -> None:
        flags = cli_text()
        m = re.search(r'const LONG_FLAGS: \[\]u8 =\s*"([^"]*)"', flags)
        assert m
        self.assertEqual(m.group(1).split(","), sorted(m.group(1).split(",")))


if __name__ == "__main__":
    unittest.main()
