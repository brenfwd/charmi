"""`charmi explain` and `charmi completions`, run as a user runs them: the tree's own compiler
(build/bin/charmi, `./x build`) from a temporary directory outside the repository.

Every diagnostic that ends with `= for more: charmi explain CODE` must name a command that answers, so the
test takes the hint from a real compile error and runs it."""

import os
import re
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "tools"))
from xcli import compiler as xcompiler  # noqa: E402

CHARMC = xcompiler.BINARY
TIMEOUT = 300  # only stops a hung compile
MISMATCH = 'pub fn main() void {\n    let n: i32 = "seven"\n}\n'
HINT = re.compile(r"= for more: charmi explain (\w+)")


@unittest.skipUnless(os.access(CHARMC, os.X_OK), "build/bin/charmi is not built (`./x build`)")
class ExplainTests(unittest.TestCase):
    def charmi(self, *argv: str, cwd: str | None = None) -> subprocess.CompletedProcess:
        with tempfile.TemporaryDirectory() as tmp:
            return subprocess.run([CHARMC, *argv], cwd=cwd or tmp, env=xcompiler.own_std_env(), capture_output=True,
                                  text=True, timeout=TIMEOUT, check=False)

    def test_the_hint_a_diagnostic_prints_is_answered(self):
        with tempfile.TemporaryDirectory() as tmp:
            with open(os.path.join(tmp, "bad.charmi"), "w", encoding="utf-8") as f:
                f.write(MISMATCH)
            checked = self.charmi("check", "bad.charmi", cwd=tmp)
        hint = HINT.search(checked.stderr + checked.stdout)
        self.assertIsNotNone(hint, checked.stderr)
        proc = self.charmi("explain", hint.group(1))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertTrue(proc.stdout.startswith("T0001 type-mismatch (error, types)\n"), proc.stdout)
        self.assertIn("## Example", proc.stdout)
        self.assertIn("## Fix", proc.stdout)

    def test_a_name_a_lower_case_code_and_a_word_all_answer(self):
        self.assertEqual(self.charmi("explain", "type-mismatch").stdout, self.charmi("explain", "t0001").stdout)
        borrow = self.charmi("explain", "borrow")
        self.assertEqual(borrow.returncode, 0)
        self.assertIn("B0001 ", borrow.stdout)
        every = self.charmi("explain")
        self.assertEqual(every.returncode, 0)
        self.assertGreater(len(every.stdout.splitlines()), 200)

    def test_a_word_that_matches_nothing_fails_with_help(self):
        proc = self.charmi("explain", "zzqqxx")
        self.assertEqual(proc.returncode, 1)
        self.assertIn("no diagnostic code, name or summary holds `zzqqxx`", proc.stderr)
        self.assertIn("`charmi explain` lists every code", proc.stderr)

    def test_a_typo_of_a_code_or_a_name_is_offered_the_nearest(self):
        code = self.charmi("explain", "t9001")
        self.assertEqual(code.returncode, 1)
        self.assertIn("did you mean T0001 (type-mismatch)", code.stderr)
        name = self.charmi("explain", "type-mismach")
        self.assertEqual(name.returncode, 1)
        self.assertIn("= help: did you mean T0001 (type-mismatch)?", name.stderr)

    def test_every_page_of_compiler_explain_is_shown(self):
        pages = os.path.join(ROOT, "compiler", "explain")
        for page in sorted(os.listdir(pages)):
            code, ext = os.path.splitext(page)
            if ext != ".md" or page == "README.md":
                continue
            with open(os.path.join(pages, page), encoding="utf-8") as f:
                body = f.read().split("\n", 2)[2]
            proc = self.charmi("explain", code)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertIn(body.strip(), proc.stdout, code)

    def test_completions_name_every_command(self):
        for shell in ("bash", "zsh", "fish"):
            proc = self.charmi("completions", shell)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            for command in ("explain", "new", "init", "clean", "watch", "build"):
                self.assertIn(command, proc.stdout, shell)
        self.assertEqual(self.charmi("completions", "tcsh").returncode, 2)


if __name__ == "__main__":
    unittest.main()
