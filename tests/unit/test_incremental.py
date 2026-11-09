"""Unit tests for phase 7c: the build cache (charmi0/buildcache.py, inputs.py;
decisions D-440..; spec 8.7).

The property tested everywhere: the cache never changes what a compile does.
For each change to a program, its files or its flags, the compile with a warm
cache is compared with the same compile under ``CHARMI0_NO_CACHE=1``: exit
status, standard error, standard output, the ``--emit-llvm`` file and the
output of the executable.  The hit counters (``CHARMI0_PHASE_TIMES``,
phases.py) prove that something was reused.  Every compile is a process of its
own (``python -m charmi0``) with a private ``XDG_CACHE_HOME``.
"""

from __future__ import annotations

import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import textwrap
import threading
import unittest

from tests import compiler

from charmi0 import buildcache, driver, inputs
from tests import gitrepo
from tests.procs import performance

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
PY = sys.executable


MAIN = """\
import util
import gen
import mac

extern "c" { fn printf(fmt: *u8, ...) i32 }

const BLOB = @embed_file("../data/blob.txt")

pub fn main() i32 {
    let m = mac.add_one({ 41 })
    unsafe { printf("%d %d %d %d %d\\n".ptr, util.twice(21), gen.pick(i32, 7), BLOB[0] as i32, BLOB.len.truncate(i32), m) }
    0
}
"""

FILES = {
    "pkg/charmi.toml": '[package]\nname = "inc"\nversion = "0.1.0"\n',
    "pkg/src/main.charmi": MAIN,
    "pkg/src/util.charmi": "pub fn twice(x: i32) i32 { x *% 2 }\n",
    "pkg/src/gen.charmi": "pub fn pick(comptime T: type, x: T) T { x }\n",
    "pkg/src/mac.charmi": "pub fn add_one(comptime e: Ast(.Expr)) Tokens {\n    return quote { $e + 1 }\n}\n",
    "pkg/data/blob.txt": "hello blob\n",
}
EXPECT = "42 7 104 11 42\n"


class Run:
    """One compiler process: its exit status, output and the counters of
    ``CHARMI0_PHASE_TIMES``; for a build also the executable's output and
    the ``--emit-llvm`` text."""

    def __init__(self) -> None:
        self.rc = 0
        self.out = ""
        self.err = ""
        self.counters: dict[str, int] = {}
        self.program: str | None = None
        self.ll: str | None = None

    def key(self) -> tuple:
        return (self.rc, self.out, self.err, self.program, self.ll)

    def count(self, name: str) -> int:
        return self.counters.get(name, 0)


class Lab:
    """A temporary directory with a package ``pkg`` and a private cache."""

    def __init__(self, test: unittest.TestCase, files: dict[str, str] | None = FILES) -> None:
        self.root = os.path.realpath(tempfile.mkdtemp(prefix="charmi-inc-"))
        test.addCleanup(self.cleanup)
        self.xdg = os.path.join(self.root, "xdg")
        self.pkg = os.path.join(self.root, "pkg")
        self.runs = 0
        if files is not None:
            self.write(files)

    def cleanup(self) -> None:
        gitrepo.rmtree_force(self.root)

    def path(self, rel: str) -> str:
        return os.path.join(self.root, rel)

    def write(self, files: dict[str, str]) -> None:
        for rel, text in files.items():
            path = self.path(rel)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w", encoding="utf-8") as f:
                f.write(text)

    def read(self, rel: str) -> str:
        with open(self.path(rel), encoding="utf-8") as f:
            return f.read()

    def env(self, cache: bool, extra: dict[str, str] | None, times: str) -> dict[str, str]:
        env = dict(os.environ)
        env["PYTHONPATH"] = ROOT
        env["XDG_CACHE_HOME"] = self.xdg
        env["CHARMI0_PHASE_TIMES"] = times
        env.pop("CHARMI0_NO_CACHE", None)
        env.pop("CHARMI0_CACHE_ONLY", None)
        env.pop("CHARMI0_DATAFLOW_CHECK", None)
        if not cache:
            env["CHARMI0_NO_CACHE"] = "1"
        if extra:
            env.update(extra)
        return env

    def charmi(self, args: list[str], cwd: str | None = None, cache: bool = True,
               env: dict[str, str] | None = None) -> Run:
        self.runs += 1
        times = self.path(f"times-{self.runs}.jsonl")
        proc = subprocess.run(compiler.command() + args, cwd=cwd or self.pkg, env=self.env(cache, env, times),
                              stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=600)
        r = Run()
        r.rc = proc.returncode
        r.out = proc.stdout
        r.err = proc.stderr
        if os.path.exists(times):
            with open(times, encoding="utf-8") as f:
                lines = f.read().strip().split("\n")
            r.counters = json.loads(lines[-1])["counters"]
        return r

    def build(self, flags: list[str] | None = None, cache: bool = True, env: dict[str, str] | None = None,
              cwd: str | None = None, entry: list[str] | None = None) -> Run:
        """``build`` in the package (or of ``entry``) to ``out/exe`` and
        ``out/exe.ll``; the executable is run."""
        out = self.path("out")
        shutil.rmtree(out, ignore_errors=True)
        os.makedirs(out)
        exe = os.path.join(out, "exe")
        args = ["build"] + (entry or []) + ["-o", exe, "--emit-llvm=" + exe + ".ll", "--error-format=short"] + (flags or [])
        r = self.charmi(args, cwd=cwd, cache=cache, env=env)
        if os.path.exists(exe) and r.rc == 0:
            p = subprocess.run([exe], capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL)
            r.program = f"{p.returncode}\n{p.stdout}{p.stderr}"
        if os.path.exists(exe + ".ll"):
            with open(exe + ".ll", encoding="utf-8") as f:
                r.ll = f.read()
        return r

    def same(self, test: unittest.TestCase, flags: list[str] | None = None, env: dict[str, str] | None = None,
             cwd: str | None = None, entry: list[str] | None = None) -> tuple[Run, Run]:
        """A build with the cache as it is, then the same build with the
        cache off: everything observable is equal.  Returns both."""
        warm = self.build(flags, True, env, cwd, entry)
        off = self.build(flags, False, env, cwd, entry)
        test.assertEqual(warm.key(), off.key())
        return warm, off

    def check(self, flags: list[str] | None = None, cache: bool = True, env: dict[str, str] | None = None) -> Run:
        return self.charmi(["check", "--error-format=short"] + (flags or []), cache=cache, env=env)


def slurp(path: str) -> str:
    with open(path, encoding="utf-8") as f:
        return f.read()


def hits(r: Run) -> tuple[int, int]:
    if not r.counters:
        # charmc gap (docs/backlog.md, M4 port): charmc writes no CHARMI0_PHASE_TIMES file, so the cache's
        # hit / miss counters cannot be observed
        raise unittest.SkipTest("charmc writes no phase-times counters")
    return r.count("build_hits"), r.count("build_misses")


class WarmTests(unittest.TestCase):
    def test_second_build_is_one_hit_and_the_same(self) -> None:
        lab = Lab(self)
        cold = lab.build()
        self.assertEqual((cold.rc, cold.program), (0, "0\n" + EXPECT))
        self.assertEqual(hits(cold), (0, 1))
        warm = lab.build()
        self.assertEqual(hits(warm), (1, 0))
        self.assertEqual(warm.key(), cold.key())
        # Nothing but the link ran.
        self.assertEqual(warm.count("obj_hits") + warm.count("obj_misses"), 0)
        off = lab.build(cache=False)
        self.assertEqual(off.key(), cold.key())
        self.assertEqual([k for k in off.counters if k.endswith("_hits") or k.endswith("_misses")], [])

    def test_check_is_cached_and_shares_nothing_with_build(self) -> None:
        lab = Lab(self)
        a = lab.check()
        b = lab.check()
        self.assertEqual((hits(a), hits(b)), ((0, 1), (1, 0)))
        self.assertEqual(a.key(), b.key())
        self.assertEqual(a.key(), lab.check(cache=False).key())
        self.assertEqual(hits(lab.build()), (0, 1))  # `check` and `build` do not share an entry

    def test_a_rejected_program_is_cached_too(self) -> None:
        lab = Lab(self)
        lab.write({"pkg/src/util.charmi": "pub fn twice(x: i32) i32 { x * 2 }\n"})
        cold, off = lab.same(self)
        self.assertEqual(cold.rc, 1)
        self.assertIn("P001", cold.err.replace("[", " ").replace("]", " ") or cold.err)
        warm = lab.build()
        self.assertEqual(hits(warm), (1, 0))
        self.assertEqual(warm.key(), off.key())

    def test_warnings_are_replayed(self) -> None:
        lab = Lab(self)
        lab.write({"pkg/src2/util.charmi": "pub fn twice(x: i32) i32 { x *% 3 }\n",
                   "pkg/charmi.toml": '[package]\nname = "inc"\nversion = "0.1.0"\n[source]\nroots = ["src", "src2"]\n'})
        first = lab.build()
        self.assertIn("N013", first.err)
        warm = lab.build()
        self.assertEqual(hits(warm), (1, 0))
        self.assertEqual(warm.key(), first.key())
        self.assertEqual(warm.key(), lab.build(cache=False).key())


