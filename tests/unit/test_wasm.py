"""WebAssembly: the wasm32-wasi target and the wasm bootstrap (docs/checklists/wasm.md)
.

Everything here needs LLVM-libc for wasm32 (``tools/llvm_libc_wasm_build.py``; a test without it
is skipped with a printed reason).  A module runs under ``$CHARMI_WASM_RUNNER``
(a command prefix, e.g. ``wasmtime run --dir . --dir /``), else wasmtime on
PATH, else the bootstrap's own interpreter (bootstrap/wasm.c, built once with
``cc``): the corpus then exercises the trust root of the wasm bootstrap too.

* TripleTests: the spellings of the target, `target_supported`, the LLVM triple.
* LayoutTests: charmc's data-layout table (targets.data_layout) is
  LLVM's, for every supported triple (needs a clang of LLVM 22 or later).
* FactsTests: std/sys/wasi.charmi's constants and charmc's fixed WASI C facts
  are the SDK's headers' values.
* BuildTests: a hello world with arguments, the environment and a file runs;
  calling into std.thread for wasm is F0204 at the call, importing it alone is not; a `usize` crosses the C
  boundary as `size_t` (saturated); the module needs nothing but WASI.
* InterpTests: bootstrap/wasm.c builds warning-free and runs a small Charmi
  program like wasmtime does.
* SeedTests: the wasm seed (third_party/deps.toml `seed`) matches its manifest; the seed builds a
  program for the host and checks its own commit's charmc;
  `tools/wasm_seed.py --check` reproduces it while charmc/ and std/ are the
  seed's commit's; HEAD's seed entry point type-checks for wasm32-wasi.
* SeedStackTests (the `cross` stage): the static stack bound of charmc's wasm
  entry point (P0202) stays within STACK_BUDGET.
* WasmCorpusTests (the `cross` stage; the unit stage skips it with
  CHARMI_CROSS=skip): every tests/run program that does not keep itself off
  wasm (`// run-hosts:` without `wasm32` / `wasi`) builds for
  wasm32-wasi and runs with the expected output and exit status; a program
  that reaches a module WASI cannot back (F0204) is skipped.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor

import cbuild
import llvm_libc_wasm_build
import staticlink
import targets
import wasm_seed
from tests import compiler, stdgraph
from tests.procs import corpus_slice, corpus_wide, full_tier, scaled, workers
from tests.run_tests import parse_expectations
from tests.stdgraph import reaches

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
TRIPLE = "wasm32-wasi"


def wasm_libc() -> str | None:
    d = llvm_libc_wasm_build.find_wasm_libc()
    return d if d else None


def find_wasm_ld() -> list[str] | None:
    wld = shutil.which("wasm-ld")
    if wld:
        return [wld]
    zig = shutil.which("zig")
    if zig:
        return [zig, "wasm-ld"]
    return None


_interp_lock = threading.Lock()
_interp_path: list[str] = []


def interpreter() -> str:
    """bootstrap/wasm.c, built once per process."""
    with _interp_lock:
        if _interp_path:
            return _interp_path[0]
        out = os.path.join(tempfile.mkdtemp(prefix="charmi-wasm-interp-"), "wasm")
        cc = os.environ.get("CC", "cc")
        subprocess.run([cc, "-std=c99", "-O2", "-o", out, os.path.join(REPO, "bootstrap", "wasm.c")], check=True,
                       timeout=scaled(300))
        _interp_path.append(out)
        return out


def runner(dirs: list[str]) -> list[str]:
    """The argv prefix that runs a module with `dirs` preopened (as themselves)."""
    given = os.environ.get("CHARMI_WASM_RUNNER", "")
    if given:
        return given.split()
    wt = shutil.which("wasmtime")
    if wt is not None:
        out = [wt, "run"]
        for d in dirs:
            out += ["--dir", d]
        return out
    out = [interpreter()]
    for d in dirs:
        out += ["--dir", d]
    return out


KILLED_STATUSES = (-9, 137)  # SIGKILL, as Popen and as a shell report it: the memory guard


def charmc(args: list[str], cwd: str | None = None, env: dict[str, str] | None = None,
           timeout: float = 600, slot: bool = False) -> subprocess.CompletedProcess:
    """charmc with `args`; `slot`: behind tools/coord/charmc-slot, which bounds the concurrent -O2 builds."""
    wrap = [os.path.join(REPO, "tools", "coord", "charmc-slot")] if slot else []
    return subprocess.run(wrap + compiler.command() + args, capture_output=True, text=True, cwd=cwd, env=env,
                          timeout=scaled(timeout))


def build(src: str, out: str, extra: list[str] | None = None) -> subprocess.CompletedProcess:
    return charmc(["build", src, "--target", TRIPLE, "-o", out, "--error-format=short"] + (extra or []))


def run_module(wasm: str, args: list[str], cwd: str, env: dict[str, str] | None = None, stdin: str = "",
               timeout: float = 120) -> subprocess.CompletedProcess:
    # The module's current directory, preopened as `.` (relative paths), and /tmp, where the corpus puts its
    # scratch files.
    argv = runner([".", "/tmp"])
    if os.path.basename(argv[0]) == "wasmtime":
        for k, v in (env or {}).items():
            argv += ["--env", f"{k}={v}"]
    elif os.path.basename(argv[0]) == "wasm":
        for k, v in (env or {}).items():
            argv += ["--env", f"{k}={v}"]
    return subprocess.run(argv + [wasm] + args, input=stdin, capture_output=True, text=True, cwd=cwd,
                          timeout=scaled(timeout))


def need_wasm_libc(t: unittest.TestCase) -> None:
    if wasm_libc() is None:
        print("skip: no LLVM-libc for wasm32 (build with `uv run --group libcbuild python tools/deps.py build llvm-libc-wasm`)",
              file=sys.stderr)
        t.skipTest("no LLVM-libc for wasm32")


class TripleTests(unittest.TestCase):
    def test_spellings(self):
        for text in ("wasm32-wasi", "wasm32-wasip1", "wasm32-unknown-wasi", "wasm32-unknown-wasip1"):
            t = targets.parse_triple(text)
            self.assertEqual((t.arch, t.os), ("wasm32", "wasi"), text)
            self.assertTrue(targets.target_supported(text), text)
            self.assertEqual(targets.llvm_triple(text), "wasm32-unknown-wasip1")
        for text in ("wasm32-wasip2", "wasm64-wasi", "wasm32-unknown-unknown", "wasm32-wasi-gnu"):
            self.assertFalse(targets.target_supported(text), text)

    def test_unsupported_wasm_triple_suggests_wasm32_wasi(self):
        # F0204 for a wasm triple std does not support, with a did-you-mean (refused before any link: no SDK).
        with tempfile.TemporaryDirectory() as tmp:
            src = os.path.join(tmp, "m.charmi")
            with open(src, "w", encoding="utf-8") as f:
                f.write("import std.process\n\npub fn main() void { process.exit(0) }\n")
            for text in ("wasm32-wasip2", "wasm32-unknown-unknown"):
                r = charmc(["build", src, "--target", text, "-o", os.path.join(tmp, "m")], cwd=tmp)
                out = r.stdout + r.stderr
                self.assertNotEqual(r.returncode, 0, out)
                self.assertIn("F0204", out)
                self.assertIn(f"the standard library does not support the target `{text}`", out)
                self.assertIn("did you mean `--target wasm32-wasi`? (WASI preview 1)", out)


# targets.data_layout (charmc/src/build/targets.charmi), the table it keeps.
LAYOUTS = {
    "x86_64-unknown-linux-gnu": "e-m:e-p270:32:32-p271:32:32-p272:64:64-i64:64-i128:128-f80:128-n8:16:32:64-S128",
    "aarch64-unknown-linux-gnu":
        "e-m:e-p270:32:32-p271:32:32-p272:64:64-i8:8:32-i16:16:32-i64:64-i128:128-n32:64-S128-Fn32",
    "arm64-apple-macosx11.0.0": "e-m:o-p270:32:32-p271:32:32-p272:64:64-i64:64-i128:128-n32:64-S128-Fn32",
    "wasm32-unknown-wasip1": "e-m:e-p:32:32-p10:8:8-p20:8:8-i64:64-i128:128-n32:64-S128-ni:1:10:20",
}


def clang22() -> str | None:
    """A clang of LLVM 22 or later (the layouts are LLVM 22's)."""
    for c in (os.environ.get("CLANG", ""), "clang-22", "clang"):
        if c and shutil.which(c):
            v = subprocess.run([c, "--version"], capture_output=True, text=True).stdout
            m = re.search(r"clang version (\d+)", v)
            if m and int(m.group(1)) >= 22:
                return c
    return None


class LayoutTests(unittest.TestCase):
    def test_table_is_llvms(self):
        cc = clang22()
        if cc is None:
            self.skipTest("no clang of LLVM 22 or later")
        src = os.path.join(REPO, "charmc", "src", "build", "targets.charmi")
        with open(src, encoding="utf-8") as f:
            text = f.read()
        for triple, want in LAYOUTS.items():
            self.assertIn('"' + want + '"', text, triple)
            p = subprocess.run([cc, "--target=" + triple, "-S", "-emit-llvm", "-x", "c", "/dev/null", "-o", "-"],
                               capture_output=True, text=True, timeout=scaled(60))
            m = re.search(r'target datalayout = "([^"]*)"', p.stdout)
            self.assertIsNotNone(m, p.stderr)
            self.assertEqual(m.group(1), want, triple)


FACTS_C = r"""
#define _GNU_SOURCE 1
#include <stdio.h>
#include <stddef.h>
#include <errno.h>
#include <fcntl.h>
#include <dirent.h>
#include <sys/stat.h>
#include <pthread.h>
#include <unistd.h>
#define P(n, v) printf("%s %ld\n", n, (long)(v));
int main(void) {
    P("O_RDONLY", O_RDONLY) P("O_WRONLY", O_WRONLY) P("O_RDWR", O_RDWR) P("O_CREAT", O_CREAT) P("O_EXCL", O_EXCL)
    P("O_TRUNC", O_TRUNC) P("O_APPEND", O_APPEND) P("O_NONBLOCK", O_NONBLOCK) P("F_GETFL", F_GETFL)
    P("F_SETFL", F_SETFL) P("DIRENT_TYPE", offsetof(struct dirent, d_type))
    P("DIRENT_NAME", offsetof(struct dirent, d_name)) P("DT_DIR", DT_DIR) P("DT_REG", DT_REG) P("DT_LNK", DT_LNK)
    P("EPERM", EPERM) P("ENOENT", ENOENT) P("ESRCH", ESRCH) P("EINTR", EINTR) P("EIO", EIO) P("EBADF", EBADF)
    P("ECHILD", ECHILD) P("ENOMEM", ENOMEM) P("EACCES", EACCES) P("EBUSY", EBUSY) P("EEXIST", EEXIST)
    P("EXDEV", EXDEV) P("ENOTDIR", ENOTDIR) P("EISDIR", EISDIR) P("EINVAL", EINVAL) P("ENFILE", ENFILE)
    P("EMFILE", EMFILE) P("ETXTBSY", ETXTBSY) P("ENOSPC", ENOSPC) P("EROFS", EROFS) P("EPIPE", EPIPE)
    P("EAGAIN", EAGAIN) P("ENAMETOOLONG", ENAMETOOLONG) P("ENOTEMPTY", ENOTEMPTY) P("EDQUOT", EDQUOT)
    P("ENOSYS", ENOSYS) P("EINPROGRESS", EINPROGRESS) P("ECONNREFUSED", ECONNREFUSED)
    P("ECONNRESET", ECONNRESET) P("EADDRINUSE", EADDRINUSE) P("EADDRNOTAVAIL", EADDRNOTAVAIL)
    P("ENOTCONN", ENOTCONN) P("ETIMEDOUT", ETIMEDOUT)
    P("layout0", offsetof(struct stat, st_mode)) P("layout1", offsetof(struct stat, st_size))
    P("layout2", offsetof(struct stat, st_mtim.tv_sec)) P("layout3", offsetof(struct stat, st_mtim.tv_nsec))
    P("layout4", sizeof(pthread_mutex_t)) P("layout5", sizeof(pthread_cond_t))
    return 0;
}
"""


class FactsTests(unittest.TestCase):
    def test_wasi_constants_match_llvm_libc_wasm_headers(self):
        need_wasm_libc(self)
        wld = find_wasm_ld()
        if wld is None:
            self.skipTest("no wasm-ld or zig on PATH")
        libc = wasm_libc()
        clang = cbuild.find_clang()
        res_inc = os.path.join(cbuild.clang_resource_dir(clang), "include")
        with open(os.path.join(REPO, "std", "sys", "wasi.charmi"), encoding="utf-8") as f:
            std = {m.group(1): int(m.group(2), 0) for m in
                   re.finditer(r"^pub\(package\) const ([A-Z_0-9]+): [a-z0-9]+ = (0x[0-9a-f]+|-?[0-9]+)$", f.read(),
                               re.M)}
        with open(os.path.join(REPO, "charmc", "src", "build", "targets.charmi"), encoding="utf-8") as f:
            m = re.search(r"WASI_C_LAYOUT: \[[_6]\]i64 = \[([0-9, ]+)\]", f.read())
        self.assertIsNotNone(m)
        for k, v in enumerate(m.group(1).split(",")):
            std[f"layout{k}"] = int(v)
        with tempfile.TemporaryDirectory() as tmp:
            src = os.path.join(tmp, "facts.c")
            obj = os.path.join(tmp, "facts.o")
            with open(src, "w", encoding="utf-8") as f:
                f.write(FACTS_C)
            wasm = os.path.join(tmp, "facts.wasm")
            p = subprocess.run([clang, "--target=wasm32-unknown-wasip1", "-O2", "-mbulk-memory",
                                "-nostdinc", "-isystem", res_inc, "-isystem", os.path.join(libc, "include"),
                                "-c", src, "-o", obj],
                               capture_output=True, text=True, timeout=scaled(120))
            self.assertEqual(p.returncode, 0, p.stderr)
            p2 = subprocess.run(wld + ["-m", "wasm32", "--gc-sections",
                                       os.path.join(libc, "lib", "crt1.o"), obj,
                                       os.path.join(libc, "lib", "libc.a"),
                                       os.path.join(libc, "lib", "libm.a"),
                                       os.path.join(libc, "lib", "libclang_rt.builtins-wasm32.a"),
                                       "-o", wasm],
                                capture_output=True, text=True, timeout=scaled(120))
            self.assertEqual(p2.returncode, 0, p2.stderr)
            r = run_module(wasm, [], tmp)
            self.assertEqual(r.returncode, 0, r.stderr)
        seen = 0
        for line in r.stdout.splitlines():
            name, value = line.split()
            with self.subTest(name=name):
                self.assertIn(name, std)
                self.assertEqual(std[name], int(value))
                seen += 1
        self.assertGreater(seen, 50)


HELLO = """\
import std.fs

pub fn main(env: Env) !void {
    errdefer env.finish()
    var out = env.stdout()
    out.print("hello from wasm\\n")?
    var first = true
    for a in env.args() {
        if not first {
            out.print(a)?
            out.print("\\n")?
        }
        first = false
    }
    out.print(env.vars().get("GREETING") ?? "none")?
    out.print("\\n")?
    env.fs().write_file("note.txt", "written by wasm\\n")?
    let back = env.fs().read_file(env.allocator(), "note.txt")?
    let r = out.print(back.as_slice())
    back.deinit()
    r?
    env.finish()
    Ok()
}
"""

# SHA-256 (FIPS 180-4 "abc", split across two updates) and SHA-512 of aws-lc; exit 42 when right.
AWSLC_HASHES = """import std.crypto.hash

pub fn main() i32 {
    var h = hash.Sha256.init()
    h.update("a")
    h.update("bc")
    let d = h.finish()
    let want = "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"
    if d.hex() == want and hash.sha512("abc").as_bytes()[0] == 0xdd { return 42 }
    return 1
}
"""


def seed_std_program(program, std_dir):
    """PROGRAM for the std at STD_DIR (the seed's commit's): `Fs.read_file` took `(path, alloc)` before
    ergo-std-b's `(alloc, path)`.  Drop this once the seed is refreshed past that change."""
    with open(os.path.join(std_dir, "fs.charmi"), encoding="utf-8") as f:
        if "read_file(self: &Self, path: []u8, alloc: Allocator)" not in f.read():
            return program
    return program.replace('read_file(env.allocator(), "note.txt")', 'read_file("note.txt", env.allocator())')


THREADS = """\
import std.thread

pub fn main() void {}
"""

# std.thread reached at run time: F0204 at the call.
AEAD_CIPHERS = """\
import std.collections.List
import std.crypto.aead
import std.crypto.ct
import std.crypto.error.CryptoError
import std.io
import std.mem

fn round_trip(comptime A: aead.Algo, alloc: mem.Allocator) CryptoError!bool {
    let kb: [aead.key_len(A)]u8 = [7u8] ** aead.key_len(A)
    let nb: [aead.nonce_len(A)]u8 = [1u8] ** aead.nonce_len(A)
    let key = aead.Key(A).from_bytes(&kb)?
    defer key.deinit()
    var buf = List(u8).init(alloc)
    defer buf.deinit()
    if buf.extend_from_slice("hello") is Err(_) { return Ok(false) }
    key.seal(aead.Nonce(A).from_wire_unchecked(&nb), "aad", &mut buf)?
    key.open(nb, "aad", &mut buf)?
    Ok(ct.eq(buf.as_slice(), "hello"))
}

pub fn main(env: Env) !void {
    defer env.finish()
    let gcm = round_trip(.Aes256Gcm, env.allocator())?
    let cha = round_trip(.ChaCha20Poly1305, env.allocator())?
    io.println(&mut env.stdout(), "sealed and opened: {} {}", gcm, cha)
}
"""

THREADS_REACHED = """\
import std.thread

fn cores() usize { thread.available_parallelism() }

pub fn main() void {
    let _ = cores()
}
"""


WASM_ENTRY = os.path.join(REPO, "charmc", "src", "main_wasm.charmi")
LOCAL_IMPORT = re.compile(r"^\s*(?:pub\s+)?import\s+([\w.]+)", re.M)
# The std modules the wasm seed's charmc (main_wasm.charmi) may reach, through charmc/src and then std itself.  The seed
# compiles charmc in 4 GiB of wasm32 memory (stage 0 peaked at 2.8 GB), and a module WASI cannot back is F0204:
# a new entry is a deliberate choice (check that the wasm build still fits), a std module that grows an import of one
# of WASM_EXCLUDED fails here, not in the next seed refresh.
WASM_ALLOWED_STD = frozenset((
    "ascii", "awslc", "base64", "bench", "blake2_raw", "collections", "collections.arena", "collections.base",
    "collections.interner", "collections.map", "collections.seq", "collections.small", "collections.sort", "compress.adler32",
    "compress.deflate", "compress.gzip", "compress.inflate", "compress.zip", "compress.zip.write", "compress.zlib", "crypto.algo",
    "crypto.ct", "crypto.error", "crypto.fips", "crypto.hash", "crypto.kdf", "crypto.mac", "crypto.random",
    "crypto.secret", "crypto.sign.ed25519", "embed", "env", "event", "fs", "hash", "hash.crc32", "hash.fxhash",
    "hash.hasher", "hash.siphash", "heap", "heap.cmalloc", "heap.gpa", "io", "json", "json.ct", "json.derive",
    "json.write", "llvm", "llvm.c", "llvm.heavy", "llvm.ir", "llvm.passes", "llvm.target", "math", "math.float",
    "math.libm", "mem", "meta", "meta.annotation", "meta.build", "meta.keypath", "meta.list", "meta.text", "netcap",
    "os", "os.sigcap", "process", "process.pump", "rand", "sim", "str", "str.format", "str.num", "str.parse",
    "str.utf8", "sync", "sync.cancel", "sync.channels", "sync.owned", "sync.wait", "sync.watch", "syntax", "sys",
    "sys.errno_slot", "sys.linux", "sys.macos", "sys.seccomp", "sys.wasi", "target", "testing", "testing.fixtures",
    "testing.fuzz_gen", "testing.fuzz_runner", "testing.snapshot", "time", "time.civil", "time.core", "time.error",
    "time.tz", "time.tzdata", "time.tzif", "toml", "valgrind",
))
WASM_EXCLUDED_STD = ("fiber", "net", "http", "db")


def charmc_file(dotted: str) -> str | None:
    """The charmc/src file of the longest prefix of `dotted` that is a charmc module, else None."""
    parts = dotted.split(".")
    for n in range(len(parts), 0, -1):
        f = os.path.join(REPO, "charmc", "src", *parts[:n]) + ".charmi"
        if os.path.isfile(f):
            return f
    return None


def wasm_std_closure() -> set[str]:
    """The std modules (`json.write`) main_wasm.charmi reaches: its charmc/src imports, then std's own."""
    seen: set[str] = set()
    std_files: set[str] = set()
    todo = [WASM_ENTRY]
    while todo:
        path = todo.pop()
        if path in seen:
            continue
        seen.add(path)
        with open(path, encoding="utf-8") as f:
            for m in LOCAL_IMPORT.finditer(f.read()):
                dotted = m.group(1)
                found = stdgraph.std_file(dotted[4:]) if dotted.startswith("std.") else charmc_file(dotted)
                if found is None:
                    continue
                if dotted.startswith("std."):
                    std_files.add(found)
                else:
                    todo.append(found)
    reached: set[str] = set()
    todo = sorted(std_files)
    while todo:
        path = todo.pop()
        if path not in reached:
            reached.add(path)
            todo.extend(stdgraph._imports(path))
    return {os.path.relpath(p, stdgraph.STD)[: -len(".charmi")].replace(os.sep, ".") for p in reached}


class WasmStdClosureTests(unittest.TestCase):
    """What the wasm seed's charmc may import (no SDK needed: a static walk of the import lines)."""

    def test_closure_stays_within_the_allowed_set(self):
        extra = sorted(wasm_std_closure() - WASM_ALLOWED_STD)
        self.assertEqual(extra, [], "std modules main_wasm.charmi newly reaches: allow them in WASM_ALLOWED_STD "
                                    "after checking the seed's stage-0 memory (tools/ratchet.json limits)")

    def test_fibers_net_http_and_db_are_out(self):
        got = wasm_std_closure()
        for prefix in WASM_EXCLUDED_STD:
            with self.subTest(module=prefix):
                self.assertEqual([m for m in got if m == prefix or m.startswith(prefix + ".")], [])
        self.assertIn("sys.wasi", got)  # the walk finds std at all


class BuildTests(unittest.TestCase):
    def test_cached_build_keeps_the_main_stack(self):
        # A build-cache hit links like the compile that stored it: `--main-stack` reaches wasm-ld's
        # `-z stack-size` (it once fell back to the 8 MiB default on a hit, so the wasm seed built warm differed).
        need_wasm_libc(self)
        with tempfile.TemporaryDirectory() as tmp:
            src = os.path.join(tmp, "hello.charmi")
            with open(src, "w", encoding="utf-8") as f:
                f.write(HELLO)
            env = dict(os.environ, XDG_CACHE_HOME=os.path.join(tmp, "cache"))
            env.pop("CHARMI_NO_CACHE", None)
            outs = []
            out = os.path.join(tmp, "hello.wasm")  # the module names its file: the same path both times
            for _ in range(4):  # the first builds store the entries; here the fourth is a `build` hit
                r = charmc(["build", src, "--target", TRIPLE, "--main-stack", "64M", "-o", out], env=env)
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                with open(out, "rb") as f:
                    outs.append(f.read())
            self.assertTrue(os.listdir(os.path.join(tmp, "cache", "charmi", "build")), "the build cache stored nothing")
            self.assertEqual(outs[0], outs[3])

    def test_hello_runs(self):
        need_wasm_libc(self)
        with tempfile.TemporaryDirectory() as tmp:
            src = os.path.join(tmp, "hello.charmi")
            with open(src, "w", encoding="utf-8") as f:
                f.write(HELLO)
            wasm = os.path.join(tmp, "hello.wasm")
            r = build(src, wasm)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            with open(wasm, "rb") as f:
                self.assertEqual(f.read(4), b"\0asm")
            p = run_module(wasm, ["one", "two"], tmp, {"GREETING": "hi"})
            self.assertEqual(p.returncode, 0, p.stderr)
            self.assertEqual(p.stdout, "hello from wasm\none\ntwo\nhi\nwritten by wasm\n")

    def test_charmc_test_runs_the_tests_under_the_wasi_runner(self):
        # `charmc test --target wasm32-wasi`: each test in its own process under the runtime, its
        # verdict through a file (a WASI module has no descriptor 3).
        need_wasm_libc(self)
        if shutil.which("wasmtime") is None and not os.environ.get("CHARMI_WASM_RUNNER"):
            self.skipTest("no WASI runtime (wasmtime or $CHARMI_WASM_RUNNER)")
        src = 'import std.testing\n\ntest "passes" {\n    testing.expect(1 + 1 == 2)?\n}\n\n' \
              'test "fails" {\n    testing.expect(1 + 1 == 3)?\n}\n'
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "t.charmi")
            with open(path, "w", encoding="utf-8") as f:
                f.write(src)
            r = charmc(["test", path, "--target", TRIPLE, "--error-format=short"], cwd=tmp)
            out = r.stdout + r.stderr
            self.assertEqual(r.returncode, 1, out)
            self.assertIn('"passes" ... ok', out)
            self.assertIn('"fails" ... FAILED', out)
            self.assertIn("1 passed; 1 failed", out)

    def test_threads_reached_are_f0204_at_the_call(self):
        # F0204 only when a refused module's function is reached at run time, at the call.  No SDK: the
        # call graph runs before code generation.  `build` frees the syntax trees the module spans live in before
        # the call graph, which once made it miss every F0204 and fail at link time instead.
        with tempfile.TemporaryDirectory() as tmp:
            src = os.path.join(tmp, "t.charmi")
            with open(src, "w", encoding="utf-8") as f:
                f.write(THREADS_REACHED)
            for args in (["check"], ["build", "-o", os.path.join(tmp, "t.wasm")]):
                with self.subTest(command=args[0]):
                    r = charmc(args[:1] + [src, "--target", TRIPLE, "--error-format=short"] + args[1:], cwd=tmp)
                    out = r.stdout + r.stderr
                    self.assertNotEqual(r.returncode, 0, out)
                    self.assertIn("F0204", out)
                    self.assertIn("`std.thread` is not available on `wasm32-wasi`", out)
                    self.assertIn("t.charmi:3:20:", out)
                    self.assertEqual(out.count("F0204"), 1, out)

    def test_threads_reached_are_f0204_in_a_build_too(self):
        # A build frees the syntax trees before the call graph's check: the F0204 must survive that (it did not,
        # so a build trapped at run time where `check` refused it).
        with tempfile.TemporaryDirectory() as tmp:
            src = os.path.join(tmp, "t.charmi")
            with open(src, "w", encoding="utf-8") as f:
                f.write(THREADS_REACHED)
            r = build(src, os.path.join(tmp, "t.wasm"))
            out = r.stdout + r.stderr
            self.assertNotEqual(r.returncode, 0, out)
            self.assertIn("`std.thread` is not available on `wasm32-wasi`", out)
            self.assertIn("t.charmi:3:20:", out)

    def test_awslc_hashes_link_and_run(self):
        # awslc-safe M4a: std.crypto.hash is aws-lc's, linked from the wasm32 entry
        # (`tools/awslc_build.py --arch wasm32`); charmc's own build cache hashes this way in the seed.
        need_wasm_libc(self)
        with tempfile.TemporaryDirectory() as tmp:
            src = os.path.join(tmp, "h.charmi")
            with open(src, "w", encoding="utf-8") as f:
                f.write(AWSLC_HASHES)
            wasm = os.path.join(tmp, "h.wasm")
            r = build(src, wasm)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            p = run_module(wasm, [], tmp)
            self.assertEqual(p.returncode, 42, p.stdout + p.stderr)

    def test_aead_links_and_runs(self):
        # std.crypto.aead (aws-lc's EVP_AEAD) links from the wasm32 entry like std.crypto.hash.
        with tempfile.TemporaryDirectory() as tmp:
            src = os.path.join(tmp, "c.charmi")
            with open(src, "w", encoding="utf-8") as f:
                f.write(AEAD_CIPHERS)
            r = charmc(["check", src, "--target", TRIPLE, "--error-format=short"], cwd=tmp)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            if wasm_libc() is None:
                return  # check-only without the SDK
            wasm = os.path.join(tmp, "c.wasm")
            r = build(src, wasm)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            p = run_module(wasm, [], tmp)
            self.assertEqual(p.stdout, "sealed and opened: true true\n", p.stdout + p.stderr)

    def test_threads_address_taken_is_f0204_where_taken(self):
        # A refused function reached only by its address (no call edge) is F0204 where the address is taken.
        src_text = ("import std.thread\n\nfn pick() fn() usize { thread.available_parallelism }\n\n"
                    "pub fn main() void {\n    let _ = pick()\n}\n")
        with tempfile.TemporaryDirectory() as tmp:
            src = os.path.join(tmp, "t.charmi")
            with open(src, "w", encoding="utf-8") as f:
                f.write(src_text)
            r = charmc(["check", src, "--target", TRIPLE, "--error-format=short"], cwd=tmp)
            out = r.stdout + r.stderr
            self.assertNotEqual(r.returncode, 0, out)
            self.assertIn("`std.thread` is not available on `wasm32-wasi`", out)
            self.assertIn("t.charmi:3:24:", out)

    def test_threads_imported_but_not_reached_compile(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = os.path.join(tmp, "t.charmi")
            with open(src, "w", encoding="utf-8") as f:
                f.write(THREADS)
            r = charmc(["check", src, "--target", TRIPLE, "--error-format=short"], cwd=tmp)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            if wasm_libc() is None:
                return  # check-only without the SDK
            r = build(src, os.path.join(tmp, "t.wasm"))
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)


