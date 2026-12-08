"""Every `### D-NNNN:` heading in docs/decisions.md names one decision.

docs/decisions.md merges with `merge=union`, so two lanes that both take the next number land a duplicate
silently (tw-fatal's safe-fatal and stack-grow took the same number).  Take a number with
`tools/coord/decisions.py next-id` (or draft under docs/decisions/unassigned/), and renumber the later one when this
fails.  The duplicates below predate the check; the list may only shrink.

    uv run python -m unittest tests.unit.test_decision_ids
"""

from __future__ import annotations

import collections
import os
import re
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
HEADING = re.compile(r"^### D-(\d+)\b", re.M)

# Number -> heading count on the trunk when this check was added (2026-12-08).
KNOWN_DUPLICATES = {
    3010: 2, 3332: 2, 3340: 2, 3348: 2, 3369: 2, 3574: 2, 3577: 3, 3578: 2, 3579: 2,
    3580: 2, 3581: 2, 3582: 2, 3583: 2, 3584: 2, 3585: 2, 3586: 2, 3590: 2, 3596: 2,
}


def new_duplicates(text: str, known: dict[int, int] = KNOWN_DUPLICATES) -> list[str]:
    """The `D-NNNN` headings used more often than `known` allows."""
    counts = collections.Counter(int(n) for n in HEADING.findall(text))
    return [f"D-{n} ({c} headings)" for n, c in sorted(counts.items()) if c > known.get(n, 1)]


class DecisionIds(unittest.TestCase):
    def test_no_new_duplicate_number(self) -> None:
        with open(os.path.join(ROOT, "docs", "decisions.md"), encoding="utf-8") as f:
            dups = new_duplicates(f.read())
        self.assertEqual(dups, [], "renumber the later decision: `tools/coord/decisions.py next-id` gives a free one")

    def test_detects_a_duplicate(self) -> None:
        text = "### D-1: a\n\n### D-2: b\n\n### D-2: c\n"
        self.assertEqual(new_duplicates(text, {}), ["D-2 (2 headings)"])
        self.assertEqual(new_duplicates(text, {2: 2}), [])


if __name__ == "__main__":
    unittest.main()