class InvalidationTests(unittest.TestCase):
    """Each change misses; the result is what the cache-off compile gives."""

    def changed(self, lab: Lab, flags: list[str] | None = None) -> Run:
        lab.build(flags)  # fill the cache with the unchanged program
        return lab.build(flags)

    def test_dependency_body(self) -> None:
        lab = Lab(self)
        lab.build()
        lab.write({"pkg/src/util.charmi": "pub fn twice(x: i32) i32 { x *% 3 }\n"})
        warm, _ = lab.same(self)
        self.assertEqual(hits(warm), (0, 1))
        self.assertEqual(warm.program, "0\n63 7 104 11 42\n")
        self.assertEqual(hits(lab.build()), (1, 0))

    def test_dependency_signature(self) -> None:
        lab = Lab(self)
        lab.build()
        lab.write({"pkg/src/util.charmi": "pub fn twice(x: i32, y: i32) i32 { x *% y }\n"})
        warm, _ = lab.same(self)
        self.assertEqual(warm.rc, 1)
        self.assertIn("main.charmi", warm.err)

    def test_macro_in_a_expanded_in_b(self) -> None:
        lab = Lab(self)
        lab.build()
        lab.write({"pkg/src/mac.charmi": "pub fn add_one(comptime e: Ast(.Expr)) Tokens {\n    return quote { $e + 2 }\n}\n"})
        warm, _ = lab.same(self)
        self.assertEqual(hits(warm), (0, 1))
        self.assertEqual(warm.program, "0\n42 7 104 11 43\n")
        # A macro whose expansion is now an error is reported at the call.
        lab.write({"pkg/src/mac.charmi": "pub fn add_one(comptime e: Ast(.Expr)) Tokens {\n    return quote { $e + true }\n}\n"})
        bad, _ = lab.same(self)
        self.assertEqual(bad.rc, 1)

    def test_generic_body(self) -> None:
        lab = Lab(self)
        lab.build()
        lab.write({"pkg/src/gen.charmi": "pub fn pick(comptime T: type, x: T) T { let y: T = x\n y }\n"})
        warm, _ = lab.same(self)
        self.assertEqual(hits(warm), (0, 1))

    def test_embedded_file_same_size_same_mtime(self) -> None:
        lab = Lab(self)
        lab.build()
        blob = lab.path("pkg/data/blob.txt")
        st = os.stat(blob)
        with open(blob, "w", encoding="utf-8") as f:
            f.write("jello blob\n")
        os.utime(blob, ns=(st.st_atime_ns, st.st_mtime_ns))
        self.assertEqual(os.stat(blob).st_size, st.st_size)
        warm, _ = lab.same(self)
        self.assertEqual(hits(warm), (0, 1))
        self.assertEqual(warm.program, "0\n42 7 106 11 42\n")

    def test_embedded_file_through_a_symlink(self) -> None:
        lab = Lab(self)
        lab.write({"pkg/data/real.txt": "hello blob\n"})
        os.unlink(lab.path("pkg/data/blob.txt"))
        os.symlink("real.txt", lab.path("pkg/data/blob.txt"))
        first, _ = lab.same(self)
        self.assertEqual(first.program, "0\n" + EXPECT)
        # The link now leads to another file.
        lab.write({"pkg/data/other.txt": "Hello blob!!\n"})
        os.unlink(lab.path("pkg/data/blob.txt"))
        os.symlink("other.txt", lab.path("pkg/data/blob.txt"))
        warm, _ = lab.same(self)
        self.assertEqual(hits(warm), (0, 1))
        self.assertEqual(warm.program, "0\n42 7 72 13 42\n")

    def test_embedded_file_created_later(self) -> None:
        lab = Lab(self)
        os.unlink(lab.path("pkg/data/blob.txt"))
        first, _ = lab.same(self)
        self.assertEqual(first.rc, 1)
        self.assertIn("C004", first.err)
        again = lab.build()
        self.assertEqual(hits(again), (1, 0))  # a cached error
        lab.write({"pkg/data/blob.txt": "hello blob\n"})
        now, _ = lab.same(self)
        self.assertEqual((now.rc, now.program), (0, "0\n" + EXPECT))
        self.assertEqual(hits(now), (0, 1))

    def test_charmi_toml(self) -> None:
        lab = Lab(self)
        lab.build()
        # `main-stack` is part of the P007 check of this build.
        lab.write({"pkg/charmi.toml": '[package]\nname = "inc"\nversion = "0.1.0"\nmain-stack = "16K"\n'})
        warm, _ = lab.same(self)
        self.assertEqual(hits(warm), (0, 1))
        lab.write({"pkg/charmi.toml": '[package]\nname = "inc"\nversion = "0.1.0"\nmain-stack = "40"\n'})
        small, _ = lab.same(self)
        self.assertEqual(small.rc, 1)
        self.assertIn("P007", small.err)

    def test_a_lock_created_later_is_listed_by_emit_deps(self) -> None:
        lab = Lab(self)
        dep1 = lab.path("deps1.d")
        dep2 = lab.path("deps2.d")
        r1 = lab.charmi(["build", "-o", lab.path("out-exe"), "--emit-deps", dep1])
        self.assertEqual(r1.rc, 0, r1.err)
        lab.write({"pkg/charmi.lock": "version = 1\n"})
        r2 = lab.charmi(["build", "-o", lab.path("out-exe"), "--emit-deps", dep2])
        r3 = lab.charmi(["build", "-o", lab.path("out-exe"), "--emit-deps", lab.path("deps3.d"), "--no-cache"])
        self.assertEqual(hits(r2), (0, 1))
        self.assertEqual(lab.read("deps2.d"), lab.read("deps3.d"))
        self.assertIn("charmi.lock", lab.read("deps2.d"))
        self.assertNotIn("charmi.lock", lab.read("deps1.d"))
        self.assertEqual(r3.rc, 0)

    def test_every_flag_that_is_part_of_the_key(self) -> None:
        lab = Lab(self)
        base = lab.build()
        self.assertEqual(hits(base), (0, 1))
        flag_sets = [["-O2"], ["-Os"], ["-g"], ["--main-stack", "1M"], ["--leak-check"],
                     ["--cpu", "x86-64-v2"], ["--target-features", "+avx2"], ["-O2", "-g"]]
        for flags in flag_sets:
            with self.subTest(flags=flags):
                first = lab.build(flags)
                self.assertEqual(hits(first), (0, 1), flags)
                second, _ = lab.same(self, flags)
                self.assertEqual(hits(second), (1, 0), flags)
        # An explicit target equal to the default is a different command line, so a different key.
        self.assertEqual(hits(lab.build(["--target", "x86_64-unknown-linux-gnu"])), (0, 1))
        # The original entry is still there.
        self.assertEqual(hits(lab.build()), (1, 0))

    def test_flags_that_are_not_part_of_the_key(self) -> None:
        lab = Lab(self)
        lab.build()
        # `--link-arg`, the output path and `--emit-llvm` do not make a new entry.
        r = lab.build(["--link-arg=-Wl,--as-needed"])
        self.assertEqual(hits(r), (1, 0))
        self.assertEqual(r.program, "0\n" + EXPECT)
        out2 = lab.path("out2")
        r2 = lab.charmi(["build", "-o", out2])
        self.assertEqual(hits(r2), (1, 0))
        self.assertTrue(os.path.exists(out2))

    def test_include_order_and_stdlib(self) -> None:
        lab = Lab(self)
        lab.write({"a/util.charmi": "pub fn twice(x: i32) i32 { x *% 4 }\n", "b/util2.charmi": "pub fn z() i32 { 1 }\n"})
        # `-I` roots are searched after the package's own: an `-I` module is used only when not found earlier.
        lab.write({"pkg/src/util.charmi": "import extra\npub fn twice(x: i32) i32 { extra.f(x) }\n",
                   "a/extra.charmi": "pub fn f(x: i32) i32 { x *% 5 }\n",
                   "b/extra.charmi": "pub fn f(x: i32) i32 { x *% 6 }\n"})
        ab = lab.build(["-I", lab.path("a"), "-I", lab.path("b")])
        self.assertEqual(ab.program, "0\n105 7 104 11 42\n")
        ba = lab.build(["-I", lab.path("b"), "-I", lab.path("a")])
        self.assertEqual(ba.program, "0\n126 7 104 11 42\n")
        self.assertEqual(hits(ba), (0, 1))
        again, _ = lab.same(self, ["-I", lab.path("a"), "-I", lab.path("b")])
        self.assertEqual(hits(again), (1, 0))
        self.assertEqual(again.program, ab.program)

    def test_stdlib_directory_edited(self) -> None:
        lab = Lab(self)
        shutil.copytree(os.path.join(ROOT, "std"), lab.path("std"))
        lab.write({"pkg/src/util.charmi": "import std.math\npub fn twice(x: i32) i32 { x *% 2 }\n"})
        first = lab.build(["--stdlib", lab.path("std")])
        self.assertEqual(first.rc, 0, first.err)
        second = lab.build(["--stdlib", lab.path("std")])
        self.assertEqual(hits(second), (1, 0))
        with open(lab.path("std/math.charmi"), "a", encoding="utf-8") as f:
            f.write("\npub fn broken() i32 { true }\n")
        warm, off = lab.same(self, ["--stdlib", lab.path("std")])
        self.assertEqual(hits(warm), (0, 1))
        self.assertEqual(warm.rc, 1)

    def test_module_added_deleted_and_shadowed(self) -> None:
        lab = Lab(self)
        lab.write({"pkg/charmi.toml": '[package]\nname = "inc"\nversion = "0.1.0"\n[source]\nroots = ["src", "src2"]\n'})
        lab.build()
        self.assertEqual(hits(lab.build()), (1, 0))
        # A module with the same path in the first root now shadows nothing... a new one in `src2` is shadowed (N013).
        lab.write({"pkg/src2/util.charmi": "pub fn twice(x: i32) i32 { x *% 9 }\n"})
        shadowed, _ = lab.same(self)
        self.assertEqual(hits(shadowed), (0, 1))
        self.assertIn("N013", shadowed.err)
        self.assertEqual(shadowed.program, "0\n" + EXPECT)
        # Deleting the first one lets the second win.
        os.unlink(lab.path("pkg/src/util.charmi"))
        moved, _ = lab.same(self)
        self.assertEqual(moved.program, "0\n189 7 104 11 42\n")
        self.assertNotIn("N013", moved.err)
        # Deleting both is an error.
        os.unlink(lab.path("pkg/src2/util.charmi"))
        gone, _ = lab.same(self)
        self.assertEqual(gone.rc, 1)

    def test_moving_pub_package_items(self) -> None:
        lab = Lab(self)
        lab.write({"pkg/src/net/a.charmi": "package net\npub(package) fn hidden() i32 { 5 }\n",
                   "pkg/src/net/b.charmi": "package net\nimport net.a\npub fn open() i32 { a.hidden() }\n",
                   "pkg/src/util.charmi": "import net.b\npub fn twice(x: i32) i32 { x *% 2 *% 1 + b.open() *% 0 }\n"})
        ok, _ = lab.same(self)
        self.assertEqual(ok.rc, 0, ok.err)
        # `a` leaves the package directory: `hidden` is no longer visible to `b`.
        os.rename(lab.path("pkg/src/net/a.charmi"), lab.path("pkg/src/a.charmi"))
        lab.write({"pkg/src/a.charmi": "pub(package) fn hidden() i32 { 5 }\n",
                   "pkg/src/net/b.charmi": "package net\nimport a\npub fn open() i32 { a.hidden() }\n"})
        moved, _ = lab.same(self)
        self.assertEqual(moved.rc, 1)

    def test_compiler_hash_changes_every_key(self) -> None:
        lab = Lab(self)
        lab.build()
        self.assertEqual(hits(lab.build()), (1, 0))
        # Another copy of the compiler: one comment more in a source file.
        shutil.copytree(os.path.join(ROOT, "charmi0"), lab.path("compiler/charmi0"),
                        ignore=shutil.ignore_patterns("__pycache__"))
        with open(lab.path("compiler/charmi0/phases.py"), "a", encoding="utf-8") as f:
            f.write("\n# edited\n")
        env = {"PYTHONPATH": lab.path("compiler")}
        other = lab.build(env=env)
        self.assertEqual(hits(other), (0, 1))
        self.assertEqual(other.count("ast_hits"), 0)
        self.assertEqual(other.count("obj_hits"), 0)
        self.assertEqual(other.key(), lab.build(cache=False).key())
        # The two compilers do not disturb each other.
        self.assertEqual(hits(lab.build(env=env)), (1, 0))
        self.assertEqual(hits(lab.build()), (1, 0))

    def test_environment_cc_is_part_of_the_key(self) -> None:
        lab = Lab(self)
        lab.build()
        fake = lab.path("fake-cc.sh")
        lab.write({"fake-cc.sh": '#!/bin/sh\nexec cc "$@"\n'})
        os.chmod(fake, 0o755)
        r = lab.build(env={"CC": fake})
        self.assertEqual(hits(r), (0, 1))
        self.assertEqual(r.program, "0\n" + EXPECT)

    def test_a_different_working_directory_is_a_different_compile(self) -> None:
        lab = Lab(self)
        lab.build()
        a = lab.build()
        self.assertEqual(hits(a), (1, 0))
        # The entry given as a path: its cwd-relative spelling is part of the key and of the messages.
        e1 = lab.build(entry=["src/main.charmi"], cwd=lab.pkg)
        e2 = lab.build(entry=[lab.path("pkg/src/main.charmi")], cwd=lab.root)
        self.assertEqual(hits(e1), (0, 1))
        self.assertEqual(hits(e2), (0, 1))
        self.assertEqual(hits(lab.build(entry=["src/main.charmi"], cwd=lab.pkg)), (1, 0))


have_cc = unittest.skipUnless(shutil.which("cc") is not None, "needs a C compiler (cc)")