CORPUS_SKIP_RE = re.compile(r"\bF0204\b")


class InterpTests(unittest.TestCase):
    """bootstrap/wasm.c, the trust root of the wasm bootstrap."""

    def test_builds_warning_free(self):
        cc = os.environ.get("CC", "cc")
        with tempfile.TemporaryDirectory() as tmp:
            r = subprocess.run([cc, "-std=c99", "-O2", "-Wall", "-Wextra", "-o", os.path.join(tmp, "wasm"),
                                os.path.join(REPO, "bootstrap", "wasm.c")], capture_output=True, text=True,
                               timeout=scaled(300))
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(r.stderr, "")
            r = subprocess.run([cc, "-std=c99", "-O1", "-DWASM_SWITCH", "-o", os.path.join(tmp, "wasm-switch"),
                                os.path.join(REPO, "bootstrap", "wasm.c")], capture_output=True, text=True,
                               timeout=scaled(300))
            self.assertEqual(r.returncode, 0, r.stderr)

    def test_runs_a_charmi_program(self):
        need_wasm_libc(self)
        with tempfile.TemporaryDirectory() as tmp:
            src = os.path.join(tmp, "hello.charmi")
            with open(src, "w", encoding="utf-8") as f:
                f.write(HELLO)
            wasm = os.path.join(tmp, "hello.wasm")
            r = build(src, wasm)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            p = subprocess.run([interpreter(), "--env", "GREETING=hi", wasm, "one", "two"], capture_output=True,
                               text=True, cwd=tmp, timeout=scaled(120))
            self.assertEqual(p.returncode, 0, p.stderr)
            self.assertEqual(p.stdout, "hello from wasm\none\ntwo\nhi\nwritten by wasm\n")

    def test_exit_status_and_trap(self):
        need_wasm_libc(self)
        with tempfile.TemporaryDirectory() as tmp:
            src = os.path.join(tmp, "x.charmi")
            with open(src, "w", encoding="utf-8") as f:
                f.write(EXIT_AND_TRAP)
            wasm = os.path.join(tmp, "x.wasm")
            r = build(src, wasm)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            p = subprocess.run([interpreter(), wasm], capture_output=True, text=True, cwd=tmp, timeout=scaled(60))
            self.assertEqual(p.returncode, 3, p.stderr)
            p = subprocess.run([interpreter(), wasm, "trap"], capture_output=True, text=True, cwd=tmp,
                               timeout=scaled(60))
            self.assertNotEqual(p.returncode, 0)
            self.assertIn("wasm: trap: unreachable executed", p.stderr)


