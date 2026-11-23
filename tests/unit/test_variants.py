"""One front end, several back ends (``charmc build|test --variants``,
``driver.compile_front`` / ``driver.compile_variant``).

tests/run_tests.py builds every run and test case at -O0 and with the
variant flag sets of ./ci.sh from ONE front end.  That is only sound if the
back end never changes what the front end produced: ``CodegenUnchangedTests``
digests the program's CIR, its HIR and its call graph before codegen and
after the back end of every flag set, over every run/test case of the
corpus, and wants them unchanged (tests/front_digest.py says how).
./ci.sh's full tier checks the same during its corpus stage's own
``--variants`` compiles (``tests/run_tests.py --check-front-unchanged``)
and runs its unit stage with ``CHARMI_FRONT_DIGESTS=corpus``, which skips
``CodegenUnchangedTests``.  ``VariantsCliTests`` checks that what
each set of ``--variants`` prints and exits with is what a compile with
only its flags prints and exits with.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import unittest

from tests import compiler

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tests"))

from tests import run_tests as rt  # noqa: E402
from tests.procs import corpus_wide, each_result  # noqa: E402

# ./ci.sh's flag sets: the default build and the variants stage's.
FLAG_SETS = ";-O2;-Os;-g;-O2 -g;-Os -g"


def run_cli(argv: list[str], cwd: str) -> tuple[int, str, str]:
    env = dict(os.environ)
    env["PYTHONPATH"] = ROOT + os.pathsep + env.get("PYTHONPATH", "")
    p = subprocess.run(compiler.command() + argv, cwd=cwd, env=env, capture_output=True,
                       text=True, timeout=600)
    return p.returncode, p.stdout, p.stderr


def read(path: str) -> str:
    with open(path, encoding="utf-8") as f:
        return f.read()


class VariantsCliTests(unittest.TestCase):
    """Each set's results equal a compile with only its flags."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="charmi-variants-cli-")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def write(self, name: str, text: str) -> str:
        path = os.path.join(self.tmp, name)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
        return path

    def compare(self, sub: str, path: str, sets: list[str]) -> None:
        out = os.path.join(self.tmp, "out")
        status, _o, _e = run_cli([sub, path, "--error-format=short", "--variants", ";".join(sets), "-o", out],
                                 self.tmp)
        first = 0
        for k, flags in enumerate(sets):
            extra = ["-o", os.path.join(self.tmp, f"alone{k}")] if sub == "build" else []
            want = run_cli([sub, path, "--error-format=short"] + flags.split() + extra, self.tmp)
            got = (int(read(os.path.join(out, f"{k}.status"))), read(os.path.join(out, f"{k}.stdout")),
                   read(os.path.join(out, f"{k}.stderr")))
            # The executable's path differs; nothing printed names it.
            self.assertEqual(got, want, flags)
            if first == 0:
                first = want[0]
            if sub == "build" and want[0] == 0:
                exe = os.path.join(out, str(k), os.path.splitext(os.path.basename(path))[0])
                self.assertTrue(os.path.isfile(exe), exe)
        self.assertEqual(status, first)

    def test_build_with_a_warning(self):
        p = self.write("w.charmi", "pub fn main() i32 {\n    let unused = 3\n    0\n}\n")
        self.compare("build", p, ["", "-O2", "-Os -g"])

    def test_build_with_errors(self):
        p = self.write("e.charmi", "pub fn main() i32 { nope }\n")
        self.compare("build", p, ["", "-O2"])

    def test_build_stack_bound_differs_by_level(self):
        # P0202 (the stack bound, checked after codegen) depends on the frame
        # sizes LLVM lays out, so it is reported per set.
        p = self.write("s.charmi", "fn big() u8 {\n    var a = [0u8] ** 9000000\n    a[0] = 1\n    a[0]\n}\n"
                                   "pub fn main() i32 {\n    let x = big()\n    0\n}\n")
        self.compare("build", p, ["", "-O2", "-g"])

    def test_test_command(self):
        p = os.path.join(ROOT, "tests", "test", "capture.charmi")
        self.compare("test", p, ["", "-O2 -g"])

    def test_usage_errors(self):
        p = self.write("u.charmi", "pub fn main() i32 { 0 }\n")
        for argv in (["build", p, "--variants", "-O2"],
                     ["build", p, "--variants", "-O4", "-o", self.tmp],
                     ["build", p, "-O2", "--variants", "-Os", "-o", self.tmp],
                     ["build", p, "--variants", "-O2", "--emit-llvm", "-o", self.tmp],
                     ["check", p, "--variants", "-O2"]):
            status, _o, err = run_cli(argv, self.tmp)
            self.assertEqual(status, 2, argv)
            self.assertIn("error:", err)
            if "-O4" in argv:
                self.assertIn("`-O4` is not valid in `--variants` (only -O0, -O1, -O2, -O3, -Os,", err)


if __name__ == "__main__":
    unittest.main()
