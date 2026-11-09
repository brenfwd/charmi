"""Phase 6h: the supported targets, checked on this host (decisions
D-383..D-388).

The supported targets are x86-64 and aarch64 Linux and aarch64 macOS
(`targets.SUPPORTED`).  Everything here runs on one x86-64 Linux machine:
LLVM (llvmlite) emits every target, `zig cc -target ...` links them (and
ships the glibc and macOS SDK headers the probes compile against), and
an aarch64 Linux executable built with `--static` (LLVM-libc, phase 7d,
decisions D-453; there is no musl target and no aarch64 glibc sysroot here)
runs under qemu-user (binfmt_misc or `qemu-aarch64`) once `tools/llvm_libc_build.py`
has filled the cache.  A test whose tool is missing is skipped with a printed
reason.  Nothing here runs macOS code: that needs a Mac
(`tools/target_smoke.sh`, D-386).

* TripleTests: the triple parser (3- and 4-part triples, unknown vendors,
  garbage) never raises; the LLVM triple of a darwin target is
  `arm64-apple-macosx11.0.0`; `target_supported`; D005 for x86-64 macOS and
  Windows (driver-level, no span) and for garbage; `test --target` needs
  `--no-run` unless the OS is the host's.
* IrTests (per triple, `--emit-llvm`): the triple and data layout
  (`i128:128`, Mach-O mangling), the per-OS symbols and constants (the
  `open` flags of `File.create`, `__error` vs `__errno_location`), the
  `var_arg` call of a variadic extern on Apple arm64, DWARF in a Mach-O
  object, P007's frame sizes read from each target's object, and that an
  extern of the other OS that nothing calls is no symbol of the object.
* HeaderTests: the linked executable's ELF / Mach-O header (format and
  machine), for each triple.
* ProbeTests: every integer constant of std/sys.charmi, std/sys/linux.charmi
  and std/sys/macos.charmi, the struct layouts std relies on, and a set of
  `@repr(c)` structs (sizes, alignments, offsets as charmi0 lays them out
  for the triple) are `_Static_assert`ed against the C headers of each
  triple (`zig cc -c`, compile only).
* StdTests: `charmi0 test std --target aarch64-apple-darwin --no-run`
  builds and links std's tests (against a stub libcrypto); the aarch64
  Linux std tests run under qemu (only the OpenSSL ones fail, against the
  stub); no std file assumes a 4096-byte page.
* InteractionTests: a handle leaked on one OS's path is L001 under that
  `--target` only; a borrow conflict through a `dyn io.Writer` over a
  `File` is the same error for every target; the interactions run test
  checks for all three.
* CorpusTests (full tier; ./ci.sh runs it as its own `cross` stage, the
  unit stage skips it with CHARMI_CROSS=skip): every tests/run program that does not use 6f's
  OpenSSL modules links for aarch64 Linux and aarch64 macOS, and the aarch64
  Linux ones run under qemu with the expected output and exit status
  (CHARMI_TEST_PROCS threads, each compile forked from one compile server,
  tests/forkserver.py).
* DeterminismTests: `--emit-llvm` for `aarch64-apple-darwin` is identical
  across two `PYTHONHASHSEED` values and two runs.
"""

from __future__ import annotations

import atexit
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor

from tests import compiler, forkserver, jobserver
from tests.procs import corpus_slice, corpus_wide, each_result, workers
from tests.run_tests import parse_expectations

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
TRIPLES = ("x86_64-unknown-linux-gnu", "aarch64-unknown-linux-gnu", "aarch64-apple-darwin")
# zig's names of each triple: the C headers / libc to compile and link with.
ZIG_TARGET = {"x86_64-unknown-linux-gnu": "x86_64-linux-gnu", "aarch64-unknown-linux-gnu": "aarch64-linux-gnu.2.35",
              "aarch64-unknown-linux-llvm": "aarch64-linux-none", "aarch64-apple-darwin": "aarch64-macos"}