EXIT_AND_TRAP = """\
import std.process

pub fn main(env: Env) !void {
    errdefer env.finish()
    let trap = env.args().len() > 1
    env.finish()
    if trap {
        // SAFETY: the test wants the trap: wasi-libc's abort() is wasm's `unreachable`.
        unsafe { process.abort() }
    }
    process.exit(3)
}
"""


def seed_wasm(dst: str) -> str:
    """The wasm seed (third_party/deps.toml `seed`, from the deps cache) uncompressed into `dst`; its sha256."""
    import gzip
    import hashlib
    with gzip.open(wasm_seed.fetched_seed(), "rb") as f:
        data = f.read()
    with open(dst, "wb") as f:
        f.write(data)
    return hashlib.sha256(data).hexdigest()


def host_triple() -> str | None:
    import platform
    m = platform.machine()
    if sys.platform.startswith("linux"):
        return {"x86_64": "x86_64-unknown-linux-llvm", "aarch64": "aarch64-unknown-linux-llvm"}.get(m)
    if sys.platform == "darwin" and m in ("arm64", "aarch64"):
        return "aarch64-apple-darwin"
    return None


_facts: list[str] = []


def c_facts() -> str:
    """The host's `$CHARMI_C_FACTS`, measured with `$CC` as bootstrap/wasm_bootstrap.sh does."""
    if _facts:
        return _facts[0]
    cc = os.environ.get("CC", "cc")

    def pre(text: str) -> str:
        return subprocess.run([cc, "-E", "-P", "-"], input=text, capture_output=True, text=True,
                              timeout=scaled(60)).stdout

    m = re.findall(r"^charmi_errno\W*([A-Za-z_]\w*)", pre("#include <errno.h>\ncharmi_errno errno\n"), re.M)
    errno = m[-1] if m else "__errno_location"
    spawn = pre("#define _GNU_SOURCE 1\n#include <spawn.h>\n")
    chdir = "posix_spawn_file_actions_addchdir_np"
    if not sys.platform.startswith("linux") and re.search(r"posix_spawn_file_actions_addchdir *\(", spawn):
        chdir = "posix_spawn_file_actions_addchdir"
    fs = 1 if re.search(r"free_sized *\(", pre("#define _GNU_SOURCE 1\n#include <stdlib.h>\n")) else 0
    with open(os.path.join(REPO, "bootstrap", "wasm_bootstrap.sh"), encoding="utf-8") as f:
        script = f.read()
    probe = script.split("cat > \"$probe/layout.c\" <<'EOF'\n")[1].split("\nEOF\n")[0]
    with tempfile.TemporaryDirectory() as tmp:
        with open(os.path.join(tmp, "layout.c"), "w", encoding="utf-8") as f:
            f.write(probe)
        subprocess.run([cc, "-o", os.path.join(tmp, "layout"), os.path.join(tmp, "layout.c")], check=True,
                       timeout=scaled(120))
        layout = subprocess.run([os.path.join(tmp, "layout")], capture_output=True, text=True, check=True).stdout.strip()
    _facts.append(f"errno={errno} spawn_chdir={chdir} layout={layout} free_sized={fs}")
    return _facts[0]


