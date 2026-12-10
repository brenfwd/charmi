"""charmc's build cache (spec 8.7) from the outside: the
command-line contract, on small temporary packages, each test with a
private ``XDG_CACHE_HOME``.

* a second ``build`` / ``check`` / ``run`` of the same input is a hit with
  the same exit status, stdout, stderr and output files (``-o``,
  ``--emit-llvm``, ``--emit-obj``, ``--emit-deps``) as the first and as a
  ``--no-cache`` compile;
* a miss after editing a module, adding a module in an earlier root (N0205),
  creating a missing ``@embed_file`` target, editing, adding or removing a
  file of an ``@embed_dir`` tree, editing ``charmi.toml``, changing ``-O`` /
  ``-g`` and changing ``$CC``;
* a failing compile replays its diagnostics and exit status;
* ``--no-cache`` and ``CHARMI_NO_CACHE=1`` write no entry;
* a truncated or corrupt entry is a miss and is written again;
* ``CHARMI_CACHE_MAX`` evicts; ``charmc cache dir|stats|clean``;
* the cache is relocatable (shareable across machines): the same package in
  another directory hits, and no entry holds an absolute path, the user
  name or $HOME.

Entries are ``$XDG_CACHE_HOME/charmi/<ns>/<xx>/<key>.entry``.  Whether a
compile hit is judged by ``cache_outcome`` alone (an entry created or
replaced is a miss; see there), so it is one place to change when charmc
reports hits itself.  The module is skipped when the compiler stores no
entry (a charmc without the cache), unless
``CHARMI_BUILDCACHE_REQUIRED=1`` (ci.sh's charmc stage) makes that a
failure.

    uv run python -m unittest tests.charmc.test_buildcache   (CHARMC=path overrides the binary)
"""

from __future__ import annotations

import getpass
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, ROOT)
from tests import compiler as _compiler  # noqa: E402

# The probe and the tests give charmc a private XDG_CACHE_HOME: the LLVM-libc cache stays the caller's.
_compiler.pin_tool_caches()

TIMEOUT = 300.0
# On aarch64 macOS charmc runs no C compiler for a Charmi-only program: it links with the in-process ld64.lld and
# libSystem's C facts are fixed (driver/static_checks.c_facts_of), so `$CC` and its headers cannot change a build.
NO_CC_RUN = sys.platform == "darwin"
NO_CC_RUN_WHY = "macOS builds run no C compiler (in-process ld64.lld, fixed libSystem facts)"
# The namespaces whose entries the tests look at (12a implements these two).
NAMESPACES = ("obj", "build", "gen")
# Environment variables of the cache that the caller's environment must not
# leak into a test.
CACHE_ENV = ("CHARMI_NO_CACHE", "CHARMI_CACHE_MAX", "CHARMI_CACHE_ONLY")

TOML = '[package]\nname = "cachepkg"\nversion = "0.1.0"\n\n[source]\npath = ["extra"]\n'
MAIN = """import helper
import util

extern "c" {
    fn printf(fmt: *u8, ...) i32
}

const DATA = @embed_file("../data.txt")

pub fn main() i32 {
    unsafe {
        printf(
            "util %d helper %d embed %d\\n".ptr,
            util.value(),
            helper.value(),
            DATA.len.truncate(i32),
        )
    }
    0
}
"""
BROKEN = """extern "c" {
    fn printf(fmt: *u8, ...) i32
}

pub fn main() i32 {
    let n: usize = 3
    unsafe { printf("%d\\n".ptr, n as i32) }
    0
}
"""
EXPECTED = "util 41 helper 1 embed 3\n"
FLEN = """import std.meta

extern "c" {
    fn printf(fmt: *u8, ...) i32
}

fn flen(comptime t: Tokens) Tokens {
    let n: u32 = t.span().file.len.truncate(u32)
    let l = meta.lit(n)
    quote { $l }
}

pub fn main() i32 {
    let n: u32 = flen({ x })
    unsafe { printf("len %u\\n".ptr, n) }
    0
}
"""
USESTD = """import std.mem

extern "c" {
    fn printf(fmt: *u8, ...) i32
}

pub fn main() i32 {
    let n: i32 = if mem.eql(u8, "ab", "ab") { 1 } else { 0 }
    unsafe { printf("std %d\\n".ptr, n) }
    0
}
"""


def charmc() -> str:
    return os.path.abspath(os.environ.get("CHARMC", "") or _compiler.charmc_binary())


def write(path: str, text: str) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)


def make_package(root: str) -> str:
    """The test package below ``root``: src/main.charmi imports `util`
    (src/) and `helper` (the `[source] path` root extra/) and embeds
    data.txt.  Returns its directory."""
    pkg = os.path.join(root, "pkg")
    write(os.path.join(pkg, "charmi.toml"), TOML)
    write(os.path.join(pkg, "src", "main.charmi"), MAIN)
    write(os.path.join(pkg, "src", "util.charmi"), "pub fn value() i32 { 41 }\n")
    write(os.path.join(pkg, "extra", "helper.charmi"), "pub fn value() i32 { 1 }\n")
    write(os.path.join(pkg, "data.txt"), "abc")
    return pkg


class Result:
    """One compile: its exit status, stdout, stderr and the bytes of the
    output files it was asked for (None: not written)."""

    def __init__(self, status: int, stdout: bytes, stderr: bytes, files: dict[str, bytes | None]) -> None:
        self.status, self.stdout, self.stderr, self.files = status, stdout, stderr, files

    def key(self) -> tuple:
        return (self.status, self.stdout, self.stderr, sorted(self.files.items()))

    def show(self) -> str:
        return (f"exit {self.status}\n--- stdout\n{self.stdout.decode('utf-8', 'replace')}"
                f"--- stderr\n{self.stderr.decode('utf-8', 'replace')}"
                f"--- files {[(k, None if v is None else len(v)) for k, v in sorted(self.files.items())]}")


def entries(xdg: str, namespaces: tuple[str, ...] = NAMESPACES) -> dict[str, tuple[int, int, int]]:
    """Every ``.entry`` file of ``namespaces`` below ``xdg``/charmc:
    relative path -> (inode, size, mtime_ns)."""
    out: dict[str, tuple[int, int, int]] = {}
    for ns in namespaces:
        d = os.path.join(xdg, "charmi", ns)
        for dirpath, _dirs, files in os.walk(d):
            for f in files:
                if f.endswith(".entry"):
                    p = os.path.join(dirpath, f)
                    st = os.stat(p)
                    out[os.path.relpath(p, os.path.join(xdg, "charmi"))] = (st.st_ino, st.st_size, st.st_mtime_ns)
    return out


def all_files(xdg: str, namespaces: tuple[str, ...]) -> list[str]:
    got: list[str] = []
    for ns in namespaces:
        for dirpath, _dirs, files in os.walk(os.path.join(xdg, "charmi", ns)):
            got.extend(os.path.relpath(os.path.join(dirpath, f), xdg) for f in files)
    return sorted(got)


def cache_outcome(before: dict, after: dict, ns: str = "build") -> str:
    """How a compile used namespace ``ns``, from the entries before and
    after it: "miss" when it created or replaced an entry there (a store
    writes a temporary file and renames it: a new inode), "hit" when an
    entry was there and none changed, "none" when the namespace is empty.
    A hit refreshes an entry's mtime at most once an hour, which a test
    never sees.  The one place to change once charmc reports its hits."""
    mine = [p for p in after if p.startswith(ns + os.sep)]
    for p in mine:
        if p not in before or before[p][:2] != after[p][:2] or before[p][2] != after[p][2]:
            return "miss"
    return "hit" if mine else "none"


