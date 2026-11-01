"""One front end, several back ends (``charmi0 build|test --variants``,
``driver.compile_front`` / ``driver.compile_variant``).

tests/run_tests.py builds every run and test case at -O0 and with the
variant flag sets of ./ci.sh from ONE front end.  That is only sound if the
back end never changes what the front end produced: ``CodegenUnchangedTests``
pickles the program's CIR, its HIR and its call graph before codegen and
after the back end of every flag set, over every run/test case of the
corpus, and wants the bytes unchanged (pickle walks every object reachable
from them, the types and comptime values included, so any attribute set,
list grown or dict filled shows).  The only state the back end may add is
the layout memos of ``types`` (``EnumType.layout_cache`` / ``layout_known``,
``StructType.layout_info``): a layout is a function of the type alone,
computed the first time anyone asks (sema for some types, codegen for
others), so the digest leaves them out and the test instead recomputes
every memo present after the last back end and wants the same layout.  ``VariantsCliTests`` checks that what
each set of ``--variants`` prints and exits with is what a compile with
only its flags prints and exits with.
"""

from __future__ import annotations

import copyreg
import hashlib
import io
import os
import pickle
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tests"))

from charmi0 import __main__ as cli  # noqa: E402
from charmi0 import driver, testrun  # noqa: E402
from charmi0 import types as T  # noqa: E402
from charmi0.diagnostics import Diagnostics  # noqa: E402
from tests import run_tests as rt  # noqa: E402
from tests.procs import corpus_wide, each_result  # noqa: E402

# ./ci.sh's flag sets: the default build and the variants stage's.
FLAG_SETS = ";-O2;-Os;-g;-O2 -g;-Os -g"


# The layout memos (module docstring): left out of the digest, checked by
# ``memo_problems``.
MEMO_FIELDS: dict[type, tuple[str, ...]] = {
    T.EnumType: ("layout_cache", "layout_known"),
    T.StructType: ("layout_info",),
}


class FrontPickler(pickle.Pickler):
    """Pickles like ``pickle`` but leaves out the layout memos, and lists
    the types that carry them (``self.memo_types``)."""

    def __init__(self, f: io.BytesIO) -> None:
        super().__init__(f, protocol=5)
        self.memo_types: list[object] = []

    def reducer_override(self, obj: object) -> object:
        names = MEMO_FIELDS.get(type(obj))
        if names is None:
            return NotImplemented
        self.memo_types.append(obj)
        state = {k: v for k, v in vars(obj).items() if k not in names}
        return (copyreg.__newobj__, (type(obj),), state)


def front_digest(front: driver.FrontEnd) -> tuple[str, list[object]]:
    """A hash of everything the back end reads: the CIR, the HIR and the
    call graph (with all they reach), without the layout memos; and the
    types carrying those."""
    buf = io.BytesIO()
    p = FrontPickler(buf)
    p.dump((front.res.program, front.res.hprog, front.res.callgraph))
    return hashlib.blake2b(buf.getvalue(), digest_size=16).hexdigest(), p.memo_types


def memo_problems(types: list[object]) -> list[str]:
    """The layout memos that differ from a fresh computation."""
    out: list[str] = []
    for t in types:
        if isinstance(t, T.EnumType) and t.layout_known:
            fresh = T._compute_enum_layout(t)
            if fresh is None or pickle.dumps(vars(fresh)) != pickle.dumps(vars(t.layout_cache)):
                out.append(f"enum {t.name}: cached layout differs from a fresh one")
        elif isinstance(t, T.StructType) and t.layout_info is not None:
            cached = t.layout_info
            t.layout_info = None
            try:
                fresh = T.struct_layout_info(t)
            finally:
                t.layout_info = cached
            if (fresh.order, fresh.size, fresh.align) != (cached.order, cached.size, cached.align):
                out.append(f"struct {t.name}: cached layout differs from a fresh one")
    return out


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
        before, _types = front_digest(front)
        after: list[tuple[str, bool, str]] = []
        types: list[object] = []
        for v in sets:
            res, _diags = driver.compile_variant(front, driver.Variant(v.opt_level, v.debug, None))
            digest, types = front_digest(front)
            after.append((v.text, res.ok, digest))
        return before, after, memo_problems(types)
    finally:
        os.chdir(old)
        sys.setrecursionlimit(limit)
        shutil.rmtree(tmp, ignore_errors=True)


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


def run_cli(argv: list[str], cwd: str) -> tuple[int, str, str]:
    env = dict(os.environ)
    env["PYTHONPATH"] = ROOT + os.pathsep + env.get("PYTHONPATH", "")
    p = subprocess.run([sys.executable, "-m", "charmi0"] + argv, cwd=cwd, env=env, capture_output=True,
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