class SeedTests(unittest.TestCase):
    """The wasm seed: its manifest, and that it compiles like HEAD's charmc."""

    def test_head_entry_point_checks_for_wasm(self):
        # What tools/wasm_seed.py builds, check-only: charmc's wasm entry point and every module it imports must be
        # available on wasm32-wasi (`watch` imported std.fiber through cli, F0204, and only a seed refresh saw
        # it).  About 10 s, no SDK.
        r = charmc(["check", "src/main_wasm.charmi", "--target", TRIPLE, "--error-format=short"],
                   cwd=os.path.join(REPO, "charmc"))
        self.assertEqual(r.returncode, 0, r.stdout[-3000:] + r.stderr[-3000:])
    def test_manifest_names_the_seed(self):
        with open(os.path.join(REPO, "bootstrap", "charmc.wasm.txt"), encoding="utf-8") as f:
            text = f.read()
        want = re.search(r"^sha256 ([0-9a-f]{64})$", text, re.M)
        self.assertIsNotNone(want, text)
        self.assertRegex(text, r"(?m)^commit [0-9a-f]{40}$")
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(seed_wasm(os.path.join(tmp, "charmc.wasm")), want.group(1))

    def test_seed_builds_a_program(self):
        # The seed (under the runner) writes HELLO as LLVM IR for the host; clang makes it an executable.
        triple = host_triple()
        clang = shutil.which(os.environ.get("CLANG", "clang"))
        if triple is None or clang is None:
            self.skipTest("no charmc target for this host, or no clang")
        with tempfile.TemporaryDirectory() as tmp:
            tmp = os.path.realpath(tmp)
            seed = os.path.join(tmp, "charmc.wasm")
            seed_wasm(seed)
            # The seed's own commit's std: HEAD's std may use what only a later charmc knows (std.meta.text).
            with open(os.path.join(REPO, "bootstrap", "charmc.wasm.txt"), encoding="utf-8") as f:
                commit = re.search(r"^commit ([0-9a-f]{40})", f.read(), re.M).group(1)
            archive = subprocess.run(["git", "archive", commit, "std"], cwd=REPO, capture_output=True,
                                     timeout=scaled(120))
            if archive.returncode != 0:
                self.skipTest(f"no git history with the seed's commit {commit}")
            subprocess.run(["tar", "-x", "-C", tmp], input=archive.stdout, check=True, timeout=scaled(120))
            src = os.path.join(tmp, "hello.charmi")
            with open(src, "w", encoding="utf-8") as f:
                f.write(seed_std_program(HELLO, os.path.join(tmp, "std")))
            args = ["build", src, "--stdlib", os.path.join(tmp, "std"), "--target", triple, "--stop-after=irbuild",
                    f"--emit-llvm-raw={tmp}/hello.ll", "-o", f"{tmp}/unused"]
            # The seed looks for the target's LLVM-libc even to stop after irbuild, and under wasm it sees neither
            # the host's cache (HOME is `tmp`) nor the repository's tools/ to build one: name the entry.
            libc, why = staticlink.find_libc(triple.split("-")[0], None)
            if libc == "":
                self.skipTest("no LLVM-libc for the host (" + why + ")")
            p = run_seed(seed, args, tmp, [REPO, libc, tmp], 600, {staticlink.LIBC_ENV: libc})
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
            r = subprocess.run([clang, "-Wno-override-module", "-o", f"{tmp}/hello", f"{tmp}/hello.ll", "-pthread"],
                               capture_output=True, text=True, timeout=scaled(300))
            self.assertEqual(r.returncode, 0, r.stderr)
            q = subprocess.run([f"{tmp}/hello", "one"], capture_output=True, text=True, cwd=tmp, env={"GREETING": "x"},
                               timeout=scaled(60))
            self.assertEqual(q.returncode, 0, q.stderr)
            self.assertEqual(q.stdout, "hello from wasm\none\nx\nwritten by wasm\n")

    @unittest.skipIf(os.environ.get("CHARMI_CROSS", "") == "skip", "CHARMI_CROSS=skip: the `cross` stage runs it")
    def test_seed_checks_its_own_charmc(self):
        # Stage 0 of the bootstrap in small: the seed (under wasmtime) runs the front end and the checkers over its
        # own commit's charmc (stage 1 is that commit; it, not the seed, must build HEAD).  About 20 s and
        # 2 GiB; bootstrap/wasm_bootstrap.sh is the full test.
        if shutil.which("wasmtime") is None:
            self.skipTest("no wasmtime (bootstrap/wasm.c would take minutes)")
        with open(os.path.join(REPO, "bootstrap", "charmc.wasm.txt"), encoding="utf-8") as f:
            commit = re.search(r"^commit ([0-9a-f]{40})", f.read(), re.M).group(1)
        with tempfile.TemporaryDirectory() as tmp:
            tmp = os.path.realpath(tmp)
            seed = os.path.join(tmp, "charmc.wasm")
            seed_wasm(seed)
            archive = subprocess.run(["git", "archive", commit, "charmc", "std"], cwd=REPO, capture_output=True,
                                     timeout=scaled(120))
            if archive.returncode != 0:
                self.skipTest(f"no git history with the seed's commit {commit}")
            subprocess.run(["tar", "-x", "-C", tmp], input=archive.stdout, check=True, timeout=scaled(120))
            # A wasm charmc cannot run fmt plugins (and the plugin lives outside charmc/): drop the line.
            toml = os.path.join(tmp, "charmc", "charmi.toml")
            with open(toml, encoding="utf-8") as f:
                text = f.read()
            with open(toml, "w", encoding="utf-8") as f:
                f.write(re.sub(r"(?m)^plugins = .*\n", "", text))
            args = ["check", os.path.join(tmp, "charmc", "src", "main.charmi"), "--stdlib", os.path.join(tmp, "std"),
                    "--target", host_triple() or "x86_64-unknown-linux-llvm"]
            p = run_seed(seed, args, os.path.join(tmp, "charmc"), [tmp], 900)
            self.assertEqual(p.returncode, 0, p.stdout[-3000:] + p.stderr[-3000:])

    def test_manifest_records_the_tools_flags(self):
        # The manifest says how the seed was made: tools/wasm_seed.py's flags at the recorded commit.
        sys.path.insert(0, os.path.join(REPO, "tools"))
        import wasm_seed  # noqa: E402
        with open(wasm_seed.MANIFEST, encoding="utf-8") as f:
            text = f.read()
        if self._seed_is_heads():
            self.assertIn("flags " + " ".join(wasm_seed.FLAGS) + "\n", text)
        self.assertRegex(text, r"(?m)^size \d+$")

    @staticmethod
    def _seed_is_heads() -> bool:
        """Whether charmc/ and std/ are the seed's commit's (then `wasm_seed.py --check` must reproduce it here)."""
        with open(os.path.join(REPO, "bootstrap", "charmc.wasm.txt"), encoding="utf-8") as f:
            m = re.search(r"^commit ([0-9a-f]{40})", f.read(), re.M)
        if m is None:
            return False
        r = subprocess.run(["git", "diff", "--quiet", m.group(1), "--", "charmc", "std"], cwd=REPO,
                           capture_output=True, timeout=scaled(60))
        st = subprocess.run(["git", "status", "--porcelain", "--", "charmc", "std"], cwd=REPO, capture_output=True,
                            text=True, timeout=scaled(60))
        return r.returncode == 0 and st.returncode == 0 and st.stdout.strip() == ""

    @unittest.skipIf(os.environ.get("CHARMI_CROSS", "") == "skip", "CHARMI_CROSS=skip: the `cross` stage runs it")
    def test_check_reproduces_the_seed(self):
        # the seed rebuilds bit for bit from the commit it records.  Here only when this tree's charmc/ and
        # std/ are that commit's (right after a refresh); later `git checkout COMMIT && tools/wasm_seed.py --check`.
        need_wasm_libc(self)
        if not self._seed_is_heads():
            self.skipTest("charmc/ or std/ changed since the seed's commit")
        p = subprocess.run([sys.executable, os.path.join(REPO, "tools", "wasm_seed.py"), "--check"],
                           capture_output=True, text=True, timeout=scaled(1800))
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("reproduced bit for bit", p.stdout)