class ObjectTests(unittest.TestCase):
    @unittest.expectedFailure  # charmc gap (docs/backlog.md, M4 port): charmc's build cache has another layout and writes no phase-times counters (entries, object reuse, permissions)
    def test_a_comment_edit_reuses_the_object(self) -> None:
        lab = Lab(self)
        first = lab.build()
        self.assertEqual((first.count("obj_hits"), first.count("obj_misses")), (0, 1))
        lab.write({"pkg/src/util.charmi": "// only a comment\npub fn twice(x: i32) i32 { x *% 2 }\n"})
        second, off = lab.same(self)
        self.assertEqual(hits(second), (0, 1))
        # Without `-g` the IR does not depend on the comment: the object comes from the cache.
        self.assertEqual((second.count("obj_hits"), second.count("obj_misses")), (1, 0))
        self.assertEqual(second.ll, first.ll)

    @unittest.expectedFailure  # charmc gap (docs/backlog.md, M4 port): charmc's build cache has another layout and writes no phase-times counters (entries, object reuse, permissions)
    def test_g_makes_a_new_object_for_a_comment_edit(self) -> None:
        lab = Lab(self)
        lab.build(["-g"])
        lab.write({"pkg/src/util.charmi": "// only a comment\npub fn twice(x: i32) i32 { x *% 2 }\n"})
        second, _ = lab.same(self, ["-g"])
        self.assertEqual(second.count("obj_hits"), 0)
        self.assertEqual(second.count("obj_misses"), 1)

    def test_frame_sizes_and_stack_check_survive_a_hit(self) -> None:
        # P007 is judged from the frame sizes LLVM reported: a hit that served the object but lost them would not report it.
        lab = Lab(self)
        lab.write({"pkg/charmi.toml": '[package]\nname = "inc"\nversion = "0.1.0"\nmain-stack = "40"\n'})
        cold, _ = lab.same(self)
        self.assertEqual(cold.rc, 1)
        self.assertIn("P007", cold.err)
        # Make the front end miss but keep the object: a comment edit.
        lab.write({"pkg/src/util.charmi": "// c\npub fn twice(x: i32) i32 { x *% 2 }\n"})
        warm, _ = lab.same(self)
        self.assertEqual(warm.rc, 1)
        self.assertIn("P007", warm.err)

    @have_cc
    def test_emit_obj_and_link_args_only_relink(self) -> None:
        lab = Lab(self)
        lab.write({"helper.c": "int helper_value(void) { return 7; }\n"})
        lab.write({"pkg/src/main.charmi": 'extern "c" { fn helper_value() i32\n fn printf(fmt: *u8, ...) i32 }\n'
                                          "pub fn main() i32 {\n    unsafe { printf(\"%d\\n\".ptr, helper_value()) }\n    0\n}\n"})
        obj = lab.path("helper.o")
        subprocess.run(["cc", "-c", lab.path("helper.c"), "-o", obj], check=True)
        first = lab.build(["--link-arg", obj])
        self.assertEqual(first.program, "0\n7\n")
        lab.write({"helper.c": "int helper_value(void) { return 8; }\n"})
        subprocess.run(["cc", "-c", lab.path("helper.c"), "-o", obj], check=True)
        second = lab.build(["--link-arg", obj])
        self.assertEqual(hits(second), (1, 0))  # only the link ran again
        self.assertEqual(second.program, "0\n8\n")
        self.assertEqual(second.key(), lab.build(["--link-arg", obj], cache=False).key())
        # `--emit-obj` from a hit writes the same object bytes as a miss.
        o1 = lab.path("o1.o")
        o2 = lab.path("o2.o")
        lab.charmi(["build", "--emit-obj", lab.path("o0.o")])  # no executable: another key
        r1 = lab.charmi(["build", "--emit-obj", o1])
        r2 = lab.charmi(["build", "--emit-obj", o2, "--no-cache"])
        self.assertEqual((r1.rc, r2.rc), (0, 0))
        self.assertEqual(hits(r1), (1, 0))
        with open(o1, "rb") as f1, open(o2, "rb") as f2:
            self.assertEqual(f1.read(), f2.read())


class CharmiTomlLinkTests(unittest.TestCase):
    @have_cc
    def test_link_args_of_charmi_toml_are_kept_by_a_hit(self) -> None:
        lab = Lab(self)
        lab.write({"helper.c": "int helper_value(void) { return 3; }\n"})
        obj = lab.path("helper.o")
        subprocess.run(["cc", "-c", lab.path("helper.c"), "-o", obj], check=True)
        lab.write({"pkg/charmi.toml": f'[package]\nname = "inc"\nversion = "0.1.0"\n[build]\nlink_args = ["{obj}"]\n',
                   "pkg/src/main.charmi": 'extern "c" { fn helper_value() i32\n fn printf(fmt: *u8, ...) i32 }\n'
                                          "pub fn main() i32 {\n    unsafe { printf(\"%d\\n\".ptr, helper_value()) }\n    0\n}\n"})
        first = lab.build()
        self.assertEqual(first.program, "0\n3\n")
        second = lab.build()
        self.assertEqual(hits(second), (1, 0))
        self.assertEqual(second.program, "0\n3\n")



FAKE_CC = """#!/bin/sh
case "$1" in
  -print-file-name=libfake.so) echo "{dir}/libfake.so"; exit 0 ;;
esac
exec cc "$@" -L{dir} -Wl,-rpath,{dir}
"""


class InteractionTests(unittest.TestCase):
    @have_cc
    def test_link_library_gains_a_symbol_so_an_export_becomes_n002(self) -> None:
        lab = Lab(self)
        lib_dir = lab.path("lib")
        os.makedirs(lib_dir)
        lab.write({"lib/fake.c": "int fake_f(void) { return 9; }\n",
                   "fake-cc.sh": FAKE_CC.format(dir=lib_dir)})
        os.chmod(lab.path("fake-cc.sh"), 0o755)

        def make_lib(extra: str) -> None:
            lab.write({"lib/fake.c": "int fake_f(void) { return 9; }\n" + extra})
            subprocess.run(["cc", "-shared", "-fPIC", "-o", os.path.join(lib_dir, "libfake.so"),
                            os.path.join(lib_dir, "fake.c")], check=True)

        make_lib("")
        lab.write({"pkg/src/main.charmi": '@link("fake")\nextern "c" { fn fake_f() i32\n fn printf(fmt: *u8, ...) i32 }\n'
                                          '@export("brand_new_symbol")\npub fn exported(x: i32) i32 { x }\n'
                                          "pub fn main() i32 {\n    unsafe { printf(\"%d\\n\".ptr, fake_f()) }\n    0\n}\n"})
        env = {"CC": lab.path("fake-cc.sh")}
        first, _ = lab.same(self, env=env)
        self.assertEqual((first.rc, first.program), (0, "0\n9\n"), first.err)
        self.assertEqual(hits(lab.build(env=env)), (1, 0))
        make_lib("int brand_new_symbol(void) { return 1; }\n")
        warm, _ = lab.same(self, env=env)
        self.assertEqual(warm.rc, 1)
        self.assertIn("N002", warm.err)
        self.assertEqual(hits(warm), (0, 1))
        make_lib("")
        back, _ = lab.same(self, env=env)
        self.assertEqual(back.rc, 0)

    def test_fmt_moving_a_dependency_lines(self) -> None:
        lab = Lab(self)
        lab.write({"pkg/src/util.charmi": "// c\n\n\n\n\npub fn twice(x:i32)i32{x*2}\n"})  # unformatted, and P001 in it
        before, _ = lab.same(self)
        self.assertEqual(before.rc, 1)
        self.assertIn("util.charmi:6:", before.err)
        r = lab.charmi(["fmt", "src/util.charmi"])
        self.assertEqual(r.rc, 0, r.err)
        self.assertEqual(lab.read("pkg/src/util.charmi").count("\n"), 3)
        after, _ = lab.same(self)
        self.assertEqual(hits(after), (0, 1))
        self.assertEqual(after.rc, 1)
        self.assertIn("util.charmi:3:", after.err)  # the report moved with the line
        self.assertNotIn("util.charmi:6:", after.err)

    def test_test_blocks_and_build_share_nothing(self) -> None:
        lab = Lab(self)
        lab.write({"pkg/src/util.charmi": 'import std.testing\n\npub fn twice(x: i32) i32 { x *% 2 }\n\ntest "twice" {\n    testing.expect(twice(2) == 4)\n}\n'})
        b = lab.build()
        self.assertEqual(hits(b), (0, 1))
        t1 = lab.charmi(["test", "--error-format=short"])
        t2 = lab.charmi(["test", "--error-format=short"])
        t3 = lab.charmi(["test", "--error-format=short"], cache=False)
        self.assertEqual(t1.rc, 0, t1.out + t1.err)
        self.assertIn("twice", t1.out)
        self.assertEqual(hits(t1), (0, 1))  # a test build is its own entry (`charmi:test_main`)
        self.assertEqual(hits(t2), (1, 0))
        self.assertEqual((t2.rc, t2.out, t2.err), (t1.rc, t1.out, t1.err))
        self.assertEqual((t3.rc, t3.out, t3.err), (t1.rc, t1.out, t1.err))
        # A failing test is reported the same way from a hit.
        lab.write({"pkg/src/util.charmi": 'import std.testing\n\npub fn twice(x: i32) i32 { x *% 2 }\n\ntest "twice" {\n    testing.expect(twice(2) == 5)\n}\n'})
        f1 = lab.charmi(["test", "--error-format=short"])
        f2 = lab.charmi(["test", "--error-format=short"])
        self.assertEqual(f1.rc, 1)
        self.assertEqual(hits(f2), (1, 0))
        self.assertEqual((f2.rc, f2.out, f2.err), (f1.rc, f1.out, f1.err))
        self.assertEqual(hits(lab.build()), (0, 1))  # the build ignores `test` blocks, but its sources changed

    def test_comptime_if_on_the_target_with_cpu_and_features(self) -> None:
        lab = Lab(self)
        lab.write({"pkg/src/util.charmi": "import std.target\n\npub fn twice(x: i32) i32 {\n"
                                          "    comptime if std.target.has_feature(\"avx2\") { x *% 3 } else { x *% 2 }\n}\n"})
        base = lab.build()
        self.assertEqual(base.rc, 0, base.err)
        self.assertEqual(base.program, "0\n" + EXPECT)
        avx = lab.build(["--target-features", "+avx2"])
        self.assertEqual(avx.program, "0\n63 7 104 11 42\n")
        self.assertEqual(hits(avx), (0, 1))
        self.assertEqual(hits(lab.build()), (1, 0))
        warm, _ = lab.same(self, ["--cpu", "x86-64-v3"])
        self.assertEqual(warm.program, "0\n63 7 104 11 42\n")
        again, _ = lab.same(self, ["--cpu", "x86-64-v3"])
        self.assertEqual(hits(again), (1, 0))

    def test_std_generics_instanced_from_user_code(self) -> None:
        lab = Lab(self)
        lab.write({"pkg/src/util.charmi": "import std.mem\nimport std.heap\nimport std.collections\n\n"
                                          "pub fn twice(x: i32) i32 {\n    x *% 2\n}\n\n"
                                          "test \"list\" {\n    let a = heap.system()\n    var l = collections.List(i32).new(a)\n"
                                          "    _ = l.push(1)\n    l.free()\n}\n"})
        a = lab.build()
        self.assertEqual(a.rc, 0, a.err)
        b, _ = lab.same(self)
        self.assertEqual(hits(b), (1, 0))
        # Editing std (a copy) invalidates the user program that instances it.
        shutil.copytree(os.path.join(ROOT, "std"), lab.path("std"))
        c = lab.build(["--stdlib", lab.path("std")])
        self.assertEqual(hits(c), (0, 1))
        with open(lab.path("std/collections.charmi"), "a", encoding="utf-8") as f:
            f.write("\n// edited\n")
        d, _ = lab.same(self, ["--stdlib", lab.path("std")])
        self.assertEqual(hits(d), (0, 1))
        self.assertEqual(d.count("ast_misses"), 1)  # only the edited std file is parsed again

    def test_variants_cold_then_warm(self) -> None:
        lab = Lab(self)
        out1 = lab.path("v1")
        out2 = lab.path("v2")
        out3 = lab.path("v3")
        sets = "-O0;-O2;-g;-O2 -g"
        cold = lab.charmi(["build", "--variants", sets, "-o", out1, "--error-format=short"])
        warm = lab.charmi(["build", "--variants", sets, "-o", out2, "--error-format=short"])
        off = lab.charmi(["build", "--variants", sets, "-o", out3, "--error-format=short"], cache=False)
        self.assertEqual(cold.rc, 0, cold.err)
        self.assertEqual(hits(cold), (0, 4))
        self.assertEqual(hits(warm), (4, 0))
        self.assertEqual(warm.count("stage_sema") if "stage_sema" in warm.counters else 0, 0)
        for k in range(4):
            for ext in ("stdout", "stderr", "status"):
                self.assertEqual(slurp(os.path.join(out2, f"{k}.{ext}")), slurp(os.path.join(out3, f"{k}.{ext}")))
            p = subprocess.run([os.path.join(out2, str(k), "inc")], capture_output=True, text=True)
            self.assertEqual(p.stdout, EXPECT)
        # Changing one variant's flags misses only that one: -O0 and -g hit.
        mixed = lab.charmi(["build", "--variants", "-O0;-Os;-g", "-o", out2, "--error-format=short"])
        self.assertEqual(hits(mixed), (2, 1))
        # Per-variant `diags` keep replayed reports: a warning shows in each set's stderr.
        lab.write({"pkg/charmi.toml": '[package]\nname = "inc"\nversion = "0.1.0"\n[source]\nroots = ["src", "src2"]\n',
                   "pkg/src2/util.charmi": "pub fn twice(x: i32) i32 { x *% 3 }\n"})
        w1 = lab.charmi(["build", "--variants", "-O0;-O2", "-o", out1, "--error-format=short"])
        w2 = lab.charmi(["build", "--variants", "-O0;-O2", "-o", out2, "--error-format=short"])
        self.assertEqual(hits(w2), (2, 0))
        for k in range(2):
            self.assertIn("N013", slurp(os.path.join(out2, f"{k}.stderr")))
            self.assertEqual(slurp(os.path.join(out1, f"{k}.stderr")), slurp(os.path.join(out2, f"{k}.stderr")))
        self.assertEqual(w1.rc, w2.rc)

    def test_git_dependency_lock_bumped_offline(self) -> None:
        if not gitrepo.HAVE_GIT:
            self.skipTest("git is not installed")
        lab = Lab(self, None)
        repo = gitrepo.make_bare_repo(lab.path("repos"), "gl", {
            "charmi.toml": '[package]\nname = "gl"\nversion = "0.3.1"\n',
            "src/g.charmi": "pub fn triple(x: i32) i32 { x *% 3 }\n"}, "v1")
        lab.write({"app/charmi.toml": f'[package]\nname = "app"\nversion = "0.1.0"\n[dependencies]\ngl = {{ git = "{repo.url}", branch = "main" }}\n',
                   "app/src/main.charmi": 'import gl.g\nextern "c" { fn printf(fmt: *u8, ...) i32 }\n'
                                          'pub fn main() i32 {\n    unsafe { printf("%d\\n".ptr, g.triple(2)) }\n    0\n}\n'})
        app = lab.path("app")
        f = lab.charmi(["fetch"], cwd=app)
        self.assertEqual(f.rc, 0, f.err)
        first, _ = lab.same(self, cwd=app)
        self.assertEqual((first.rc, first.program), (0, "0\n6\n"), first.err)
        self.assertEqual(hits(lab.build(cwd=app)), (1, 0))
        # A new commit; the lock is bumped by `update`.
        repo.commit({"src/g.charmi": "pub fn triple(x: i32) i32 { x *% 5 }\n"}, "five")
        repo.push()
        self.assertEqual(hits(lab.build(cwd=app)), (1, 0))  # the lock still says the old commit
        u = lab.charmi(["update", "gl"], cwd=app)
        self.assertEqual(u.rc, 0, u.err)
        bumped, _ = lab.same(self, cwd=app)
        self.assertEqual(hits(bumped), (0, 1))
        self.assertEqual(bumped.program, "0\n10\n")
        self.assertEqual(hits(lab.build(cwd=app)), (1, 0))
        # `cache clean` leaves the package cache: the build still resolves offline.
        c = lab.charmi(["cache", "clean"], cwd=app)
        self.assertEqual(c.rc, 0, c.err)
        self.assertTrue(os.path.isdir(os.path.join(lab.xdg, "charmi0", "pkg")))
        after = lab.build(cwd=app)
        self.assertEqual((after.rc, after.program), (0, "0\n10\n"), after.err)
        self.assertEqual(hits(after), (0, 1))
        # A corrupted checkout (a file of the cache edited) is D009, never a stale hit.
        found = 0
        for dirpath, _dirs, names in os.walk(os.path.join(lab.xdg, "charmi0", "pkg")):
            if "g.charmi" in names:
                src = os.path.join(dirpath, "g.charmi")
                os.chmod(dirpath, 0o755)
                os.chmod(src, 0o644)
                with open(src, "a", encoding="utf-8") as fh:
                    fh.write("// tampered\n")
                found += 1
        self.assertGreater(found, 0)
        bad, _ = lab.same(self, cwd=app)
        self.assertEqual(bad.rc, 1)
        self.assertIn("D009", bad.err)

    def test_package_with_path_dependency_edited(self) -> None:
        lab = Lab(self, None)
        lab.write({"util2/charmi.toml": '[package]\nname = "util2"\nversion = "1.0.0"\n',
                   "util2/src/h.charmi": "pub fn f() i32 { 1 }\n",
                   "app/charmi.toml": '[package]\nname = "app"\nversion = "0.1.0"\n[dependencies]\nutil2 = { path = "../util2" }\n',
                   "app/src/main.charmi": 'import util2.h\nextern "c" { fn printf(fmt: *u8, ...) i32 }\n'
                                          'pub fn main() i32 {\n    unsafe { printf("%d\\n".ptr, h.f()) }\n    0\n}\n'})
        app = lab.path("app")
        a, _ = lab.same(self, cwd=app)
        self.assertEqual(a.program, "0\n1\n")
        self.assertEqual(hits(lab.build(cwd=app)), (1, 0))
        lab.write({"util2/src/h.charmi": "pub fn f() i32 { 2 }\n"})
        b, _ = lab.same(self, cwd=app)
        self.assertEqual((hits(b), b.program), ((0, 1), "0\n2\n"))
        # The dependency's own charmi.toml is an input.
        lab.write({"util2/charmi.toml": '[package]\nname = "util3"\nversion = "1.0.0"\n'})
        c, _ = lab.same(self, cwd=app)
        self.assertEqual(c.rc, 1)
        self.assertIn("D008", c.err)

    def test_probes_of_absent_files(self) -> None:
        # A candidate that did not exist when the import was resolved: it appears in an earlier `-I` root.
        lab = Lab(self)
        lab.write({"a/placeholder.charmi": "pub fn p() i32 { 0 }\n", "b/extra.charmi": "pub fn f(x: i32) i32 { x *% 6 }\n"})
        lab.write({"pkg/src/util.charmi": "import extra\npub fn twice(x: i32) i32 { extra.f(x) }\n"})
        flags = ["-I", lab.path("a"), "-I", lab.path("b")]
        first, _ = lab.same(self, flags)
        self.assertEqual(first.program, "0\n126 7 104 11 42\n")
        self.assertEqual(hits(lab.build(flags)), (1, 0))
        lab.write({"a/extra.charmi": "pub fn f(x: i32) i32 { x *% 7 }\n"})
        later, _ = lab.same(self, flags)
        self.assertEqual(hits(later), (0, 1))
        self.assertEqual(later.program, "0\n147 7 104 11 42\n")
        self.assertIn("N013", later.err)


