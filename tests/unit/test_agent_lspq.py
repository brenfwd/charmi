"""./x sig | hover | def (.agents/skills/charmi-nav/scripts/lspq.py): one-shot answers from the language server."""

import contextlib
import importlib.util
import io
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SCRIPTS = os.path.join(ROOT, ".agents", "skills", "charmi-nav", "scripts")

sys.path.insert(0, SCRIPTS)
spec = importlib.util.spec_from_file_location("agent_lspq", os.path.join(SCRIPTS, "lspq.py"))
lspq = importlib.util.module_from_spec(spec)
spec.loader.exec_module(lspq)


def run(*argv):
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = lspq.main(list(argv))
    return code, out.getvalue()


class TextTests(unittest.TestCase):
    def test_hover_text_drops_fences_and_rules_and_shortens_paths(self):
        result = {"contents": {"kind": "markdown", "value": "```charmi\npub fn f(a: u8) bool\n```\n\n---\n\n"
                                                             "Doc.\n\n*defined in `/repo/std/a.charmi`*"}}
        self.assertEqual(lspq.hover_text(result, "/repo"),
                         ["pub fn f(a: u8) bool", "Doc.", "*defined in `std/a.charmi`*"])
        self.assertEqual(lspq.hover_text(None), [])

    def test_hover_text_is_capped(self):
        result = {"contents": {"value": "\n".join(f"line {i}" for i in range(40))}}
        lines = lspq.hover_text(result)
        self.assertEqual(len(lines), lspq.MAX_HOVER_LINES + 1)
        self.assertEqual(lines[-1], "(30 more lines)")

    def test_columns_count_utf16_units(self):
        self.assertEqual(lspq.utf16_col("ab", 1), 2)
        self.assertEqual(lspq.utf16_col("\U0001f600x", 1), 3)

    def test_a_target_names_the_words_of_its_line(self):
        target = lspq.Target("std/ascii.charmi:10")
        words = [w for w, _ in target.places]
        self.assertIn("is_digit", words)
        self.assertNotIn("pub", words)
        self.assertNotIn("fn", words)
        one = lspq.Target("std/ascii.charmi:10:is_digit")
        self.assertEqual(one.places, [("is_digit", 8)])

    def test_package_root_is_the_nearest_manifest(self):
        self.assertEqual(lspq.package_root(os.path.join(ROOT, "charmc", "src", "sema", "core.charmi"), ROOT),
                         os.path.join(ROOT, "charmc"))
        self.assertEqual(lspq.package_root(os.path.join(ROOT, "std", "ascii.charmi"), ROOT), ROOT)


class ServerTests(unittest.TestCase):
    """With a compiler: the server's answer; with a compiler older than the tree it may be the declaration's text,
    which carries the same signature."""

    def setUp(self):
        if not lspq.ctx.pick_compiler(ROOT)[0]:
            self.skipTest("no charmc built")
        here = os.getcwd()
        os.chdir(ROOT)
        self.addCleanup(os.chdir, here)

    def test_sig_prints_the_signature_and_the_range(self):
        code, out = run("sig", "is_digit", "std/ascii.charmi")
        self.assertEqual(code, 0)
        self.assertIn("std/ascii.charmi:10-10", out)
        self.assertIn("pub fn is_digit(c: u8) bool", out)

    def test_sig_of_an_unknown_name(self):
        code, out = run("sig", "no_such_function_anywhere_zz", "std/ascii.charmi")
        self.assertEqual(code, 1)
        self.assertIn("no definition", out)


if __name__ == "__main__":
    unittest.main()