# The stack charmc's wasm entry point may need (P0202's static bound): the seed is linked with
# tools/wasm_seed.py's larger `--main-stack`, so a regrowth fails here first and the seed keeps its margin.  The
# bound was 584 MiB on 8e1586f2, 389 MiB after the recursion fix (the sema/comptime recursion: about 50 `@recursive` functions
# in one component, each counted at its own max_depth) and 298 MiB after
# It regrew to 318 MiB on ee6c2003 (comptime-meta-4's
# `comptime match` path put a 4 KiB piece, `check_match` -> `untaken.check_comptime_match` -> `no_type_arm` ->
# `eval_type`, under `sema.matching.check_match`'s 4096) and is 302 MiB once `check_match`, `check_arm_body`,
# `control.check_if_branches` and `control.check_else`, which recurse only under nesting-counted callers, declare 1024
# (docs/decisions/unassigned/wasm-stack-nesting-callees.md).  It regrew unseen to 335 MiB (no gate stage ran this
# test; the cross stage does now) and is 261 MiB once the comptime chain's stand-in BodyChecker
# (`body.new_stand_in`) and `fnbody.RunParts` are made and freed in heap blocks by helpers rather than as frame
# locals (docs/decisions/unassigned/wasm-stack-comptime-chain.md).  To measure it: in charmc/, `CHARMI_NO_CACHE=1 CHARMI_STACK_REPORT=1 charmc build
# src/main_wasm.charmi` with tools/wasm_seed.py's flags (about 6 min) prints the bound, the deepest path with each
# recursion's pieces, and the largest frames on stderr.  Raise it only deliberately, with a decision amending.
# It regrew to 310.8 MiB on c2f79998 (D-3625's grow-stack fields and the code-2 lint walkers), 0.8 MiB over 310M, so the
# budget is 320M (the seed's 448M keeps 128 MiB of headroom); a lane that shrinks the bound lowers it again.
STACK_BUDGET = "320M"


