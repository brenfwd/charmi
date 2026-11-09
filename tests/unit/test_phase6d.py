"""Phase 6d: std.thread, std.sync, `Send` / `Sync` (decisions D-350..D-358).

* SendSyncTests: ``types.is_send`` / ``is_sync`` on structural types, the
  reference rules, a recursive struct (a type in progress counts as
  `Send`), the strict mode (std overrides of view types not trusted), and
  nesting depth 1..32 answering in linear time.
* ReflectTests: `send`, `sync` and `result` are reflection members with
  docs (hover / completion read them).
* Spec95Tests: `charmi0 check` passes on spec 9.5's text verbatim except the
  one line D-257 keeps for Phase 10 (`buf.slice(0, n) ?? break`).
* CodegenTests: the atomics lower to LLVM `load atomic`, `store atomic`,
  `atomicrmw`, `cmpxchg` and `fence`; P007 names a thread's closure.
* SeamTests: the futex system call appears only in std.sys's `futex_wait` /
  `futex_wake` (the D-356 seam for 6h).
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
import time
import unittest

from tests import compiler

from charmi0 import project
from charmi0 import reflect as RF
from charmi0 import types as T
from tests.procs import performance  # noqa: E402

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def charmi0(args: list[str], cwd: str = REPO) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    old = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = REPO if old == "" else REPO + os.pathsep + old
    return subprocess.run(compiler.command() + args, cwd=cwd, env=env,
                          stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=600)


def struct(name: str, fields: list[tuple[str, T.Type]], linear: bool = False) -> T.StructType:
    st = T.StructType(name=name, declared_linear=linear)
    for n, ty in fields:
        st.fields.append(T.StructField(n, ty))
    st.kind_complete = True
    return st


class SendSyncTests(unittest.TestCase):
    def test_primitives_and_pointers(self):
        self.assertTrue(T.is_send(T.U32) and T.is_sync(T.U32))
        raw = T.RawPtrType(T.U8, False)
        self.assertFalse(T.is_send(raw) or T.is_sync(raw))
        self.assertFalse(T.is_send(T.RawPtrType(T.U8, True, True)))
        self.assertIn("raw pointer", T.send_sync_problem(raw, "send"))
        self.assertTrue(T.is_send(T.FnType((T.U32,), T.U32)))

    def test_reference_rules(self):
        tok = struct("Tok", [("id", T.U32)], linear=True)
        self.assertTrue(T.is_send(tok))
        self.assertFalse(T.is_sync(tok))
        self.assertFalse(T.is_send(T.RefType(tok, False)))  # &T needs T Sync
        self.assertTrue(T.is_send(T.RefType(tok, True)))  # &mut T needs T Send
        self.assertFalse(T.is_send(T.SliceType(tok, False)))
        self.assertTrue(T.is_send(T.SliceType(tok, True)))
        plain = struct("P", [("a", T.U32)])
        self.assertTrue(T.is_send(T.RefType(plain, False)))
        self.assertTrue(T.is_sync(T.TupleType((plain, T.ArrayType(T.U8, 4)))))

    def test_not_send_and_overrides(self):
        ns = struct("N", [("a", T.U32)])
        ns.not_send = True
        self.assertFalse(T.is_send(ns) or T.is_sync(ns))
        holder = struct("H", [("p", T.RawPtrType(T.U8, True))], linear=True)
        holder.send_attr = "true"
        holder.sync_attr = "true"
        self.assertTrue(T.is_send(holder) and T.is_sync(holder))

    def test_strict_ignores_view_overrides(self):
        iface = T.InterfaceType(name="Raw")
        view = struct("V", [("raw", T.DynType(iface, False))])
        view.send_attr = "true"
        self.assertTrue(T.is_send(view))
        self.assertNotEqual(T.send_sync_problem(view, "send", None, True), "")
        owner = struct("O", [("p", T.RawPtrType(T.U8, True))], linear=True)
        owner.sync_attr = "true"  # no reference: the override is trusted
        self.assertEqual(T.send_sync_problem(owner, "sync", None, True), "")

    def test_recursive_type(self):
        node = T.StructType(name="Node")
        node.fields.append(T.StructField("next", T.RefType(node, True)))
        node.fields.append(T.StructField("v", T.U32))
        node.kind_complete = True
        self.assertTrue(T.is_send(node))
        bad = T.StructType(name="Bad")
        bad.fields.append(T.StructField("next", T.RefType(bad, True)))
        bad.fields.append(T.StructField("p", T.RawPtrType(T.U8, False)))
        bad.kind_complete = True
        self.assertFalse(T.is_send(bad))

    def test_nesting_is_linear(self):
        # Depth 1..32 of structs over a shared leaf: each query walks each
        # type once (visited set), so the time grows linearly.
        times = []
        for depth in (8, 16, 32):
            leaf = struct("L", [("a", T.U32)])
            cur: T.Type = leaf
            for k in range(depth):
                cur = struct(f"S{k}", [("x", cur), ("y", cur), ("r", T.RefType(cur, False))])
            start = time.perf_counter()
            self.assertTrue(T.is_send(cur))
            self.assertTrue(T.is_sync(cur))
            times.append(time.perf_counter() - start)
        self.assertLess(times[-1], 0.5)
        deep: T.Type = T.U8
        for _ in range(T.MAX_SEND_DEPTH + 5):
            deep = T.ArrayType(deep, 1)
        self.assertFalse(T.is_send(deep))  # too deep: conservatively no


class ReflectTests(unittest.TestCase):
    def test_members(self):
        for m in ("send", "sync", "result"):
            self.assertIn(m, RF.MEMBERS)
            self.assertIn(m, RF.MEMBER_DOCS)
            self.assertIn(m, RF.MEMBER_TYPES)
        self.assertEqual(RF.result_type(T.FnType((), T.U8)), T.U8)
        self.assertIsNone(RF.result_type(T.U8))


def spec_9_5_text() -> str:
    with open(os.path.join(REPO, "docs", "spec.md"), encoding="utf-8") as f:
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
            r = charmi0(["check", path])
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)


class CodegenTests(unittest.TestCase):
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
            r = charmi0(["build", path, "-o", os.path.join(tmp, "a"), "--emit-llvm=" + ll])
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
    """The 6d review findings settled by the fixer (D-357, D-359, D-360)."""

    def check(self, src: str) -> subprocess.CompletedProcess:
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "a.charmi")
            with open(path, "w", encoding="utf-8") as f:
                f.write(src)
            return charmi0(["check", path])

    def test_mutex_with_refuses_reference_results(self):
        r = self.check(
            "import std.sync.Mutex\n"
            "fn id(v: &mut u32) &mut u32 { v }\n"
            "pub fn main() i32 {\n"
            "    let m = Mutex(u32).init(4)\n"
            "    let r = m.with(&mut u32, id)\n"
            "    *r = 9\n"
            "    m.into_inner().truncate(i32)\n"
            "}\n")
        out = r.stdout + r.stderr
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("error[C011]", out)
        self.assertIn("would outlive the lock", out)
        self.assertNotIn("error[L008]", out)

    def test_mutex_with_owned_result_ok(self):
        r = self.check(
            "import std.sync.Mutex\n"
            "fn bump(v: &mut u32) u32 {\n"
            "    *v = *v +% 1\n"
            "    *v\n"
            "}\n"
            "pub fn main() i32 {\n"
            "    let m = Mutex(u32).init(4)\n"
            "    let a = m.with(u32, bump)\n"
            "    (a +% m.into_inner()).truncate(i32)\n"
            "}\n")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_closure_type_help_names_d351(self):
        r = self.check(
            "fn apply(comptime F: type, x: u32, f: F) u32 { f(x) }\n"
            "pub fn main() i32 {\n"
            "    let f = fn || (v: u32) u32 { v }\n"
            "    apply(3, f).truncate(i32)\n"
            "}\n")
        out = r.stdout + r.stderr
        self.assertIn("error[T002]", out)
        self.assertIn("only when that argument is a closure literal, decisions D-351", out)

    def test_recursive_send_is_greatest_fixpoint(self):
        # Mutually recursive std overrides resolve to the greatest fixpoint
        # once no type is being defined (D-359).
        r = self.check(
            "import std.meta\nimport std.collections.List\n"
            "const A = struct { b: List(B), n: u32 }\n"
            "const B = struct { a: List(A), p: *u8 }\n"
            "const A2 = struct { b: List(B2), n: u32 }\n"
            "const B2 = struct { a: List(A2), m: u64 }\n"
            "comptime { meta.assert(not List(A).send and not A.send and List(A2).send and B2.send) }\n"
            "pub fn main() i32 { 0 }\n")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)


class SeamTests(unittest.TestCase):
    def test_futex_behind_one_pair(self):
        # Phase 6h (D-384), D-458: the pair's Linux body is std.sys's POSIX
        # parking lot (no raw system call anywhere in std), its macOS body
        # (`__ulock_*`) in std/sys/macos.charmi.
        std = os.path.join(REPO, "std")
        users = []
        for name in project.module_files_under(std):
            with open(name, encoding="utf-8") as f:
                text = "\n".join(ln.split("//")[0] for ln in f)  # code, not comments
            self.assertIsNone(re.search(r"\bsyscall\b|FUTEX_WAIT|FUTEX_WAKE", text), name)
            if "pthread_cond_timedwait" in text or "__ulock" in text:
                users.append(os.path.relpath(name, std))
        self.assertEqual(sorted(users), ["sys.charmi", "sys/macos.charmi"])
        with open(os.path.join(std, "sys.charmi"), encoding="utf-8") as f:
            sys_text = f.read()
        self.assertEqual(len(re.findall(r"\.Linux => park_(?:wait|wake)\(", sys_text)), 2)


class RobustTests(unittest.TestCase):
    @performance
    def test_threads_under_ten_seconds(self):
        with tempfile.TemporaryDirectory() as tmp:
            exe = os.path.join(tmp, "robust")
            r = charmi0(["build", os.path.join(REPO, "tests", "run", "thread_robust.charmi"), "-o", exe])
            self.assertEqual(r.returncode, 0, r.stderr)
            start = time.monotonic()
            p = subprocess.run([exe], capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL)
            took = time.monotonic() - start
            self.assertEqual(p.returncode, 0, p.stderr)
            self.assertIn("atomic: 640000", p.stdout)
            self.assertIn("nested: 63 threads", p.stdout)
            self.assertLess(took, 10.0)


if __name__ == "__main__":
    unittest.main()
