"""tools/codemods/renumber_codes.py: the rewrite rules on synthetic files, and the lint that refuses an
old-style (pre-w23, three-digit) code anywhere in the tracked tree."""

from __future__ import annotations

import importlib.util
import os
import subprocess
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
spec = importlib.util.spec_from_file_location("renumber_codes", os.path.join(ROOT, "tools", "codemods", "renumber_codes.py"))
rc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rc)


class RewriteTests(unittest.TestCase):
    def setUp(self) -> None:
        self.mapping = rc.Mapping()

    def test_codes_markers_and_lower_case_names_are_renamed(self) -> None:
        old = "// <- T001, S001\nerror[W001] t001_x.charmi `D009`"
        new = rc.rewrite_text(old, self.mapping)
        self.assertEqual(new, "// <- T0001, S0001\nerror[T0905] t0001_x.charmi `K0201`")

    def test_codes_after_an_escape_are_renamed(self) -> None:
        self.assertEqual(rc.rewrite_text(r're.compile(r"\bD005\b|\nT001")', self.mapping), r're.compile(r"\bF0204\b|\nT0001")')

    def test_rerun_changes_nothing(self) -> None:
        once = rc.rewrite_text("T001 d002 M005", self.mapping)
        self.assertEqual(rc.rewrite_text(once, self.mapping), once)

    def test_other_tokens_stay(self) -> None:
        text = "X509 P256 E402 T0001 xT001 T001x 0xD001 T0010"
        self.assertEqual(rc.rewrite_text(text, self.mapping), text)

    def test_merged_codes_share_one_new_code(self) -> None:
        self.assertEqual(self.mapping.rename["T015"], self.mapping.rename["I002"])

    def test_renumber_rewrites_and_moves_files(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            os.makedirs(os.path.join(root, "tests", "reject"))
            path = os.path.join(root, "tests", "reject", "t001_a.charmi")
            with open(path, "w") as f:
                f.write("let x: i32 = true  // <- T001\n")
            rewritten, moved = rc.renumber(root, self.mapping, ["tests/reject/t001_a.charmi"], use_git=False)
            self.assertEqual((rewritten, moved), (1, 1))
            with open(os.path.join(root, "tests", "reject", "t0001_a.charmi")) as f:
                self.assertEqual(f.read(), "let x: i32 = true  // <- T0001\n")


class OldCodeLint(unittest.TestCase):
    def test_no_old_style_code_in_the_tree(self) -> None:
        mapping = rc.Mapping()
        files = rc.tracked_files(ROOT)
        left = rc.check(ROOT, mapping, files)
        self.assertEqual(left, [], "old three-digit codes: run `uv run tools/codemods/renumber_codes.py`, then use the new code")


if __name__ == "__main__":
    unittest.main()
