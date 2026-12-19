"""Std.thread, std.sync, `Send` / `Sync`.

* SendSyncTests: ``types.is_send`` / ``is_sync`` on structural types, the
  reference rules, a recursive struct (a type in progress counts as
  `Send`), the strict mode (std overrides of view types not trusted), and
  nesting depth 1..32 answering in linear time.
* ReflectTests: `send`, `sync` and `result` are reflection members with
  docs (hover / completion read them).
* Spec95Tests: `charmi check` passes on spec 9.5's text verbatim except the
  one line kept for later (`buf.slice(0, n) ?? break`).
* CodegenTests: the atomics lower to LLVM `load atomic`, `store atomic`,
  `atomicrmw`, `cmpxchg` and `fence`; P0202 names a thread's closure.
* SeamTests: the futex system call appears only in std.sys's `futex_wait` /
  `futex_wake` (the seam for fibers).
* RobustTests: tests/run/thread_robust.charmi (64 threads x 10,000
  `fetch_add`, a 100-thread channel fan-in, a 32-thread mutex, scopes nested
  5 deep) runs in under 10 s.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
import tempfile
import unittest

from tests.unit.gaps import gap
from tests import compiler

from tests.procs import run_cpu, performance  # noqa: E402

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def charmi(args: list[str], cwd: str = REPO) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    old = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = REPO if old == "" else REPO + os.pathsep + old
    return subprocess.run(compiler.command() + args, cwd=cwd, env=env,
                          stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=600)


def spec_9_5_text() -> str:
    with open(os.path.join(REPO, "docs", "spec", "09-example-programs.md"), encoding="utf-8") as f:
        text = f.read()
    start = text.index("### 9.5 TCP echo server (threads)")
    block = text[start:]
    a = block.index("```\n") + 4
    b = block.index("```\n", a)
    return block[a:b]


class Spec95Tests(unittest.TestCase):
    def test_check_verbatim_but_one_line(self):
        src = spec_9_5_text()
        old = "if s.write_all(buf[0..n]).is_err() { break }"
        self.assertIn(old, src)
        src = src.replace(old, "if s.write_all(buf.slice(0, n) ?? break).is_err() { break }")
        self.assertEqual(src.count("\n"), spec_9_5_text().count("\n"))
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "spec_9_5.charmi")
            with open(path, "w", encoding="utf-8") as f:
                f.write(src)
            r = charmi(["check", path])
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)


class CodegenTests(unittest.TestCase):
    @gap("compiler/src/cli/TODO.md", "`--emit-llvm`: the IR printer")
    def test_atomic_instructions(self):
        src = (
            "import std.sync\nimport std.sync.Atomic\n"
            "pub fn main() i32 {\n"
            "    let a = Atomic(u32).init(1)\n"
            "    let _ = a.fetch_add(2, .SeqCst)\n"
            "    let _ = a.fetch_max(2, .Relaxed)\n"
            "    a.store(3, .Release)\n"
            "    let _ = a.compare_exchange(3, 4, .AcqRel)\n"
            "    let v = a.load(.Acquire)\n"
            "    sync.fence(.SeqCst)\n"
            "    let b = Atomic(bool).init(true)\n"
            "    let _ = b.swap(false, .SeqCst)\n"
            "    b.deinit()\n"
            "    a.deinit()\n"
            "    if v == 4 { 0 } else { 1 }\n"
            "}\n")
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "a.charmi")
            with open(path, "w", encoding="utf-8") as f:
                f.write(src)
            ll = os.path.join(tmp, "a.ll")
            r = charmi(["build", path, "-o", os.path.join(tmp, "a"), "--emit-llvm=" + ll])
            self.assertEqual(r.returncode, 0, r.stderr)
            with open(ll, encoding="utf-8") as f:
                ir = f.read()
            self.assertIn("atomicrmw add", ir)
            self.assertIn("atomicrmw umax", ir)
            self.assertRegex(ir, r"store atomic i32 .* release")
            self.assertRegex(ir, r"load atomic i32, ptr .* acquire")
            self.assertRegex(ir, r"cmpxchg ptr .* acq_rel acquire")
            self.assertIn("fence seq_cst", ir)
            self.assertIn("atomicrmw xchg ptr", ir)  # the bool, as a byte
            p = subprocess.run([os.path.join(tmp, "a")], capture_output=True, timeout=30)
            self.assertEqual(p.returncode, 0)


class FixerTests(unittest.TestCase):
    """The 6d review findings settled by the fixer."""

    def check(self, src: str) -> subprocess.CompletedProcess:
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "a.charmi")
            with open(path, "w", encoding="utf-8") as f:
                f.write(src)
            return charmi(["check", path])

    def test_mutex_with_refuses_reference_results(self):
        r = self.check(
            "import std.sync.Mutex\n"
            "fn id(v: &mut u32) &mut u32 { v }\n"
            "pub fn main() i32 {\n"
            "    let m = Mutex(u32).init(4)\n"
            "    let r = m.with(id)\n"
            "    *r = 9\n"
            "    m.into_inner().truncate(i32)\n"
            "}\n")
        out = r.stdout + r.stderr
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("error[C0005]", out)
        self.assertIn("would outlive the lock", out)
        self.assertNotIn("error[L0104]", out)

    def test_mutex_with_owned_result_ok(self):
        r = self.check(
            "import std.sync.Mutex\n"
            "fn bump(v: &mut u32) u32 {\n"
            "    *v = *v +% 1\n"
            "    *v\n"
            "}\n"
            "pub fn main() i32 {\n"
            "    let m = Mutex(u32).init(4)\n"
            "    let a = m.with(bump)\n"
            "    (a +% m.into_inner()).truncate(i32)\n"
            "}\n")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_closure_type_inferred_from_any_argument(self):
        # Widened: `F` follows from any argument of type `F`, not only a closure literal.
        r = self.check(
            "fn apply(comptime F: type, x: u32, f: F) u32 { f(x) }\n"
            "pub fn main() i32 {\n"
            "    let f = fn || (v: u32) u32 { v }\n"
            "    apply(3, f).truncate(i32)\n"
            "}\n")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    @gap("compiler/src/sema/TODO.md", "a type that names itself through `List` (false T0002)")
    def test_recursive_send_is_greatest_fixpoint(self):
        # Mutually recursive std overrides resolve to the greatest fixpoint
        # once no type is being defined.
        r = self.check(
            "import std.meta\nimport std.collections.List\n"
            "const A = struct { b: List(B), n: u32 }\n"
            "const B = struct { a: List(A), p: *u8 }\n"
            "const A2 = struct { b: List(B2), n: u32 }\n"
            "const B2 = struct { a: List(A2), m: u64 }\n"
            "comptime { meta.assert(not List(A).send and not A.send and List(A2).send and B2.send) }\n"
            "pub fn main() i32 { 0 }\n")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)


class RobustTests(unittest.TestCase):
    @performance
    def test_threads_under_ten_cpu_seconds(self):
        with tempfile.TemporaryDirectory() as tmp:
            exe = os.path.join(tmp, "robust")
            r = charmi(["build", os.path.join(REPO, "tests", "run", "thread_robust.charmi"), "-o", exe])
            self.assertEqual(r.returncode, 0, r.stderr)
            p, took = run_cpu([exe], capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL)
            self.assertEqual(p.returncode, 0, p.stderr)
            self.assertIn("atomic: 640000", p.stdout)
            self.assertIn("nested: 63 threads", p.stdout)
            self.assertLess(took, 10.0)


if __name__ == "__main__":
    unittest.main()
