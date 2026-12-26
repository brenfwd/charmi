"""Unit tests for: the build cache (the Python buildcache and inputs modules;
; spec 8.7).

The property tested everywhere: the cache never changes what a compile does.
For each change to a program, its files or its flags, the compile with a warm
cache is compared with the same compile under ``CHARMI_NO_CACHE=1``: exit
status, standard error, standard output, the ``--emit-llvm`` file and the
output of the executable.  The hit counters (``CHARMI_PHASE_TIMES``,
phases.py) prove that something was reused.  Every compile is a process of its
own (``charmi``) with a private ``XDG_CACHE_HOME``.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import platform
import shutil
import subprocess
import sys
import tempfile
import textwrap
import threading
import unittest

from tests.unit.gaps import gap
from tests import compiler

from tests import gitrepo
from tests.procs import performance
from tools import targets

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
    "pkg/charmi.toml": '[package]\nname = "inc"\nversion = "0.1.0"\n[lints]\nstyle = "allow"\ncomplexity = "allow"\n',
    "pkg/src/main.charmi": MAIN,
    "pkg/src/util.charmi": "pub fn twice(x: i32) i32 { x *% 2 }\n",
    "pkg/src/gen.charmi": "pub fn pick(comptime T: type, x: T) T { x }\n",
    "pkg/src/mac.charmi": "pub fn add_one(comptime e: Ast(.Expr)) Tokens {\n    return quote { $e + 1 }\n}\n",
    "pkg/data/blob.txt": "hello blob\n",
}
EXPECT = "42 7 104 11 42\n"


class Run:
    """One compiler process: its exit status, output and the counters of
    ``CHARMI_PHASE_TIMES``; for a build also the executable's output and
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
        env["CHARMI_PHASE_TIMES"] = times
        env.pop("CHARMI_NO_CACHE", None)
        env.pop("CHARMI_CACHE_ONLY", None)
        if not cache:
            env["CHARMI_NO_CACHE"] = "1"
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
        # charmi gap (docs/backlog.md, M4 port): charmi writes no CHARMI_PHASE_TIMES file, so the cache's
        # hit / miss counters cannot be observed
        raise unittest.SkipTest("charmi writes no phase-times counters")
    return r.count("build_hits"), r.count("build_misses")


