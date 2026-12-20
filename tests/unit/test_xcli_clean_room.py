"""A checkout with a `.clean-room` file never shows a line of its forbidden paths through the navigation commands
(tools/xcore/clean_room.py): default searches skip them with a note, explicit paths are refused with status 2, and
a path that only shares a prefix (`charmi` beside `charmc/src`) is never caught."""

import contextlib
import io
import os
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

sys.path.insert(0, os.path.join(ROOT, "tools"))
from xcli import common  # noqa: E402,F401  (sets the shared xcore root, loads the Charmi languages)
from xcli.__main__ import main as xmain  # noqa: E402
from xcore import clean_room, text  # noqa: E402

FILES = {
    "charmc/src/old.charmi": "// old\npub fn secret_helper() i32 {\n    1\n}\n",
    "charmc/tests/old_test.charmi": "fn secret_helper_test() {}\n",
    "compiler/src/new.charmi": "// new\npub fn secret_helper() i32 {\n    2\n}\n",
    "std/lib.charmi": "// lib\npub fn secret_helper() i32 {\n    3\n}\n",
    "docs/internals/design.md": "# Design\n\nsecret_helper details\n",
    "docs/guide.md": "# Guide\n\nsecret_helper usage\n",
}
MARKER = "# the old compiler\ncharmc/src\ncharmc/tests/\n\ndocs/internals\n"
OLD_LINES = ("charmc/src", "charmc/tests", "docs/internals")
NOTE = "3 forbidden paths skipped (clean room)"


class CleanRoomTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = tmp.name
        for rel, body in FILES.items():
            os.makedirs(os.path.dirname(os.path.join(self.root, rel)), exist_ok=True)
            self.write(rel, body)
        self.git("init", "-q")
        self.git("add", ".")
        self.git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "x")
        old = text.ROOT
        text.ROOT = self.root
        self.addCleanup(setattr, text, "ROOT", old)
        clean_room._noted = False

    def write(self, rel, body):
        with open(os.path.join(self.root, rel), "w", encoding="utf-8") as f:
            f.write(body)

    def git(self, *argv):
        subprocess.run(["git", "-C", self.root, *argv], check=True, capture_output=True)

    def enter(self):
        self.write(clean_room.MARKER, MARKER)

    def run_x(self, *argv):
        """(exit status, stdout) of `./x ARGV`; a refusal is its SystemExit status."""
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            try:
                code = xmain(list(argv))
            except SystemExit as stop:
                code = stop.code
        clean_room._noted = False
        return code, out.getvalue()

    def assert_no_old_lines(self, out):
        for forbidden in OLD_LINES:
            self.assertNotIn(forbidden, out)
        self.assertNotIn("old.charmi", out)
        self.assertNotIn("old_test", out)
        self.assertNotIn("design.md", out)

    def test_without_marker_everything_is_searched(self):
        _, out = self.run_x("grep", "secret_helper", ".")
        self.assertIn("charmc/src/old.charmi", out)
        self.assertIn("docs/internals/design.md", out)
        self.assertNotIn("clean room", out)

    def test_default_search_skips_forbidden_paths_with_one_note(self):
        self.enter()
        for argv in (("grep", "secret_helper", "."), ("grep", "secret_helper", "charmc", "docs"),
                     ("uses", "secret_helper"), ("find", "secret_helper"), ("sym", "secret_helper")):
            code, out = self.run_x(*argv)
            self.assertIn(NOTE, out, argv)
            self.assertEqual(out.count("clean room"), 1, argv)
            self.assertIn("secret_helper", out.replace("forbidden", ""), argv)
            self.assert_no_old_lines(out)

    def test_explicit_forbidden_path_is_refused_with_status_2(self):
        self.enter()
        for argv in (("grep", "secret_helper", "charmc/src"), ("grep", "secret_helper", "charmc/src/old.charmi"),
                     ("grep", "secret_helper", "charmc/src/*.charmi"), ("grep", "secret_helper", "charmc/tests"),
                     ("uses", "secret_helper", "docs/internals"), ("sym", "secret_helper", "charmc/src"),
                     ("outline", "charmc/src/old.charmi"), ("at", "charmc/src/old.charmi:2"),
                     ("at", "charmc/src/old.charmi@HEAD:2"), ("doc", "docs/internals/design.md"),
                     ("map", "charmc/src"), ("grep", "--rev", "HEAD", "secret_helper", "charmc/src"),
                     ("changed", "HEAD", "charmc/src")):
            code, out = self.run_x(*argv)
            self.assertEqual(code, 2, argv)
            self.assertEqual(out, "", argv)

    def test_refusal_message_is_one_line_on_stderr(self):
        self.enter()
        err = io.StringIO()
        with contextlib.redirect_stderr(err), self.assertRaises(SystemExit):
            xmain(["outline", "charmc/src/old.charmi"])
        self.assertEqual(err.getvalue(), "x: charmc/src/old.charmi is forbidden in this clean room (charmc/src)\n")

    def test_a_path_sharing_only_a_prefix_is_not_caught(self):
        self.enter()
        code, out = self.run_x("grep", "secret_helper", "compiler")
        self.assertEqual(code, 0)
        self.assertIn("compiler/src/new.charmi", out)
        self.assertNotIn("clean room", out)
        code, out = self.run_x("outline", "compiler/src/new.charmi")
        self.assertEqual(code, 0)
        self.assertIn("secret_helper", out)
        code, _ = self.run_x("at", "compiler/src/new.charmi:2")
        self.assertEqual(code, 0)
        self.assertEqual(self.run_x("map", "compiler")[0], 0)

    def test_a_marker_listing_only_a_prefix_does_not_forbid_the_longer_name(self):
        self.write(clean_room.MARKER, "charmc\n")
        code, out = self.run_x("grep", "secret_helper", "compiler", "std")
        self.assertEqual(code, 0)
        self.assertIn("compiler/src/new.charmi", out)
        self.assertEqual(self.run_x("grep", "secret_helper", "charmc")[0], 2)

    def test_map_without_a_directory_skips_forbidden_folders(self):
        self.enter()
        code, out = self.run_x("map", self.root)
        self.assertEqual(code, 0)
        self.assertIn("compiler/src/new.charmi", out)
        self.assertIn(NOTE, out)
        self.assert_no_old_lines(out)

    def test_changed_diff_leaves_out_forbidden_files(self):
        self.write("charmc/src/old.charmi", "// old\npub fn secret_helper() i32 {\n    9\n}\n")
        self.write("std/lib.charmi", "// lib\npub fn secret_helper() i32 {\n    8\n}\n")
        self.assertIn("charmc/src/old.charmi", self.run_x("changed", "HEAD", "--diff")[1])
        self.enter()
        for argv in (("changed", "HEAD"), ("changed", "HEAD", "--diff")):
            _, out = self.run_x(*argv)
            self.assertIn("std/lib.charmi", out)
            self.assert_no_old_lines(out)

    def test_suggestions_for_a_missing_file_skip_forbidden_paths(self):
        self.enter()
        _, out = self.run_x("outline", "old.charmi")
        self.assertEqual(out, "")
        err = io.StringIO()
        with contextlib.redirect_stderr(err), self.assertRaises(SystemExit):
            xmain(["outline", "charmc/src/old.charmx"])
        self.assertNotIn("old.charmi", err.getvalue().replace("old.charmx", ""))

    def test_every_lookup_shows_only_the_allowed_definition(self):
        self.enter()
        for argv in (("find", "secret_helper"), ("sym", "secret_helper"), ("uses", "secret_helper"),
                     ("grep", "secret_helper"), ("grep", "-e", "secret_helper", "--at"),
                     ("map",), ("changed", "HEAD"), ("doc", "secret_helper")):
            code, out = self.run_x(*argv)
            self.assert_no_old_lines(out)
        for argv in (("find", "secret_helper"), ("sym", "secret_helper"), ("uses", "secret_helper")):
            out = self.run_x(*argv)[1]
            self.assertIn("compiler/src/new.charmi", out, argv)
            self.assertIn("std/lib.charmi", out, argv)

    def test_sig_hover_def_and_sub_refuse_forbidden_paths(self):
        self.enter()
        for argv in (("sig", "secret_helper", "charmc/src"), ("find", "secret_helper", "charmc/src"),
                     ("hover", "charmc/src/old.charmi:2"), ("def", "charmc/src/old.charmi:2"),
                     ("sub", "charmc/src/old.charmi", "old", "new"), ("doc", "docs/internals")):
            code, out = self.run_x(*argv)
            self.assertEqual(code, 2, argv)
            self.assertEqual(out.replace("-- definition\n", "").replace("1 forbidden paths skipped (clean room)", "").replace(NOTE, "").strip(), "", argv)  # a heading or the note may come first
        self.assertEqual(self.run_x("sig", "secret_helper")[0] in (0, 1), True)
        self.assert_no_old_lines(self.run_x("sig", "secret_helper")[1])

    def test_a_missing_name_suggests_no_forbidden_file(self):
        self.enter()
        for argv in (("outline", "charmc/src"), ("doc", "desing"), ("at", "old.charmi:2")):
            err = io.StringIO()
            with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
                try:
                    xmain(list(argv))
                except SystemExit as stop:
                    self.assertNotEqual(stop.code, 0)
            self.assertNotIn("charmc/src/old.charmi", err.getvalue(), argv)
            self.assertNotIn("design.md", err.getvalue().replace("desing", ""), argv)

    def test_marker_parsing(self):
        self.write(clean_room.MARKER, "# c\n\n./charmc/src/\n  docs/internals  \n")
        self.assertEqual(clean_room.forbidden(self.root), ["charmc/src", "docs/internals"])
        os.remove(os.path.join(self.root, clean_room.MARKER))
        self.assertEqual(clean_room.forbidden(self.root), [])


if __name__ == "__main__":
    unittest.main()
