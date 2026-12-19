"""WebAssembly: the wasm32-wasi target.

Everything here needs LLVM-libc for wasm32 (``tools/llvm_libc_wasm_build.py``; a test without it
is skipped with a printed reason).  A module runs under ``$CHARMI_WASM_RUNNER``
(a command prefix, e.g. ``wasmtime run --dir . --dir /``), else wasmtime on
PATH, else the bootstrap's own interpreter (bootstrap/wasm.c, built once with
``cc``): the corpus then exercises the trust root of the wasm bootstrap too.

* TripleTests: the spellings of the target, `target_supported`, the LLVM triple.
* LayoutTests: charmi's data-layout table (targets.data_layout) is
  LLVM's, for every supported triple (needs a clang of LLVM 22 or later).
* FactsTests: std/sys/wasi.charmi's constants and charmi's fixed WASI C facts
  are the SDK's headers' values.
* BuildTests: a hello world with arguments, the environment and a file runs;
  calling into std.thread for wasm is F0204 at the call, importing it alone is not; a `usize` crosses the C
  boundary as `size_t` (saturated); the module needs nothing but WASI.
* InterpTests: bootstrap/wasm.c builds warning-free and runs a small Charmi
  program like wasmtime does.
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
import targets
from tests.unit.gaps import gap
from tests import compiler
from tests.procs import corpus_slice, corpus_wide, scaled, workers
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




def charmi(args: list[str], cwd: str | None = None, env: dict[str, str] | None = None,
           timeout: float = 600) -> subprocess.CompletedProcess:
    """charmi with `args`."""
    return subprocess.run(compiler.command() + args, capture_output=True, text=True, cwd=cwd, env=env,
                          timeout=scaled(timeout))


def build(src: str, out: str, extra: list[str] | None = None) -> subprocess.CompletedProcess:
    return charmi(["build", src, "--target", TRIPLE, "-o", out, "--error-format=short"] + (extra or []))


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

    @gap("compiler/src/cli/TODO.md", "`--target T`: cross builds")
    def test_unsupported_wasm_triple_suggests_wasm32_wasi(self):
        # F0204 for a wasm triple std does not support, with a did-you-mean (refused before any link: no SDK).
        with tempfile.TemporaryDirectory() as tmp:
            src = os.path.join(tmp, "m.charmi")
            with open(src, "w", encoding="utf-8") as f:
                f.write("import std.process\n\npub fn main() void { process.exit(0) }\n")
            for text in ("wasm32-wasip2", "wasm32-unknown-unknown"):
                r = charmi(["build", src, "--target", text, "-o", os.path.join(tmp, "m")], cwd=tmp)
                out = r.stdout + r.stderr
                self.assertNotEqual(r.returncode, 0, out)
                self.assertIn("F0204", out)
                self.assertIn(f"the standard library does not support the target `{text}`", out)
                self.assertIn("did you mean `--target wasm32-wasi`? (WASI preview 1)", out)


# `data_layout` (compiler/src/backend/llvm/lower/session.charmi), the table it keeps.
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
        src = os.path.join(REPO, "compiler", "src", "backend", "llvm", "lower", "session.charmi")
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
    P("ENOTCONN", ENOTCONN) P("ETIMEDOUT", ETIMEDOUT) P("ELOOP", ELOOP)
    P("O_DIRECTORY", O_DIRECTORY) P("O_NOFOLLOW", O_NOFOLLOW) P("AT_REMOVEDIR", AT_REMOVEDIR)
    P("AT_FDCWD", AT_FDCWD)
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
                r = charmi(["build", src, "--target", TRIPLE, "--main-stack", "64M", "-o", out], env=env)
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

    def test_charmi_test_runs_the_tests_under_the_wasi_runner(self):
        # `charmi test --target wasm32-wasi`: each test in its own process under the runtime, its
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
            r = charmi(["test", path, "--target", TRIPLE, "--error-format=short"], cwd=tmp)
            out = r.stdout + r.stderr
            self.assertEqual(r.returncode, 1, out)
            self.assertIn('"passes" ... ok', out)
            self.assertIn('"fails" ... FAILED', out)
            self.assertIn("1 passed; 1 failed", out)

    @gap("compiler/src/cli/TODO.md", "`--target T`: cross builds")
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
                    r = charmi(args[:1] + [src, "--target", TRIPLE, "--error-format=short"] + args[1:], cwd=tmp)
                    out = r.stdout + r.stderr
                    self.assertNotEqual(r.returncode, 0, out)
                    self.assertIn("F0204", out)
                    self.assertIn("`std.thread` is not available on `wasm32-wasi`", out)
                    self.assertIn("t.charmi:3:20:", out)
                    self.assertEqual(out.count("F0204"), 1, out)

    @gap("compiler/src/cli/TODO.md", "`--target T`: cross builds")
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
        # (`tools/awslc_build.py --arch wasm32`); charmi's own build cache hashes this way in the seed.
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

    @gap("compiler/src/cli/TODO.md", "`--target T`: cross builds")
    def test_aead_links_and_runs(self):
        # std.crypto.aead (aws-lc's EVP_AEAD) links from the wasm32 entry like std.crypto.hash.
        with tempfile.TemporaryDirectory() as tmp:
            src = os.path.join(tmp, "c.charmi")
            with open(src, "w", encoding="utf-8") as f:
                f.write(AEAD_CIPHERS)
            r = charmi(["check", src, "--target", TRIPLE, "--error-format=short"], cwd=tmp)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            if wasm_libc() is None:
                return  # check-only without the SDK
            wasm = os.path.join(tmp, "c.wasm")
            r = build(src, wasm)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            p = run_module(wasm, [], tmp)
            self.assertEqual(p.stdout, "sealed and opened: true true\n", p.stdout + p.stderr)

    @gap("compiler/src/cli/TODO.md", "`--target T`: cross builds")
    def test_threads_address_taken_is_f0204_where_taken(self):
        # A refused function reached only by its address (no call edge) is F0204 where the address is taken.
        src_text = ("import std.thread\n\nfn pick() fn() usize { thread.available_parallelism }\n\n"
                    "pub fn main() void {\n    let _ = pick()\n}\n")
        with tempfile.TemporaryDirectory() as tmp:
            src = os.path.join(tmp, "t.charmi")
            with open(src, "w", encoding="utf-8") as f:
                f.write(src_text)
            r = charmi(["check", src, "--target", TRIPLE, "--error-format=short"], cwd=tmp)
            out = r.stdout + r.stderr
            self.assertNotEqual(r.returncode, 0, out)
            self.assertIn("`std.thread` is not available on `wasm32-wasi`", out)
            self.assertIn("t.charmi:3:24:", out)

    @gap("compiler/src/cli/TODO.md", "`--target T`: cross builds")
    def test_threads_imported_but_not_reached_compile(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = os.path.join(tmp, "t.charmi")
            with open(src, "w", encoding="utf-8") as f:
                f.write(THREADS)
            r = charmi(["check", src, "--target", TRIPLE, "--error-format=short"], cwd=tmp)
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
