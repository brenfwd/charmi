"""The SQL conformance corpus (tests/sql/*/*.test, tools/sql_conformance.py) against tests/sql/expected.tsv.

It builds one program per corpus file (about two minutes), so it runs where it can matter: master-ci
(`CHARMI_SQL_CONFORMANCE=1`) and any lane that changes std/db, the corpus or the runner (`--affected` tiers).
A regression fails; a better result is listed, and `run --update` records it."""

from __future__ import annotations

import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "tools"))
sys.path.insert(0, ROOT)

import affected  # noqa: E402
import sql_conformance  # noqa: E402
from sqlconf import status  # noqa: E402
from tests import compiler  # noqa: E402

TOUCHES = ("std/db/", "std/db.charmi", "tests/sql/", "tools/sql_conformance.py", "tools/sqlconf/")
JOBS = 3


def corpus_is_relevant() -> bool:
    """True under master-ci, or when this lane's diff touches what the corpus measures."""
    if os.environ.get("CHARMI_SQL_CONFORMANCE") == "1":
        return True
    try:
        paths = affected.changed_paths(affected.default_base())
    except Exception:  # no trunk to diff against: run
        return True
    return any(p.startswith(TOUCHES) for p in paths)


class Corpus(unittest.TestCase):
    def test_corpus_matches_expected_statuses(self):
        compiler.skip_without_charmc(self)
        if not corpus_is_relevant():
            self.skipTest("no change to std/db, tests/sql or the runner (CHARMI_SQL_CONFORMANCE=1 forces it)")
        results = sql_conformance.run_corpus(sql_conformance.corpus_files(), JOBS)
        diff = status.compare(status.read_expected(sql_conformance.EXPECTED), results)
        problems = diff.regressions + [f"not in expected.tsv: {c}" for c in diff.unlisted] + [f"did not run: {c}" for c in diff.missing]
        self.assertEqual(problems, [], "run `uv run python tools/sql_conformance.py run -v` (and --update to record improvements)")


if __name__ == "__main__":
    unittest.main()