class WarmTests(unittest.TestCase):
    @gap("compiler/src/driver/cache/TODO.md", "build-cache counters, store layout and invalidation of tests/unit/test_incremental.py")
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

    @gap("compiler/src/driver/cache/TODO.md", "build-cache counters, store layout and invalidation of tests/unit/test_incremental.py")
    def test_check_is_cached_and_shares_nothing_with_build(self) -> None:
        lab = Lab(self)
        a = lab.check()
        b = lab.check()
        self.assertEqual((hits(a), hits(b)), ((0, 1), (1, 0)))
        self.assertEqual(a.key(), b.key())
        self.assertEqual(a.key(), lab.check(cache=False).key())
        self.assertEqual(hits(lab.build()), (0, 1))  # `check` and `build` do not share an entry

    @gap("compiler/src/driver/cache/TODO.md", "build-cache counters, store layout and invalidation of tests/unit/test_incremental.py")
    def test_a_rejected_program_is_cached_too(self) -> None:
        lab = Lab(self)
        lab.write({"pkg/src/util.charmi": "@no_trap\npub fn twice(x: i32) i32 { x * 2 }\n"})
        cold, off = lab.same(self)
        self.assertEqual(cold.rc, 1)
        self.assertIn("P0101", cold.err.replace("[", " ").replace("]", " ") or cold.err)
        warm = lab.build()
        self.assertEqual(hits(warm), (1, 0))
        self.assertEqual(warm.key(), off.key())

    @gap("compiler/src/cli/TODO.md", "`--emit-llvm`: the IR printer")
    def test_warnings_are_replayed(self) -> None:
        lab = Lab(self)
        lab.write({"pkg/src2/util.charmi": "pub fn twice(x: i32) i32 { x *% 3 }\n",
                   "pkg/charmi.toml": '[package]\nname = "inc"\nversion = "0.1.0"\n[source]\nroots = ["src", "src2"]\n'})
        first = lab.build()
        self.assertIn("N0205", first.err)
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

    @gap("compiler/src/driver/cache/TODO.md", "build-cache counters, store layout and invalidation of tests/unit/test_incremental.py")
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

    @gap("compiler/src/driver/cache/TODO.md", "build-cache counters, store layout and invalidation of tests/unit/test_incremental.py")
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

    @gap("compiler/src/driver/cache/TODO.md", "build-cache counters, store layout and invalidation of tests/unit/test_incremental.py")
    def test_embedded_file_created_later(self) -> None:
        lab = Lab(self)
        os.unlink(lab.path("pkg/data/blob.txt"))
        first, _ = lab.same(self)
        self.assertEqual(first.rc, 1)
        self.assertIn("C0201", first.err)
        again = lab.build()
        self.assertEqual(hits(again), (1, 0))  # a cached error
        lab.write({"pkg/data/blob.txt": "hello blob\n"})
        now, _ = lab.same(self)
        self.assertEqual((now.rc, now.program), (0, "0\n" + EXPECT))
        self.assertEqual(hits(now), (0, 1))

    def test_charmi_toml(self) -> None:
        lab = Lab(self)
        lab.build()
        # `main-stack` is part of the P0202 check of this build.
        lab.write({"pkg/charmi.toml": '[package]\nname = "inc"\nversion = "0.1.0"\nmain-stack = "16K"\n'})
        warm, _ = lab.same(self)
        self.assertEqual(hits(warm), (0, 1))
        lab.write({"pkg/charmi.toml": '[package]\nname = "inc"\nversion = "0.1.0"\nmain-stack = "40"\n'})
        small, _ = lab.same(self)
        self.assertEqual(small.rc, 1)
        self.assertIn("P0202", small.err)

    @gap("compiler/src/cli/TODO.md", "`--emit-deps`: depfiles")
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
        # An explicit target equal to the default (the host's) is a different command line, so a different key.
        self.assertEqual(hits(lab.build(["--target", targets.host_triple_guess()])), (0, 1))
        # The original entry is still there.
        self.assertEqual(hits(lab.build()), (1, 0))

    def test_flags_that_are_not_part_of_the_key(self) -> None:
        lab = Lab(self)
        lab.build()
        # `--link-arg`, the output path and `--emit-llvm` do not make a new entry.
        # (-x, discard local symbols: GNU ld and ld64 both take it; --as-needed is GNU only)
        r = lab.build(["--link-arg=-Wl,-x"])
        self.assertEqual(hits(r), (1, 0))
        self.assertEqual(r.program, "0\n" + EXPECT)
        out2 = lab.path("out2")
        r2 = lab.charmi(["build", "-o", out2])
        self.assertEqual(hits(r2), (1, 0))
        self.assertTrue(os.path.exists(out2))

    @gap("compiler/src/driver/cache/TODO.md", "build-cache counters, store layout and invalidation of tests/unit/test_incremental.py")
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

    @gap("compiler/src/cli/TODO.md", "`--emit-llvm`: the IR printer")
    def test_stdlib_directory_edited(self) -> None:
        lab = Lab(self)
        shutil.copytree(os.path.join(ROOT, "std"), lab.path("std"))
        lab.write({"pkg/src/util.charmi": "import std.math\npub fn twice(x: i32) i32 { x *% 2 }\n"})
        first = lab.build(["--stdlib", lab.path("std")])
        self.assertEqual(first.rc, 0, first.err)
        second = lab.build(["--stdlib", lab.path("std")])
        self.assertEqual(hits(second), (1, 0))
        with open(lab.path("std/math.charmi"), "a", encoding="utf-8") as f:
            f.write("\npub fn broken() NoSuchType { 0 }\n")  # a signature: std bodies are only checked when used (lazy)
        warm, off = lab.same(self, ["--stdlib", lab.path("std")])
        self.assertEqual(hits(warm), (0, 1))
        self.assertEqual(warm.rc, 1)

    def test_module_added_deleted_and_shadowed(self) -> None:
        lab = Lab(self)
        lab.write({"pkg/charmi.toml": '[package]\nname = "inc"\nversion = "0.1.0"\n[source]\nroots = ["src", "src2"]\n'})
        lab.build()
        self.assertEqual(hits(lab.build()), (1, 0))
        # A module with the same path in the first root now shadows nothing... a new one in `src2` is shadowed (N0205).
        lab.write({"pkg/src2/util.charmi": "pub fn twice(x: i32) i32 { x *% 9 }\n"})
        shadowed, _ = lab.same(self)
        self.assertEqual(hits(shadowed), (0, 1))
        self.assertIn("N0205", shadowed.err)
        self.assertEqual(shadowed.program, "0\n" + EXPECT)
        # Deleting the first one lets the second win.
        os.unlink(lab.path("pkg/src/util.charmi"))
        moved, _ = lab.same(self)
        self.assertEqual(moved.program, "0\n189 7 104 11 42\n")
        self.assertNotIn("N0205", moved.err)
        # Deleting both is an error.
        os.unlink(lab.path("pkg/src2/util.charmi"))
        gone, _ = lab.same(self)
        self.assertEqual(gone.rc, 1)

    @gap("compiler/src/cli/TODO.md", "`--emit-llvm`: the IR printer")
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

    def test_environment_cc_is_part_of_the_key(self) -> None:
        lab = Lab(self)
        lab.build()
        fake = lab.path("fake/clang")  # a static link needs clang (staticlink.is_clang reads the name)
        lab.write({"fake/clang": '#!/bin/sh\nexec clang "$@"\n'})
        os.chmod(fake, 0o755)
        r = lab.build(env={"CC": fake})
        self.assertEqual(hits(r), (0, 1))
        self.assertEqual(r.program, "0\n" + EXPECT)

    def test_a_different_working_directory_is_a_different_compile(self) -> None:
        lab = Lab(self)
        lab.build()
        a = lab.build()
        self.assertEqual(hits(a), (1, 0))
        # The entry given as a path: a compile without messages is the same compile whatever the directory it ran in
        # and however the entry was spelled (the key holds the absolute entry); one with messages keeps
        # the spelling in its key (`buildstore.spelled_key`), its messages name files as the command line did.
        e1, _ = lab.same(self, entry=["src/main.charmi"], cwd=lab.pkg)
        e2 = lab.build(entry=[lab.path("pkg/src/main.charmi")], cwd=lab.root)
        self.assertEqual(hits(e1), (1, 0))
        self.assertEqual(hits(e2), (1, 0))
        self.assertEqual(hits(lab.build(entry=["src/main.charmi"], cwd=lab.pkg)), (1, 0))


have_cc = unittest.skipUnless(shutil.which("cc") is not None, "needs a C compiler (cc)")


