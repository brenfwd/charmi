"""The Markdown docs name only what exists, and carry nothing project-internal (tools/doc_drift.py).

A doc that names a diagnostic code, a repository path or a `std.` name which the tree does not have is out of date:
the thing was renamed or removed and the page was not told.  A doc that cites a decision number, a planning
document or a private application was written for the people who built Charmi, not for its readers.  Both are
found here, per file and line, so the change that causes one fixes it (skill `charmi-docs`).
"""

import os
import sys
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(REPO, "tools"))
import doc_drift  # noqa: E402


class DocsDrift(unittest.TestCase):
    def test_docs_name_only_what_exists(self):
        codes = doc_drift.known_codes()
        self.assertGreater(len(codes), 100)
        found = []
        docs = doc_drift.tracked_docs()
        self.assertGreater(len(docs), 100)
        for doc in docs:
            found += [f"{doc}:{line}: {kind}: {text}" for line, kind, text in doc_drift.findings(doc, codes)]
        self.assertEqual(found, [], "fix the page, or the name it gives (python3 tools/doc_drift.py FILE.md):\n"
                         + "\n".join(found[:40]))

    def test_the_checks_have_teeth(self):
        """Each kind of finding is reported for a text that has it, and not for a pattern or a real name."""
        codes = doc_drift.known_codes()
        self.assertIn("L0001", codes)
        self.assertTrue(doc_drift.std_resolves("std.collections", "List"))
        self.assertTrue(doc_drift.std_resolves("std.fs", None))
        self.assertFalse(doc_drift.std_resolves("std.no_such_module", None))
        self.assertFalse(doc_drift.std_resolves("std.fs", "NoSuchItemAnywhere"))
        self.assertIsNotNone(doc_drift.PLACEHOLDER.search("std/NAME.charmi"))
        self.assertIsNotNone(doc_drift.PLACEHOLDER.search("tests/run/<name>.charmi"))
        self.assertIsNone(doc_drift.PLACEHOLDER.search("std/fs.charmi"))
        self.assertEqual([m.group(1) for m in doc_drift.CODE.finditer("see L0001, not .B2048 or X-L0001")], ["L0001"])
        kinds = {kind for kind, pattern in doc_drift.INTERNAL
                 if pattern.search("D-1234 (decision some-name) in docs/checklists/x.md, phase 7d of wave 22")}
        self.assertEqual(kinds, {"a decision number", "a decision name", "a planning document", "a planning round"})


if __name__ == "__main__":
    unittest.main()
