"""The Markdown docs name only what exists, and carry nothing project-internal (tools/doc_drift.py).

A doc that names a diagnostic code, a repository path or a `std.` name which the tree does not have is out of date:
the thing was renamed or removed and the page was not told.  A doc that cites a decision number, a planning
document or a private application was written for the people who built Charmi, not for its readers.  Both are
found here, per file and line, so the change that causes one fixes it (skill `charmi-docs`).
"""

import os
import sys
import tempfile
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

    def test_no_file_carries_an_internal_reference(self):
        """Source, tests, tools and configuration say nothing of how the project was built."""
        files = doc_drift.tracked_text()
        self.assertGreater(len(files), 1000)
        found = []
        for path in files:
            found += [f"{path}:{line}: {kind}: {text}" for line, kind, text in doc_drift.internal_findings(path)]
        self.assertEqual(found, [], "drop the reference, keeping what the comment explains (python3 tools/doc_drift.py):\n"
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
        history = {kind for kind, pattern in doc_drift.INTERNAL
                   if pattern.search("ported from the old tool by the coordinator, per STATE.md; see the master-ci log")}
        self.assertEqual(history, {"history wording", "queue wording"})
        for fine in ("two-phase 4 16 42", "phase 1 of the handshake", "a lane of the vector", "the port of the socket"):
            self.assertFalse(any(pattern.search(fine) for _, pattern in doc_drift.INTERNAL), fine)

    def test_internal_references_are_found_in_any_text_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            with open(os.path.join(tmp, "x.py"), "w", encoding="utf-8") as f:
                f.write("# fine\n# (lane some-task, decisions D-1234)\nx = 1  # Fridgie\n")
            with open(os.path.join(tmp, "blob.bin"), "wb") as f:
                f.write(b"\0D-1234")
            real_root, doc_drift.ROOT = doc_drift.ROOT, tmp
            try:
                found = doc_drift.internal_findings("x.py")
                self.assertEqual(doc_drift.internal_findings("blob.bin"), [])
            finally:
                doc_drift.ROOT = real_root
        self.assertEqual(sorted((line, text) for line, _, text in found),
                         [(2, "D-1234"), (2, "decisions D-1234"), (2, "lane some-task"), (3, "Fridgie")])


if __name__ == "__main__":
    unittest.main()