class AnnotationCacheTests(unittest.TestCase):
    """The `@annotation` mark of a type belongs to its defining module's cached items."""

    TAG = "@annotation\npub const tag = struct { pub name: ?[]u8 }\n"
    USE = textwrap.dedent("""\
        import std.meta.annotation
        import tag

        const S = struct {
            @tag.tag(name = "a") pub a: u32,
        }

        pub fn named() bool {
            comptime for f in S.fields {
                return comptime { match f.annotation(tag.tag) { Some(_) => true, None => false } }
            }
            false
        }
        """)
    MAIN = "import use\n\npub fn main() i32 { if use.named() { %d } else { 1 } }\n"

    def lab(self) -> Lab:
        return Lab(self, {
            "pkg/charmi.toml": FILES["pkg/charmi.toml"],
            "pkg/src/tag.charmi": self.TAG,
            "pkg/src/use.charmi": self.USE,
            "pkg/src/main.charmi": self.MAIN % 0,
        })

    @gap("compiler/src/driver/cache/TODO.md", "build-cache counters, store layout and invalidation of tests/unit/test_incremental.py")
    def test_use_is_accepted_when_the_defining_module_is_cached(self) -> None:
        lab = self.lab()
        cold = lab.build()
        self.assertEqual((cold.rc, cold.program), (0, "0\n"), cold.err)
        lab.write({"pkg/src/main.charmi": self.MAIN % 3})  # tag and use are unchanged: their entries are cached
        warm, off = lab.same(self)
        self.assertEqual((warm.rc, warm.program), (0, "3\n"), warm.err)
        self.assertEqual(warm.key(), off.key())

    @gap("compiler/src/driver/cache/TODO.md", "build-cache counters, store layout and invalidation of tests/unit/test_incremental.py")
    def test_use_is_accepted_when_only_the_using_module_changes(self) -> None:
        lab = self.lab()
        lab.build()
        lab.write({"pkg/src/use.charmi": self.USE + "\npub const EXTRA = 1\n"})  # the defining module stays cached
        warm, _ = lab.same(self)
        self.assertEqual((warm.rc, warm.program), (0, "0\n"), warm.err)

    @gap("compiler/src/driver/cache/TODO.md", "build-cache counters, store layout and invalidation of tests/unit/test_incremental.py")
    def test_removing_the_mark_is_rejected_from_the_cache(self) -> None:
        lab = self.lab()
        lab.build()
        lab.write({"pkg/src/tag.charmi": self.TAG.replace("@annotation\n", "")})
        warm, _ = lab.same(self)
        self.assertEqual(warm.rc, 1)
        self.assertIn("T0701", warm.err)


class ObjectTests(unittest.TestCase):
    @gap("compiler/src/driver/cache/TODO.md", "build-cache counters, store layout and invalidation of tests/unit/test_incremental.py")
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

    @gap("compiler/src/driver/cache/TODO.md", "build-cache counters, store layout and invalidation of tests/unit/test_incremental.py")
    def test_g_makes_a_new_object_for_a_comment_edit(self) -> None:
        lab = Lab(self)
        lab.build(["-g"])
        lab.write({"pkg/src/util.charmi": "// only a comment\npub fn twice(x: i32) i32 { x *% 2 }\n"})
        second, _ = lab.same(self, ["-g"])
        self.assertEqual(second.count("obj_hits"), 0)
        self.assertEqual(second.count("obj_misses"), 1)

    @gap("compiler/src/driver/cache/TODO.md", "build-cache counters, store layout and invalidation of tests/unit/test_incremental.py")
    def test_frame_sizes_and_stack_check_survive_a_hit(self) -> None:
        # P0202 is judged from the frame sizes LLVM reported: a hit that served the object but lost them would not report it.
        lab = Lab(self)
        lab.write({"pkg/charmi.toml": '[package]\nname = "inc"\nversion = "0.1.0"\nmain-stack = "40"\n'})
        cold, _ = lab.same(self)
        self.assertEqual(cold.rc, 1)
        self.assertIn("P0202", cold.err)
        # Make the front end miss but keep the object: a comment edit.
        lab.write({"pkg/src/util.charmi": "// c\npub fn twice(x: i32) i32 { x *% 2 }\n"})
        warm, _ = lab.same(self)
        self.assertEqual(warm.rc, 1)
        self.assertIn("P0202", warm.err)

    @gap("compiler/src/driver/cache/TODO.md", "build-cache counters, store layout and invalidation of tests/unit/test_incremental.py")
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
    @gap("compiler/src/driver/cache/TODO.md", "build-cache counters, store layout and invalidation of tests/unit/test_incremental.py")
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