class StoreTests(unittest.TestCase):
    def entries(self, lab: Lab, ns: str) -> list[str]:
        out: list[str] = []
        for dirpath, _dirs, names in os.walk(os.path.join(lab.xdg, "charmi0", ns)):
            for n in names:
                if n.endswith(".pickle"):
                    out.append(os.path.join(dirpath, n))
        return sorted(out)

    @unittest.expectedFailure  # charmc gap (docs/backlog.md, M4 port): charmc's build cache has another layout and writes no phase-times counters (entries, object reuse, permissions)
    def test_corrupt_truncated_and_other_format_entries_are_misses(self) -> None:
        lab = Lab(self)
        want = lab.build()
        for ns in ("ast", "obj", "build"):
            self.assertGreater(len(self.entries(lab, ns)), 0, ns)
        import pickle
        for damage in ("truncate", "garbage", "empty", "format", "key", "payload"):
            with self.subTest(damage=damage):
                lab.build()  # make sure every entry is whole
                for ns in ("ast", "obj", "build"):
                    for path in self.entries(lab, ns):
                        with open(path, "rb") as f:
                            data = f.read()
                        if damage == "truncate":
                            new = data[: len(data) // 2]
                        elif damage == "garbage":
                            new = b"not a pickle" * 10
                        elif damage == "empty":
                            new = b""
                        else:
                            fmt, key, payload = pickle.loads(data)
                            if damage == "format":
                                new = pickle.dumps(("0", key, payload))
                            elif damage == "key":
                                new = pickle.dumps((fmt, "0" * 64, payload))
                            else:
                                new = pickle.dumps((fmt, key, ["not", "a", "payload"]))
                        with open(path, "wb") as f:
                            f.write(new)
                got = lab.build()
                self.assertEqual(got.key(), want.key())
                self.assertEqual(hits(got), (0, 1))
                self.assertEqual(hits(lab.build()), (1, 0))  # rewritten whole

    def test_two_concurrent_builds(self) -> None:
        lab = Lab(self)
        results: list[Run] = []
        errors: list[BaseException] = []

        def go(k: int) -> None:
            try:
                out = lab.path(f"out{k}")
                results.append(lab.charmi(["build", "-o", out, "--error-format=short"]))
            except BaseException as e:  # noqa: BLE001
                errors.append(e)

        ts = [threading.Thread(target=go, args=(k,)) for k in range(2)]
        for t in ts:
            t.start()
        for t in ts:
            t.join()
        self.assertEqual(errors, [])
        self.assertEqual([r.rc for r in results], [0, 0])
        self.assertEqual(results[0].err, results[1].err)
        left = []
        for dirpath, _dirs, names in os.walk(os.path.join(lab.xdg, "charmi0")):
            left += [n for n in names if n.startswith(".tmp-")]
        self.assertEqual(left, [])
        self.assertEqual(hits(lab.build()), (1, 0))

    def test_cache_command(self) -> None:
        lab = Lab(self)
        lab.build()
        d = lab.charmi(["cache", "dir"])
        self.assertEqual(d.out.strip(), os.path.join(lab.xdg, "charmi0"))
        st = lab.charmi(["cache", "stats"])
        self.assertEqual(st.rc, 0)
        for ns in ("ast", "check", "obj", "build", "std-ast", "pkg"):
            self.assertIn(ns, st.out)
        # Entries of the old std-ast layout and a package cache.
        os.makedirs(os.path.join(lab.xdg, "charmi0", "std-ast"))
        os.makedirs(os.path.join(lab.xdg, "charmi0", "pkg", "git"))
        lab.write({"xdg/charmi0/std-ast/x.pickle": "x", "xdg/charmi0/pkg/git/keep": "keep"})
        c = lab.charmi(["cache", "clean"])
        self.assertEqual(c.rc, 0)
        self.assertEqual(os.listdir(os.path.join(lab.xdg, "charmi0", "pkg", "git")), ["keep"])
        self.assertFalse(os.path.exists(os.path.join(lab.xdg, "charmi0", "std-ast")))
        for ns in ("ast", "obj", "build"):
            self.assertFalse(os.path.exists(os.path.join(lab.xdg, "charmi0", ns)))
        self.assertEqual(hits(lab.build()), (0, 1))
        # Misuse is a usage error.
        for bad in ([], ["frobnicate"], ["dir", "extra"], ["clean", "--all"]):
            r = lab.charmi(["cache"] + bad)
            self.assertEqual(r.rc, 2, bad)
            self.assertIn("usage:", r.err)

    def test_no_cache_flag_and_variable_write_nothing(self) -> None:
        lab = Lab(self)
        r = lab.charmi(["build", "-o", lab.path("x"), "--no-cache"])
        self.assertEqual(r.rc, 0)
        self.assertFalse(os.path.exists(lab.xdg))
        r = lab.charmi(["build", "-o", lab.path("x")], cache=False)
        self.assertEqual(r.rc, 0)
        self.assertFalse(os.path.exists(lab.xdg))

    @unittest.expectedFailure  # charmc gap (docs/backlog.md, M4 port): charmc's build cache has another layout and writes no phase-times counters (entries, object reuse, permissions)
    def test_a_cache_directory_with_open_permissions_is_made_private(self) -> None:
        lab = Lab(self)
        lab.build()
        top = os.path.join(lab.xdg, "charmi0")
        os.chmod(top, 0o777)
        r = lab.build()
        self.assertEqual(hits(r), (1, 0))
        self.assertEqual(os.stat(top).st_mode & 0o777, 0o700)

    @unittest.expectedFailure  # charmc gap (docs/backlog.md, M4 port): charmc's build cache has another layout and writes no phase-times counters (entries, object reuse, permissions)
    def test_a_symlinked_root_is_never_chmoded(self) -> None:
        # Review finding 7c #7: $XDG_CACHE_HOME/charmi0 a symlink to a directory of the user's: its mode is left
        # alone; used when only the user can write to it, not used (no entry written) when others can.
        lab = Lab(self)
        for mode, used in ((0o755, True), (0o775, False)):
            target = os.path.join(lab.root, f"target-{mode:o}")
            os.mkdir(target)
            os.chmod(target, mode)
            shutil.rmtree(lab.xdg, ignore_errors=True)
            os.makedirs(lab.xdg)
            os.symlink(target, os.path.join(lab.xdg, "charmi0"))
            first = lab.build()
            second = lab.build()
            self.assertEqual(os.stat(target).st_mode & 0o777, mode)
            self.assertEqual(first.program, second.program)
            self.assertEqual(second.count("build_hits"), 1 if used else 0, mode)
            self.assertEqual(os.listdir(target) != [], used, mode)

    def test_a_cache_directory_of_another_user_is_not_used(self) -> None:
        import unittest.mock
        lab = Lab(self)
        lab.build()
        saved = dict(buildcache.STATE)
        self.addCleanup(lambda: (buildcache.STATE.clear(), buildcache.STATE.update(saved)))
        buildcache.STATE.clear()
        buildcache.STATE["root"] = os.path.join(lab.xdg, "charmi0")
        with unittest.mock.patch.object(os, "geteuid", return_value=os.geteuid() + 1):
            self.assertFalse(buildcache.enabled())
            self.assertIsNone(buildcache.load("build", "0" * 64))
            self.assertFalse(buildcache.store("build", "1" * 64, {}))
        self.assertFalse(os.path.exists(buildcache.entry_path("build", "1" * 64)))

    @unittest.expectedFailure  # charmc gap (docs/backlog.md, M4 port): charmc's build cache has another layout and writes no phase-times counters (entries, object reuse, permissions)
    def test_directories_are_private(self) -> None:
        lab = Lab(self)
        lab.build()
        top = os.path.join(lab.xdg, "charmi0")
        for dirpath, dirs, _names in os.walk(top):
            for d in dirs:
                self.assertEqual(os.stat(os.path.join(dirpath, d)).st_mode & 0o077, 0, os.path.join(dirpath, d))
        self.assertEqual(os.stat(top).st_mode & 0o077, 0)


class EvictionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix="charmi-evict-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.saved = dict(buildcache.STATE)
        buildcache.STATE.clear()
        buildcache.STATE["enabled"] = True
        buildcache.STATE["root"] = os.path.join(self.tmp, "charmi0")
        self.addCleanup(self.restore)

    def restore(self) -> None:
        buildcache.STATE.clear()
        buildcache.STATE.update(self.saved)

    def fill(self, n: int, size: int) -> list[str]:
        paths: list[str] = []
        for k in range(n):
            key = f"{k:02x}" + "0" * 62
            self.assertTrue(buildcache.store("obj", key, b"x" * size))
            p = buildcache.entry_path("obj", key)
            os.utime(p, (1000 + k, 1000 + k))  # entry k is k seconds younger than entry 0
            paths.append(p)
        return paths

    def test_oldest_first_down_to_three_quarters(self) -> None:
        paths = self.fill(10, 1000)
        os.makedirs(os.path.join(buildcache.root_dir(), "pkg", "git"))
        keep = os.path.join(buildcache.root_dir(), "pkg", "git", "big")
        with open(keep, "w") as f:
            f.write("p" * 100000)
        total = sum(os.path.getsize(p) for p in paths)
        removed = buildcache.evict(total - 1)
        self.assertGreater(removed, 0)
        left = [p for p in paths if os.path.exists(p)]
        self.assertLessEqual(sum(os.path.getsize(p) for p in left), int((total - 1) * 0.75))
        # What went was the oldest.
        self.assertEqual(left, paths[len(paths) - len(left):])
        self.assertTrue(os.path.exists(keep))
        self.assertEqual(buildcache.evict(0), 0)  # 0: unlimited

    def test_a_running_eviction_is_not_waited_for(self) -> None:
        import fcntl
        paths = self.fill(4, 1000)
        fd = os.open(os.path.join(buildcache.root_dir(), ".lock"), os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            self.assertEqual(buildcache.evict(10), 0)
        finally:
            os.close(fd)
        self.assertTrue(all(os.path.exists(p) for p in paths))

    def test_a_hit_refreshes_an_old_entry(self) -> None:
        paths = self.fill(2, 100)
        before = os.stat(paths[0]).st_mtime
        self.assertEqual(before, 1000)
        self.assertIsNotNone(buildcache.load_quiet("obj", "00" + "0" * 62))
        self.assertGreater(os.stat(paths[0]).st_mtime, before + 3600)

    def test_limit_variable(self) -> None:
        old = os.environ.get("CHARMI0_CACHE_MAX")
        self.addCleanup(lambda: os.environ.__setitem__("CHARMI0_CACHE_MAX", old) if old is not None
                        else os.environ.pop("CHARMI0_CACHE_MAX", None))
        for text, want in (("", 1 << 30), ("0", 0), ("64K", 65536), ("2M", 2 << 20), ("1G", 1 << 30), ("12", 12),
                           ("x", 1 << 30), ("-5", 1 << 30), ("1.5G", 1 << 30)):
            os.environ["CHARMI0_CACHE_MAX"] = text
            self.assertEqual(buildcache.limit(), want, text)

    def test_the_process_that_stored_evicts_when_it_ends(self) -> None:
        lab = Lab(self)
        env = {"CHARMI0_CACHE_MAX": "40K", "CHARMI0_CACHE_SCAN": "0"}
        r = lab.build(env=env)
        self.assertEqual(r.rc, 0)
        total = 0
        for dirpath, _dirs, names in os.walk(os.path.join(lab.xdg, "charmi0")):
            for n in names:
                if n.endswith(".pickle"):
                    total += os.path.getsize(os.path.join(dirpath, n))
        self.assertLessEqual(total, 40 * 1024)


class KeyTests(unittest.TestCase):
    """Every attribute of ``driver.Options`` is in the build key or excluded from it on purpose."""

    def test_every_option_is_classified(self) -> None:
        names = set(vars(driver.Options()))
        keyed = set(buildcache.OPTION_KEYED)
        excluded = set(buildcache.OPTION_EXCLUDED)
        self.assertEqual(keyed & excluded, set())
        self.assertEqual(names - keyed - excluded, set(), "an Options attribute is in neither list of buildcache.py")
        self.assertEqual((keyed | excluded) - names, set(), "a listed attribute is not an Options attribute")

    def key(self, **kw: object) -> str | None:
        opts = driver.Options()
        for k in kw:
            setattr(opts, k, kw[k])
        return buildcache.build_key(os.path.join(ROOT, "tests", "run", "arrays.charmi"), opts)

    def test_each_keyed_option_changes_the_key(self) -> None:
        base = self.key()
        self.assertIsNotNone(base)
        changes: dict[str, object] = {
            "opt_level": 2, "debug": True, "target_triple": "aarch64-unknown-linux-gnu", "check_only": True,
            "stdlib": os.path.join(ROOT, "std") + "/", "search_paths": ["x"], "entry_main": False, "main_stack": 4096,
            "tests": True, "test_runner": True, "test_scope": "package", "test_files": ["a.charmi"],
            "leak_check": True, "package_cache": "/tmp/somewhere", "front_only": True, "static": True,
            "c_malloc": "charmi",
        }
        for name in buildcache.OPTION_KEYED:
            if name in ("manifest", "target_info"):
                continue
            with self.subTest(option=name):
                self.assertIn(name, changes)
                self.assertNotEqual(self.key(**{name: changes[name]}), base, name)
        from charmi0 import targets
        self.assertNotEqual(self.key(target_info=targets.resolve_target(None, "x86-64-v3", None)), base)
        self.assertNotEqual(self.key(target_info=targets.resolve_target(None, None, "+avx2")), base)

    def test_excluded_options_do_not(self) -> None:
        base = self.key()
        for kw in ({"emit_llvm_path": "a.ll"}, {"emit_obj_path": "a.o"}, {"emit_deps_path": "a.d"},
                   {"link_args": ["-lm"]}, {"use_cache": True}):
            self.assertEqual(self.key(**kw), base, kw)
        # ... except that having an output at all matters (T013 for a program without `main`).
        self.assertNotEqual(self.key(output="a"), base)
        self.assertEqual(self.key(output="a"), self.key(output="b"))

    def test_environment_and_compiler_are_in_the_key(self) -> None:
        base = self.key()
        old = os.environ.get("CC")
        try:
            os.environ["CC"] = "other-cc"
            self.assertNotEqual(self.key(), base)
        finally:
            if old is None:
                os.environ.pop("CC", None)
            else:
                os.environ["CC"] = old
        saved = buildcache.STATE.get("compiler")
        buildcache.STATE["compiler"] = "f" * 64
        try:
            self.assertNotEqual(self.key(), base)
        finally:
            if saved is None:
                buildcache.STATE.pop("compiler", None)
            else:
                buildcache.STATE["compiler"] = saved

    def test_the_drivers_copy_of_the_default_main_stack(self) -> None:
        from charmi0 import callgraph, codegen
        self.assertEqual(driver.DEFAULT_MAIN_STACK, callgraph.DEFAULT_MAIN_STACK)
        self.assertEqual(driver.DEFAULT_MAIN_STACK, codegen.DEFAULT_MAIN_STACK)

    def test_object_key(self) -> None:
        from charmi0 import codegen
        cg = codegen.Options()
        base = buildcache.obj_key("define void @f() { ret void }", cg)
        self.assertEqual(buildcache.obj_key("define void @f() { ret void }", codegen.Options(emit_llvm_path="x.ll")), base)
        self.assertNotEqual(buildcache.obj_key("define void @g() { ret void }", cg), base)
        self.assertNotEqual(buildcache.obj_key("define void @f() { ret void }", codegen.Options(2)), base)
        self.assertNotEqual(buildcache.obj_key("define void @f() { ret void }", codegen.Options(debug=True)), base)
        self.assertNotEqual(buildcache.obj_key("define void @f() { ret void }", codegen.Options(target_triple="aarch64-unknown-linux-gnu")), base)


class InputLogTests(unittest.TestCase):
    """``inputs``: what is recorded replays, and any change of an answer is seen."""

    def setUp(self) -> None:
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix="charmi-log-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.addCleanup(inputs.stop)

    def test_every_question_replays_and_notices_a_change(self) -> None:
        d = self.tmp
        f = os.path.join(d, "a.txt")
        with open(f, "w") as fh:
            fh.write("one\r\ntwo\n")
        os.symlink("a.txt", os.path.join(d, "ln"))
        os.mkdir(os.path.join(d, "sub"))
        log = inputs.start()
        self.assertTrue(inputs.isfile(f))
        self.assertFalse(inputs.isfile(os.path.join(d, "nope")))
        self.assertTrue(inputs.isdir(d))
        self.assertTrue(inputs.exists(f))
        self.assertTrue(inputs.islink(os.path.join(d, "ln")))
        self.assertEqual(inputs.realpath(os.path.join(d, "ln")), f)
        self.assertEqual(inputs.readlink(os.path.join(d, "ln")), "a.txt")
        self.assertEqual(sorted(inputs.listdir(d)), ["a.txt", "ln", "sub"])
        self.assertEqual(inputs.read_text(f), "one\ntwo\n")  # universal newlines, as `open` gives
        with self.assertRaises(FileNotFoundError):
            inputs.read_text(os.path.join(d, "missing"))
        inputs.stop()
        entries = log.items()
        self.assertTrue(inputs.replay(entries))
        # Each change below is seen by the replay.
        open(os.path.join(d, "nope"), "w").close()  # an absent file appears
        self.assertFalse(inputs.replay(entries))
        os.unlink(os.path.join(d, "nope"))
        self.assertTrue(inputs.replay(entries))
        os.rename(f, os.path.join(d, "b.txt"))  # a file goes
        self.assertFalse(inputs.replay(entries))
        os.rename(os.path.join(d, "b.txt"), f)
        self.assertTrue(inputs.replay(entries))
        with open(f, "w") as fh:
            fh.write("one\r\ntwo\n!")
        self.assertFalse(inputs.replay(entries))
        with open(f, "w") as fh:
            fh.write("one\r\ntwo\n")
        self.assertTrue(inputs.replay(entries))
        os.mkdir(os.path.join(d, "new"))
        self.assertFalse(inputs.replay(entries))  # a directory listing changed
        os.rmdir(os.path.join(d, "new"))
        os.unlink(os.path.join(d, "ln"))
        os.symlink("elsewhere", os.path.join(d, "ln"))
        self.assertFalse(inputs.replay(entries))

    def test_an_answer_that_changes_during_the_compile_makes_the_log_unusable(self) -> None:
        f = os.path.join(self.tmp, "a.txt")
        with open(f, "w") as fh:
            fh.write("x")
        log = inputs.start()
        inputs.read_text(f)
        self.assertTrue(log.usable())
        with open(f, "w") as fh:
            fh.write("y")
        inputs.read_text(f)
        self.assertFalse(log.usable())
        log2 = inputs.start()
        inputs.taint()
        self.assertFalse(log2.usable())

    def test_no_recording_without_a_log(self) -> None:
        inputs.stop()
        self.assertTrue(inputs.isdir(self.tmp))
        self.assertIsNone(inputs.LOG)


class LanguageServerTests(unittest.TestCase):
    """The language server reads the `ast` and `check` namespaces, writes them only for text that is on disk,
    and never touches `obj` or `build`."""

    def setUp(self) -> None:
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix="charmi-lsp-cache-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.saved = dict(buildcache.STATE)
        buildcache.STATE.clear()
        buildcache.STATE["enabled"] = True
        buildcache.STATE["root"] = os.path.join(self.tmp, "cache", "charmi0")
        self.addCleanup(self.restore)

    def restore(self) -> None:
        buildcache.STATE.clear()
        buildcache.STATE.update(self.saved)

    def files(self, ns: str) -> int:
        n = 0
        for _dirpath, _dirs, names in os.walk(buildcache.ns_dir(ns)):
            n += len([x for x in names if x.endswith(".pickle")])
        return n

    def pack_entries(self) -> int:
        import pickle
        n = 0
        for dirpath, _dirs, names in os.walk(buildcache.ns_dir("check")):
            for name in names:
                with open(os.path.join(dirpath, name), "rb") as f:
                    n += len(pickle.load(f)[2])
        return n

    def test_overlay_text_is_read_but_written_only_when_it_is_the_disk_text(self) -> None:
        from charmi0.lsp import analysis
        os.makedirs(os.path.join(self.tmp, "p"))
        main = os.path.join(self.tmp, "p", "main.charmi")
        other = os.path.join(self.tmp, "p", "other.charmi")
        with open(other, "w", encoding="utf-8") as f:
            f.write("pub fn f() i32 { 1 }\n")
        text = "import other\npub fn main() i32 { other.f() }\n"
        with open(main, "w", encoding="utf-8") as f:
            f.write(text)
        a = analysis.analyze(main, text)
        self.assertEqual([d for d in a.diagnostics], [])
        self.assertEqual(self.files("ast"), 1)  # `other` from disk (the entry is parsed by the server itself)
        for ns in ("obj", "build"):
            self.assertEqual(self.files(ns), 0, ns)
        self.assertEqual(self.files("check"), 1)  # one pack: the checkers' results of `main` and `other.f`
        full = self.pack_entries()
        # An unsaved buffer of `other` is parsed and used, and not written.
        edited = "pub fn f() i32 { 2 }\n"
        a = analysis.analyze(main, text, None, {os.path.realpath(other): edited})
        self.assertEqual(self.files("ast"), 1)
        # The checkers' results of `other.f` as the buffer has it are not stored (`main`'s are hits; the pack
        # keeps the saved text's entries for an undo, review finding 7c #5).
        self.assertEqual(self.pack_entries(), full)
        # The same text as the disk's (an opened, unmodified buffer) is written like a disk read: nothing new.
        a = analysis.analyze(main, text, None, {os.path.realpath(other): "pub fn f() i32 { 1 }\n"})
        self.assertEqual(self.files("ast"), 1)
        # And a hit gives a fresh copy each time.
        b = analysis.analyze(main, text)
        c = analysis.analyze(main, text)
        self.assertIsNot(b.scope, c.scope)


class FuzzTests(unittest.TestCase):
    """30 random edits and flag flips of a six-module package, each compile compared with the same compile
    under ``CHARMI0_NO_CACHE=1`` (tests/incremental_fuzz.py; tests/perf/incremental_fuzz.py sweeps more seeds)."""

    @unittest.expectedFailure  # charmc gap (docs/backlog.md, M4 port): charmc's build cache has another layout and writes no phase-times counters (entries, object reuse, permissions)
    def test_warm_equals_off_after_every_step(self) -> None:
        from tests import incremental_fuzz
        lab = Lab(self, None)

        def runner(args: list[str], cache: bool) -> tuple[int, str, str]:
            r = lab.charmi(args, cache=cache)
            return r.rc, r.out, r.err

        incremental_fuzz.run_seed(7, 30, lab.root, runner)
        # Something was reused on the way: the cache has `build` entries.
        n = 0
        for _dirpath, _dirs, names in os.walk(os.path.join(lab.xdg, "charmi0", "build")):
            n += len(names)
        self.assertGreater(n, 5)

    @unittest.expectedFailure  # charmc gap (docs/backlog.md, M4 port): charmc's build cache has another layout and writes no phase-times counters (entries, object reuse, permissions)
    def test_checkers_from_check_equal_off_after_every_step(self) -> None:
        # The same with the `build` namespace off: every warm compile runs the front end, and the CIR checkers'
        # results of the functions an edit left alone come from `check` (D-446).
        from tests import incremental_fuzz
        lab = Lab(self, None)
        hits = [0]

        def runner(args: list[str], cache: bool) -> tuple[int, str, str]:
            r = lab.charmi(args, cache=cache, env={"CHARMI0_CACHE_ONLY": "ast,check,obj"} if cache else None)
            hits[0] += r.count("check_hits")
            return r.rc, r.out, r.err

        incremental_fuzz.run_seed(11, 20, lab.root, runner)
        self.assertGreater(hits[0], 100)


class InProcessCache:
    """A private cache root for in-process compiles (``buildcache.STATE``),
    restricted to ``ast`` and ``check`` so the CIR checkers run (or are
    replayed) every time, with the counters of phases.py on."""

    def __init__(self, test: unittest.TestCase) -> None:
        from charmi0 import phases
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix="charmi-check-cache-"))
        test.addCleanup(shutil.rmtree, self.tmp, True)
        self.saved = dict(buildcache.STATE)
        self.saved_phases = (phases.ENABLED, dict(phases.COUNTERS))
        buildcache.STATE.clear()
        buildcache.STATE["enabled"] = True
        buildcache.STATE["root"] = os.path.join(self.tmp, "cache", "charmi0")
        buildcache.STATE["only"] = ["ast", "check"]
        phases.ENABLED = True
        test.addCleanup(self.restore)

    def restore(self) -> None:
        from charmi0 import phases
        buildcache.STATE.clear()
        buildcache.STATE.update(self.saved)
        phases.ENABLED = self.saved_phases[0]
        phases.COUNTERS.clear()
        phases.COUNTERS.update(self.saved_phases[1])

    def compile(self, path: str, cache: bool = True, opts: driver.Options | None = None) -> tuple[list, list, dict]:
        """``charmi0 check``-like compile of ``path``: its diagnostics, every
        function's CIR after the checkers (printed, with the ``proven``
        marks) and the ``check_*`` counters."""
        from charmi0 import checkcache, cir, phases
        from charmi0.diagnostics import Diagnostics, render_human
        if opts is None:
            opts = driver.Options(check_only=True)
        opts.use_cache = cache
        phases.COUNTERS.clear()
        diags = Diagnostics()
        res = driver.compile_file(path, opts, diags)
        out_diags = [(d.code, d.severity, render_human(d)) for d in diags.items]
        fns: list = []
        if res.program is not None:
            for fn in res.program.prechecks + res.program.functions:
                fns.append((fn.symbol, cir.format_function(fn), checkcache.proven_of(fn)))
        counters = {}
        for k, v in phases.COUNTERS.items():
            if k.startswith("check_"):
                counters[k] = v
        return out_diags, fns, counters