ZIG_HEADERS = {"x86_64-unknown-linux-gnu": "x86_64-linux-gnu", "aarch64-unknown-linux-gnu": "aarch64-linux-gnu",
               "aarch64-apple-darwin": "aarch64-macos"}
OS_OF = {"x86_64-unknown-linux-gnu": "linux", "aarch64-unknown-linux-gnu": "linux", "aarch64-apple-darwin": "macos"}
HOST = "x86_64-unknown-linux-gnu"


def charmi0(args: list[str], env_extra: dict[str, str] | None = None, cwd: str | None = None,
            timeout: int = 600) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    old = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = REPO if old == "" else REPO + os.pathsep + old
    if env_extra is not None:
        for k in env_extra:
            env[k] = env_extra[k]
    return subprocess.run(compiler.command() + args, cwd=cwd or REPO, env=env,
                          stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=timeout)


def zig() -> str | None:
    return shutil.which("zig")


def zig_cc(triple: str) -> str:
    """The `$CC` that links for ``triple``: the aarch64 Linux `-gnu` link has
    no glibc sysroot to run against here (D-386), so it is link-only; the
    `-llvm` triple is the static build (LLVM-libc, which needs only clang's
    driver and lld, here zig's)."""
    z = zig()
    assert z is not None
    return z + " cc -target " + ZIG_TARGET[triple]


def can_run_aarch64() -> bool:
    if os.path.exists("/proc/sys/fs/binfmt_misc/qemu-aarch64"):
        return True
    return shutil.which("qemu-aarch64") is not None


def run_argv(triple: str, exe: str) -> list[str]:
    if triple.startswith("aarch64") and "linux" in triple and not os.path.exists(
            "/proc/sys/fs/binfmt_misc/qemu-aarch64"):
        q = shutil.which("qemu-aarch64")
        assert q is not None
        return [q, exe]
    return [exe]


def stub_crypto(tmp: str, triple: str) -> str:
    """A directory with a stub `libcrypto` for ``triple`` (every function
    of std/crypto/openssl.charmi, doing nothing): links only."""
    names: list[str] = []
    with open(os.path.join(REPO, "std", "crypto", "openssl.charmi"), encoding="utf-8") as f:
        for line in f:
            m = re.match(r"^\s+fn (\w+)\(", line)
            if m:
                names.append(m.group(1))
    d = os.path.join(tmp, "stub-" + triple)
    os.makedirs(d, exist_ok=True)
    src = os.path.join(d, "crypto.c")
    with open(src, "w", encoding="utf-8") as f:
        for n in names:
            f.write(f"void {n}(void) {{}}\n")
    z = zig()
    assert z is not None
    if triple == "aarch64-apple-darwin":
        subprocess.run([z, "cc", "-target", ZIG_TARGET[triple], "-shared", "-o", os.path.join(d, "libcrypto.dylib"),
                        src], check=True, capture_output=True, timeout=300)
    else:
        obj = os.path.join(d, "crypto.o")
        subprocess.run([z, "cc", "-target", ZIG_TARGET[triple], "-c", src, "-o", obj], check=True,
                       capture_output=True, timeout=300)
        subprocess.run([z, "ar", "rcs", os.path.join(d, "libcrypto.a"), obj], check=True, capture_output=True,
                       timeout=300)
    return d


STD_PROGRAM = r"""
import std.fs.File
import std.io
import std.time.Duration
extern "c" { fn printf(fmt: *u8, ...) i32 }

pub fn main(env: Env) !void {
    errdefer env.finish()
    let fs = env.fs()
    var f = File.create(fs, "/tmp/charmi-cross-probe.txt")?
    errdefer f.close()
    f.write_all("x")?
    f.sync()?
    let md = f.stat()?
    f.close()?
    env.clock().sleep(Duration.from_millis(1))
    unsafe { printf("%d %llu\n".ptr, 7, md.size()) }
    env.finish()
    Ok({})
}
"""