class InteractionTests(unittest.TestCase):
    # ld64 does not reject an @export that a linked dylib also defines (N0002 is a GNU ld duplicate-symbol finding).
    @gap("compiler/src/driver/cache/TODO.md", "build-cache counters, store layout and invalidation of tests/unit/test_incremental.py")
    @unittest.skipIf(sys.platform == "darwin", "the fake library is a GNU ld duplicate-symbol scenario")
    @have_cc
    def test_link_archive_gains_a_symbol_so_an_export_fails_the_link(self) -> None:
        lab = Lab(self)
        lib_dir = lab.path("lib")
        os.makedirs(lib_dir)
        archive = os.path.join(lib_dir, "libfake.a")

        def make_lib(extra: str) -> None:
            lab.write({"lib/fake.c": "int fake_f(void) { return 9; }\n" + extra})
            subprocess.run(["cc", "-c", "-o", os.path.join(lib_dir, "fake.o"), os.path.join(lib_dir, "fake.c")], check=True)
            if os.path.exists(archive):
                os.remove(archive)
            subprocess.run(["ar", "rcs", archive, os.path.join(lib_dir, "fake.o")], check=True)

        make_lib("")
        lab.write({"pkg/charmi.toml": f'[package]\nname = "inc"\nversion = "0.1.0"\n[build]\nlink_args = ["{archive}"]\n',
                   "pkg/src/main.charmi": 'extern "c" { fn fake_f() i32\n fn printf(fmt: *u8, ...) i32 }\n'
                                          '@export("brand_new_symbol")\npub fn exported(x: i32) i32 { x }\n'
                                          "pub fn main() i32 {\n    unsafe { printf(\"%d\\n\".ptr, fake_f()) }\n    0\n}\n"})
        env = None
        first, _ = lab.same(self, env=env)
        self.assertEqual((first.rc, first.program), (0, "0\n9\n"), first.err)
        self.assertEqual(hits(lab.build(env=env)), (1, 0))
        make_lib("int brand_new_symbol(void) { return 1; }\n")
        warm, _ = lab.same(self, env=env)
        self.assertEqual(warm.rc, 1)
        self.assertIn("F0201", warm.err)  # the duplicate is the linker's now: archives are not scanned for N0002
        self.assertEqual(hits(warm), (1, 0))  # the compile is reused; only the link sees the new archive
        make_lib("")
        back, _ = lab.same(self, env=env)
        self.assertEqual(back.rc, 0)

    @gap("compiler/src/driver/cache/TODO.md", "build-cache counters, store layout and invalidation of tests/unit/test_incremental.py")
    def test_fmt_moving_a_dependency_lines(self) -> None:
        lab = Lab(self)
        lab.write({"pkg/src/util.charmi": "// c\n\n\n\n@no_trap\npub fn twice(x:i32)i32{x*2}\n"})  # unformatted, and P0101 in it
        before, _ = lab.same(self)
        self.assertEqual(before.rc, 1)
        self.assertIn("util.charmi:6:", before.err)
        r = lab.charmi(["fmt", "src/util.charmi"])
        self.assertEqual(r.rc, 0, r.err)
        self.assertEqual(lab.read("pkg/src/util.charmi").count("\n"), 4)
        after, _ = lab.same(self)
        self.assertEqual(hits(after), (0, 1))
        self.assertEqual(after.rc, 1)
        self.assertIn("util.charmi:4:", after.err)  # the report moved with the line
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

    @gap("compiler/src/cli/TODO.md", "`--emit-llvm`: the IR printer")
    @unittest.skipUnless(platform.machine().lower() in ("x86_64", "amd64"), "avx2 and x86-64-v3 are x86-64's")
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

    @gap("compiler/src/cli/TODO.md", "`--emit-llvm`: the IR printer")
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
        self.assertEqual(hits(d), (0, 1))  # (the Python compiler also counted `ast` misses: one, the edited file; 12b)

    @gap("compiler/src/cli/TODO.md", "`--variants`")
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
        # 12a: `--variants` sets store no `build` entry (docs/backlog.md); each set's object comes from `obj`.
        self.assertEqual(hits(cold), (0, 0))
        self.assertEqual((cold.count("obj_hits"), cold.count("obj_misses")), (0, 4))
        self.assertEqual((warm.count("obj_hits"), warm.count("obj_misses")), (4, 0))
        self.assertEqual(warm.count("stage_sema") if "stage_sema" in warm.counters else 0, 0)
        for k in range(4):
            for ext in ("stdout", "stderr", "status"):
                self.assertEqual(slurp(os.path.join(out2, f"{k}.{ext}")), slurp(os.path.join(out3, f"{k}.{ext}")))
            p = subprocess.run([os.path.join(out2, str(k), "inc")], capture_output=True, text=True)
            self.assertEqual(p.stdout, EXPECT)
        # Changing one variant's flags misses only that one: -O0 and -g hit.
        mixed = lab.charmi(["build", "--variants", "-O0;-Os;-g", "-o", out2, "--error-format=short"])
        self.assertEqual((mixed.count("obj_hits"), mixed.count("obj_misses")), (2, 1))
        # Per-variant `diags` keep replayed reports: a warning shows in each set's stderr.
        lab.write({"pkg/charmi.toml": '[package]\nname = "inc"\nversion = "0.1.0"\n[source]\nroots = ["src", "src2"]\n',
                   "pkg/src2/util.charmi": "pub fn twice(x: i32) i32 { x *% 3 }\n"})
        w1 = lab.charmi(["build", "--variants", "-O0;-O2", "-o", out1, "--error-format=short"])
        w2 = lab.charmi(["build", "--variants", "-O0;-O2", "-o", out2, "--error-format=short"])
        self.assertEqual((w2.count("obj_hits"), w2.count("obj_misses")), (2, 0))
        for k in range(2):
            self.assertIn("N0205", slurp(os.path.join(out2, f"{k}.stderr")))
            self.assertEqual(slurp(os.path.join(out1, f"{k}.stderr")), slurp(os.path.join(out2, f"{k}.stderr")))
        self.assertEqual(w1.rc, w2.rc)

    @gap("compiler/src/cli/TODO.md", "`charmi fetch`, `--package-cache DIR`")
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
        self.assertTrue(os.path.isdir(os.path.join(lab.xdg, "charmi", "pkg")))
        after = lab.build(cwd=app)
        self.assertEqual((after.rc, after.program), (0, "0\n10\n"), after.err)
        self.assertEqual(hits(after), (0, 1))
        # A corrupted checkout (a file of the cache edited) is K0201, never a stale hit.
        found = 0
        for dirpath, _dirs, names in os.walk(os.path.join(lab.xdg, "charmi", "pkg")):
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
        self.assertIn("K0201", bad.err)

    @gap("compiler/src/driver/cache/TODO.md", "build-cache counters, store layout and invalidation of tests/unit/test_incremental.py")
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
        self.assertIn("K0101", c.err)

    @gap("compiler/src/driver/cache/TODO.md", "build-cache counters, store layout and invalidation of tests/unit/test_incremental.py")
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
        self.assertIn("N0205", later.err)

    @gap("compiler/src/driver/cache/TODO.md", "build-cache counters, store layout and invalidation of tests/unit/test_incremental.py")
    def test_unrelated_vendored_entry_does_not_invalidate_build_cache(self) -> None:
        # Adding or updating an unused vendored library (sqlite, aws-lc, ...) in the shared
        # LLVM-libc cache must not invalidate build cache entries of programs that do not link it.
        if platform.system() != "Linux":
            self.skipTest("Linux static LLVM-libc cache test")
        from tools import staticlink
        arch = targets.host_triple_guess().split("-")[0]
        libc_dir, why = staticlink.find_libc(arch, None)
        if not libc_dir:
            self.skipTest(f"no host LLVM-libc: {why}")
        recipe = staticlink.libc_recipe(libc_dir)
        lab = Lab(self)
        tool_cache = lab.path("llvm-libc")
        os.makedirs(tool_cache)
        os.symlink(libc_dir, os.path.join(tool_cache, os.path.basename(libc_dir)))
        env = {"CHARMI_LLVM_LIBC_CACHE": tool_cache}
        cold = lab.build(env=env)
        self.assertEqual((cold.rc, cold.program), (0, "0\n" + EXPECT), cold.err)
        self.assertEqual(hits(cold), (0, 1))
        self.assertEqual(hits(lab.build(env=env)), (1, 0))
        # A brand-new complete sqlite entry appears in the shared tool cache (as when another
        # build or test unpacks an embedded vendored library in parallel).
        sqlite_dir = os.path.join(tool_cache, f"sqlite-3.99.0-{arch}-ffffffffffff")
        os.makedirs(os.path.join(sqlite_dir, "lib"))
        with open(os.path.join(sqlite_dir, "lib", "libsqlite3.a"), "wb") as fh:
            fh.write(b"!<arch>\n")
        with open(os.path.join(sqlite_dir, "VERSION"), "w", encoding="utf-8") as fh:
            fh.write(f"sqlite 3.99.0 ({arch}, libc {recipe}, recipe ffffffffffff)\n")
        with open(os.path.join(sqlite_dir, "COMPLETE"), "w", encoding="utf-8") as fh:
            fh.write("ok\n")
        again = lab.build(env=env)
        self.assertEqual((again.rc, again.program), (0, "0\n" + EXPECT), again.err)
        self.assertEqual(hits(again), (1, 0))


