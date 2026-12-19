"""The SQL conformance corpus (tests/sql/*/*.test, tools/sql_conformance.py) against tests/sql/expected.tsv.

It builds one program per corpus file (about two minutes).
A regression fails; a better result is listed, and `run --update` records it."""

from __future__ import annotations

import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "tools"))
sys.path.insert(0, ROOT)

import sql_conformance  # noqa: E402
from sqlconf import status  # noqa: E402
from tests.unit.gaps import gap
from tests import compiler  # noqa: E402

JOBS = 3


class Corpus(unittest.TestCase):
    @gap("compiler/src/sema/macro/TODO.md", "std.sql conformance corpus statuses")
    def test_corpus_matches_expected_statuses(self):
        compiler.skip_without_charmi(self)
        results = sql_conformance.run_corpus(sql_conformance.corpus_files(), JOBS)
        diff = status.compare(status.read_expected(sql_conformance.EXPECTED), results)
        problems = diff.regressions + [f"not in expected.tsv: {c}" for c in diff.unlisted] + [f"did not run: {c}" for c in diff.missing]
        self.assertEqual(problems, [], "run `uv run python tools/sql_conformance.py run -v` (and --update to record improvements)")


if __name__ == "__main__":
    unittest.main()