class TripleTests(unittest.TestCase):


    def test_d005_names_the_supported_list(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = os.path.join(tmp, "p.charmi")
            with open(src, "w", encoding="utf-8") as f:
                f.write("import std.heap\npub fn main() void { let _ = heap.page() }\n")
            for triple in ("x86_64-apple-darwin", "x86_64-pc-windows-msvc", "aarch64-pc-windows-msvc", "garbage",
                           "aarch64-apple-ios"):
                r = charmi0(["build", src, "--target", triple, "--emit-obj", os.path.join(tmp, "p.o")])
                self.assertEqual(r.returncode, 1, r.stderr)
                self.assertIn("error[D005]: the standard library does not support the target `" + triple + "`",
                              r.stderr)
                self.assertIn("`aarch64-apple-darwin`", r.stderr)
                self.assertNotIn("-->", r.stderr)  # driver-level: no span
                self.assertNotIn("Traceback", r.stderr)
                self.assertEqual(r.stderr.count("error["), 1, r.stderr)

    def test_triple_is_stripped_once(self):
        # 6h review: surrounding whitespace is stripped before D005, LLVM
        # and the linker see the triple (one spelling everywhere).
        with tempfile.TemporaryDirectory() as tmp:
            src = os.path.join(tmp, "p.charmi")
            with open(src, "w", encoding="utf-8") as f:
                f.write("import std.heap\npub fn main() void { let _ = heap.page() }\n")
            ll = os.path.join(tmp, "p.ll")
            for form in (["--target", " x86_64-unknown-linux-gnu "], ["--target=x86_64-unknown-linux-gnu\t"]):
                r = charmi0(["build", src] + form + ["--emit-llvm=" + ll, "--emit-obj", os.path.join(tmp, "p.o")])
                self.assertEqual(r.returncode, 0, r.stderr)
                with open(ll, encoding="utf-8") as f:
                    self.assertIn('target triple = "x86_64-unknown-linux-gnu"\n', f.read())


    def test_garbage_without_std_is_a_diagnostic(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = os.path.join(tmp, "p.charmi")
            with open(src, "w", encoding="utf-8") as f:
                f.write("import std.target\npub fn main() i32 {\n"
                        "    match target.os { .Linux => 0, .Macos => 1, .Windows => 2 }\n}\n")
            for triple in ("garbage", "x86_64-unknown-nonsense", "zz-yy-xx-ww"):
                r = charmi0(["build", src, "--target", triple, "--emit-obj", os.path.join(tmp, "p.o")])
                self.assertNotEqual(r.returncode, 0)
                self.assertNotIn("Traceback", r.stderr)
                self.assertNotIn("I001", r.stderr)
                self.assertRegex(r.stderr, r"error\[D00[25]\]")

    def test_test_target_flags(self):
        r = charmi0(["test", os.path.join(REPO, "std", "target.charmi"), "--target", "aarch64-apple-darwin"])
        self.assertEqual(r.returncode, 2)
        self.assertIn("needs `--no-run`", r.stderr)


# -- C header probes --------------------------------------------------------------

CONST_RE = re.compile(r"^pub\(package\) const (\w+): \w+ = (0 - )?(\d+)\s*$")
# Charmi name -> C expression, where they differ.
C_NAME = {"SC_NPROCESSORS_ONLN": "_SC_NPROCESSORS_ONLN", "SC_THREAD_STACK_MIN": "_SC_THREAD_STACK_MIN"}
# Facts that are not a C macro of the same name, per OS ({v} is the value).
SPECIAL = {
    "linux": {
        "DIRENT_TYPE": "offsetof(struct dirent, d_type) == {v}",
        "DIRENT_NAME": "offsetof(struct dirent, d_name) == {v}",
    },
    "macos": {
        "DIRENT_NAMLEN": "offsetof(struct dirent, d_namlen) == {v}",
        "DIRENT_TYPE": "offsetof(struct dirent, d_type) == {v}",
        "DIRENT_NAME": "offsetof(struct dirent, d_name) == {v}",
    },
    "any": {
        "SOCKADDR_IN_SIZE": "sizeof(struct sockaddr_in) == {v}",
        "SOCKADDR_IN6_SIZE": "sizeof(struct sockaddr_in6) == {v}",
        "ADDRINFO_SIZE": "sizeof(struct addrinfo) == {v}",
    },
}
# Not C facts: std's own limits (`STAT_BUF_SIZE`: the buffer `struct stat`
# must fit, which the compiler checks, D-458) and orderings; <sys/ulock.h> is private (not
# in the SDK), so its three values are taken from it as published (D-384).
NOT_C = {"PATH_MAX", "STAT_BUF_SIZE", "RELAXED", "ACQUIRE", "RELEASE", "SEQ_CST", "UL_COMPARE_AND_WAIT", "ULF_WAKE_ALL",
         "ULF_NO_ERRNO"}
HEADERS = {
    "linux": ["#define _GNU_SOURCE", "<linux/futex.h>", "<sys/epoll.h>", "<sys/eventfd.h>"],
    "macos": ["<sys/event.h>"],
}
COMMON_HEADERS = ["<fcntl.h>", "<poll.h>", "<errno.h>", "<unistd.h>", "<sys/stat.h>", "<dirent.h>", "<stddef.h>",
                  "<sys/mman.h>", "<pthread.h>", "<spawn.h>", "<signal.h>", "<sys/wait.h>", "<time.h>",
                  "<netdb.h>", "<netinet/in.h>", "<netinet/tcp.h>", "<sys/socket.h>", "<sys/time.h>"]
# Layouts std builds or reads by hand (std.net, std.event, std.thread,
# std.process, the start-up's ATTR_WORDS).


def module_constants(path: str) -> list[tuple[str, int]]:
    out: list[tuple[str, int]] = []
    with open(path, encoding="utf-8") as f:
        for line in f:
            m = CONST_RE.match(line)
            if m:
                v = int(m.group(3))
                out.append((m.group(1), -v if m.group(2) else v))
    return out


def probe_lines(os_name: str, consts: list[tuple[str, int]]) -> list[str]:
    lines: list[str] = []
    for name, v in consts:
        if name in NOT_C:
            continue
        expr = SPECIAL[os_name].get(name) or SPECIAL["any"].get(name)
        if expr is None:
            expr = "(long long)(" + C_NAME.get(name, name) + ") == {v}"
        lines.append(f"_Static_assert({expr.format(v=v)}, \"{name} = {v}\");")
    return lines


def compile_probe(triple: str, lines: list[str], tmp: str, tag: str) -> subprocess.CompletedProcess:
    os_name = OS_OF[triple]
    src = os.path.join(tmp, f"{tag}-{triple}.c")
    with open(src, "w", encoding="utf-8") as f:
        for h in HEADERS[os_name][:1]:
            if h.startswith("#"):
                f.write(h + "\n")
        for h in COMMON_HEADERS + [h for h in HEADERS[os_name] if not h.startswith("#")]:
            f.write(f"#include {h}\n")
        f.write("\n".join(lines) + "\n")
    z = zig()
    assert z is not None
    return subprocess.run([z, "cc", "-target", ZIG_HEADERS[triple], "-c", src, "-o", os.path.join(tmp, tag + ".o")],
                          capture_output=True, text=True, timeout=300)


REPR_PROGRAM = r"""
extern "c" { fn printf(fmt: *u8, ...) i32 }
const S1 = @repr(c) struct { a: u8, b: u32, c: u16, d: u64 }
const S2 = @repr(c) struct { a: u8, b: i128, c: u8 }
const S3 = @repr(c) struct { a: f32, b: f64, c: u8 }
const S4 = @repr(c) struct { a: [3]u16, b: *u8, c: bool }
const S5 = @repr(c) struct { a: u8, inner: S1, z: u8 }
const S6 = @repr(c, packed) struct { a: u8, b: u32, c: u16 }
const S7 = @repr(c) struct { a: i16, b: [5]u8, c: f64, d: u8 }
const U1 = @repr(c) union { a: u8, b: u64, c: [3]u32 }

fn show(comptime T: type) void {
    unsafe { printf("%zu\n".ptr, T.size) }
    unsafe { printf("%zu\n".ptr, T.align) }
    comptime for f in T.fields {
        unsafe { printf("%zu\n".ptr, f.offset) }
    }
}

pub fn main() void {
    show(S1)
    show(S2)
    show(S3)
    show(S4)
    show(S5)
    show(S6)
    show(S7)
    show(U1)
}
"""
REPR_C = """#include <stddef.h>
#include <stdint.h>
#include <stdbool.h>
struct S1 { uint8_t a; uint32_t b; uint16_t c; uint64_t d; };
struct S2 { uint8_t a; __int128 b; uint8_t c; };
struct S3 { float a; double b; uint8_t c; };
struct S4 { uint16_t a[3]; const char *b; bool c; };
struct S5 { uint8_t a; struct S1 inner; uint8_t z; };
struct __attribute__((packed)) S6 { uint8_t a; uint32_t b; uint16_t c; };
struct S7 { int16_t a; uint8_t b[5]; double c; uint8_t d; };
union U1 { uint8_t a; uint64_t b; uint32_t c[3]; };
"""
REPR_SHAPES = [("struct S1", ["a", "b", "c", "d"]), ("struct S2", ["a", "b", "c"]), ("struct S3", ["a", "b", "c"]),
               ("struct S4", ["a", "b", "c"]), ("struct S5", ["a", "inner", "z"]), ("struct S6", ["a", "b", "c"]),
               ("struct S7", ["a", "b", "c", "d"]), ("union U1", ["a", "b", "c"])]


BORROW_PROGRAM = r"""
import std.fs.File
import std.io
import std.io.IoError
import std.target

fn log_twice(f: &mut File) IoError!void {
    let w = dyn io.Writer(f)
    let r = &f
    w.write_all("x")?
    let _ = r
    Ok({})
}

pub fn main(env: Env) !void {
    errdefer env.finish()
    var f = File.create(env.fs(), "/tmp/charmi-6h-borrow.txt")?
    errdefer f.close()
    comptime if target.is_macos() {
        log_twice(&mut f)?
    } else {
        log_twice(&mut f)?
    }
    f.close()?
    env.finish()
    Ok({})
}
"""


class InteractionTests(unittest.TestCase):
    """Per-OS paths are checked under their own `--target` only, and the
    same code is checked identically for every target (D-385)."""

    def errors(self, path: str, triple: str) -> list[tuple[str, int]]:
        r = charmi0(["check", path, "--target", triple, "--error-format=short"])
        self.assertNotIn("Traceback", r.stderr)
        return sorted((m.group(2), int(m.group(1))) for m in re.finditer(r":(\d+):\d+: error\[(\w+)\]", r.stderr))

    def test_branch_leak_per_target(self):
        path = os.path.join(REPO, "tests", "reject", "target_os_branch_leak.charmi")
        self.assertEqual(self.errors(path, "x86_64-unknown-linux-gnu"), [("L001", 23)])
        self.assertEqual(self.errors(path, "aarch64-unknown-linux-gnu"), [("L001", 23)])
        self.assertEqual(self.errors(path, "aarch64-apple-darwin"), [("L001", 33)])

    def test_example_leak_only_on_linux(self):
        path = os.path.join(REPO, "examples", "rejected", "target_branch_leak.charmi")
        self.assertEqual(self.errors(path, "x86_64-unknown-linux-gnu"), [("L001", 19)])
        self.assertEqual(self.errors(path, "aarch64-apple-darwin"), [])

    def test_borrows_through_dyn_are_the_same(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "borrow.charmi")
            with open(path, "w", encoding="utf-8") as f:
                f.write(BORROW_PROGRAM)
            got = [self.errors(path, t) for t in TRIPLES]
            self.assertTrue(len(got[0]) > 0 and got[0][0][0].startswith("B"), got)
            self.assertEqual(got[0], got[1])
            self.assertEqual(got[0], got[2])

    def test_interactions_program_checks_everywhere(self):
        path = os.path.join(REPO, "tests", "run", "target_os_interactions.charmi")
        for t in TRIPLES:
            self.assertEqual(self.errors(path, t), [], t)


# -- the run-test corpus, cross-linked (and run under qemu) -------------------------

# Programs that are about one architecture on purpose.
CROSS_SKIP = {"simd_abi.charmi": "keeps AVX2 closures made at compile time: x86-64 only (D-329)"}
OPENSSL_IMPORT = re.compile(r"^import std\.crypto(\.aes|\.rsa|\.\*)?(\.\w+)?\s*$", re.M)


def corpus_programs() -> list[str]:
    out: list[str] = []
    d = os.path.join(REPO, "tests", "run")
    for name in sorted(os.listdir(d)):
        if not name.endswith(".charmi") or name in CROSS_SKIP:
            continue
        path = os.path.join(d, name)
        with open(path, encoding="utf-8") as f:
            text = f.read()
        exp = parse_expectations(text)
        if exp.output is None and not exp.has_exit:
            continue
        if len(exp.errors) > 0 or len(exp.bindgens) > 0:
            continue
        uses_openssl = False
        for m in OPENSSL_IMPORT.finditer(text):
            if m.group(1) != "" and m.group(1) is not None and m.group(1) in (".aes", ".rsa", ".*"):
                uses_openssl = True
            elif m.group(1) is None and (m.group(2) is None or m.group(2) in (".aes", ".rsa")):
                uses_openssl = True
        if uses_openssl:
            continue
        out.append(path)
    return out


# This process's compile server (tests/forkserver.py), started by
# ``cross_results`` or the first ``cross_build``; closed at exit.
_SERVER: forkserver.CompileServer | None = None


def server() -> forkserver.CompileServer:
    env = dict(os.environ)
    env["PYTHONPATH"] = REPO + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    s = forkserver.CompileServer(env)
    atexit.register(s.close)
    return s


def cross_build(args: list[str], cc: str, tmp: str) -> tuple[int, str]:
    """``charmi0 ARGS`` with ``$CC`` = ``cc``, as ``charmi0`` runs it (a
    process of its own, so memory is returned after each program), forked
    from this worker's compile server when ``os.fork`` exists: (exit status,
    stdout + stderr)."""
    global _SERVER
    if not compiler.is_charmi0():
        # charmc is the compiler (D-1374): one process per program
        env = dict(os.environ)
        env["CC"] = cc
        try:
            b = subprocess.run(compiler.command() + args, cwd=REPO, env=env, stdin=subprocess.DEVNULL,
                               capture_output=True, text=True, timeout=600)
        except subprocess.TimeoutExpired:
            return 1, "timed out after 600 s\n"
        return b.returncode, b.stdout + b.stderr
    if not forkserver.available():
        b = charmi0(args, {"CC": cc})
        return b.returncode, b.stdout + b.stderr
    if _SERVER is None:
        _SERVER = server()
    out = _SERVER.run(args, REPO, 600, tmp, env={"CC": cc})
    times = os.environ.get("CHARMI_SHARD_TIMES", "")
    if times != "":
        with open(times, "a", encoding="utf-8") as f:
            f.write(f"0\tcross-compile {os.path.basename(args[1])} {args[3]}\t\t{out.cpu:.1f}\n")
    if out.timed_out:
        return 1, "timed out after 600 s\n" + out.stdout + out.stderr
    if out.start_error != "":
        return 1, out.start_error
    return out.returncode, out.stdout + out.stderr


if __name__ == "__main__":
    unittest.main()