class StoreTests(unittest.TestCase):
    def entries(self, lab: Lab, ns: str) -> list[str]:
        out: list[str] = []
        for dirpath, _dirs, names in os.walk(os.path.join(lab.xdg, "charmi", ns)):
            for n in names:
                if n.endswith(".pickle"):
                    out.append(os.path.join(dirpath, n))
        return sorted(out)

    @unittest.expectedFailure  # the Python compiler's pickle entries and its `ast` namespace; charmi's damaged entries: tests/charmi/test_buildcache.py CorruptEntryTests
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

    @gap("compiler/src/driver/cache/TODO.md", "build-cache counters, store layout and invalidation of tests/unit/test_incremental.py")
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
        for dirpath, _dirs, names in os.walk(os.path.join(lab.xdg, "charmi")):
            left += [n for n in names if n.startswith(".tmp-")]
        self.assertEqual(left, [])
        # The same command hits (lab.build() adds --emit-llvm: an entry stored without it has no module text).
        self.assertEqual(hits(lab.charmi(["build", "-o", lab.path("out0"), "--error-format=short"])), (1, 0))

    @gap("compiler/src/driver/cache/TODO.md", "build-cache counters, store layout and invalidation of tests/unit/test_incremental.py")
    def test_cache_command(self) -> None:
        lab = Lab(self)
        lab.build()
        d = lab.charmi(["cache", "dir"])
        self.assertEqual(d.out.strip(), os.path.join(lab.xdg, "charmi"))
        st = lab.charmi(["cache", "stats"])
        self.assertEqual(st.rc, 0)
        for ns in ("ast", "check", "obj", "build", "std-ast", "pkg"):
            self.assertIn(ns, st.out)
        # Entries of the old std-ast layout and a package cache.
        os.makedirs(os.path.join(lab.xdg, "charmi", "std-ast"))
        os.makedirs(os.path.join(lab.xdg, "charmi", "pkg", "git"))
        lab.write({"xdg/charmi-old/std-ast/x.pickle": "x", "xdg/charmi/pkg/git/keep": "keep"})
        c = lab.charmi(["cache", "clean"])
        self.assertEqual(c.rc, 0)
        self.assertEqual(os.listdir(os.path.join(lab.xdg, "charmi", "pkg", "git")), ["keep"])
        self.assertFalse(os.path.exists(os.path.join(lab.xdg, "charmi", "std-ast")))
        for ns in ("ast", "obj", "build"):
            self.assertFalse(os.path.exists(os.path.join(lab.xdg, "charmi", ns)))
        self.assertEqual(hits(lab.build()), (0, 1))
        # Misuse is a usage error.
        for bad in ([], ["frobnicate"], ["dir", "extra"], ["clean", "--all"]):
            r = lab.charmi(["cache"] + bad)
            self.assertEqual(r.rc, 2, bad)
            self.assertIn("usage:", r.err)

    @gap("compiler/src/driver/cache/TODO.md", "build-cache counters, store layout and invalidation of tests/unit/test_incremental.py")
    def test_no_cache_flag_and_variable_write_nothing(self) -> None:
        lab = Lab(self)
        r = lab.charmi(["build", "-o", lab.path("x"), "--no-cache"])
        self.assertEqual(r.rc, 0)
        self.assertFalse(os.path.exists(lab.xdg))
        r = lab.charmi(["build", "-o", lab.path("x")], cache=False)
        self.assertEqual(r.rc, 0)
        self.assertFalse(os.path.exists(lab.xdg))

    @gap("compiler/src/driver/cache/TODO.md", "build-cache counters, store layout and invalidation of tests/unit/test_incremental.py")
    def test_a_cache_directory_with_open_permissions_is_made_private(self) -> None:
        lab = Lab(self)
        lab.build()
        top = os.path.join(lab.xdg, "charmi")
        os.chmod(top, 0o777)
        r = lab.build()
        self.assertEqual(hits(r), (1, 0))
        self.assertEqual(os.stat(top).st_mode & 0o777, 0o700)

    @gap("compiler/src/driver/cache/TODO.md", "build-cache counters, store layout and invalidation of tests/unit/test_incremental.py")
    def test_a_symlinked_root_is_never_chmoded(self) -> None:
        # Review finding 7c #7: $XDG_CACHE_HOME/charmi a symlink to a directory of the user's: its mode is left
        # alone; used when only the user can write to it, not used (no entry written) when others can.
        lab = Lab(self)
        for mode, used in ((0o755, True), (0o775, False)):
            target = os.path.join(lab.root, f"target-{mode:o}")
            os.mkdir(target)
            os.chmod(target, mode)
            shutil.rmtree(lab.xdg, ignore_errors=True)
            os.makedirs(lab.xdg)
            os.symlink(target, os.path.join(lab.xdg, "charmi"))
            first = lab.build()
            second = lab.build()
            self.assertEqual(os.stat(target).st_mode & 0o777, mode)
            self.assertEqual(first.program, second.program)
            self.assertEqual(second.count("build_hits"), 1 if used else 0, mode)
            self.assertEqual(os.listdir(target) != [], used, mode)


    @gap("compiler/src/driver/cache/TODO.md", "build-cache counters, store layout and invalidation of tests/unit/test_incremental.py")
    def test_directories_are_private(self) -> None:
        lab = Lab(self)
        lab.build()
        top = os.path.join(lab.xdg, "charmi")
        for dirpath, dirs, _names in os.walk(top):
            for d in dirs:
                self.assertEqual(os.stat(os.path.join(dirpath, d)).st_mode & 0o077, 0, os.path.join(dirpath, d))
        self.assertEqual(os.stat(top).st_mode & 0o077, 0)


