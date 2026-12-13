"""./x hover | def | sig | check forward to `charmi code` (tools/xcli/code.py)."""

import os
import sys
import unittest
import unittest.mock

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "tools"))
from xcli import code  # noqa: E402


class ForwardTests(unittest.TestCase):
    def forwarded(self, cmd, argv, returns=0):
        with unittest.mock.patch.object(code, "run_code", return_value=returns) as run:
            status = code.main(cmd, argv)
        return status, run.call_args.args[0]

    def test_each_verb_maps_to_a_code_verb(self):
        self.assertEqual(self.forwarded("hover", ["a.charmi:3:x"]), (0, ["hover", "a.charmi:3:x"]))
        self.assertEqual(self.forwarded("def", ["a.charmi:3"]), (0, ["find", "a.charmi:3"]))
        self.assertEqual(self.forwarded("sig", ["name"]), (0, ["doc", "name"]))

    def test_no_semantic_answer_is_not_checked(self):
        status, _ = self.forwarded("hover", ["a.charmi:3"], returns=code.NO_ANSWER)
        self.assertEqual(status, code.NOT_CHECKED)

    def test_check_forwards_files_to_diag(self):
        with unittest.mock.patch.object(code, "run_code", return_value=1) as run:
            self.assertEqual(code.check_files([os.path.join(ROOT, "std", "ascii.charmi")]), 1)
        self.assertEqual(run.call_args.args[0], ["diag", "std/ascii.charmi"])

    def test_no_compiler_is_not_checked(self):
        with unittest.mock.patch.object(code, "pick_compiler", return_value=("", False)):
            self.assertEqual(code.run_code(["diag", "x.charmi"], ROOT), code.NOT_CHECKED)

    def test_the_compiler_reads_this_checkouts_std(self):
        done = unittest.mock.Mock(stdout="", returncode=0)
        with unittest.mock.patch.object(code, "pick_compiler", return_value=("/bin/charmc", False)):
            with unittest.mock.patch.object(code.subprocess, "run", return_value=done) as run:
                code.run_code(["diag", "x.charmi"], ROOT)
        self.assertEqual(run.call_args.kwargs["env"]["CHARMI_STDLIB"], os.path.join(ROOT, "std"))


if __name__ == "__main__":
    unittest.main()