class CacheCase(unittest.TestCase):
    """A temporary directory with the package, an output directory and a
    private cache."""

    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp(prefix="charmc-buildcache-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.xdg = os.path.join(self.tmp, "xdg")
        os.mkdir(self.xdg)
        self.out = os.path.join(self.tmp, "out")
        os.mkdir(self.out)
        self.pkg = make_package(self.tmp)

    def env(self, extra: dict[str, str] | None = None) -> dict[str, str]:
        env = {k: v for k, v in os.environ.items() if k not in CACHE_ENV}
        env["XDG_CACHE_HOME"] = self.xdg
        env.update(extra or {})
        return env

    def run_charmc(self, args: list[str], outputs: tuple[str, ...] = (), extra_env: dict[str, str] | None = None,
                   cwd: str | None = None) -> Result:
        """``charmc ARGS`` in the package (or ``cwd``); ``outputs`` (paths,
        absolute or relative to the run's directory) are removed first and
        read afterwards."""
        cwd = cwd or self.pkg
        for o in outputs:
            if os.path.exists(os.path.join(cwd, o)):
                os.remove(os.path.join(cwd, o))
        try:
            p = subprocess.run([charmc()] + args, cwd=cwd, env=self.env(extra_env),
                               stdin=subprocess.DEVNULL, capture_output=True, timeout=TIMEOUT)
        except subprocess.TimeoutExpired:
            self.fail(f"charmc {' '.join(args)}: no answer in {TIMEOUT:.0f} s")
        files: dict[str, bytes | None] = {}
        for o in outputs:
            full = os.path.join(cwd, o)
            name = os.path.relpath(o, self.out) if os.path.isabs(o) else o
            if os.path.exists(full):
                with open(full, "rb") as f:
                    files[name] = f.read()
            else:
                files[name] = None
        return Result(p.returncode, p.stdout, p.stderr, files)

    def compile(self, args: list[str], outputs: tuple[str, ...] = (),
                extra_env: dict[str, str] | None = None, cwd: str | None = None) -> tuple[Result, str]:
        """A compile and how it used the `build` namespace."""
        before = entries(self.xdg)
        r = self.run_charmc(args, outputs, extra_env, cwd)
        return r, cache_outcome(before, entries(self.xdg))

    def assertSameResult(self, a: Result, b: Result, what: str) -> None:
        if a.key() != b.key():
            self.fail(f"{what}: the results differ\n=== first\n{a.show()}\n=== second\n{b.show()}")

    def assertOutcome(self, got: str, want: str, what: str, r: Result | None = None) -> None:
        if got != want:
            self.fail(f"{what}: a {got}, expected a {want}" + (f"\n{r.show()}" if r is not None else ""))

    def uncached(self, args: list[str], outputs: tuple[str, ...] = (),
                 extra_env: dict[str, str] | None = None) -> Result:
        """The same compile with the cache off (it must write no entry)."""
        before = entries(self.xdg)
        r = self.run_charmc(args + ["--no-cache"], outputs, extra_env)
        self.assertEqual(entries(self.xdg), before, "a --no-cache compile changed the cache")
        return r

    def check_hit_twice(self, args: list[str], outputs: tuple[str, ...] = (),
                        extra_env: dict[str, str] | None = None) -> Result:
        """``args`` compiled three times: a miss that stores, a hit, and
        ``--no-cache``; all three alike.  Returns the first."""
        r1, o1 = self.compile(args, outputs, extra_env)
        self.assertOutcome(o1, "miss", f"first `{' '.join(args)}`", r1)
        r2, o2 = self.compile(args, outputs, extra_env)
        self.assertOutcome(o2, "hit", f"second `{' '.join(args)}`", r2)
        self.assertSameResult(r1, r2, f"`{' '.join(args)}` and its hit")
        self.assertSameResult(r1, self.uncached(args, outputs, extra_env), f"`{' '.join(args)}` and --no-cache")
        return r1

    def build_args(self) -> tuple[list[str], tuple[str, ...]]:
        o = lambda name: os.path.join(self.out, name)  # noqa: E731
        args = ["build", "src/main.charmi", "-o", o("prog"), "--emit-llvm=" + o("prog.ll"),
                "--emit-obj", o("prog.o"), "--emit-deps", o("prog.d")]
        return args, (o("prog"), o("prog.ll"), o("prog.o"), o("prog.d"))

    def run_prog(self) -> str:
        p = subprocess.run([os.path.join(self.out, "prog")], capture_output=True, timeout=60)
        self.assertEqual(p.returncode, 0, p.stderr)
        return p.stdout.decode()

    def miss_after(self, change, args: list[str] | None = None, outputs: tuple[str, ...] | None = None,
                   env1: dict[str, str] | None = None, env2: dict[str, str] | None = None) -> tuple[Result, Result]:
        """Compile, apply ``change``, compile again: the second must be a
        miss that matches ``--no-cache``.  Returns both results."""
        if args is None:
            args, outputs = self.build_args()
        r1, o1 = self.compile(args, outputs or (), env1)
        self.assertOutcome(o1, "miss", "first compile", r1)
        change()
        r2, o2 = self.compile(args, outputs or (), env2)
        self.assertOutcome(o2, "miss", "the compile after the change", r2)
        self.assertSameResult(r2, self.uncached(args, outputs or (), env2), "after the change, and --no-cache")
        return r1, r2


_PROBED: list[str] = []


def setUpModule() -> None:
    """Skip unless this charmc has the cache: `charmc cache stats` works and
    a build stores an entry."""
    if _PROBED:
        return
    _PROBED.append("done")
    required = os.environ.get("CHARMI_BUILDCACHE_REQUIRED", "") == "1"

    def no_cache(why: str) -> None:
        if required:
            raise RuntimeError(f"CHARMI_BUILDCACHE_REQUIRED=1, but {why}")
        raise unittest.SkipTest(f"{why} (a charmc without spec 8.7's build cache)")

    tmp = tempfile.mkdtemp(prefix="charmc-buildcache-probe-")
    try:
        env = {k: v for k, v in os.environ.items() if k not in CACHE_ENV}
        env["XDG_CACHE_HOME"] = os.path.join(tmp, "xdg")
        p = subprocess.run([charmc(), "cache", "stats"], env=env, capture_output=True, timeout=60)
        if p.returncode != 0:
            no_cache(f"`charmc cache stats` exits {p.returncode}")
        pkg = make_package(tmp)
        p = subprocess.run([charmc(), "build", "src/main.charmi", "-o", os.path.join(tmp, "prog")], cwd=pkg,
                           env=env, capture_output=True, timeout=TIMEOUT)
        if p.returncode != 0:
            raise RuntimeError(f"the probe build failed ({p.returncode}):\n{p.stderr.decode()}")
        if not entries(env["XDG_CACHE_HOME"]):
            no_cache("a build stored no entry below $XDG_CACHE_HOME/charmi/{obj,build}")
    finally:
        shutil.rmtree(tmp, True)


class HitTests(CacheCase):
    def test_build_hit(self) -> None:
        args, outs = self.build_args()
        r = self.check_hit_twice(args, outs)
        self.assertEqual(r.status, 0, r.show())
        self.assertTrue(all(v for v in r.files.values()), r.show())
        self.assertTrue(entries(self.xdg, ("obj",)), "no obj entry after a build")
        self.assertEqual(self.run_prog(), EXPECTED)

    def test_outputs_in_missing_directories(self) -> None:
        # Every output's parent directories are created: on a miss and on a hit.
        o = lambda name: os.path.join(self.out, "new", "deep", name)  # noqa: E731
        args = ["build", "src/main.charmi", "-o", o("prog"), "--emit-llvm=" + o("prog.ll"),
                "--emit-obj", o("prog.o")]
        outs = (o("prog"), o("prog.ll"), o("prog.o"))
        r = self.check_hit_twice(args, outs)
        self.assertEqual(r.status, 0, r.show())
        for p in outs:
            self.assertTrue(os.path.isfile(p), p)

    def test_package_build_hit(self) -> None:
        # No FILE: the package around the working directory.
        prog = os.path.join(self.out, "prog")
        self.check_hit_twice(["build", "-o", prog], (prog,))
        self.assertEqual(self.run_prog(), EXPECTED)

    def test_check_hit(self) -> None:
        d = os.path.join(self.out, "check.d")
        r = self.check_hit_twice(["check", "src/main.charmi", "--emit-deps", d], (d,))
        self.assertEqual(r.status, 0, r.show())

    def test_run_hit(self) -> None:
        r = self.check_hit_twice(["run", "src/main.charmi"])
        self.assertEqual((r.status, r.stdout.decode()), (0, EXPECTED), r.show())

    def test_warning_replayed(self) -> None:
        # A compile with a warning (N0205) replays it on a hit.
        write(os.path.join(self.pkg, "src", "helper.charmi"), "pub fn value() i32 { 2 }\n")
        r = self.check_hit_twice(["run", "src/main.charmi"])
        self.assertIn(b"warning[N0205]", r.stderr)


class MissTests(CacheCase):
    def test_edited_module(self) -> None:
        self.miss_after(lambda: write(os.path.join(self.pkg, "src", "util.charmi"), "pub fn value() i32 { 42 }\n"))
        self.assertEqual(self.run_prog(), "util 42 helper 1 embed 3\n")

    def test_module_added_in_earlier_root(self) -> None:
        # src/ comes before extra/: a new src/helper.charmi shadows extra's (N0205).
        _, r2 = self.miss_after(
            lambda: write(os.path.join(self.pkg, "src", "helper.charmi"), "pub fn value() i32 { 2 }\n"))
        self.assertIn(b"warning[N0205]", r2.stderr)
        self.assertEqual(self.run_prog(), "util 41 helper 2 embed 3\n")

    def test_embed_target_created(self) -> None:
        os.remove(os.path.join(self.pkg, "data.txt"))
        r1, r2 = self.miss_after(lambda: write(os.path.join(self.pkg, "data.txt"), "hello"))
        self.assertNotEqual(r1.status, 0, r1.show())
        self.assertIn(b"C0201", r1.stderr)
        self.assertEqual(r2.status, 0, r2.show())
        self.assertEqual(self.run_prog(), "util 41 helper 1 embed 5\n")

    def test_embed_target_edited(self) -> None:
        self.miss_after(lambda: write(os.path.join(self.pkg, "data.txt"), "abcdefg"))
        self.assertEqual(self.run_prog(), "util 41 helper 1 embed 7\n")

    def test_charmi_toml_edited(self) -> None:
        self.miss_after(lambda: write(os.path.join(self.pkg, "charmi.toml"), TOML.replace("0.1.0", "0.2.0")))
        self.assertEqual(self.run_prog(), EXPECTED)

    def test_charmi_toml_root_changed(self) -> None:
        write(os.path.join(self.pkg, "extra2", "helper.charmi"), "pub fn value() i32 { 3 }\n")
        self.miss_after(lambda: write(os.path.join(self.pkg, "charmi.toml"), TOML.replace('"extra"', '"extra2"')))
        self.assertEqual(self.run_prog(), "util 41 helper 3 embed 3\n")

    def flags_case(self, flags: list[str]) -> None:
        args, outs = self.build_args()
        r0, o0 = self.compile(args, outs)
        self.assertOutcome(o0, "miss", "the -O0 build", r0)
        r1, o1 = self.compile(args + flags, outs)
        self.assertOutcome(o1, "miss", f"the build with {' '.join(flags)} after -O0", r1)
        self.assertSameResult(r1, self.uncached(args + flags, outs), f"{' '.join(flags)} and --no-cache")
        # `--emit-llvm` is the IR before LLVM's passes, the same at -O0 and -O2: the object differs.
        self.assertNotEqual(r0.files["prog.o"], r1.files["prog.o"], f"{' '.join(flags)} made the same object")
        # Both entries stay usable.
        r2, o2 = self.compile(args, outs)
        self.assertOutcome(o2, "hit", "the -O0 build again", r2)
        self.assertSameResult(r0, r2, "-O0 and its hit")
        r3, o3 = self.compile(args + flags, outs)
        self.assertOutcome(o3, "hit", f"the {' '.join(flags)} build again", r3)
        self.assertSameResult(r1, r3, f"{' '.join(flags)} and its hit")

    def test_opt_level(self) -> None:
        self.flags_case(["-O2"])

    def test_debug_info(self) -> None:
        self.flags_case(["-g"])

    @unittest.skipUnless(NO_CC_RUN, "Linux links through $CC (test_cc_changed)")
    def test_macos_build_runs_no_cc(self) -> None:
        log = os.path.join(self.tmp, "cc.log")
        os.mkdir(os.path.join(self.tmp, "wrap"))
        wrapper = os.path.join(self.tmp, "wrap", "clang")
        write(wrapper, f'#!/bin/sh\necho "$@" >> {log}\nexit 1\n')
        os.chmod(wrapper, 0o755)
        args, outs = self.build_args()
        r, _ = self.compile(args, outs, {"CC": wrapper})
        self.assertEqual(r.status, 0, r.show())
        self.assertFalse(os.path.exists(log), "a macOS build ran $CC")

    @unittest.skipIf(NO_CC_RUN, NO_CC_RUN_WHY)
    def test_cc_changed(self) -> None:
        log = os.path.join(self.tmp, "cc.log")
        os.mkdir(os.path.join(self.tmp, "wrap"))
        wrapper = os.path.join(self.tmp, "wrap", "clang")  # a static link needs clang (staticlink.is_clang: the name)
        real = shutil.which("clang") or shutil.which("cc") or "cc"
        write(wrapper, f'#!/bin/sh\necho "$@" >> {log}\nexec {real} "$@"\n')
        os.chmod(wrapper, 0o755)
        self.miss_after(lambda: None, env2={"CC": wrapper})
        self.assertTrue(os.path.exists(log), "the build with CC=wrapper did not run it")
        self.assertEqual(self.run_prog(), EXPECTED)


SITE_MAIN = """import std.embed

extern "c" {
    fn printf(fmt: *u8, ...) i32
}

const SITE = @embed_dir("../site")

pub fn main() i32 {
    var bytes: usize = 0
    var sum: usize = 0
    var it = SITE.entries()
    while it.next() is Some(e) {
        bytes = bytes +% e.size
        for b in e.bytes { sum = sum +% b as usize }
    }
    unsafe { printf("files %d bytes %d sum %d\\n".ptr, SITE.len().truncate(i32), bytes.truncate(i32), sum.truncate(i32)) }
    0
}
"""


class EmbedDirTests(CacheCase):
    """`@embed_dir` reads a tree through sema's C calls: every
    listing, kind probe, realpath and read is in the input log, so a changed
    tree is a miss."""

    def setUp(self) -> None:
        super().setUp()
        write(os.path.join(self.pkg, "src", "main.charmi"), SITE_MAIN)
        write(os.path.join(self.pkg, "site", "index.html"), "<p>hi</p>")
        write(os.path.join(self.pkg, "site", "css", "a.css"), "p{}")

    def site(self, *parts: str) -> str:
        return os.path.join(self.pkg, "site", *parts)

    def test_hit(self) -> None:
        args, outs = self.build_args()
        r = self.check_hit_twice(args, outs)
        self.assertEqual(r.status, 0, r.show())
        self.assertEqual(self.run_prog(), "files 2 bytes 12 sum 1084\n")

    def test_file_edited_same_size(self) -> None:
        # Only the bytes change: the `embed` answer (their digest) misses.
        self.miss_after(lambda: write(self.site("css", "a.css"), "q{}"))
        self.assertEqual(self.run_prog(), "files 2 bytes 12 sum 1085\n")

    def test_file_edited(self) -> None:
        self.miss_after(lambda: write(self.site("css", "a.css"), "p{color:red}"))
        out = self.run_prog()
        self.assertTrue(out.startswith("files 2 bytes 21 "), out)

    def test_file_added(self) -> None:
        self.miss_after(lambda: write(self.site("css", "b.css"), "b"))
        self.assertEqual(self.run_prog(), "files 3 bytes 13 sum 1182\n")

    def test_file_removed(self) -> None:
        self.miss_after(lambda: os.remove(self.site("index.html")))
        self.assertEqual(self.run_prog(), "files 1 bytes 3 sum 360\n")

    def test_file_becomes_directory(self) -> None:
        def change() -> None:
            os.remove(self.site("index.html"))
            write(self.site("index.html", "x.txt"), "x")
        self.miss_after(change)
        self.assertEqual(self.run_prog(), "files 2 bytes 4 sum 480\n")


class FailureReplayTests(CacheCase):
    def test_error_replayed(self) -> None:
        write(os.path.join(self.pkg, "src", "main.charmi"), BROKEN)
        r = self.check_hit_twice(["build", "src/main.charmi", "-o", os.path.join(self.out, "prog")],
                                 (os.path.join(self.out, "prog"),))
        self.assertEqual(r.status, 1, r.show())
        self.assertIn(b"error[T0402]", r.stderr)
        self.assertIsNone(r.files["prog"])

    def test_error_replayed_short(self) -> None:
        write(os.path.join(self.pkg, "src", "main.charmi"), BROKEN)
        r = self.check_hit_twice(["check", "src/main.charmi", "--error-format=short"])
        self.assertEqual(r.status, 1, r.show())
        self.assertIn(b"T0402", r.stderr)

    def test_missing_embed_replayed(self) -> None:
        os.remove(os.path.join(self.pkg, "data.txt"))
        r = self.check_hit_twice(["run", "src/main.charmi"])
        self.assertNotEqual(r.status, 0, r.show())
        self.assertIn(b"C0201", r.stderr)


class SpellingTests(CacheCase):
    """The key of a compile is the same from every directory (bugs-12en), but
    a compile with messages stores its entry under a key that also holds the
    entry's spelling and the working directory: its diagnostics name files as
    the command line did, so a replay from another directory must show the
    paths of that invocation (integ10)."""

    def src(self) -> str:
        return os.path.join(self.pkg, "src")

    def check_spelled(self, root_args: list[str], sub_args: list[str], root_path: bytes, sub_path: bytes) -> None:
        """``check`` from the package root, then from src/ (another spelling
        of the same entry): both miss (their messages differ), each replays
        from its own directory, and each equals an uncached run."""
        r1, o1 = self.compile(root_args)
        self.assertOutcome(o1, "miss", "check from the package root", r1)
        self.assertIn(root_path, r1.stderr, r1.show())
        r2, o2 = self.compile(sub_args, cwd=self.src())
        self.assertOutcome(o2, "miss", "check from src/ (its messages name other paths)", r2)
        self.assertIn(sub_path, r2.stderr, r2.show())
        self.assertNotIn(root_path, r2.stderr, "paths spelled for the first directory were replayed\n" + r2.show())
        r2u = self.run_charmc(sub_args + ["--no-cache"], cwd=self.src())
        self.assertSameResult(r2, r2u, "src/ miss and --no-cache")
        # Both entries now hit, each with its own spelling.
        r3, o3 = self.compile(sub_args, cwd=self.src())
        self.assertOutcome(o3, "hit", "second check from src/", r3)
        self.assertSameResult(r3, r2u, "src/ hit and --no-cache")
        r4, o4 = self.compile(root_args)
        self.assertOutcome(o4, "hit", "second check from the root", r4)
        self.assertSameResult(r4, r1, "root hit and the first root run")
        self.assertSameResult(r4, self.run_charmc(root_args + ["--no-cache"]), "root hit and --no-cache")

    def test_error_spelled_for_each_directory(self) -> None:
        write(os.path.join(self.pkg, "src", "main.charmi"), BROKEN)
        self.check_spelled(["check", "src/main.charmi"], ["check", "main.charmi"],
                           b"--> src/main.charmi:", b"--> main.charmi:")
        r = self.run_charmc(["check", "main.charmi"], cwd=self.src())
        self.assertEqual(r.status, 1, r.show())
        self.assertIn(b"error[T0402]", r.stderr)

    def test_error_by_absolute_path(self) -> None:
        # The absolute spelling and the relative one do not share messages.
        write(os.path.join(self.pkg, "src", "main.charmi"), BROKEN)
        absolute = os.path.join(self.pkg, "src", "main.charmi")
        self.check_spelled(["check", "src/main.charmi"], ["check", absolute],
                           b"--> src/main.charmi:", b"--> " + absolute.encode() + b":")

    def test_warning_spelled_for_each_directory(self) -> None:
        write(os.path.join(self.pkg, "src", "helper.charmi"), "pub fn value() i32 { 2 }\n")
        r = self.run_charmc(["check", "src/main.charmi", "--no-cache"])
        self.assertIn(b"warning[N0205]", r.stderr, r.show())
        self.check_spelled(["check", "src/main.charmi"], ["check", "main.charmi"],
                           b"--> src/main.charmi", b"--> main.charmi")

    def test_clean_compile_hits_from_a_subdirectory(self) -> None:
        # No messages: one entry for every directory and spelling.
        prog = os.path.join(self.out, "prog")
        r1, o1 = self.compile(["build", "-o", prog], (prog,))
        self.assertOutcome(o1, "miss", "build from the package root", r1)
        self.assertEqual(r1.status, 0, r1.show())
        self.assertNotIn(b"warning", r1.stderr)
        r2, o2 = self.compile(["build", "-o", prog], (prog,), cwd=self.src())
        self.assertOutcome(o2, "hit", "build from src/", r2)
        self.assertSameResult(r1, r2, "root build and src/ build")
        r3, o3 = self.compile(["build", "main.charmi", "-o", prog], (prog,), cwd=self.src())
        self.assertOutcome(o3, "hit", "build of main.charmi from src/", r3)
        self.assertEqual(self.run_prog(), EXPECTED)


class NoCacheTests(CacheCase):
    def assertNothingWritten(self, what: str) -> None:
        self.assertEqual(all_files(self.xdg, ("obj", "build", "ast", "check")), [], what)

    def test_flag(self) -> None:
        args, outs = self.build_args()
        for a in (args, ["check", "src/main.charmi"], ["run", "src/main.charmi"]):
            r = self.run_charmc(a + ["--no-cache"], outs if a is args else ())
            self.assertEqual(r.status, 0, r.show())
            self.assertNothingWritten(f"`{' '.join(a)} --no-cache`")

    def test_env(self) -> None:
        args, outs = self.build_args()
        for a in (args, ["check", "src/main.charmi"], ["run", "src/main.charmi"]):
            r = self.run_charmc(a, outs if a is args else (), {"CHARMI_NO_CACHE": "1"})
            self.assertEqual(r.status, 0, r.show())
            self.assertNothingWritten(f"`CHARMI_NO_CACHE=1 {' '.join(a)}`")


class CorruptEntryTests(CacheCase):
    def damage(self, ns: str, how: str) -> dict[str, int]:
        """Damages every entry of ``ns``; their sizes before."""
        sizes: dict[str, int] = {}
        for p, (_ino, size, _m) in entries(self.xdg, (ns,)).items():
            full = os.path.join(self.xdg, "charmi", p)
            sizes[p] = size
            with open(full, "r+b") as f:
                if how == "truncate":
                    f.truncate(size // 2)
                elif how == "empty":
                    f.truncate(0)
                elif how == "flip":  # one byte of the payload, near its end
                    f.seek(size - 7)
                    b = f.read(1)
                    f.seek(size - 7)
                    f.write(bytes([b[0] ^ 0x20]))
                else:  # garbage of the same size
                    f.write(bytes((i * 37 + 11) & 0xFF for i in range(size)))
        self.assertTrue(sizes, f"no {ns} entry to damage")
        return sizes

    def damaged_case(self, ns: str, how: str) -> None:
        args, outs = self.build_args()
        r1, _ = self.compile(args, outs)
        self.assertEqual(r1.status, 0, r1.show())
        sizes = self.damage(ns, how)
        before = entries(self.xdg)
        r2 = self.run_charmc(args, outs)
        self.assertSameResult(r1, r2, f"a build and the build after a {how} {ns} entry")
        self.assertOutcome(cache_outcome(before, entries(self.xdg), ns), "miss", f"the {how} {ns} entry")
        after = entries(self.xdg, (ns,))
        for p, size in sizes.items():
            self.assertEqual(after.get(p, (0, -1, 0))[1], size, f"the {how} {ns} entry {p} was not written again")
        r3, o3 = self.compile(args, outs)
        self.assertOutcome(o3, "hit", f"the build after the {ns} entry was repaired", r3)
        self.assertSameResult(r1, r3, "a build and the hit after the repair")

    def test_truncated_build_entry(self) -> None:
        self.damaged_case("build", "truncate")

    def test_empty_build_entry(self) -> None:
        self.damaged_case("build", "empty")

    def test_garbage_build_entry(self) -> None:
        self.damaged_case("build", "garbage")

    def test_truncated_obj_entry(self) -> None:
        self.damaged_case("obj", "truncate")

    def test_garbage_obj_entry(self) -> None:
        self.damaged_case("obj", "garbage")

    def test_flipped_byte_build_entry(self) -> None:
        self.damaged_case("build", "flip")

    def test_flipped_byte_obj_entry(self) -> None:
        self.damaged_case("obj", "flip")


class ReviewTests(CacheCase):
    """Stale hits the 12a correctness review found."""

    def test_emit_llvm_after_an_entry_stored_without_it(self) -> None:
        args, outs = self.build_args()
        plain = [a for a in args if not a.startswith("--emit-llvm")]
        r0, o0 = self.compile(plain, outs)
        self.assertOutcome(o0, "miss", "the build without --emit-llvm", r0)
        r1, _ = self.compile(args, outs)
        self.assertTrue(r1.files["prog.ll"], f"--emit-llvm wrote an empty file\n{r1.show()}")
        self.assertSameResult(r1, self.uncached(args, outs), "--emit-llvm after a build without it, and --no-cache")
        r2, o2 = self.compile(args, outs)
        self.assertOutcome(o2, "hit", "the second build with --emit-llvm", r2)
        self.assertSameResult(r1, r2, "--emit-llvm and its hit")

    @unittest.skipIf(NO_CC_RUN, NO_CC_RUN_WHY)
    def test_header_created_in_an_include_directory_of_cc(self) -> None:
        # The C header facts (the `errno` function) come from the headers $CC finds: a header created in
        # one of its -I directories changes them.
        inc = os.path.join(self.tmp, "inc")
        os.makedirs(inc)
        real = shutil.which("clang") or shutil.which("cc") or "cc"
        env = {"CC": f"{real} -I{inc}"}
        # std.io's writes read errno
        main = os.path.join(self.tmp, "errno_main.charmi")
        write(main, 'import std.io\n\npub fn main(env: Env) !void {\n    let r = env.stdout().print("hi\\n")\n'
                    '    env.finish()\n    r\n}\n')
        o = lambda name: os.path.join(self.out, name)  # noqa: E731
        args, outs = ["build", main, "-o", o("e"), "--emit-llvm=" + o("e.ll")], (o("e"), o("e.ll"))
        r1, o1 = self.compile(args, outs, env)
        self.assertOutcome(o1, "miss", "the first build", r1)
        self.assertEqual(r1.status, 0, r1.show())
        write(os.path.join(inc, "errno.h"), "#define errno (*__charmi_test_errno_location ())\n")
        r2 = self.run_charmc(args, outs, env)
        r3 = self.uncached(args, outs, env)
        # (stderr names a temporary object when the link fails: compared without it)
        self.assertEqual((r2.status, r2.files["e.ll"]), (r3.status, r3.files["e.ll"]),
                         f"after errno.h appeared in -I {inc}\n=== cached\n{r2.show()}\n=== --no-cache\n{r3.show()}")
        self.assertNotEqual((r1.status, r1.files["e.ll"]), (r3.status, r3.files["e.ll"]),
                            "the header changed nothing: the test proves nothing")


class StrayFileTests(CacheCase):
    """A listing of a source root logs only the names an import can use (BC2
    (4)): an editor's swap file or a notes file there is not a miss."""

    def test_stray_files_in_a_source_root_hit(self) -> None:
        args, outs = self.build_args()
        r1, o1 = self.compile(args, outs)
        self.assertOutcome(o1, "miss", "first compile", r1)
        write(os.path.join(self.pkg, "src", ".main.charmi.swp"), "x")
        write(os.path.join(self.pkg, "src", "notes.md"), "x")
        write(os.path.join(self.pkg, "extra", "README.txt"), "x")
        r2, o2 = self.compile(args, outs)
        self.assertOutcome(o2, "hit", "the compile after stray files appeared", r2)
        self.assertSameResult(r1, r2, "before and after the stray files")

    def test_a_new_module_file_misses(self) -> None:
        self.miss_after(lambda: write(os.path.join(self.pkg, "src", "newmod.charmi"), "pub fn v() i32 { 1 }\n"))


class EvictionTests(CacheCase):
    def total(self) -> int:
        return sum(s for _i, s, _m in entries(self.xdg, ("ast", "check", "obj", "build")).values())

    def test_limit_evicts(self) -> None:
        args, outs = self.build_args()
        r = self.run_charmc(args, outs, {"CHARMI_CACHE_MAX": "1K"})
        self.assertEqual(r.status, 0, r.show())
        self.assertEqual(self.run_prog(), EXPECTED)
        # The process that stored evicts down to 75% of the limit.
        self.assertLessEqual(self.total(), 768, f"CHARMI_CACHE_MAX=1K left {entries(self.xdg)}")
        st = self.run_charmc(["cache", "stats"], extra_env={"CHARMI_CACHE_MAX": "1K"})
        self.assertIn(b"limit: 1024 bytes", st.stdout, st.show())

    def test_no_limit_keeps(self) -> None:
        args, outs = self.build_args()
        r = self.run_charmc(args, outs, {"CHARMI_CACHE_MAX": "0"})
        self.assertEqual(r.status, 0, r.show())
        self.assertGreater(self.total(), 1024, "the entries of one build are smaller than 1K: the eviction test proves nothing")
        st = self.run_charmc(["cache", "stats"], extra_env={"CHARMI_CACHE_MAX": "0"})
        self.assertIn(b"limit: none", st.stdout, st.show())


class RelocationTests(CacheCase):
    """The cache is shareable across machines (a monorepo's remote cache,
    later): the same package in another directory hits the entries the
    first one wrote, and no entry holds an absolute path, the user name or
    $HOME."""

    REL_ARGS = ["build", "src/main.charmi", "-o", "out/prog", "--emit-llvm=out/prog.ll",
                "--emit-obj", "out/prog.o", "--emit-deps", "out/prog.d"]
    REL_OUTS = ("out/prog", "out/prog.ll", "out/prog.o", "out/prog.d")

    def copies(self) -> tuple[str, str]:
        # Different absolute paths, of different lengths; src/usestd.charmi
        # reads std's modules (their paths hang from std's root).
        write(os.path.join(self.pkg, "src", "usestd.charmi"), USESTD)
        a = os.path.join(self.tmp, "a", "pkg")
        b = os.path.join(self.tmp, "bb", "deeper", "pkg")
        for d in (a, b):
            shutil.copytree(self.pkg, d)
            os.mkdir(os.path.join(d, "out"))
        return a, b

    def test_other_directory_hits(self) -> None:
        a, b = self.copies()
        for args, outs in ((self.REL_ARGS, self.REL_OUTS), (["run", "src/main.charmi"], ()),
                           (["check", "src/main.charmi"], ()), (["run", "src/usestd.charmi"], ())):
            # (`run` may hit the entry `build` stored: both make an executable.)
            ra, _oa = self.compile(args, outs, cwd=a)
            rb, ob = self.compile(args, outs, cwd=b)
            self.assertOutcome(ob, "hit", f"`{' '.join(args)}` in {b} after {a}", rb)
            self.assertSameResult(ra, rb, f"`{' '.join(args)}` in two directories")
            rn = self.run_charmc(args + ["--no-cache"], outs, cwd=b)
            self.assertSameResult(rb, rn, f"`{' '.join(args)}` in {b} and --no-cache")

    def test_other_directory_edit_misses(self) -> None:
        # The hit across directories still sees the copy's own files.
        a, b = self.copies()
        self.compile(self.REL_ARGS, self.REL_OUTS, cwd=a)
        write(os.path.join(b, "src", "util.charmi"), "pub fn value() i32 { 42 }\n")
        rb, ob = self.compile(self.REL_ARGS, self.REL_OUTS, cwd=b)
        self.assertOutcome(ob, "miss", "the edited copy", rb)
        p = subprocess.run([os.path.join(b, "out", "prog")], capture_output=True, timeout=60)
        self.assertEqual(p.stdout.decode(), "util 42 helper 1 embed 3\n")

    def test_no_machine_paths_in_entries(self) -> None:
        a, b = self.copies()
        for args, outs in ((self.REL_ARGS, self.REL_OUTS), (["run", "src/main.charmi"], ()),
                           (["run", "src/usestd.charmi"], ())):
            self.run_charmc(args, outs, cwd=a)
        needles: dict[str, bytes] = {}
        for what, text in (("the temporary root", self.tmp), ("its real path", os.path.realpath(self.tmp)),
                           ("$HOME", os.environ.get("HOME", "")), ("the cache directory", self.xdg),
                           ("the compiler's path", os.path.dirname(charmc()))):
            if len(text) > 1:
                needles[f"{what} ({text})"] = text.encode()
        try:
            user = getpass.getuser()
        except (KeyError, OSError):
            user = ""
        if len(user) >= 4:
            needles[f"the user name ({user})"] = user.encode()
        found: list[str] = []
        got = entries(self.xdg)
        self.assertTrue(got, "no entries to look at")
        for rel in sorted(got):
            with open(os.path.join(self.xdg, "charmi", rel), "rb") as f:
                data = f.read()
            for what, n in needles.items():
                i = data.find(n)
                if i >= 0:
                    ctx = data[max(0, i - 40):i + len(n) + 40]
                    found.append(f"{rel}: {what} at byte {i}: {ctx!r}")
        if found:
            self.fail("entries hold machine-specific paths (a cache shared across machines needs none):\n"
                      + "\n".join(found))

    def test_absolute_entry_path_is_pinned(self) -> None:
        # An absolute entry path makes the program's value paths (`span.file`) absolute: comptime code may compute
        # with them, so the entry is pinned to its directory: another checkout misses, the same one hits.
        a, b = self.copies()
        args_a = ["check", os.path.join(a, "src", "main.charmi")]
        self.compile(args_a, cwd=a)
        args_b = ["check", os.path.join(b, "src", "main.charmi")]
        rb, ob = self.compile(args_b, cwd=b)
        self.assertOutcome(ob, "miss", "the second directory", rb)
        self.assertSameResult(rb, self.run_charmc(args_b + ["--no-cache"], cwd=b), "the second directory and --no-cache")
        ra, oa = self.compile(args_a, cwd=a)
        self.assertOutcome(oa, "hit", "the first directory again", ra)

    def test_debug_info_is_pinned(self) -> None:
        # -g writes the source directories into the object: an entry from another directory must not
        # serve it (it is pinned to its anchors); the same directory still hits (its local copy).
        a, b = self.copies()
        args, outs = self.REL_ARGS + ["-g"], self.REL_OUTS
        self.compile(args, outs, cwd=a)
        rb, ob = self.compile(args, outs, cwd=b)
        self.assertOutcome(ob, "miss", "-g in another directory", rb)
        self.assertSameResult(rb, self.run_charmc(args + ["--no-cache"], outs, cwd=b), "-g and --no-cache")
        ra2, oa2 = self.compile(args, outs, cwd=a)
        self.assertOutcome(oa2, "hit", "-g again in the first directory", ra2)

    def test_path_and_home_are_not_keys(self) -> None:
        # Another PATH (finding the same C compiler) or HOME is the same compile.
        bindir = os.path.join(self.tmp, "bin")
        os.mkdir(bindir)
        home = os.path.join(self.tmp, "home")
        os.mkdir(home)
        args, outs = self.build_args()
        r1, o1 = self.compile(args, outs)
        self.assertOutcome(o1, "miss", "first compile", r1)
        # the LLVM-libc cache stays where it is (pin_tool_caches named it before HOME changed)
        env = {"PATH": bindir + os.pathsep + os.environ.get("PATH", ""), "HOME": home}
        r2, o2 = self.compile(args, outs, env)
        self.assertOutcome(o2, "hit", "another PATH and HOME", r2)
        self.assertSameResult(r1, r2, "another PATH and HOME")

    @unittest.skipIf(NO_CC_RUN, NO_CC_RUN_WHY)
    def test_c_compiler_found_elsewhere_on_path_misses(self) -> None:
        # The C compiler is keyed by what PATH finds: a wrapper named clang first on PATH is another one.
        real = shutil.which("clang") or shutil.which("cc")
        if real is None:
            self.skipTest("no C compiler")
        bindir = os.path.join(self.tmp, "bin")
        log = os.path.join(self.tmp, "cc.log")
        write(os.path.join(bindir, "clang"), f'#!/bin/sh\necho "$@" >> {log}\nexec {real} "$@"\n')
        os.chmod(os.path.join(bindir, "clang"), 0o755)
        self.miss_after(lambda: None, env2={"PATH": bindir + os.pathsep + os.environ.get("PATH", "")})
        self.assertTrue(os.path.exists(log), "the build did not run the clang found first on PATH")

    def test_checkouts_keep_their_own_entries(self) -> None:
        # Two checkouts whose files differ each keep their last compile (the local copy of an entry): a, then
        # an edited copy, then a again hits.
        a, b = self.copies()
        write(os.path.join(b, "src", "util.charmi"), "pub fn value() i32 { 42 }\n")
        args = ["check", "src/main.charmi"]
        self.compile(args, cwd=a)
        rb, ob = self.compile(args, cwd=b)
        self.assertOutcome(ob, "miss", "the edited copy", rb)
        ra, oa = self.compile(args, cwd=a)
        self.assertOutcome(oa, "hit", "the first checkout again", ra)

    def test_absolute_root_in_manifest_is_pinned(self) -> None:
        # Correctness review (12a2): a `[source] path` that names the first checkout's directory must not be
        # relocated to the second's on a hit (the second compile reads the first checkout's files).
        a = os.path.join(self.tmp, "a", "pkg")
        shutil.copytree(self.pkg, a)
        write(os.path.join(a, "charmi.toml"), TOML.replace('path = ["extra"]', f'path = ["{a}/extra"]'))
        b = os.path.join(self.tmp, "bb", "pkg")
        shutil.copytree(a, b)
        args = ["run", "src/main.charmi"]
        ra, _ = self.compile(args, cwd=a)
        self.assertEqual(ra.stdout.decode(), EXPECTED, ra.show())
        write(os.path.join(a, "extra", "helper.charmi"), "pub fn value() i32 { 2 }\n")
        rb, ob = self.compile(args, cwd=b)
        self.assertSameResult(rb, self.run_charmc(args + ["--no-cache"], cwd=b), "the second checkout and --no-cache")
        self.assertEqual(rb.stdout.decode(), "util 41 helper 2 embed 3\n", rb.show())

    def test_file_path_seen_by_comptime_is_pinned(self) -> None:
        # Correctness review (12a2): with an absolute entry path, `span.file` is absolute; a macro that returns
        # its length must not be replayed in a directory of another length.
        a, b = self.copies()
        for d in (a, b):
            write(os.path.join(d, "src", "flen.charmi"), FLEN)
        outs = []
        for d in (a, b):
            r, _ = self.compile(["run", os.path.join(d, "src", "flen.charmi")], cwd=d)
            outs.append(r.stdout.decode())
            self.assertEqual(r.stdout.decode(), f"len {len(os.path.join(d, 'src', 'flen.charmi'))}\n", r.show())
        self.assertNotEqual(outs[0], outs[1])


class PhaseTimesTests(CacheCase):
    """`CHARMI_PHASE_TIMES` splits the front end: every file lexed and parsed counts in `parsed_files`
    and its time in `stage_parse`, whichever stage parsed it (an imported module is parsed during `resolve`)."""

    def times(self, args: list[str], extra_env: dict[str, str] | None = None) -> dict:
        path = os.path.join(self.tmp, "times.jsonl")
        if os.path.exists(path):
            os.remove(path)
        r = self.run_charmc(args, extra_env={"CHARMI_PHASE_TIMES": path, **(extra_env or {})})
        self.assertEqual(r.status, 0, r.show())
        with open(path, encoding="utf-8") as f:
            lines = f.read().splitlines()
        self.assertEqual(len(lines), 1, lines)
        return json.loads(lines[0])

    def loaded_sources(self, args: list[str]) -> list[str]:
        """The `.charmi` files `charmc check ARGS` loads, from its depfile: the program's own and the std modules
        every program loads (std.meta, for derived `deinit`s, and its imports)."""
        deps = os.path.join(self.tmp, "loaded.d")
        r = self.run_charmc(["check", *args, "--no-cache", f"--emit-deps={deps}"])
        self.assertEqual(r.status, 0, r.show())
        with open(deps, encoding="utf-8") as f:
            words = f.read().replace("\\\n", " ").split()
        return sorted({w for w in words[1:] if w.endswith(".charmi")})

    def test_a_lone_file_parses_once(self) -> None:
        lone = os.path.join(self.tmp, "lone.charmi")
        write(lone, "pub fn main() void {}\n")
        loaded = self.loaded_sources([lone])
        self.assertIn(lone, loaded)
        rec = self.times(["check", lone, "--no-cache"])
        # every loaded file once: the lone file and the implicit std modules
        self.assertEqual(rec["counters"].get("parsed_files"), len(loaded), (rec, loaded))
        self.assertGreater(rec["stages"]["stage_parse"], 0.0, rec)

    def test_imported_modules_count_as_parse_not_resolve(self) -> None:
        loaded = self.loaded_sources(["src/main.charmi"])
        cold = self.times(["check", "src/main.charmi"])
        # main, util (src/) and helper (extra/), each once, besides the implicit std modules
        own = [f for f in loaded if not os.path.isabs(f) or f.startswith(self.pkg)]
        self.assertEqual(len(own), 3, loaded)
        self.assertEqual(cold["counters"].get("parsed_files"), len(loaded), (cold, loaded))
        self.assertEqual(cold["counters"].get("build_misses"), 1, cold)
        stages = cold["stages"]
        self.assertGreater(stages["stage_parse"], 0.0, cold)
        self.assertGreaterEqual(stages["stage_resolve"], 0.0, cold)
        warm = self.times(["check", "src/main.charmi"])
        self.assertEqual(warm["counters"].get("build_hits"), 1, warm)
        self.assertNotIn("parsed_files", warm["counters"], "a hit parses nothing")


class TimingsTests(CacheCase):
    """`--timings` (docs/tooling.md "Where the time goes"): the table on stderr; rows are counted, durations never
    compared."""

    def test_timings_table(self) -> None:
        r = self.run_charmc(["check", "src/main.charmi", "--no-cache", "--timings"])
        self.assertEqual(r.status, 0, r.show())
        err = r.stderr.decode()
        lines = err.splitlines()
        self.assertIn("timings (wall clock):", lines, err)
        start = lines.index("timings (wall clock):") + 1
        stages = []
        for line in lines[start:]:
            if not line.startswith("  ") or line.startswith("    ") or line.endswith(":"):
                break
            stages.append(line.split()[0])
        for stage in ("parse", "resolve", "sema", "total"):
            self.assertIn(stage, stages, err)
        self.assertEqual(stages[-1], "total", err)
        for title in ("  sema, by step:", "  sema, the slowest function bodies (with what they check on demand):"):
            self.assertIn(title, lines, err)
        steps = lines.index("  sema, by step:") + 1
        self.assertEqual([ln.split()[0] for ln in lines[steps:steps + 7]],
                         ["module", "items", "constants", "signatures", "generic", "bodies", "used"], err)

    def test_env_scope_walks_grow_linearly(self) -> None:
        """Regression guard (lane check-perf): sema's walks of a scope's comptime entries visit that scope's entries,
        not every entry of the program, so doubling the generic instances about doubles the visits (a scan of
        every entry per walk quadruples them)."""
        def visits(n: int) -> int:
            src = os.path.join(self.tmp, f"gen{n}.charmi")
            fns = "".join(f"fn gen{i}(comptime T: type, x: T) T {{ x }}\n" for i in range(n))
            calls = "".join(f"    let _ = gen{i}(u32, {i})\n    let _ = gen{i}(u64, {i})\n" for i in range(n))
            write(src, fns + "pub fn main() void {\n" + calls + "}\n")
            return PhaseTimesTests.times(self, ["check", src, "--no-cache"])["counters"].get("env_scope_visits", 0)
        small, big = visits(40), visits(80)
        self.assertGreater(small, 0)
        self.assertLess(big, 3 * small, (small, big))

    def test_comptime_loop_reuses_instance_of_large_value(self) -> None:
        """Regression guard (lane comptime-mem): a comptime loop that passes the same large value to a `comptime`
        parameter on every iteration reuses the instance the first iteration made: it neither freezes a copy of
        the value nor keeps its instance key per iteration.  Each copy was ~10 MB for a 1 MB value (Tuff's
        `loot_table` generator passes its 1.5 MB `Env` thousands of times and was killed at 8 GB).  The frozen
        copies are value cells: their peak must not grow with the iterations."""
        def peak_cells(calls: int) -> int:
            src = os.path.join(self.tmp, f"loop{calls}.charmi")
            write(src, "const Env = struct { pub big: [65536]u32, pub k: usize }\n"
                  "fn look(comptime e: Env, i: usize) usize { (*(e.big.get(i) ?? &0)) as usize +% e.k }\n"
                  "fn run(comptime n: usize) usize {\n    comptime {\n"
                  "        let e = Env { big: [7u32] ** 65536, k: 1 }\n"
                  "        var acc: usize = 0\n        var i: usize = 0\n"
                  "        while i < n {\n            acc +%= look(e, i)\n            i +%= 1\n        }\n"
                  "        acc\n    }\n}\n"
                  f"const R: usize = run({calls})\npub fn main() void {{ _ = R }}\n")
            return PhaseTimesTests.times(self, ["check", src, "--no-cache"])["counters"].get("ct_peak_cells", 0)
        few, many = peak_cells(2), peak_cells(12)
        self.assertGreater(few, 0)
        # one copy of the value is 65,537 cells; ten more iterations made ten more copies
        self.assertLess(many - few, 65_536, (few, many))

    def test_comptime_fold_of_distinct_values_keeps_no_copies(self) -> None:
        """Regression guard (lane comptime-mem-2, decision comptime-value-params): a comptime fold that passes a
        growing table through a helper (`add(comptime t: Table, comptime i: usize) Table`, its body one `comptime`
        block) calls one erased instance that takes the table as a parameter of comptime code.  An instance per
        call froze a copy of the table and keyed it by its canonical text each time (Tuff's split `loot_table`
        generator, ~1,200 calls, past 8 GB).  The split fold peaks like the same fold written in one body, and its
        key bytes do not grow with the calls."""
        step = "        var u = t\n        u.cells[i % 4096] = i.truncate(u32)\n        u.n +%= 1\n"

        def counters(calls: int, split: bool) -> dict:
            src = os.path.join(self.tmp, f"fold{calls}{split}.charmi")
            body = "            t = add(t, i)\n" if split else step.replace("        ", "            ") + "            t = u\n"
            write(src, "const Table = struct { pub cells: [4096]u32, pub n: usize }\n"
                  "fn add(comptime t: Table, comptime i: usize) Table {\n    comptime {\n" + step + "        u\n    }\n}\n"
                  "fn run(comptime n: usize) usize {\n    comptime {\n"
                  "        var t = Table { cells: [0u32] ** 4096, n: 0 }\n        var i: usize = 0\n"
                  "        while i < n {\n" + body + "            i +%= 1\n        }\n"
                  "        t.n\n    }\n}\n"
                  f"const R: usize = run({calls})\npub fn main() void {{ _ = R }}\n")
            return PhaseTimesTests.times(self, ["check", src, "--no-cache"])["counters"]
        few, many, one_body = counters(100, True), counters(1000, True), counters(1000, False)
        # one table is 4,097 cells; an instance per call kept a frozen copy of each
        self.assertLess(many["ct_peak_cells"], one_body["ct_peak_cells"] + 10 * 4097, (many, one_body))
        self.assertLess(many.get("ct_canon_bytes", 0), 2 * few.get("ct_canon_bytes", 0) + 4096, (few, many))

    def test_sql_query_memo_keys_stay_small(self) -> None:
        """Regression guard (lane sql-check-perf): the typed-SQL checker passes its `Parser` (whose tokens hold
        comptime-only `TokenTree`s, but no `type`) through many small helpers.  Those calls are not memoized, so no
        call encodes the whole parser and schema as a key: the canonical-text bytes do not grow with the number of
        queries (memoizing them encoded ~50 KB per `tok(p)` call, about 7 MB per query)."""
        def canon_bytes(queries: int) -> int:
            src = os.path.join(self.tmp, f"sql{queries}.charmi")
            fields = "".join(f"    pub c{c}: ?[]u8,\n" for c in range(20))
            reads = "".join(f"    let r{q} = db.query_as(Row, {{ SELECT id, c0 FROM items WHERE id > {q} }})?\n"
                            f"    r{q}.deinit()\n" for q in range(queries))
            write(src, "import std.db.orm\nimport std.db.sqlite\nimport std.str.String\n"
                  f"const Item = struct {{\n    @orm.primary_key pub id: i64,\n{fields}}}\n"
                  "const Db = orm.Database(struct { pub items: Item }, sqlite.Driver)\n"
                  "const Row = struct { pub id: i64, pub c0: ?String }\n"
                  f"pub fn read(db: &mut Db) !void {{\n{reads}    Ok()\n}}\npub fn main() void {{}}\n")
            return PhaseTimesTests.times(self, ["check", src, "--no-cache"])["counters"].get("ct_canon_bytes", 0)
        one, four = canon_bytes(1), canon_bytes(4)
        self.assertGreater(one, 0)
        # about 0.1 MB a query is its instances (row checks, the Query struct); the parser keys were ~7 MB a query
        self.assertLess(four - one, 3 * 250_000, (one, four))


class CacheCommandTests(CacheCase):
    def test_dir(self) -> None:
        r = self.run_charmc(["cache", "dir"])
        self.assertEqual((r.status, r.stdout.decode()), (0, os.path.join(self.xdg, "charmi") + "\n"), r.show())

    def test_stats(self) -> None:
        args, outs = self.build_args()
        self.run_charmc(args, outs)
        r = self.run_charmc(["cache", "stats"])
        self.assertEqual(r.status, 0, r.show())
        lines = {ln.split()[0]: ln.split() for ln in r.stdout.decode().splitlines() if ln.split()}
        self.assertIn("cache", lines, r.show())
        self.assertIn(os.path.join(self.xdg, "charmi"), r.stdout.decode())
        for ns in NAMESPACES:
            want = entries(self.xdg, (ns,))
            self.assertIn(ns, lines, r.show())
            self.assertEqual(int(lines[ns][1]), len(want), f"{ns} files\n{r.show()}")
            self.assertEqual(int(lines[ns][3]), sum(s for _i, s, _m in want.values()), f"{ns} bytes\n{r.show()}")

    def test_clean_dry_run(self) -> None:
        args, outs = self.build_args()
        self.run_charmc(args, outs)
        before = entries(self.xdg)
        self.assertGreater(len(before), 0)
        r = self.run_charmc(["cache", "clean", "--dry-run"])
        self.assertEqual(r.status, 0, r.show())
        self.assertRegex(r.stdout.decode(), r"^would remove \d+ files \(", r.show())
        self.assertEqual(entries(self.xdg), before, "`cache clean --dry-run` removed entries")
        bad = self.run_charmc(["cache", "clean", "--bogus"])
        self.assertEqual(bad.status, 2, bad.show())

    def test_stats_says_why_a_cache_is_not_used(self) -> None:
        root = os.path.join(self.xdg, "charmi")
        os.mkdir(root)
        os.chmod(root, 0o777)
        os.symlink(root, os.path.join(self.tmp, "link"))
        # A symlink to a world-writable directory is ignored: stats says why.
        os.makedirs(os.path.join(self.tmp, "x2"))
        os.symlink(root, os.path.join(self.tmp, "x2", "charmi"))
        r = self.run_charmc(["cache", "stats"], extra_env={"XDG_CACHE_HOME": os.path.join(self.tmp, "x2")})
        self.assertIn(b"(not used: it is a symlink to a group- or world-writable directory)", r.stdout, r.show())

    def test_clean(self) -> None:
        args, outs = self.build_args()
        self.run_charmc(args, outs)
        n = len(entries(self.xdg))
        self.assertGreater(n, 0)
        marker = os.path.join(self.xdg, "charmi", "pkg", "marker")
        write(marker, "kept")
        r = self.run_charmc(["cache", "clean"])
        self.assertEqual(r.status, 0, r.show())
        self.assertTrue(r.stdout.decode().startswith("removed "), r.show())
        self.assertRegex(r.stdout.decode(), r"^removed \d+ files \([\d.]+ (bytes|KiB|MiB)\) from ", r.show())
        self.assertEqual(entries(self.xdg), {}, "entries left after `cache clean`")
        self.assertTrue(os.path.exists(marker), "`cache clean` removed the package cache")
        # The next build is a miss and stores again.
        r2, o2 = self.compile(args, outs)
        self.assertOutcome(o2, "miss", "the build after `cache clean`", r2)
        self.assertEqual(self.run_prog(), EXPECTED)

    def test_misuse(self) -> None:
        for a in (["cache"], ["cache", "frob"], ["cache", "dir", "x"]):
            r = self.run_charmc(a)
            self.assertEqual(r.status, 2, r.show())
            self.assertIn(b"usage:", r.stderr, r.show())


class ExplainTests(CacheCase):
    """``--explain-cache``: one ``cache: PATH: ...`` line on stderr
    per lookup and per store, and nothing else changes."""

    def explained(self, args: list[str], outputs: tuple[str, ...] = (), extra_env: dict[str, str] | None = None,
                  cwd: str | None = None) -> tuple[Result, list[str]]:
        r = self.run_charmc(args + ["--explain-cache"], outputs, extra_env, cwd)
        lines = [ln for ln in r.stderr.decode().splitlines() if ln.startswith("cache: ")]
        return r, lines

    def test_miss_store_hit(self) -> None:
        args, outs = self.build_args()
        r1, l1 = self.explained(args, outs)
        self.assertEqual(r1.status, 0, r1.show())
        self.assertEqual(l1, ["cache: src/main.charmi: miss: no entry (the first compile with this compiler, these "
                              "flags and this environment)", "cache: src/main.charmi: stored"], r1.show())
        r2, l2 = self.explained(args, outs)
        self.assertEqual(l2, ["cache: src/main.charmi: hit"], r2.show())
        # The flag adds its lines and changes nothing else.
        plain = self.run_charmc(args, outs)
        stripped = b"".join(ln for ln in r2.stderr.splitlines(keepends=True) if not ln.startswith(b"cache: "))
        self.assertEqual((r2.status, r2.stdout, stripped, r2.files),
                         (plain.status, plain.stdout, plain.stderr, plain.files))

    def test_names_the_changed_file(self) -> None:
        args = ["check", "src/main.charmi"]
        self.explained(args)
        write(os.path.join(self.pkg, "src", "util.charmi"), "pub fn value() i32 { 42 }\n")
        r, lines = self.explained(args)
        self.assertIn("cache: src/main.charmi: miss: the file `src/util.charmi` changed", lines, r.show())

    def test_names_a_new_module(self) -> None:
        args = ["check", "src/main.charmi"]
        self.explained(args)
        write(os.path.join(self.pkg, "src", "added.charmi"), "pub fn f() {}\n")
        r, lines = self.explained(args)
        self.assertTrue(any(ln.startswith("cache: src/main.charmi: miss: ") and "`src`" in ln for ln in lines),
                        r.show())

    def test_says_why_the_cache_is_not_used(self) -> None:
        args = ["check", "src/main.charmi"]
        for flags, env, want in (
                (["--no-cache"], None, "not used: --no-cache"),
                ([], {"CHARMI_NO_CACHE": "true"}, "not used: CHARMI_NO_CACHE is set"),
                ([], {"CHARMI_CACHE_ONLY": "obj"}, "not used: CHARMI_CACHE_ONLY leaves out `build`")):
            r, lines = self.explained(args + flags, extra_env=env)
            self.assertEqual(lines, ["cache: src/main.charmi: " + want], r.show())

    def test_says_a_limit_is_not_a_size(self) -> None:
        r, lines = self.explained(["check", "src/main.charmi"], extra_env={"CHARMI_CACHE_MAX": "lots"})
        self.assertIn("cache: src/main.charmi: CHARMI_CACHE_MAX=`lots` is not a size (a number with K, M or G, as "
                      "`500M` or `1.5G`; 0 for none), so the default", lines, r.show())

    def test_says_what_an_entry_is_pinned_to(self) -> None:
        # An absolute entry path pins the entry to the package root (`span.file`): another copy is told so.
        a = os.path.join(self.tmp, "a", "pkg")
        b = os.path.join(self.tmp, "b", "pkg")
        for d in (a, b):
            shutil.copytree(self.pkg, d)
        ra, la = self.explained(["check", os.path.join(a, "src", "main.charmi")], cwd=a)
        self.assertTrue(any(ln.endswith(": stored, pinned to the package root (what it wrote or read names them)")
                            for ln in la), ra.show())
        rb, lb = self.explained(["check", os.path.join(b, "src", "main.charmi")], cwd=b)
        self.assertTrue(any("miss: the entry is pinned to the package root of another directory" in ln
                            for ln in lb), rb.show())


class SwitchAndSizeTests(CacheCase):
    """``CHARMI_NO_CACHE`` reads as a switch; ``CHARMI_CACHE_MAX``
    takes decimals."""

    def test_no_cache_spellings(self) -> None:
        args = ["check", "src/main.charmi"]
        for v in ("true", "YES", "on"):
            self.run_charmc(args, extra_env={"CHARMI_NO_CACHE": v})
            self.assertEqual(all_files(self.xdg, ("build",)), [], f"CHARMI_NO_CACHE={v} stored an entry")
        for v in ("0", "false", "off", ""):
            shutil.rmtree(os.path.join(self.xdg, "charmi"), True)
            self.run_charmc(args, extra_env={"CHARMI_NO_CACHE": v})
            self.assertNotEqual(all_files(self.xdg, ("build",)), [], f"CHARMI_NO_CACHE={v!r} stored nothing")

    def test_decimal_limit(self) -> None:
        r = self.run_charmc(["cache", "stats"], extra_env={"CHARMI_CACHE_MAX": "1.5K"})
        self.assertIn(b"limit: 1536 bytes", r.stdout, r.show())

    def test_default_limit(self) -> None:
        # 1 GiB, shared by every build on a busy machine, evicted a large package's `check` pack between two of its
        # own edits (module-store-3): the default is 10 GiB.
        r = self.run_charmc(["cache", "stats"])
        self.assertIn(b"limit: 10737418240 bytes (10 GiB)", r.stdout, r.show())


class PackageRootKeyTests(CacheCase):
    """BC2 (6),: `build` with no FILE is one entry from the package
    root and from a directory below it."""

    def test_build_without_file_hits_from_a_subdirectory(self) -> None:
        r1, o1 = self.compile(["build"])
        self.assertOutcome(o1, "miss", "`build` in the package root", r1)
        r2, o2 = self.compile(["build"], cwd=os.path.join(self.pkg, "src"))
        self.assertOutcome(o2, "hit", "`build` in src/", r2)


class PinTests(CacheCase):
    """BC2 (7),: a pinned entry holds only to the anchors its output
    names."""

    def test_pinned_entry_hits_under_another_home(self) -> None:
        # The entry names the package root (an absolute entry path), not $HOME (outside it): another $HOME hits.
        home = os.path.join(self.tmp, "home")
        os.mkdir(home)
        args = ["check", os.path.join(self.pkg, "src", "main.charmi")]
        r1, o1 = self.compile(args)
        self.assertOutcome(o1, "miss", "first compile", r1)
        r2, o2 = self.compile(args, extra_env={"HOME": home})
        self.assertOutcome(o2, "hit", "the same package under another $HOME", r2)
        self.assertSameResult(r1, r2, "another $HOME")


def host_llvm_libc() -> str | None:
    """The host's LLVM-libc directory ($CHARMI_LLVM_LIBC, else the newest
    complete entry of the libc cache), or None."""
    if sys.platform != "linux" or os.uname().machine != "x86_64":
        return None
    given = os.environ.get("CHARMI_LLVM_LIBC", "")
    if given:
        return given if os.path.isfile(os.path.join(given, "lib", "libc.a")) else None
    root = os.environ["CHARMI_LLVM_LIBC_CACHE"]
    if not os.path.isdir(root):
        return None
    found = [os.path.join(root, d) for d in sorted(os.listdir(root))
             if "-x86_64-" in d and os.path.isfile(os.path.join(root, d, "COMPLETE"))
             # the vendored entries (openssl-, awslc-, sqlite-) share the cache: only an LLVM-libc has libc.a
             and os.path.isfile(os.path.join(root, d, "lib", "libc.a"))]
    return found[-1] if found else None


class StaticBuildTests(CacheCase):
    """BC3,: a `--static` build is one entry whose log holds the
    LLVM-libc archives it linked."""

    def setUp(self) -> None:
        super().setUp()
        libc = host_llvm_libc()
        if libc is None:
            self.skipTest("no x86-64 LLVM-libc on this host (`uv run python tools/llvm_libc_build.py`)")
        self.libc = os.path.join(self.tmp, "libc")
        shutil.copytree(libc, self.libc)
        self.no_openssl = {"CHARMI_OPENSSL": os.path.join(self.tmp, "none")}
        self.prog = os.path.join(self.out, "prog")
        self.args = ["build", "src/main.charmi", "-o", self.prog, "--static", "--llvm-libc", self.libc]

    def static_build(self, args: list[str] | None = None) -> tuple[Result, str]:
        return self.compile(args or self.args, (self.prog,), self.no_openssl)

    def test_static_build_is_stored_and_hits(self) -> None:
        r1, o1 = self.static_build()
        self.assertOutcome(o1, "miss", "the first static build", r1)
        self.assertEqual(r1.status, 0, r1.show())
        self.assertEqual(self.run_prog(), EXPECTED)
        self.assertTrue(entries(self.xdg, ("build",)), "a static build stored no `build` entry")
        r2, o2 = self.static_build()
        self.assertOutcome(o2, "hit", "the second static build", r2)
        self.assertSameResult(r1, r2, "a static build and its hit")
        self.assertEqual(self.run_prog(), EXPECTED)

    def test_static_and_dynamic_are_separate_entries(self) -> None:
        r1, o1 = self.static_build()
        self.assertOutcome(o1, "miss", "static", r1)
        dyn = ["build", "src/main.charmi", "-o", self.prog]
        r2, o2 = self.compile(dyn, (self.prog,))
        self.assertOutcome(o2, "miss", "the dynamic build after the static one", r2)

    def test_a_changed_archive_misses_and_is_named(self) -> None:
        self.static_build()
        # An empty archive in place of libm.a: valid, and nothing of this program is in it.
        with open(os.path.join(self.libc, "lib", "libm.a"), "wb") as f:
            f.write(b"!<arch>\n")
        r = self.run_charmc(self.args + ["--explain-cache"], (self.prog,), self.no_openssl)
        lines = [ln for ln in r.stderr.decode().splitlines() if ln.startswith("cache: ")]
        self.assertEqual(r.status, 0, r.show())
        self.assertTrue(any("miss: the file `" in ln and ln.endswith("lib/libm.a` changed") for ln in lines),
                        r.show())
        self.assertEqual(self.run_prog(), EXPECTED)

    def test_touching_an_archive_hits(self) -> None:
        self.static_build()
        os.utime(os.path.join(self.libc, "lib", "libc.a"), (1, 1))
        r, o = self.static_build()
        self.assertOutcome(o, "hit", "a static build after touching libc.a", r)

    def test_another_libc_directory_misses(self) -> None:
        self.static_build()
        other = os.path.join(self.tmp, "libc2")
        shutil.copytree(self.libc, other)
        args = self.args[:-1] + [other]
        r, o = self.static_build(args)
        self.assertOutcome(o, "miss", "a static build against another directory", r)

    def test_a_failed_static_link_stores_nothing(self) -> None:
        write(os.path.join(self.pkg, "src", "util.charmi"),
              'extern "c" {\n    fn no_such_function_anywhere() i32\n}\n\n'
              "pub fn value() i32 { unsafe { no_such_function_anywhere() } }\n")
        before = entries(self.xdg, ("build",))
        r, _ = self.static_build()
        self.assertNotEqual(r.status, 0, r.show())
        self.assertEqual(entries(self.xdg, ("build",)), before, "a failed static build stored a `build` entry")


if __name__ == "__main__":
    unittest.main()