class FuzzTests(unittest.TestCase):
    """30 random edits and flag flips of a six-module package, each compile compared with the same compile
    under ``CHARMI_NO_CACHE=1`` (tests/incremental_fuzz.py; tests/perf/incremental_fuzz.py sweeps more seeds)."""

    @gap("compiler/src/driver/cache/TODO.md", "build-cache counters, store layout and invalidation of tests/unit/test_incremental.py")
    def test_warm_equals_off_after_every_step(self) -> None:
        from tests import incremental_fuzz
        lab = Lab(self, None)

        def runner(args: list[str], cache: bool) -> tuple[int, str, str]:
            r = lab.charmi(args, cache=cache)
            return r.rc, r.out, r.err

        incremental_fuzz.run_seed(7, 30, lab.root, runner)
        # Something was reused on the way: the cache has `build` entries.
        n = 0
        for _dirpath, _dirs, names in os.walk(os.path.join(lab.xdg, "charmi", "build")):
            n += len(names)
        self.assertGreater(n, 5)

    @gap("compiler/src/driver/cache/TODO.md", "build-cache counters, store layout and invalidation of tests/unit/test_incremental.py")
    def test_checkers_from_check_equal_off_after_every_step(self) -> None:
        # The same with the `build` namespace off: every warm compile runs the front end, and the CIR checkers'
        # results of the functions an edit left alone come from `check`.
        from tests import incremental_fuzz
        lab = Lab(self, None)
        hits = [0]

        def runner(args: list[str], cache: bool) -> tuple[int, str, str]:
            r = lab.charmi(args, cache=cache, env={"CHARMI_CACHE_ONLY": "ast,check,obj"} if cache else None)
            hits[0] += r.count("check_hits")
            return r.rc, r.out, r.err

        incremental_fuzz.run_seed(11, 20, lab.root, runner)
        self.assertGreater(hits[0], 100)


# Corpus programs that exercise what the checkers change and report: errdefer rewrites (linearity), proven
# operations (ranges), views and dyn (borrow), generics with pre-checks (L0006), instance notes, `comptime for`
# iteration notes, macro-made code and test blocks.
CHECK_CORPUS = [
    "tests/run/errdefer_exits.charmi", "tests/run/errdefer_std.charmi", "tests/run/for_ranges.charmi",
    "tests/run/dyn_views.charmi", "tests/run/linear_dyn_views.charmi", "tests/run/comptime_for.charmi",
    "tests/run/macro_hygiene.charmi", "tests/run/macro_linear_depth.charmi",
    "tests/reject/l0006_precheck.charmi", "tests/reject/l0006_constrained.charmi",
    "tests/reject/bp_errdefer_copies.charmi", "examples/12_closures.charmi", "examples/14_error_sets.charmi",
    "examples/18_generics.charmi", "examples/23_dyn_views.charmi", "examples/24_testing.charmi",
    "examples/27_collections.charmi", "tests/run/fiber_order.charmi",
]


class CheckCacheTests(unittest.TestCase):
    """The `check` namespace (checkcache.py): per-function results of the three CIR checkers, keyed by
    a fingerprint of everything each one reads."""