class SeedStackTests(unittest.TestCase):
    """charmc's wasm entry point fits STACK_BUDGET."""

    @unittest.skipIf(os.environ.get("CHARMI_CROSS", "") == "skip", "CHARMI_CROSS=skip: the `cross` stage runs it")
    @full_tier("-O2 build")
    def test_wasm_entry_stack_fits_the_budget(self):
        # A count, not a time: P0202's bound of `charmi:env_start` against STACK_BUDGET.  The bound needs LLVM's frame
        # sizes, so this is the seed's whole -O2 build (about 6 min, 3 GB): full tier only (the quick tier's lanes would be
        # held red by a memory kill), and through charmc-slot like every direct -O2 HEAD build (CLAUDE.md).
        need_wasm_libc(self)
        sys.path.insert(0, os.path.join(REPO, "tools"))
        import wasm_seed  # noqa: E402
        flags = list(wasm_seed.FLAGS)
        flags[flags.index("--main-stack") + 1] = STACK_BUDGET
        env = dict(os.environ, CHARMI_NO_CACHE="1", CHARMI_STACK_REPORT="1")
        with tempfile.TemporaryDirectory() as tmp:
            r = charmc(flags + ["-o", os.path.join(tmp, "charmc.wasm")], cwd=os.path.join(REPO, "charmc"), env=env,
                       timeout=1800, slot=True)
        self.assertNotIn(r.returncode, KILLED_STATUSES, "killed (memory), retry: the -O2 build was SIGKILLed")
        self.assertNotIn("P0202", r.stdout + r.stderr, r.stderr[-6000:])
        self.assertEqual(r.returncode, 0, r.stdout[-3000:] + r.stderr[-3000:])
        self.assertIn("stack report: `charmi:env_start` may need", r.stderr)


