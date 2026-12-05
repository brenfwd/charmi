"""`./x try`: the words after `--` are the program's arguments for `run`, compiler flags for the other modes."""

import argparse
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "tools"))
from xcli import run  # noqa: E402


def parsed(*argv: str) -> argparse.Namespace:
    p = argparse.ArgumentParser()
    sub = p.add_subparsers(dest="cmd")
    run.add_try(sub)
    args = p.parse_args(["try", *run.split_after_dashes(list(argv))])
    run.validate(p, args)
    return args


class TryArgsTests(unittest.TestCase):
    def test_run_passes_the_words_after_dashes_to_the_program(self):
        args = parsed("run", "--", "a", "--help", "b c")
        self.assertEqual(run.try_tail(args), ["--", "a", "--help", "b c"])

    def test_check_passes_them_as_compiler_flags(self):
        self.assertEqual(run.try_tail(parsed("check", "--", "--help")), ["--help"])

    def test_no_dashes_no_tail(self):
        self.assertEqual(run.try_tail(parsed("run")), [])


if __name__ == "__main__":
    unittest.main()