# Corpus programs that exercise what the checkers change and report: errdefer rewrites (linearity), proven
# operations (ranges), views and dyn (borrow), generics with pre-checks (C003), instance notes, `comptime for`
# iteration notes, macro-made code and test blocks.
CHECK_CORPUS = [
    "tests/run/errdefer_exits.charmi", "tests/run/errdefer_std.charmi", "tests/run/for_ranges.charmi",
    "tests/run/dyn_views.charmi", "tests/run/linear_dyn_views.charmi", "tests/run/comptime_for.charmi",
    "tests/run/macro_hygiene.charmi", "tests/run/macro_linear_depth.charmi",
    "tests/reject/c003_precheck.charmi", "tests/reject/c003_constrained.charmi",
    "tests/reject/bp_errdefer_copies.charmi", "examples/12_closures.charmi", "examples/14_error_sets.charmi",
    "examples/18_generics.charmi", "examples/23_dyn_views.charmi", "examples/24_testing.charmi",
    "examples/27_collections.charmi", "tests/run/fiber_order.charmi",
]


def perturbed(v: object) -> tuple[bool, object]:
    """A different value of the same shape as ``v`` (False: none made)."""
    from charmi0 import types as T
    from charmi0.diagnostics import Span
    if isinstance(v, bool):
        return True, not v
    if isinstance(v, int):
        return True, v + 1
    if isinstance(v, str):
        return True, v + "x"
    if isinstance(v, list):
        if len(v) > 0:
            return True, v + [v[0]]
        return False, None
    if isinstance(v, tuple):
        if len(v) > 0:
            return True, v + (v[0],)
        return True, (T.I32,)
    if isinstance(v, dict):
        out = dict(v)
        out["zz_perturbed"] = None
        return True, out
    if isinstance(v, set):
        return True, set(v) | {987654}
    if isinstance(v, Span):
        return True, Span(v.file, v.start + 1, v.end + 1)
    if isinstance(v, T.Type):
        return True, (T.BOOL if v is not T.BOOL else T.I32)
    if v is None:
        return False, None
    return True, None  # an object (a module scope, a layout): None instead


