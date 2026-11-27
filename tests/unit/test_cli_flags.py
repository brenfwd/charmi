"""cli.charmi's LONG_FLAGS (what `unknown_option` suggests from) names every long flag of the FLAGS table (FT1, in
cli/flags.charmi).

`parse_args` looks flags up in FLAGS; LONG_FLAGS is a separate string, so this keeps the two from drifting."""

from __future__ import annotations

import glob
import os
import re
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def cli_text() -> str:
    """cli.charmi and its modules (cli/*.charmi), one text."""
    src = os.path.join(ROOT, "charmc", "src")
    paths = [os.path.join(src, "cli.charmi")] + sorted(glob.glob(os.path.join(src, "cli", "*.charmi")))
    return "\n".join(open(p, encoding="utf-8").read() for p in paths)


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

    def test_debug_flags_are_neither_suggested_nor_in_a_usage(self) -> None:
        # The internal dumps are `charmi debug WHAT` (cli/debug.charmi); their flags stay for scripts and the seed.
        text = cli_text()
        start = text.index("const DEBUG_FLAGS: [_]Flag = [")
        debug = set(re.findall(r'name: "(--[a-z0-9][a-z0-9-]*)', text[start:text.index("\n]\n", start)]))
        self.assertIn("--emit-tokens", debug)
        self.assertEqual(sorted(debug & long_flags(text)), [])
        with open(os.path.join(ROOT, "charmc", "src", "usage.charmi"), encoding="utf-8") as f:
            usage = f.read()
        self.assertEqual([d for d in sorted(debug) if d in usage], [])

    def test_the_list_is_sorted(self) -> None:
        flags = cli_text()
        m = re.search(r'const LONG_FLAGS: \[\]u8 =\s*"([^"]*)"', flags)
        assert m
        self.assertEqual(m.group(1).split(","), sorted(m.group(1).split(",")))


if __name__ == "__main__":
    unittest.main()