def run_seed(seed: str, args: list[str], cwd: str, dirs: list[str], timeout: float,
             env: dict[str, str] | None = None) -> subprocess.CompletedProcess:
    """Runs `seed` with `dirs` preopened; `env` adds variables (the runner passes the module none of the host's)."""
    argv = runner(dirs)
    if os.path.basename(argv[0]) == "wasmtime":
        # wasm calls run on the native stack under wasmtime.
        argv = ["sh", "-c", 'ulimit -s unlimited 2> /dev/null; exec "$@"', "sh", argv[0], "run",
                "-W", "max-memory-size=4294967296", "-W", "max-wasm-stack=268435456"] + argv[2:]
    if os.path.basename(argv[0]) in ("wasm", "sh"):
        argv += ["--env", "CHARMI_C_FACTS=" + c_facts(), "--env", "HOME=" + dirs[-1]]
        for name, value in (env or {}).items():
            argv += ["--env", name + "=" + value]
    return subprocess.run(argv + [seed] + args, capture_output=True, text=True, cwd=cwd, timeout=scaled(timeout))


def corpus_programs() -> list[str]:
    out: list[str] = []
    d = os.path.join(REPO, "tests", "run")
    for name in sorted(os.listdir(d)):
        if not name.endswith(".charmi"):
            continue
        path = os.path.join(d, name)
        with open(path, encoding="utf-8") as f:
            exp = parse_expectations(f.read())
        if exp.output is None and not exp.has_exit:
            continue
        if len(exp.errors) > 0 or len(exp.bindgens) > 0 or len(exp.c_sources) > 0:
            continue
        if exp.hosts and not ("wasm32" in exp.hosts or "wasi" in exp.hosts):
            continue
        out.append(path)
    return out