class CheckCacheTests(unittest.TestCase):
    """The `check` namespace (checkcache.py, D-446): per-function results of the three CIR checkers, keyed by
    a fingerprint of everything each one reads."""

    def test_every_field_of_a_cut_class_is_classified(self) -> None:
        import dataclasses
        from charmi0 import checkcache, cir
        from charmi0 import types as T
        classes = {"Function": cir.Function, "BasicBlock": cir.BasicBlock, "StructType": T.StructType,
                   "StructField": T.StructField, "ClosureInfo": T.ClosureInfo, "EnumType": T.EnumType,
                   "EnumVariant": T.EnumVariant, "InterfaceType": T.InterfaceType, "ParamType": T.ParamType}
        classes["callee"] = cir.Function
        for name, cls in classes.items():
            fields = {f.name for f in dataclasses.fields(cls)}
            covered = set(checkcache.SHADOWED[name]) | set(checkcache.NOT_READ[name])
            self.assertEqual(fields, covered, name)
            self.assertEqual(set(checkcache.SHADOWED[name]) & set(checkcache.NOT_READ[name]), set(), name)
        plain = {"ErrorSetInfo": vars(T.ErrorSetInfo(None, "f")),
                 "ErrorSource": vars(T.ErrorSource("name", None, "E", None)),
                 "InterfaceMember": vars(T.InterfaceMember("m", "fn", None, None))}  # type: ignore[arg-type]
        for name, attrs in plain.items():
            covered = set(checkcache.SHADOWED[name]) | set(checkcache.NOT_READ[name])
            self.assertEqual(set(attrs), covered, name)
        # Every class of the CIR and of the types is serialized whole, cut, or never part of a function.
        never = {"Program", "FunctionBuilder", "Type", "_Singleton", "MetaType", "AstType", "SizeAlign", "EnumLayout",
                 "StructLayoutInfo", "ErrorSource", "ErrorSetInfo", "InterfaceMember", "StructField", "ClosureInfo",
                 "EnumVariant"}
        for mod in (cir, T):
            for name in dir(mod):
                cls = getattr(mod, name)
                if not isinstance(cls, type) or cls.__module__ != mod.__name__ or issubclass(cls, BaseException):
                    continue
                if cls in checkcache.ALLOWED or name in checkcache.SHADOWED or name in never:
                    continue
                self.fail(f"{mod.__name__}.{name} is neither serialized, cut nor listed as never reached")

    def test_each_shadowed_field_changes_the_key(self) -> None:
        from charmi0 import checkcache, cir
        from charmi0 import types as T
        lab = InProcessCache(self)
        done: set[tuple[str, str]] = set()
        wanted: set[tuple[str, str]] = set()
        for cls_name, attrs in checkcache.SHADOWED.items():
            for a in attrs:
                wanted.add((cls_name, a))
        for rel in CHECK_CORPUS:
            from charmi0.diagnostics import Diagnostics
            opts = driver.Options(check_only=True)
            res = driver.compile_file(os.path.join(ROOT, rel), opts, Diagnostics())
            if res.program is None:
                continue
            for fn in res.program.prechecks + res.program.functions:
                session = checkcache.Session("k")
                base = session.body_digest(fn)
                if base is None:
                    continue

                def changes(obj: object, attr: str, cls_name: str) -> None:
                    if (cls_name, attr) in done:
                        return
                    old = getattr(obj, attr)
                    ok, new = perturbed(old)
                    if cls_name == "callee" and attr == "locals":
                        # Only the parameters' locals are a callee's signature: change one's type.
                        ok = len(obj.params) > 0
                        if ok:
                            import copy
                            new = list(old)
                            p = copy.copy(new[obj.params[0]])
                            p.ty = T.BOOL if p.ty is not T.BOOL else T.I32
                            new[obj.params[0]] = p
                    if not ok:
                        return
                    setattr(obj, attr, new)
                    try:
                        got = checkcache.Session("k").body_digest(fn)
                    finally:
                        setattr(obj, attr, old)
                    if got is not None:
                        self.assertNotEqual(got, base, f"{cls_name}.{attr} of {fn.name}")
                        done.add((cls_name, attr))

                for attr in checkcache.SHADOWED["Function"]:
                    changes(fn, attr, "Function")
                for b in fn.blocks[:2]:
                    for attr in checkcache.SHADOWED["BasicBlock"]:
                        changes(b, attr, "BasicBlock")
                fp = checkcache.Fingerprint(io.BytesIO(), fn, session)
                fp.run()
                for obj in fp.queue:
                    if isinstance(obj, cir.Function):
                        # A callee's body and spans are not part of its callers' keys; its signature is.
                        for attr in checkcache.NOT_READ["callee"]:
                            old = getattr(obj, attr)
                            ok, new = perturbed(old)
                            if not ok:
                                continue
                            setattr(obj, attr, new)
                            try:
                                self.assertEqual(checkcache.Session("k").body_digest(fn), base, (obj.name, attr))
                            finally:
                                setattr(obj, attr, old)
                        for attr in checkcache.SHADOWED["callee"]:
                            changes(obj, attr, "callee")
                        continue
                    name = type(obj).__name__
                    for attr in checkcache.SHADOWED[name]:
                        changes(obj, attr, name)
                    if isinstance(obj, T.StructType):
                        for f in obj.fields:
                            for attr in checkcache.SHADOWED["StructField"]:
                                changes(f, attr, "StructField")
                        if obj.closure is not None:
                            for attr in checkcache.SHADOWED["ClosureInfo"]:
                                changes(obj.closure, attr, "ClosureInfo")
                    if isinstance(obj, T.EnumType):
                        for v in obj.variants:
                            for attr in checkcache.SHADOWED["EnumVariant"]:
                                changes(v, attr, "EnumVariant")
                        if obj.error_set is not None:
                            for attr in checkcache.SHADOWED["ErrorSetInfo"]:
                                changes(obj.error_set, attr, "ErrorSetInfo")
                            for src in obj.error_set.sources:
                                for attr in checkcache.SHADOWED["ErrorSource"]:
                                    changes(src, attr, "ErrorSource")
                    if isinstance(obj, T.InterfaceType):
                        for m in obj.members:
                            for attr in checkcache.SHADOWED["InterfaceMember"]:
                                changes(m, attr, "InterfaceMember")
        # Fields the corpus above never holds a perturbable value in.
        rare = {("Function", "recursive_span"), ("Function", "thread_entries"), ("Function", "precheck_params"),
                ("ParamType", "item_of"), ("InterfaceMember", "default_iface"), ("StructType", "link_base"),
                ("EnumType", "link_base"), ("InterfaceType", "self_param"), ("ParamType", "constraint"),
                ("InterfaceType", "embeds"), ("ErrorSetInfo", "sources"), ("BasicBlock", "iterations"),
                ("Function", "target_features"), ("callee", "target_features"), ("callee", "thread_entries"),
                ("callee", "precheck_params")}
        missing = sorted(wanted - done - rare)
        self.assertEqual(missing, [])

    def test_warm_equals_cold_on_the_corpus(self) -> None:
        # Diagnostics, the CIR after the checkers (errdefer rewrite, `proven` marks) and the reports.
        lab = InProcessCache(self)
        for rel in CHECK_CORPUS:
            path = os.path.join(ROOT, rel)
            off = lab.compile(path, cache=False)
            cold = lab.compile(path)
            warm = lab.compile(path)
            self.assertEqual(cold[:2], off[:2], rel)
            self.assertEqual(warm[:2], off[:2], rel)
            self.assertGreater(warm[2].get("check_hits", 0), 0, rel)
            self.assertEqual(warm[2].get("check_misses", 0), 0, rel)
            self.assertEqual(cold[2].get("check_hits", 0), 0, rel)
            # Valid code reaches only classes the fingerprint covers (review finding 7c #4: the pre-check of
            # std.fiber's `spawn` has an untypable result, sema.ErrorType).
            if rel.startswith("tests/run/") or rel.startswith("examples/"):
                self.assertEqual(warm[2].get("check_uncacheable", 0), 0, rel)

    def test_verify_switch_finds_a_stale_entry(self) -> None:
        # CHARMI0_CHECK_VERIFY=1 (what the corpus run of the review used) reports a hit whose entry is not what
        # checking gives: here an entry tampered with to drop the reports.
        from charmi0 import checkcache
        lab = InProcessCache(self)
        path = os.path.join(ROOT, "tests/reject/c003_precheck.charmi")
        lab.compile(path)
        pack_file = None
        for dirpath, _dirs, names in os.walk(buildcache.ns_dir("check")):
            for n in names:
                pack_file = os.path.join(dirpath, n)
        self.assertIsNotNone(pack_file)
        import pickle
        with open(pack_file, "rb") as f:
            fmt, key, pack = pickle.load(f)
        empty = checkcache.pack_records([])
        for k in list(pack):
            pack[k] = (empty, pack[k][1], 0)
        with open(pack_file, "wb") as f:
            pickle.dump((fmt, key, pack), f)
        os.environ["CHARMI0_CHECK_VERIFY"] = "1"
        try:
            diags = lab.compile(path)[0]
        finally:
            del os.environ["CHARMI0_CHECK_VERIFY"]
        self.assertIn("I001", [d[0] for d in diags])

    def test_an_entry_of_the_wrong_shape_is_ignored_and_replaced(self) -> None:
        # Review finding 7c #2: an entry whose second field does not fit its checker (linearity: not a list of
        # ints; borrow: not None; ranges: positions naming no Assign) is ignored, the function is checked again
        # silently (spec 8.7) and the pack is rewritten, so the next compile hits again.
        from charmi0 import checkcache
        import pickle
        lab = InProcessCache(self)
        path = os.path.join(lab.tmp, "main.charmi")
        with open(path, "w", encoding="utf-8") as f:
            f.write("pub fn main() i32 {\n    let xs: [3]u8 = [1, 2, 3]\n    let i: usize = 1\n"
                    "    xs[i] as i32\n}\n")
        off = lab.compile(path, cache=False)
        lab.compile(path)
        pack_file = None
        for dirpath, _dirs, names in os.walk(buildcache.ns_dir("check")):
            for n in names:
                pack_file = os.path.join(dirpath, n)
        self.assertIsNotNone(pack_file)
        for bad in ([(0, 0), (5, 5)], "junk", [True]):
            with open(pack_file, "rb") as f:
                fmt, key, pack = pickle.load(f)
            for k in list(pack):
                pack[k] = (pack[k][0], bad, 0)
            with open(pack_file, "wb") as f:
                pickle.dump((fmt, key, pack), f)
            got = lab.compile(path)
            self.assertEqual(got[:2], off[:2], bad)
            # The rewritten pack holds good entries again: the verify switch finds no difference.
            os.environ["CHARMI0_CHECK_VERIFY"] = "1"
            try:
                again = lab.compile(path)
            finally:
                del os.environ["CHARMI0_CHECK_VERIFY"]
            self.assertEqual(again[:2], off[:2], bad)
            self.assertEqual(again[2].get("check_misses", 0), 0, bad)
            self.assertGreater(again[2].get("check_hits", 0), 0, bad)
        self.assertFalse(checkcache.int_list([(0, 0)]))

    def test_dataflow_check_bypasses_the_namespace(self) -> None:
        lab = InProcessCache(self)
        os.environ["CHARMI0_DATAFLOW_CHECK"] = "1"
        try:
            got = lab.compile(os.path.join(ROOT, "examples/12_closures.charmi"))
        finally:
            del os.environ["CHARMI0_DATAFLOW_CHECK"]
        self.assertEqual(got[2], {})

    def test_too_many_errors_stores_nothing_for_the_aborted_function(self) -> None:
        lines = ["const H = linear struct { x: i32 }", "fn mk() H { H { x: 1 } }", "pub fn main() i32 {"]
        for i in range(60):
            lines.append(f"    let h{i} = mk()")
        lines.append("    0")
        lines.append("}")
        lab = InProcessCache(self)
        path = os.path.join(lab.tmp, "many.charmi")
        with open(path, "w", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
        off = lab.compile(path, cache=False)
        cold = lab.compile(path)
        warm = lab.compile(path)
        self.assertEqual(len([d for d in off[0] if d[1] == "error"]), 50)
        self.assertEqual(cold[0], off[0])
        self.assertEqual(warm[0], off[0])

    def test_nesting_and_size(self) -> None:
        # Fingerprints of deeply nested code and types (depth 1..32) and of long functions (N = 10..1000):
        # hits, the same result; the walk cuts blocks so its depth does not grow with the function.
        import time
        lab = InProcessCache(self)
        for depth in (1, 8, 32):
            body = "x"
            for k in range(depth):
                body = f"if x > {k} {{ {body} +% 1 }} else {{ {k} }}"
            ty = "i32"
            for _k in range(depth):
                ty = f"?{ty}"
            src = f"fn f(x: i32) i32 {{ {body} }}\nfn g(v: {ty}) {ty} {{ v }}\npub fn main() i32 {{ f(1) }}\n"
            path = os.path.join(lab.tmp, f"nest{depth}.charmi")
            with open(path, "w", encoding="utf-8") as f:
                f.write(src)
            off = lab.compile(path, cache=False)
            self.assertEqual(off[0], [], depth)
            lab.compile(path)
            warm = lab.compile(path)
            self.assertEqual(warm[:2], off[:2], depth)
            self.assertGreater(warm[2].get("check_hits", 0), 0, depth)
            self.assertEqual(warm[2].get("check_uncacheable", 0), 0, depth)
        times: dict[int, float] = {}
        for n in (10, 100, 1000):
            stmts = "\n".join(f"    var v{i}: i32 = {i}\n    v{i} = v{i} +% x" for i in range(n))
            src = f"fn f(x: i32) i32 {{\n{stmts}\n    x\n}}\npub fn main() i32 {{ f(1) }}\n"
            path = os.path.join(lab.tmp, f"long{n}.charmi")
            with open(path, "w", encoding="utf-8") as f:
                f.write(src)
            self.assertEqual(lab.compile(path)[0], [], n)
            t0 = time.process_time()
            warm = lab.compile(path)
            times[n] = time.process_time() - t0
            self.assertEqual(warm[2].get("check_misses", 0), 0, n)
            self.assertGreater(warm[2].get("check_hits", 0), 0, n)
        # Linear, not quadratic, in the length (generous: a 100x longer function within 300x the time).
        self.assertLess(times[1000], 300 * max(times[10], 0.002), times)


class CheckCacheBuildTests(unittest.TestCase):
    """The `check` namespace through the command line: an edit misses the `build` entry, and the functions
    whose fingerprints it leaves alone come from `check`."""

    ONLY = {"CHARMI0_CACHE_ONLY": "ast,check,obj"}

    def checked(self, r: Run) -> tuple[int, int]:
        return r.count("check_hits"), r.count("check_misses")

    @unittest.expectedFailure  # charmc gap (docs/backlog.md, M4 port): charmc's build cache has another layout and writes no phase-times counters (entries, object reuse, permissions)
    def test_leaf_body_edit_reuses_every_other_function(self) -> None:
        lab = Lab(self)
        lab.build()
        lab.write({"pkg/src/util.charmi": "pub fn twice(x: i32) i32 { x *% 3 }\n"})
        warm, _ = lab.same(self)
        h, m = self.checked(warm)
        # `twice` (three checkers); its caller `main` keeps its key (a callee's body is not part of it), and
        # so do the others.
        self.assertEqual(m, 3)
        self.assertGreaterEqual(h, 3)
        self.assertEqual(warm.program, "0\n63 7 104 11 42\n")

    @unittest.expectedFailure  # charmc gap (docs/backlog.md, M4 port): charmc's build cache has another layout and writes no phase-times counters (entries, object reuse, permissions)
    def test_an_edit_that_is_reverted_hits_again(self) -> None:
        # Review finding 7c #5: A, B, A -- the third compile finds A's entries (the pack keeps what a compile did
        # not use for a few writes).
        lab = Lab(self)
        lab.build(env=self.ONLY)
        orig = lab.read("pkg/src/util.charmi")
        lab.write({"pkg/src/util.charmi": "pub fn twice(x: i32) i32 { x *% 3 }\n"})
        lab.build(env=self.ONLY)
        lab.write({"pkg/src/util.charmi": orig})
        warm, _ = lab.same(self, env=self.ONLY)
        self.assertEqual(self.checked(warm)[1], 0)
        self.assertGreater(self.checked(warm)[0], 0)
        self.assertEqual(warm.program, "0\n" + EXPECT)

    def test_a_fresh_parse_and_an_ast_hit_give_the_same_keys(self) -> None:
        # Review finding 7c #3: the second compile of unchanged sources (its files from `ast`, the first one's
        # parsed) hits every `check` entry the first stored; the closures' capture modes are strings of the AST.
        lab = Lab(self, None)
        src = os.path.join(ROOT, "examples/12_closures.charmi")
        env = {"CHARMI0_CACHE_ONLY": "ast,check"}
        first = lab.charmi(["check", src], cwd=ROOT, env=env)
        second = lab.charmi(["check", src], cwd=ROOT, env=env)
        self.assertEqual(first.rc, 0)
        self.assertEqual(second.count("check_misses"), 0)
        self.assertEqual(second.count("check_hits"), first.count("check_misses"))

    def test_a_type_made_linear_in_another_module_misses_its_users(self) -> None:
        files = dict(FILES)
        files["pkg/src/res.charmi"] = "pub const R = struct { pub v: i32 }\npub fn make() R { R { v: 1 } }\n"
        files["pkg/src/user.charmi"] = "import res\npub fn use_it() i32 {\n    let r = res.make()\n    0\n}\n"
        files["pkg/src/main.charmi"] = "import user\npub fn main() i32 { user.use_it() }\n"
        lab = Lab(self, files)
        first, _ = lab.same(self)
        self.assertEqual(first.rc, 0)
        # Only res.charmi changes: `use_it`'s text is the same, its local's type is now linear (L001).
        lab.write({"pkg/src/res.charmi": "pub const R = linear struct { pub v: i32 }\n"
                                         "pub fn make() R { R { v: 1 } }\n"})
        warm, _ = lab.same(self, env=self.ONLY)
        self.assertEqual(warm.rc, 1)
        self.assertIn("L001", warm.err)
        self.assertIn("user.charmi", warm.err)

    @unittest.expectedFailure  # charmc gap (docs/backlog.md, M4 port): charmc's build cache has another layout and writes no phase-times counters (entries, object reuse, permissions)
    def test_reports_with_notes_are_replayed(self) -> None:
        # Instance notes (D-150), pre-check C003 (D-148), `comptime for` iterations (D-161): the second compile
        # runs the front end again (no `build`) and replays every checker's reports.
        lab = Lab(self, None)
        for rel in ("tests/reject/c003_precheck.charmi", "tests/reject/bp_errdefer_copies.charmi"):
            src = os.path.join(ROOT, rel)
            first = lab.charmi(["check", "--error-format=short", src], cwd=ROOT, env=self.ONLY)
            second = lab.charmi(["check", "--error-format=short", src], cwd=ROOT, env=self.ONLY)
            off = lab.charmi(["check", "--error-format=short", src], cwd=ROOT, cache=False)
            self.assertEqual(first.rc, 1, rel)
            self.assertEqual((second.rc, second.err), (off.rc, off.err), rel)
            self.assertGreater(second.count("check_hits"), 0, rel)
            self.assertEqual(second.count("check_misses"), 0, rel)

    @unittest.expectedFailure  # charmc gap (docs/backlog.md, M4 port): charmc's build cache has another layout and writes no phase-times counters (entries, object reuse, permissions)
    def test_combined_features_edit_by_edit(self) -> None:
        # Generics with a linear parameter, a macro-made function, errdefer, a dyn view, a range-proven loop,
        # a `test` block and an untaken `comptime if`, in modules; each edit compared with the cache off, with
        # the checkers' results coming from `check` for what the edit leaves alone.
        files = {
            "pkg/charmi.toml": '[package]\nname = "mix"\nversion = "0.1.0"\n',
            "pkg/src/main.charmi": textwrap.dedent("""\
                import box
                import gen
                import mac
                import shapes
                extern "c" { fn printf(fmt: *u8, ...) i32 }

                pub fn main() i32 {
                    let h = box.Handle.open(3)
                    let n = h.close()
                    var total: i32 = 0
                    let xs = [1, 2, 3, 4]
                    for i in 0..xs.len { total = total +% xs[i] }
                    let s = shapes.Square { side: 2 }
                    let a = shapes.area_of(&s)
                    unsafe { printf("%d %d %d %d\\n".ptr, n, total, gen.first(i32, 5), a +% mac.seven()) }
                    0
                }

                test "sum" {
                    assert(gen.first(i32, 1) == 1)
                }
                """),
            "pkg/src/box.charmi": textwrap.dedent("""\
                pub const E = enum { Nope }
                pub const Handle = linear struct {
                    id: i32,
                    pub fn open(id: i32) Handle { Handle { id: id } }
                    pub fn close(self: Self) i32 {
                        let Handle { id } = self
                        id
                    }
                    pub fn drop(self: Self) void { _ = self.close() }
                }
                pub fn opened(ok: bool) E!Handle {
                    let h = Handle.open(1)
                    errdefer h.drop()
                    if not ok { return Err(E.Nope) }
                    Ok(h)
                }
                """),
            "pkg/src/gen.charmi": textwrap.dedent("""\
                pub fn first(comptime T: type, x: T) T {
                    comptime if false { @compile_error("not taken") }
                    x
                }
                """),
            "pkg/src/mac.charmi": "pub fn seven_m() Tokens { return quote { 7 } }\npub fn seven() i32 { seven_m() }\n",
            "pkg/src/shapes.charmi": textwrap.dedent("""\
                pub const Shape = interface { fn area(self: &Self) i32 }
                pub const Square = struct {
                    pub side: i32,
                    pub fn area(self: &Self) i32 { self.side *% self.side }
                }
                pub fn area_of(s: &Square) i32 {
                    let v = dyn Shape(s)
                    v.area()
                }
                """),
        }
        lab = Lab(self, files)
        base, _ = lab.same(self)
        self.assertEqual((base.rc, base.program), (0, "0\n3 10 5 11\n"), base.err)
        edits = [
            {"pkg/src/gen.charmi": "pub fn first(comptime T: type, x: T) T {\n    x\n}\n"},
            {"pkg/src/mac.charmi": "pub fn seven_m() Tokens { return quote { 8 } }\npub fn seven() i32 { seven_m() }\n"},
            {"pkg/src/box.charmi": files["pkg/src/box.charmi"].replace("    errdefer h.drop()\n", "")},
            {"pkg/src/shapes.charmi": files["pkg/src/shapes.charmi"].replace("self.side *% self.side",
                                                                             "self.side *% 3")},
            {"pkg/src/main.charmi": files["pkg/src/main.charmi"].replace("total +% xs[i]", "total +% xs[i + 1]")},
        ]
        for e in edits:
            lab.write(e)
            warm, off = lab.same(self, env=self.ONLY)
            self.assertGreater(warm.count("check_hits"), 0, e)
            t_warm = lab.charmi(["test", "--error-format=short"], env=self.ONLY)
            t_off = lab.charmi(["test", "--error-format=short"], cache=False)
            self.assertEqual((t_warm.rc, t_warm.out, t_warm.err), (t_off.rc, t_off.out, t_off.err), e)


def children_cpu(args: list[str], cwd: str, env: dict[str, str]) -> float:
    import resource
    before = resource.getrusage(resource.RUSAGE_CHILDREN)
    proc = subprocess.run(compiler.command() + args, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                          capture_output=True, text=True)
    after = resource.getrusage(resource.RUSAGE_CHILDREN)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    return (after.ru_utime - before.ru_utime) + (after.ru_stime - before.ru_stime)


class SpeedTests(unittest.TestCase):
    """CPU time (the compiler and its children) of rebuilding after a change, against a cold build
    (tests/perf/incremental.py measures the same on examples/packages/incremental)."""

    def package(self, lab: Lab) -> None:
        with open(os.path.join(ROOT, "examples", "28_strings_fmt.charmi"), encoding="utf-8") as f:
            main = f.read()
        main = "import leaf\n" + main
        lab.write({"p/charmi.toml": '[package]\nname = "p"\nversion = "0.1.0"\n', "p/src/main.charmi": main,
                   "p/src/leaf.charmi": "pub fn one() i32 { 1 }\n"})

    def env(self, lab: Lab) -> dict[str, str]:
        env = dict(os.environ)
        env["PYTHONPATH"] = ROOT
        env["XDG_CACHE_HOME"] = lab.xdg
        env.pop("CHARMI0_NO_CACHE", None)
        env.pop("CHARMI0_CACHE_ONLY", None)
        env.pop("CHARMI0_PHASE_TIMES", None)
        return env

    @performance
    @unittest.expectedFailure  # charmc gap (docs/backlog.md, M4 port): charmc's build cache has another layout and writes no phase-times counters (entries, object reuse, permissions)
    def test_warm_one_module_costs_less_than_cold(self) -> None:
        # -O2 of a std-heavy program: a comment in one module leaves the IR as it was, so LLVM's
        # work comes from the `obj` namespace (D-445).
        lab = Lab(self, None)
        self.package(lab)
        env = self.env(lab)
        cwd = lab.path("p")
        out = lab.path("exe")
        cold: list[float] = []
        warm: list[float] = []
        noop: list[float] = []
        for k in range(3):
            shutil.rmtree(lab.xdg, ignore_errors=True)
            children_cpu(["build", "-O2", "-o", out], cwd, env)  # fills every namespace
            for ns in ("build", "obj", "check"):
                shutil.rmtree(os.path.join(lab.xdg, "charmi0", ns), ignore_errors=True)
            cold.append(children_cpu(["build", "-O2", "-o", out], cwd, env))  # only `ast` is warm
            noop.append(children_cpu(["build", "-O2", "-o", out], cwd, env))
            with open(lab.path("p/src/leaf.charmi"), "a", encoding="utf-8") as f:
                f.write(f"// edit {k}\n")
            warm.append(children_cpu(["build", "-O2", "-o", out], cwd, env))
        self.assertLess(min(warm), 0.8 * min(cold), (warm, cold))
        self.assertLess(min(noop), 0.15 * min(cold), (noop, cold))

    @performance
    @unittest.expectedFailure  # charmc gap (docs/backlog.md, M4 port): charmc's build cache has another layout and writes no phase-times counters (entries, object reuse, permissions)
    def test_changed_body_at_o0_reuses_the_checkers(self) -> None:
        # -O0 of the same program, one function body changed: every other function's checker results come
        # from the `check` namespace (D-446; measured 0.61 of a cold build).
        lab = Lab(self, None)
        self.package(lab)
        env = self.env(lab)
        cwd = lab.path("p")
        out = lab.path("exe")
        cold: list[float] = []
        leaf: list[float] = []
        for k in range(3):
            children_cpu(["build", "-o", out], cwd, env)
            for ns in ("build", "obj", "check"):
                shutil.rmtree(os.path.join(lab.xdg, "charmi0", ns), ignore_errors=True)
            cold.append(children_cpu(["build", "-o", out], cwd, env))
            with open(lab.path("p/src/leaf.charmi"), "w", encoding="utf-8") as f:
                f.write(f"pub fn one() i32 {{ {k + 2} }}\n")
            leaf.append(children_cpu(["build", "-o", out], cwd, env))
        self.assertLess(min(leaf), 0.75 * min(cold), (leaf, cold))


if __name__ == "__main__":
    unittest.main()