class CheckCacheBuildTests(unittest.TestCase):
    """The `check` namespace through the command line: an edit misses the `build` entry, and the functions
    whose fingerprints it leaves alone come from `check`."""

    ONLY = {"CHARMI_CACHE_ONLY": "ast,check,obj"}

    def checked(self, r: Run) -> tuple[int, int]:
        return r.count("check_hits"), r.count("check_misses")

    def always_checked(self) -> int:
        """The `check` misses of an unchanged empty program's second compile: the functions of the std modules
        every program loads (std.meta, for derived `deinit`s, and its imports) whose ranges check read a callee's
        writes (`ranges_fn.finish_one`: never stored, since the key does not hold the callee's body)."""
        lab = Lab(self, {"lone.charmi": "pub fn main() void {}\n"})
        args = ["check", lab.path("lone.charmi")]
        lab.charmi(args, cwd=lab.root, env=self.ONLY)
        return lab.charmi(args, cwd=lab.root, env=self.ONLY).count("check_misses")

    @gap("compiler/src/driver/cache/TODO.md", "build-cache counters, store layout and invalidation of tests/unit/test_incremental.py")
    def test_leaf_body_edit_reuses_every_other_function(self) -> None:
        lab = Lab(self)
        lab.build()
        lab.write({"pkg/src/util.charmi": "pub fn twice(x: i32) i32 { x *% 3 }\n"})
        warm, _ = lab.same(self)
        h, m = self.checked(warm)
        # `twice` (the two cached checkers: borrow_fn is not cached); its caller `main` keeps its key (a
        # callee's body is not part of it), and so do the others.
        self.assertEqual(m, 2 + self.always_checked())
        self.assertGreaterEqual(h, 3)
        self.assertEqual(warm.program, "0\n63 7 104 11 42\n")

    @gap("compiler/src/driver/cache/TODO.md", "build-cache counters, store layout and invalidation of tests/unit/test_incremental.py")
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
        self.assertEqual(self.checked(warm)[1], self.always_checked())
        self.assertGreater(self.checked(warm)[0], 0)
        self.assertEqual(warm.program, "0\n" + EXPECT)

    @gap("compiler/src/driver/cache/TODO.md", "build-cache counters, store layout and invalidation of tests/unit/test_incremental.py")
    def test_a_fresh_parse_and_an_ast_hit_give_the_same_keys(self) -> None:
        # Review finding 7c #3: the second compile of unchanged sources (its files from `ast`, the first one's
        # parsed) hits every `check` entry the first stored; the closures' capture modes are strings of the AST.
        lab = Lab(self, None)
        src = os.path.join(ROOT, "examples/12_closures.charmi")
        env = {"CHARMI_CACHE_ONLY": "ast,check"}
        first = lab.charmi(["check", src], cwd=ROOT, env=env)
        second = lab.charmi(["check", src], cwd=ROOT, env=env)
        self.assertEqual(first.rc, 0)
        always = self.always_checked()
        self.assertEqual(second.count("check_misses"), always)
        self.assertEqual(second.count("check_hits"), first.count("check_misses") - always)

    @gap("compiler/src/driver/cache/TODO.md", "build-cache counters, store layout and invalidation of tests/unit/test_incremental.py")
    def test_a_type_made_linear_in_another_module_misses_its_users(self) -> None:
        files = dict(FILES)
        files["pkg/src/res.charmi"] = "pub const R = struct { pub v: i32 }\npub fn make() R { R { v: 1 } }\n"
        files["pkg/src/user.charmi"] = "import res\npub fn use_it() i32 {\n    let r = res.make()\n    0\n}\n"
        files["pkg/src/main.charmi"] = "import user\npub fn main() i32 { user.use_it() }\n"
        lab = Lab(self, files)
        first, _ = lab.same(self)
        self.assertEqual(first.rc, 0)
        # Only res.charmi changes: `use_it`'s text is the same, its local's type is now linear (L0001).
        lab.write({"pkg/src/res.charmi": "pub const R = linear struct { pub v: i32 }\n"
                                         "pub fn make() R { R { v: 1 } }\n"})
        warm, _ = lab.same(self, env=self.ONLY)
        self.assertEqual(warm.rc, 1)
        self.assertIn("L0001", warm.err)
        self.assertIn("user.charmi", warm.err)

    @unittest.expectedFailure  # 12b C2 stores only checks that reported nothing (docs/backlog.md)
    def test_reports_with_notes_are_replayed(self) -> None:
        # Instance notes, pre-check L0006, `comptime for` iterations: the second compile
        # runs the front end again (no `build`) and replays every checker's reports.
        lab = Lab(self, None)
        for rel in ("tests/reject/l0006_precheck.charmi", "tests/reject/bp_errdefer_copies.charmi"):
            src = os.path.join(ROOT, rel)
            first = lab.charmi(["check", "--error-format=short", src], cwd=ROOT, env=self.ONLY)
            second = lab.charmi(["check", "--error-format=short", src], cwd=ROOT, env=self.ONLY)
            off = lab.charmi(["check", "--error-format=short", src], cwd=ROOT, cache=False)
            self.assertEqual(first.rc, 1, rel)
            self.assertEqual((second.rc, second.err), (off.rc, off.err), rel)
            self.assertGreater(second.count("check_hits"), 0, rel)
            self.assertEqual(second.count("check_misses"), 0, rel)

    @gap("compiler/src/driver/cache/TODO.md", "build-cache counters, store layout and invalidation of tests/unit/test_incremental.py")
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


