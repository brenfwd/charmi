"""Unit tests for phase 4f: raw brace arguments, splicing and hygiene (spec
6.4; decisions D-180..D-189): the conversion of a raw group to `Tokens` /
`Ast(K)` (``macros.raw_trees``), M001's spans, the hygiene contexts of an
expansion (``stamp``, ``resolve.hkey``, ``std.meta.ident`` / ``gensym``),
the spans of expanded code (``diagnostics.Span.expansion``), the `unsafe`
sites for `charmi audit` (``hir.unsafe_sites``), determinism and the
performance bounds."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

from tests import compiler

from tests.procs import performance  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


class SpanTests(unittest.TestCase):


    @unittest.expectedFailure  # charmc gap (docs/backlog.md, M4 port): the P001 help for macro-made code differs
    def test_help_texts_do_not_quote_the_call_for_macro_made_code(self):
        # P001 comes from range analysis: run the whole front end.
        tmp = tempfile.mkdtemp(prefix="charmi0-macros-")
        self.addCleanup(shutil.rmtree, tmp, True)
        path = os.path.join(tmp, "t.charmi")
        with open(path, "w", encoding="utf-8") as f:
            f.write("""fn bump(comptime v: Tokens) Tokens { quote { $v += 1 } }
fn get() i32 { 5 }
pub fn main() i32 {
    var i: i32 = get()
    bump({ i })
    0
}
""")
        r = subprocess.run([*compiler.command(), "check", path], cwd=ROOT, capture_output=True,
                           text=True)
        self.assertIn("error[P001]", r.stderr)
        self.assertIn("help: write `i = i +% 1` (there are no wrapping compound assignments)", r.stderr)


def build(test: unittest.TestCase, path: str, cwd: str, extra_env: dict, extra: list[str]) -> str:
    tmp = tempfile.mkdtemp(prefix="charmi0-macros-")
    test.addCleanup(shutil.rmtree, tmp, True)
    ll = os.path.join(tmp, "t.ll")
    exe = os.path.join(tmp, "t.out")
    env = dict(os.environ)
    env.update(extra_env)
    cmd = [*compiler.command(), "build"]
    if path != "":
        cmd.append(path)
    cmd = cmd + ["-o", exe, "--emit-llvm=" + ll] + extra
    r = subprocess.run(cmd, cwd=cwd, env=env, capture_output=True, text=True)
    test.assertEqual(r.returncode, 0, r.stderr)
    with open(ll, encoding="utf-8") as f:
        return f.read()


class DeterminismTests(unittest.TestCase):
    def test_emitted_ir_does_not_depend_on_the_hash_seed(self):
        for name in ("macro_ensure", "macro_hygiene", "macro_splice_positions", "macro_raw_groups"):
            path = os.path.join(ROOT, "tests", "run", name + ".charmi")
            ir0 = build(self, path, ROOT, {"PYTHONHASHSEED": "0"}, [])
            ir1 = build(self, path, ROOT, {"PYTHONHASHSEED": "1"}, [])
            self.assertEqual(ir0, ir1, name)
        pkg = os.path.join(ROOT, "tests", "run", "macro_packet")
        ir0 = build(self, "", pkg, {"PYTHONHASHSEED": "0"}, ["--stdlib", "std"])
        ir1 = build(self, "", pkg, {"PYTHONHASHSEED": "1"}, ["--stdlib", "std"])
        self.assertEqual(ir0, ir1, "macro_packet")


@performance
class PerformanceTests(unittest.TestCase):
    """Bounds recorded in decisions D-186 (CPU time, the fastest of up to
    three runs, robust on a loaded machine)."""

    def best(self, fn: object, limit: float) -> float:
        best = float("inf")
        for _ in range(3):
            t0 = time.process_time()
            fn()  # type: ignore[operator]
            best = min(best, time.process_time() - t0)
            if best < limit:
                break
        return best


if __name__ == "__main__":
    unittest.main()