def corpus_one(path: str) -> tuple[str, str]:
    with open(path, encoding="utf-8") as f:
        exp = parse_expectations(f.read())
    tmp = tempfile.mkdtemp(prefix="charmi-wasm-")
    try:
        wasm = os.path.join(tmp, "a.out")
        r = build(path, wasm)
        if r.returncode != 0 or not os.path.exists(wasm):
            text = r.stdout + r.stderr
            if CORPUS_SKIP_RE.search(text) and "is not available on" in text:
                return ("skip", text[-500:])
            if reaches(path, "awslc") or reaches(path, "sqlite3"):
                # aws-lc / sqlite3 have no wasm32-wasi archive linked here
                return ("skip", text[-500:])
            return ("build", text[-3000:])
        try:
            p = run_module(wasm, exp.run_args, tmp, dict(exp.run_env), exp.stdin if exp.stdin is not None else "")
        except subprocess.TimeoutExpired:
            return ("run", "timed out")
        want_out = exp.output if exp.output is not None else p.stdout
        if p.returncode != exp.exit_code or p.stdout != want_out:
            return ("run", f"exit {p.returncode} (want {exp.exit_code})\n--- got\n{p.stdout[-2000:]}\n--- want\n"
                           f"{want_out[-2000:]}\n--- stderr\n{p.stderr[-1000:]}")
        if exp.stderr is not None and p.stderr != exp.stderr:
            return ("run", f"stderr\n--- got\n{p.stderr[-2000:]}\n--- want\n{exp.stderr[-2000:]}")
        return ("ok", "")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


@unittest.skipIf(os.environ.get("CHARMI_CROSS", "") == "skip",
                 "CHARMI_CROSS=skip: ./ci.sh runs the wasm corpus in its `cross` stage")
class WasmCorpusTests(unittest.TestCase):
    @corpus_wide
    def test_corpus_runs_on_wasm(self):
        need_wasm_libc(self)
        items = corpus_slice(corpus_programs())
        with ThreadPoolExecutor(max_workers=max(1, workers())) as pool:
            results = list(zip(items, pool.map(corpus_one, items)))
        skipped = [os.path.basename(p) for p, (s, _) in results if s == "skip"]
        if skipped:
            print(f"wasm corpus: {len(skipped)} programs reach a module WASI cannot back (F0204): "
                  + ", ".join(skipped), file=sys.stderr)
        for path, (status, detail) in results:
            with self.subTest(program=os.path.relpath(path, REPO)):
                self.assertIn(status, ("ok", "skip"), detail)


if __name__ == "__main__":
    unittest.main()