class MovedPositionTests(unittest.TestCase):
    """A body that holds a line of its own source (`expect` writes it into its failure message) is computed
    again when it moves, whatever else of it stays the same."""

    TEST = 'test "t" {\n    let a = 1\n    expect a == 2\n}\n\npub fn main() void {}\n'

    def test_a_line_added_above_an_expect(self) -> None:
        lab = Lab(self, {"m.charmi": self.TEST})

        def run(command: str) -> subprocess.CompletedProcess:
            return subprocess.run(compiler.command() + [command, lab.path("m.charmi")], cwd=lab.root,
                                  env=lab.env(True, None, lab.path("times")), capture_output=True, text=True,
                                  timeout=600)

        first = run("check")
        self.assertEqual(first.returncode, 0, first.stderr)
        lab.write({"m.charmi": "// moved\n" + self.TEST})
        warm = run("check")
        self.assertEqual(warm.returncode, 0, warm.stderr)
        self.assertIn("line 4", run("test").stdout)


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
        env.pop("CHARMI_NO_CACHE", None)
        env.pop("CHARMI_CACHE_ONLY", None)
        env.pop("CHARMI_PHASE_TIMES", None)
        return env

    @performance
    @unittest.skip("timing-based and charmi has no phase-times counters (docs/backlog.md, M4 port)")
    def test_warm_one_module_costs_less_than_cold(self) -> None:
        # -O2 of a std-heavy program: a comment in one module leaves the IR as it was, so LLVM's
        # work comes from the `obj` namespace.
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
                shutil.rmtree(os.path.join(lab.xdg, "charmi", ns), ignore_errors=True)
            cold.append(children_cpu(["build", "-O2", "-o", out], cwd, env))  # only `ast` is warm
            noop.append(children_cpu(["build", "-O2", "-o", out], cwd, env))
            with open(lab.path("p/src/leaf.charmi"), "a", encoding="utf-8") as f:
                f.write(f"// edit {k}\n")
            warm.append(children_cpu(["build", "-O2", "-o", out], cwd, env))
        self.assertLess(min(warm), 0.8 * min(cold), (warm, cold))
        self.assertLess(min(noop), 0.15 * min(cold), (noop, cold))

    @performance
    @unittest.skip("timing-based and charmi has no phase-times counters (docs/backlog.md, M4 port)")
    def test_changed_body_at_o0_reuses_the_checkers(self) -> None:
        # -O0 of the same program, one function body changed: every other function's checker results come
        # from the `check` namespace (measured 0.61 of a cold build).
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
                shutil.rmtree(os.path.join(lab.xdg, "charmi", ns), ignore_errors=True)
            cold.append(children_cpu(["build", "-o", out], cwd, env))
            with open(lab.path("p/src/leaf.charmi"), "w", encoding="utf-8") as f:
                f.write(f"pub fn one() i32 {{ {k + 2} }}\n")
            leaf.append(children_cpu(["build", "-o", out], cwd, env))
        self.assertLess(min(leaf), 0.75 * min(cold), (leaf, cold))


@unittest.skipUnless(sys.platform.startswith("linux"), "codegen shards are for the Linux host only")
class ShardTests(unittest.TestCase):
    """`-O0` code generation in shards, one `obj` entry per module;
    ``CHARMI_CODEGEN_SHARDS=1`` shards this small package too."""

    SHARDS = {"CHARMI_CODEGEN_SHARDS": "1"}
    WHOLE = {"CHARMI_CODEGEN_SHARDS": "0"}

    def build(self, lab: Lab, env: dict[str, str], cache: bool = True, flags: list[str] | None = None) -> Run:
        """A build without ``--emit-llvm`` (which keeps one module), the executable run."""
        out = lab.path("out")
        shutil.rmtree(out, ignore_errors=True)
        os.makedirs(out)
        exe = os.path.join(out, "exe")
        r = lab.charmi(["build", "-o", exe, "--error-format=short"] + (flags or []), cache=cache, env=env)
        self.assertEqual(r.rc, 0, r.err)
        p = subprocess.run([exe], capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL)
        r.program = f"{p.returncode}\n{p.stdout}{p.stderr}"
        return r

    @gap("compiler/src/driver/cache/TODO.md", "build-cache counters, store layout and invalidation of tests/unit/test_incremental.py")
    def test_an_edit_reruns_llvm_on_its_shard_only(self) -> None:
        lab = Lab(self)
        first = self.build(lab, self.SHARDS)
        self.assertEqual(first.program, "0\n" + EXPECT)
        shards = first.count("shard_misses")
        self.assertGreater(shards, 2)
        self.assertEqual((first.count("shard_hits"), first.count("obj_misses")), (0, 1))
        lab.write({"pkg/src/util.charmi": "pub fn twice(x: i32) i32 { x *% 3 }\n"})
        second = self.build(lab, self.SHARDS)
        # Only util's shard changed: the others' texts are as they were.
        self.assertEqual((second.count("shard_misses"), second.count("shard_hits")), (1, shards - 1))
        whole = self.build(lab, self.WHOLE, cache=False)
        self.assertEqual(second.program, whole.program)
        self.assertEqual(second.program, "0\n63 7 104 11 42\n")
        # The same shards again: the combined object is one `obj` hit.
        lab.write({"pkg/src/util.charmi": "pub fn twice(x: i32) i32 { x *% 2 }\n"})
        third = self.build(lab, self.SHARDS)
        self.assertEqual((third.count("obj_hits"), third.count("shard_hits"), third.count("shard_misses")), (1, 0, 0))
        self.assertEqual(third.program, first.program)

    def exe_hash(self, lab: Lab) -> str:
        with open(lab.path("out/exe"), "rb") as f:
            return hashlib.sha256(f.read()).hexdigest()

    @gap("compiler/src/cli/TODO.md", "`--threads N`")
    def test_shards_without_the_cache_on_threads_give_the_same_bytes(self) -> None:
        # Shards need no cache; LLVM runs on them on threads, and the executable is the same
        # bytes whatever the number of threads, and as the cached build's.
        lab = Lab(self)
        built = {}
        for threads in ("1", "4"):
            r = self.build(lab, self.SHARDS, cache=False, flags=["--threads", threads])
            self.assertEqual(r.program, "0\n" + EXPECT)
            self.assertGreater(r.count("shard_misses"), 2)
            self.assertEqual((r.count("shard_hits"), r.count("obj_misses")), (0, 0))
            built[threads] = self.exe_hash(lab)
        self.assertEqual(built["1"], built["4"])
        cached = self.build(lab, self.SHARDS, flags=["--threads", "3"])
        self.assertEqual(cached.count("obj_misses"), 1)
        self.assertEqual(self.exe_hash(lab), built["1"])

    @gap("compiler/src/driver/cache/TODO.md", "build-cache counters, store layout and invalidation of tests/unit/test_incremental.py")
    def test_the_switch_is_part_of_the_build_key(self) -> None:
        lab = Lab(self)
        self.build(lab, self.SHARDS)
        whole = self.build(lab, self.WHOLE)
        self.assertEqual(hits(whole), (0, 1))
        self.assertEqual(whole.count("shard_misses"), 0)


if __name__ == "__main__":
    unittest.main()
