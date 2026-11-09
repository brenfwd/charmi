"""One front end, several back ends (``charmi0 build|test --variants``,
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

from charmi0 import __main__ as cli  # noqa: E402
from charmi0 import driver, testrun  # noqa: E402
from charmi0.diagnostics import Diagnostics  # noqa: E402
from tests import run_tests as rt  # noqa: E402
from tests import front_digest  # noqa: E402
from tests.front_digest import front_digest as digest_of, memo_problems  # noqa: E402
from tests.procs import corpus_wide, each_result  # noqa: E402

# ./ci.sh's flag sets: the default build and the variants stage's.
FLAG_SETS = ";-O2;-Os;-g;-O2 -g;-Os -g"


def case_front(case: rt.TestCase, tmp: str) -> tuple[driver.FrontEnd | None, list]:
    """The front end ``charmi0 build|test --variants FLAG_SETS`` runs for a
    run/test case (from the case's directory, as tests/run_tests.py runs
    it), and the parsed flag sets; None if it reported a usage error."""
    sub = "test" if case.kind == "test" else "build"
    argv = [sub] + case.target() + ["--error-format=short", "--variants", FLAG_SETS, "-o", tmp] + case.compiler_flags()
    args = cli.parse_args(argv)
    assert args.variants is not None
    if sub == "build":
        if args.file is None and cli.find_package_entry(args) != 0:
            return None, args.variants
        return cli.build_front(args), args.variants
    diags = Diagnostics()
    targets, err = testrun.select_targets(args, diags)
    if err != "" or len(targets) != 1 or targets[0].empty:
        return None, args.variants
    t = targets[0]
    return driver.compile_front(t.path, testrun.test_options(args, t, None, None), diags), args.variants


def digests_of_case(item: tuple[str, str, str, str | None]) -> tuple[str, list[tuple[str, bool, str]],
                                                                      list[str]] | None:
    """(digest before the back end, [(flags, built, digest after its back
    end)] per flag set, ``memo_problems`` after the last) of one case (in a
    worker process), or None if it does not get to the back end."""
    kind, path, tests_dir, root = item
    case = rt.TestCase(kind, path, tests_dir, root)
    old = os.getcwd()
    tmp = tempfile.mkdtemp(prefix="charmi-variants-")
    limit = sys.getrecursionlimit()
    sys.setrecursionlimit(max(limit, 20000))  # pickle recurses over the nesting
    try:
        os.chdir(case.cwd)
        front, sets = case_front(case, tmp)
        if front is None or not front.ok:
            return None
        before, _types = digest_of(front)
        after: list[tuple[str, bool, str]] = []
        types: list[object] = []
        for v in sets:
            res, _diags = driver.compile_variant(front, driver.Variant(v.opt_level, v.debug, None))
            digest, types = digest_of(front)
            after.append((v.text, res.ok, digest))
        return before, after, memo_problems(types)
    finally:
        os.chdir(old)
        sys.setrecursionlimit(limit)
        shutil.rmtree(tmp, ignore_errors=True)


@unittest.skipIf(os.environ.get("CHARMI_FRONT_DIGESTS", "") == "corpus",
                 "CHARMI_FRONT_DIGESTS=corpus: ./ci.sh's corpus stage checks the same during its own --variants "
                 "compiles (tests/run_tests.py --check-front-unchanged)")
class CodegenUnchangedTests(unittest.TestCase):
    @corpus_wide
    def test_back_end_leaves_the_front_end_unchanged_at_every_flag_set(self):
        cases = [c for c in rt.discover(rt.TESTS_DIR) if c.kind == "run" or c.kind == "test"]
        self.assertGreater(len(cases), 100)
        items = [(c.kind, c.path, rt.TESTS_DIR, c.root if c.multi else None) for c in cases]
        checked = 0
        for item, get in each_result(digests_of_case, items):
            got = get()
            if got is None:
                continue
            before, after, memos = got
            with self.subTest(case=os.path.relpath(item[1], ROOT)):
                # Every flag set got its back end (none was dropped).
                self.assertEqual([flags for flags, _b, _d in after],
                                 [" ".join(s.split()) for s in FLAG_SETS.split(";")])
                for flags, built, digest in after:
                    self.assertTrue(built, f"`{flags}`: the back end failed")
                    self.assertEqual(digest, before, f"the back end at `{flags}` changed the CIR/HIR")
                self.assertEqual(memos, [])
                checked += 1
        self.assertGreater(checked, 100)


class FrontDigestHookTests(unittest.TestCase):
    """``tests/front_digest.install`` / ``judge``, which the corpus stage of
    ./ci.sh uses instead of ``CodegenUnchangedTests``: they see a back end
    that changes the front end, and pass one that does not."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="charmi-front-digest-")
        self.saved = driver.compile_variant

    def tearDown(self):
        driver.compile_variant = self.saved
        shutil.rmtree(self.tmp, ignore_errors=True)

    def front(self) -> driver.FrontEnd:
        path = os.path.join(self.tmp, "p.charmi")
        with open(path, "w", encoding="utf-8") as f:
            f.write("const P = struct { a: u8, b: u32 }\n"
                    "pub fn main() i32 {\n    let p = P { a: 1, b: 2 }\n    if p.b == 2 { 0 } else { 1 }\n}\n")
        args = cli.parse_args(["build", path, "--variants", ";-O2", "-o", os.path.join(self.tmp, "out")])
        front = cli.build_front(args)
        self.assertTrue(front.ok)
        return front

    def run_sets(self, front: driver.FrontEnd, record: str) -> tuple[bool, str]:
        for level in (0, 2):
            driver.compile_variant(front, driver.Variant(level, False, None))
        return front_digest.judge(record, ["", "-O2"])

    def test_unchanged_front_end_passes(self):
        record = os.path.join(self.tmp, "d.json")
        front_digest.install(record)
        self.assertEqual(self.run_sets(self.front(), record), (True, ""))

    def test_changed_front_end_is_reported(self):
        original = driver.compile_variant

        def mutating(front, v):
            res = original(front, v)
            if v.opt_level == 2:
                front.res.program.charmi_test_mark = 1  # an attribute the back end set
            return res

        driver.compile_variant = mutating
        record = os.path.join(self.tmp, "d.json")
        front_digest.install(record)
        checked, problems = self.run_sets(self.front(), record)
        self.assertTrue(checked)
        self.assertIn("the back end at `-O2` changed the CIR/HIR", problems)
        self.assertNotIn("`-O0`", problems)

    def test_no_back_end_is_not_checked(self):
        self.assertEqual(front_digest.judge(os.path.join(self.tmp, "none.json"), [""]), (False, ""))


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
        # P007 (the stack bound, checked after codegen) depends on the frame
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
                     ["build", p, "--variants", "-O3", "-o", self.tmp],
                     ["build", p, "-O2", "--variants", "-Os", "-o", self.tmp],
                     ["build", p, "--variants", "-O2", "--emit-llvm", "-o", self.tmp],
                     ["check", p, "--variants", "-O2"]):
            status, _o, err = run_cli(argv, self.tmp)
            self.assertEqual(status, 2, argv)
            self.assertIn("error:", err)


if __name__ == "__main__":
    unittest.main()
