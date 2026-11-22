"""tools/codemods/split_docs.py: a mechanical split with an index, and every reference to the old files rewritten."""
import os
import subprocess
import sys
import tempfile
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(REPO, "tools", "codemods"))
import split_docs as S  # noqa: E402

DOC = "# Title\n\nintro\n\n## 1. First part\n\ntext\n```\n## not a heading\n```\n\n### Sub one\n\nmore\n\n## 2. Second `part`\n\nend\n"


class SplitTest(unittest.TestCase):
    def test_split_is_mechanical(self):
        pre, chapters = S.split(DOC)
        self.assertEqual([c[0] for c in chapters], ["01-first-part.md", "02-second-part.md"])
        index = S.index_text(pre, chapters)
        self.assertEqual(S.join_back(index, [c[2] for c in chapters]), DOC)
        self.assertIn("- [1. First part](01-first-part.md)", index)

    def test_fenced_heading_stays_in_its_chapter(self):
        _, chapters = S.split(DOC)
        self.assertIn("## not a heading", chapters[0][2])

    def test_refs_rewritten(self):
        _, chapters = S.split(DOC)
        tables = {"spec": S.heading_table("spec", chapters), "std": [], "internals": []}

        def rw(text):
            return S.rewrite_refs(text, tables)

        self.assertEqual(rw('see docs/spec.md "Sub one" now'), 'see docs/spec/01-first-part.md "Sub one" now')
        self.assertEqual(rw('docs/spec.md "second part"'), 'docs/spec/02-second-part.md "second part"')
        self.assertEqual(rw("[a](../spec.md#sub-one)"), "[a](../spec/01-first-part.md#sub-one)")
        self.assertEqual(rw("docs/spec.md and docs/std.md."), "docs/spec/index.md and docs/std/index.md.")
        self.assertEqual(rw("foo-spec.md, a/spec.md"), "foo-spec.md, a/spec.md")
        self.assertEqual(rw(rw("docs/spec.md")), "docs/spec/index.md")

    def test_end_to_end(self):
        with tempfile.TemporaryDirectory() as d:
            def git(*a):
                subprocess.run(["git", *a], cwd=d, check=True, capture_output=True)

            git("init", "-q")
            os.makedirs(os.path.join(d, "docs"))
            for name in S.DOCS:
                with open(os.path.join(d, "docs", f"{name}.md"), "w") as f:
                    f.write(DOC)
            with open(os.path.join(d, "docs", "other.md"), "w") as f:
                f.write("[s](../docs/spec.md#sub-one) docs/std.md\n")
            git("add", "-A")
            tables = S.split_all(d)
            git("add", "-A")
            S.rewrite_all(d, tables)
            self.assertFalse(os.path.exists(os.path.join(d, "docs", "spec.md")))
            with open(os.path.join(d, "docs", "other.md")) as f:
                self.assertEqual(f.read(), "[s](../docs/spec/01-first-part.md#sub-one) docs/std/index.md\n")


if __name__ == "__main__":
    unittest.main()
