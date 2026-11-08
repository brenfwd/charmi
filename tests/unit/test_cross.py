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

from charmi0 import codegen
from charmi0 import targets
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


def host_is_x86_linux() -> bool:
    return sys.platform.startswith("linux") and targets.arch_of_triple(targets.host_triple_guess()) == "x86_64"


def charmi0(args: list[str], env_extra: dict[str, str] | None = None, cwd: str | None = None,
            timeout: int = 600) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    old = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = REPO if old == "" else REPO + os.pathsep + old
    if env_extra is not None:
        for k in env_extra:
            env[k] = env_extra[k]
    return subprocess.run([sys.executable, "-m", "charmi0"] + args, cwd=cwd or REPO, env=env,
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


def static_libc_aarch64() -> bool:
    """LLVM-libc for AArch64 is in the cache (`tools/llvm_libc_build.py`)."""
    from charmi0 import staticlink
    return staticlink.find_libc("aarch64", None)[0] != ""


def static_openssl_aarch64() -> bool:
    """...and the OpenSSL built against it (`tools/openssl_build.py`, D-459)."""
    from charmi0 import staticlink
    libc = staticlink.find_libc("aarch64", None)[0]
    return libc != "" and staticlink.find_openssl("aarch64", libc, None)[0] != ""


def can_run_static_aarch64() -> bool:
    return can_run_aarch64() and static_libc_aarch64()


def can_run_static_aarch64_openssl() -> bool:
    return can_run_static_aarch64() and static_openssl_aarch64()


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
    def test_parse_forms(self):
        cases = {
            "x86_64-unknown-linux-gnu": ("x86_64", "linux"),
            "aarch64-linux-gnu": ("aarch64", "linux"),
            "aarch64-unknown-linux-musl": ("aarch64", "linux"),
            "aarch64-apple-darwin": ("aarch64", "macos"),
            "arm64-apple-macosx11.0.0": ("aarch64", "macos"),
            "arm64-apple-darwin23.1.0": ("aarch64", "macos"),
            "x86_64-pc-windows-msvc": ("x86_64", "windows"),
            "x86_64-w64-mingw32": ("x86_64", "windows"),
            "aarch64-somevendor-linux-gnu": ("aarch64", "linux"),
            "riscv64-unknown-linux-gnu": ("", "linux"),
            "garbage": ("", ""),
            "": ("", ""),
            "---": ("", ""),
            "x86_64": ("x86_64", ""),
            "x86_64-apple": ("x86_64", "macos"),
            # An explicit Apple OS other than macOS is unknown (6h review).
            "aarch64-apple-ios": ("aarch64", ""),
            "aarch64-apple-tvos17.0": ("aarch64", ""),
            "arm64-apple-watchos": ("aarch64", ""),
        }
        for text in cases:
            t = targets.parse_triple(text)
            self.assertEqual((t.arch, t.os), cases[text], text)

    def test_supported_and_llvm_triple(self):
        for t in targets.SUPPORTED_TRIPLES:
            self.assertTrue(targets.target_supported(t), t)
        for t in ("x86_64-apple-darwin", "x86_64-pc-windows-msvc", "aarch64-pc-windows-msvc", "garbage",
                  "riscv64-unknown-linux-gnu", "aarch64-apple-ios", "aarch64-apple-tvos"):
            self.assertFalse(targets.target_supported(t), t)
        self.assertEqual(targets.llvm_triple("aarch64-apple-darwin"), "arm64-apple-macosx11.0.0")
        self.assertEqual(targets.llvm_triple("arm64-apple-macosx14.2"), "arm64-apple-macosx11.0.0")
        self.assertEqual(targets.llvm_triple("x86_64-unknown-linux-gnu"), "x86_64-unknown-linux-gnu")
        self.assertEqual(targets.MACOS_MIN, "11.0")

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

    def test_failed_cross_link_names_the_cc_hook(self):
        # 6h review: a cross link with the default linker that fails gets a
        # note about `$CC` (D-386); a native build or a set `$CC` gets none.
        from charmi0 import driver
        old = os.environ.pop("CC", None)
        try:
            hint = driver.cross_link_hint("aarch64-unknown-linux-gnu")
            self.assertIn('CC="zig cc -target aarch64-linux-gnu.2.35"', hint)
            self.assertIn("or build static with `--static`", hint)
            self.assertNotIn("musl", hint)
            self.assertNotIn('CC="zig cc -target x86_64', hint)
            self.assertIn('CC="zig cc -target aarch64-macos"', driver.cross_link_hint("aarch64-apple-darwin"))
            self.assertEqual(driver.cross_link_hint(targets.host_triple_guess()), "")
            self.assertEqual(driver.cross_link_hint(None), "")
            os.environ["CC"] = "cc"
            self.assertEqual(driver.cross_link_hint("aarch64-apple-darwin"), "")
        finally:
            os.environ.pop("CC", None)
            if old is not None:
                os.environ["CC"] = old
        with tempfile.TemporaryDirectory() as tmp:
            src = os.path.join(tmp, "p.charmi")
            with open(src, "w", encoding="utf-8") as f:
                f.write("pub fn main() void {}\n")
            env = dict(os.environ)
            env.pop("CC", None)
            env["PYTHONPATH"] = REPO
            r = subprocess.run([sys.executable, "-m", "charmi0", "build", src, "--target", "aarch64-unknown-linux-gnu",
                                "-o", os.path.join(tmp, "p")], cwd=REPO, env=env, stdin=subprocess.DEVNULL,
                               capture_output=True, text=True, timeout=600)
            self.assertNotIn("Traceback", r.stderr)
            if r.returncode != 0:
                self.assertIn("error[D002]", r.stderr)
                self.assertIn("for `aarch64-unknown-linux-gnu` set, for example, `CC=", r.stderr)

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


@unittest.skipUnless(host_is_x86_linux(), "the cross checks are written for an x86-64 Linux host")
class IrTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(prefix="charmi-cross-ir-")
        cls.src = os.path.join(cls.tmp.name, "prog.charmi")
        with open(cls.src, "w", encoding="utf-8") as f:
            f.write(STD_PROGRAM)
        cls.ir: dict[str, str] = {}
        cls.obj: dict[str, bytes] = {}
        for t in TRIPLES:
            ll = os.path.join(cls.tmp.name, t + ".ll")
            o = os.path.join(cls.tmp.name, t + ".o")
            r = charmi0(["build", cls.src, "--target", t, "--emit-llvm=" + ll, "--emit-obj", o])
            assert r.returncode == 0, r.stderr
            with open(ll, encoding="utf-8") as f:
                cls.ir[t] = f.read()
            with open(o, "rb") as f:
                cls.obj[t] = f.read()

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_triple_and_layout(self):
        want = {"x86_64-unknown-linux-gnu": "x86_64-unknown-linux-gnu",
                "aarch64-unknown-linux-gnu": "aarch64-unknown-linux-gnu",
                "aarch64-apple-darwin": "arm64-apple-macosx11.0.0"}
        for t in TRIPLES:
            text = self.ir[t]
            self.assertIn(f'target triple = "{want[t]}"', text)
            layout = re.search(r'target datalayout = "([^"]*)"', text)
            assert layout is not None
            parts = layout.group(1).split("-")
            self.assertIn("e", parts)  # little endian (create_target_machine's check)
            self.assertIn("i128:128", parts)  # i128 is aligned to 16 on every target
            self.assertIn("m:o" if OS_OF[t] == "macos" else "m:e", parts)

    def test_per_os_symbols_and_constants(self):
        for t in TRIPLES:
            text = self.ir[t]
            calls = set(re.findall(r"call [^\n]*@\"?([\w.]+)\"?\(", text))
            if OS_OF[t] == "macos":
                self.assertIn("__error", calls)
                for name in ("__errno_location", "statx", "clock_nanosleep", "pthread_getattr_np",
                             "pthread_get_stackaddr_np"):
                    self.assertNotIn(name, calls, t)
                self.assertTrue({"fstat", "nanosleep", "fcntl", "mmap", "pthread_attr_setstack"} <= calls, calls)
                flags = (1 | 512 | 1024, 16777216)  # O_WRONLY | O_CREAT | O_TRUNC, O_CLOEXEC
            else:
                self.assertIn("__errno_location", calls)
                for name in ("__error", "statx", "nanosleep", "syscall", "pthread_getattr_np",
                             "pthread_get_stackaddr_np"):
                    self.assertNotIn(name, calls, t)
                # POSIX stat / fstat and the start-up's own stack (D-458)
                self.assertTrue({"fstat", "clock_nanosleep", "fsync", "mmap", "pthread_attr_setstack"} <= calls, calls)
                flags = (1 | 64 | 512, 524288)
            opens = re.findall(r"call i32 \(ptr, i32, \.\.\.\) @open\(ptr [^,]+, i32 (\d+|%[\w.]+)", text)
            self.assertTrue(len(opens) > 0, t)
            self.assertIn(f"i32 {flags[0]}", text, t)
            self.assertRegex(text, r"or i32 %[\w.]+, " + str(flags[1]) + r"\b")

    def test_variadic_calls_are_var_arg(self):
        for t in TRIPLES:
            self.assertRegex(self.ir[t], r"call i32 \(ptr, \.\.\.\) @printf\(ptr [^,]+, i32 7, i64 ")
            self.assertRegex(self.ir[t], r"declare i32 @printf\(ptr, \.\.\.\)")

    def test_unused_externs_are_no_symbols(self):
        # The other OS's externs are declared (both per-OS modules are
        # checked) but nothing calls them, so the object never names them.
        linux_only = (b"__errno_location", b"pipe2", b"accept4", b"epoll_", b"eventfd", b"getrandom",
                      b"clock_nanosleep", b"getauxval")
        mac_only = (b"__error\x00", b"kqueue", b"kevent", b"getentropy", b"__ulock", b"sysctlbyname")
        never = (b"statx", b"syscall", b"pthread_getattr_np", b"pthread_get_stackaddr_np", b"addinherit_np")
        for t in TRIPLES:
            data = self.obj[t]
            others = mac_only if OS_OF[t] == "linux" else linux_only
            for name in others + never:
                self.assertNotIn(name, data, f"{t} object names {name!r}")
        self.assertEqual(self.obj["aarch64-apple-darwin"][:4], b"\xcf\xfa\xed\xfe")  # Mach-O 64
        self.assertEqual(self.obj["aarch64-unknown-linux-gnu"][:4], b"\x7fELF")

    def test_large_hfa_slot(self):
        # An AArch64 HFA of four f64 (32 bytes) crosses in d0..d3 through a
        # 32-byte scratch slot (a 16-byte one lost f2 / f3; D-386).
        prog = ("const E4 = @repr(c) struct { a: f64, b: f64, c: f64, d: f64 }\n"
                "extern \"c\" { fn echo(x: E4) E4 }\n"
                "pub fn main() void {\n"
                "    let r = unsafe { echo(E4 { a: 1.0, b: 2.0, c: 3.0, d: 4.0 }) }\n"
                "    let _ = r.d\n}\n")
        with tempfile.TemporaryDirectory() as tmp:
            src = os.path.join(tmp, "hfa.charmi")
            with open(src, "w", encoding="utf-8") as f:
                f.write(prog)
            for t in ("aarch64-unknown-linux-gnu", "aarch64-apple-darwin"):
                ll = os.path.join(tmp, t + ".ll")
                r = charmi0(["build", src, "--target", t, "--emit-llvm=" + ll, "--emit-obj", os.path.join(tmp, "h.o")])
                self.assertEqual(r.returncode, 0, r.stderr)
                with open(ll, encoding="utf-8") as f:
                    text = f.read()
                if t == "aarch64-apple-darwin":
                    # DarwinPCS packs stack arguments: no alignstack (clang).
                    self.assertIn("@echo([4 x double]", text)
                    self.assertNotIn("alignstack", text)
                else:
                    self.assertIn("@echo([4 x double] alignstack(8)", text)
                self.assertNotIn("alloca [16 x i8]", text)
                self.assertEqual(text.count("alloca [32 x i8]"), 2)

    def test_macos_spawn_inherits_and_accept_blocks(self):
        # D-458: no target spawns with POSIX_SPAWN_CLOEXEC_DEFAULT or names
        # `posix_spawn_file_actions_addinherit_np` (every descriptor std
        # makes is close-on-exec; macOS makes its two-call ones and spawns
        # under the descriptor lock); BSD `accept` copies the listener's
        # O_NONBLOCK, so macOS's accept_fd clears it (fcntl F_GETFL = 3 /
        # F_SETFL = 4).  Checked statically: no Mac here.
        with tempfile.TemporaryDirectory() as tmp:
            for name in ("process_inherit_stdio", "net_nonblocking"):
                src = os.path.join(REPO, "tests", "run", name + ".charmi")
                for t in TRIPLES:
                    ll = os.path.join(tmp, name + t + ".ll")
                    o = os.path.join(tmp, name + t + ".o")
                    r = charmi0(["build", src, "--target", t, "--emit-llvm=" + ll, "--emit-obj", o])
                    self.assertEqual(r.returncode, 0, r.stderr)
                    with open(ll, encoding="utf-8") as f:
                        text = f.read()
                    with open(o, "rb") as f:
                        data = f.read()
                    self.assertNotIn("addinherit_np", text, t)
                    self.assertNotIn(b"addinherit_np", data, t)
                    if name == "process_inherit_stdio":
                        # the spawn's flags are POSIX_SPAWN_SETSIGDEF (4) alone
                        self.assertRegex(text, r"@posix_spawnattr_setflags\(ptr [^,]+, i16 (signext |zeroext )?4\)")
                        m = re.search(r'^define [^\n]*std\.sys\.spawnp_locked"\(.*?^}', text, re.M | re.S)
                        assert m is not None
                        self.assertIn("std.sys.fd_lock_take", m.group(0))  # taken on macOS only
                    if OS_OF[t] == "linux":
                        continue
                    if name != "net_nonblocking":
                        continue
                    m = re.search(r'^define [^\n]*std\.sys\.macos\.accept_fd"\(.*?^}', text, re.M | re.S)
                    assert m is not None
                    self.assertIn("std.sys.macos.set_blocking", m.group(0))
                    m = re.search(r'^define [^\n]*std\.sys\.macos\.set_blocking"\(.*?^}', text, re.M | re.S)
                    assert m is not None
                    self.assertIn("@fcntl(i32 %", m.group(0))
                    self.assertRegex(m.group(0), r"@fcntl\(i32 %[\w.]+, i32 4, i32 %")

    def test_startup_maps_the_main_stack_on_every_target(self):
        # D-458: every target's start-up maps the main thread's stack itself
        # (mmap of a PROT_NONE guard and the stack, MAP_PRIVATE | MAP_ANONYMOUS
        # = 34 on Linux, MAP_PRIVATE | MAP_ANON = 4098 on macOS), makes the
        # stack readable and writable and gives it to the thread with
        # pthread_attr_setstack; the @recursive limit is the thread's stack
        # pointer minus --main-stack (D-129).  No target asks the C library
        # for a thread's stack.  The macOS executable links in the corpus
        # stage (CorpusTests); here its IR.
        from charmi0 import codegen
        src = os.path.join(REPO, "tests", "run", "recursive_depth_limit.charmi")
        main_stack = 16 * 1024 * 1024
        with tempfile.TemporaryDirectory() as tmp:
            for t in TRIPLES:
                ll = os.path.join(tmp, t + ".ll")
                r = charmi0(["build", src, "--target", t, "--main-stack", "16M", "--emit-llvm=" + ll,
                             "--emit-obj", os.path.join(tmp, t + ".o")])
                self.assertEqual(r.returncode, 0, r.stderr)
                with open(ll, encoding="utf-8") as f:
                    text = f.read()
                main = text.split("define i32 @main(")[1].split("\n}\n")[0]
                flags = 4098 if OS_OF[t] == "macos" else 34
                self.assertRegex(main, r"@mmap\(ptr null, i64 %[\w.\"]+, i32 0, i32 " + str(flags)
                                 + r", i32 -1, i64 0\)")
                self.assertRegex(main, r"@mprotect\(ptr %[\w.\"]+, i64 %[\w.\"]+, i32 3\)")
                self.assertIn("@pthread_attr_setstack(", main)
                self.assertIn(f"i64 {codegen.thread_stack_size(main_stack)}", main)
                start = text.split('define internal ptr @"charmi:start"(')[1].split("\n}\n")[0]
                self.assertIn(f"sub i64 %sp, {main_stack}", start)
                for name in ("pthread_getattr_np", "pthread_attr_getstack", "pthread_get_stackaddr_np",
                             "pthread_get_stacksize_np"):
                    self.assertNotIn(name, text, t)

    def test_stack_hfa_matches_clang(self):
        # 6h review: an HFA passed on the stack after a float.  AAPCS64
        # (Linux) rounds its slot to 8 bytes (alignstack(8)); DarwinPCS
        # packs it at its natural alignment (no alignstack), so in
        # g(8 x f64, f32 s, P2 p) p.x is at [sp+4] on macOS.  The call's
        # parameter types equal clang's (zig cc -S -emit-llvm) on each triple.
        prog = ("const P2 = @repr(c) struct { x: f32, y: f32 }\n"
                "extern \"c\" { fn g(a: f64, b: f64, c: f64, d: f64, e: f64, f: f64, h: f64, i: f64,"
                " s: f32, p: P2) f64 }\n"
                "pub fn main() void {\n"
                "    let r = unsafe { g(1.0, 2.0, 3.0, 4.0, 5.0, 6.0, 7.0, 8.0, 9.0, P2 { x: 10.0, y: 11.0 }) }\n"
                "    if r != 0.0 { return }\n}\n")
        csrc = ("typedef struct P2 { float x, y; } P2;\n"
                "double g(double, double, double, double, double, double, double, double, float, P2);\n"
                "double caller(void) { P2 p = {10, 11}; return g(1,2,3,4,5,6,7,8,9,p); }\n")
        want_decl = {"aarch64-unknown-linux-gnu": "float, [2 x float] alignstack(8))",
                     "aarch64-apple-darwin": "float, [2 x float])"}
        with tempfile.TemporaryDirectory() as tmp:
            src = os.path.join(tmp, "hfa_stack.charmi")
            with open(src, "w", encoding="utf-8") as f:
                f.write(prog)
            cfile = os.path.join(tmp, "hfa_stack.c")
            with open(cfile, "w", encoding="utf-8") as f:
                f.write(csrc)
            for t in want_decl:
                ll = os.path.join(tmp, t + ".ll")
                r = charmi0(["build", src, "--target", t, "--emit-llvm=" + ll, "--emit-obj", os.path.join(tmp, "h.o")])
                self.assertEqual(r.returncode, 0, r.stderr)
                with open(ll, encoding="utf-8") as f:
                    text = f.read()
                decl = [ln for ln in text.splitlines() if ln.startswith("declare double @g(")]
                self.assertEqual(len(decl), 1, text)
                self.assertTrue(decl[0].endswith(want_decl[t] + " #0") or decl[0].endswith(want_decl[t]), decl[0])
                z = zig()
                if z is None:
                    print("skip: zig not found, clang comparison not run", file=sys.stderr)
                    continue
                cll = os.path.join(tmp, t + ".c.ll")
                subprocess.run([z, "cc", "-target", ZIG_HEADERS[t], "-S", "-emit-llvm", "-O0", cfile, "-o", cll],
                               check=True, capture_output=True, timeout=300)
                with open(cll, encoding="utf-8") as f:
                    ctext = f.read()
                calls = re.findall(r"call double @g\((.*)\)(?:, !dbg !\d+)?$", ctext, re.MULTILINE)
                self.assertEqual(len(calls), 1, ctext)
                ctypes = [re.sub(r" (noundef )?%?[\w.+-]+$", "", a.strip()).replace(" noundef", "")
                          for a in calls[0].split(", ")]
                params = decl[0][decl[0].index("(") + 1:decl[0].rindex(")")]
                self.assertEqual([a.strip() for a in params.split(", ")], ctypes)

    def test_dwarf_in_mach_o(self):
        with tempfile.TemporaryDirectory() as tmp:
            o = os.path.join(tmp, "g.o")
            r = charmi0(["build", self.src, "--target", "aarch64-apple-darwin", "-g", "--emit-obj", o])
            self.assertEqual(r.returncode, 0, r.stderr)
            with open(o, "rb") as f:
                data = f.read()
            self.assertIn(b"__debug_info", data)
            self.assertIn(b"__debug_line", data)
            self.assertIn(b"__DWARF", data)

    def test_frame_sizes_per_target(self):
        # P007 checks each `--target`'s own frames: the stack report reads
        # the frame sizes LLVM reported for that target's object.
        from charmi0 import driver
        from charmi0.diagnostics import Diagnostics
        sizes = {}
        for t in TRIPLES:
            diags = Diagnostics()
            opts = driver.Options(target_triple=t)
            opts.emit_obj_path = os.path.join(self.tmp.name, t + ".p.o")
            res = driver.compile_file(self.src, opts, diags)
            self.assertFalse(diags.has_errors, diags.render("short"))
            self.assertTrue(len(res.frame_sizes) > 10, t)
            self.assertIsNotNone(res.stack_bound, t)
            sizes[t] = res.frame_sizes
        self.assertEqual(set(sizes["x86_64-unknown-linux-gnu"]) & {"main"},
                         set(sizes["aarch64-apple-darwin"]) & {"main"})


@unittest.skipUnless(host_is_x86_linux(), "the cross checks are written for an x86-64 Linux host")
class HeaderTests(unittest.TestCase):
    def test_executable_headers(self):
        if zig() is None:
            print("skip: zig is not installed (the cross links need `zig cc`)", file=sys.stderr)
            self.skipTest("zig is not installed")
        with tempfile.TemporaryDirectory() as tmp:
            src = os.path.join(tmp, "hello.charmi")
            with open(src, "w", encoding="utf-8") as f:
                f.write("pub fn main(env: Env) !void {\n    errdefer env.finish()\n    var o = env.stdout()\n"
                        "    o.print(\"hello\\n\")?\n    env.finish()\n    Ok({})\n}\n")
            for t in TRIPLES:
                exe = os.path.join(tmp, "hello-" + t)
                extra = None if t == HOST else {"CC": zig_cc(t)}
                r = charmi0(["build", src, "--target", t, "-o", exe], extra)
                self.assertEqual(r.returncode, 0, r.stderr)
                with open(exe, "rb") as f:
                    head = f.read(64)
                if OS_OF[t] == "macos":
                    self.assertEqual(head[:4], b"\xcf\xfa\xed\xfe")  # MH_MAGIC_64, little endian
                    self.assertEqual(int.from_bytes(head[4:8], "little"), 0x0100000C)  # CPU_TYPE_ARM64
                    self.assertEqual(int.from_bytes(head[12:16], "little"), 2)  # MH_EXECUTE
                else:
                    self.assertEqual(head[:4], b"\x7fELF")
                    self.assertEqual(head[4], 2)  # ELFCLASS64
                    self.assertEqual(head[5], 1)  # little endian
                    machine = int.from_bytes(head[18:20], "little")
                    self.assertEqual(machine, 0x3E if t.startswith("x86_64") else 0xB7)
            if can_run_static_aarch64():
                # the static AArch64 build (LLVM-libc) is a runnable executable
                exe = os.path.join(tmp, "hello-static")
                st = "aarch64-unknown-linux-llvm"
                r = charmi0(["build", src, "--target", st, "-o", exe], {"CC": zig_cc(st)})
                self.assertEqual(r.returncode, 0, r.stderr)
                p = subprocess.run(run_argv(st, exe), capture_output=True, text=True, timeout=60)
                self.assertEqual((p.returncode, p.stdout), (0, "hello\n"))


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
LAYOUTS = {
    "linux": [
        "offsetof(struct addrinfo, ai_addr) == 24", "offsetof(struct addrinfo, ai_canonname) == 32",
        "offsetof(struct sockaddr_in, sin_family) == 0", "sizeof(((struct sockaddr_in *)0)->sin_family) == 2",
        "sizeof(posix_spawn_file_actions_t) <= 128", "sizeof(posix_spawnattr_t) <= 512", "sizeof(sigset_t) <= 128",
    ],
    "macos": [
        "offsetof(struct addrinfo, ai_canonname) == 24", "offsetof(struct addrinfo, ai_addr) == 32",
        "offsetof(struct sockaddr_in, sin_len) == 0", "offsetof(struct sockaddr_in, sin_family) == 1",
        "offsetof(struct sockaddr_in6, sin6_len) == 0", "offsetof(struct sockaddr_in6, sin6_family) == 1",
        "sizeof(struct kevent) == 32", "offsetof(struct kevent, filter) == 8", "offsetof(struct kevent, flags) == 10",
        "offsetof(struct kevent, fflags) == 12", "offsetof(struct kevent, data) == 16",
        "offsetof(struct kevent, udata) == 24", "sizeof(posix_spawn_file_actions_t) <= 128",
        "sizeof(posix_spawnattr_t) <= 512", "sizeof(sigset_t) <= 128",
    ],
    "any": [
        "sizeof(struct timespec) == 16", "sizeof(struct timeval) == 16", "offsetof(struct timeval, tv_usec) == 8",
        "offsetof(struct sockaddr_in, sin_port) == 2", "offsetof(struct sockaddr_in, sin_addr) == 4",
        "offsetof(struct sockaddr_in6, sin6_port) == 2", "offsetof(struct sockaddr_in6, sin6_flowinfo) == 4",
        "offsetof(struct sockaddr_in6, sin6_addr) == 8", "offsetof(struct sockaddr_in6, sin6_scope_id) == 24",
        f"sizeof(pthread_attr_t) <= {codegen.ATTR_WORDS * 8}", "sizeof(pthread_attr_t) <= 64",
        "sizeof(pthread_t) == 8",
    ],
}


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


@unittest.skipUnless(host_is_x86_linux(), "the cross checks are written for an x86-64 Linux host")
class ProbeTests(unittest.TestCase):
    def setUp(self):
        if zig() is None:
            print("skip: zig is not installed (the probes compile with `zig cc`)", file=sys.stderr)
            self.skipTest("zig is not installed")

    def test_sys_constants_match_the_headers(self):
        shared = module_constants(os.path.join(REPO, "std", "sys.charmi"))
        per_os = {"linux": module_constants(os.path.join(REPO, "std", "sys", "linux.charmi")),
                  "macos": module_constants(os.path.join(REPO, "std", "sys", "macos.charmi"))}
        self.assertTrue(len(shared) > 40 and len(per_os["linux"]) > 40 and len(per_os["macos"]) > 40)
        with tempfile.TemporaryDirectory() as tmp:
            for t in TRIPLES:
                os_name = OS_OF[t]
                lines = probe_lines(os_name, shared) + probe_lines(os_name, per_os[os_name])
                for fact in LAYOUTS[os_name] + LAYOUTS["any"]:
                    lines.append(f"_Static_assert({fact}, \"{fact}\");")
                if os_name == "linux":
                    size = 12 if t.startswith("x86_64") else 16
                    lines.append(f"_Static_assert(sizeof(struct epoll_event) == {size}, \"epoll_event\");")
                self.assertGreater(len(lines), 120)
                r = compile_probe(t, lines, tmp, "consts")
                with self.subTest(triple=t):
                    self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                # The probe is not vacuous: a wrong value fails it.
                bad = compile_probe(t, lines + ["_Static_assert(O_CREAT == 12345, \"wrong\");"], tmp, "bad")
                self.assertNotEqual(bad.returncode, 0)
                self.assertIn("wrong", bad.stdout + bad.stderr)

    # SO_RCVTIMEO_OLD / _NEW and SO_SNDTIMEO_OLD / _NEW of <asm-generic/socket.h>:
    # glibc's 64-bit headers name the old numbers, LLVM-libc's the new ones;
    # the kernel treats them alike where `time_t` is 64 bits (D-500).
    TIME64_ALIAS = {"SO_RCVTIMEO": 66, "SO_SNDTIMEO": 67}

    def test_sys_constants_match_llvm_libc_headers(self):
        # Phase 7d (decisions D-453): the same constants and layouts, against the
        # headers of an LLVM-libc install (`<install>/include`, compiled with
        # `clang --target=ARCH-unknown-linux-llvm -nostdinc -isystem`).  A macro
        # LLVM-libc does not define is skipped (`#ifdef`), a layout std relies on
        # in a static build is checked.  Skipped without the cache.
        from charmi0 import staticlink
        clang = shutil.which("clang")
        if clang is None:
            self.skipTest("no clang")
        shared = module_constants(os.path.join(REPO, "std", "sys.charmi"))
        linux = module_constants(os.path.join(REPO, "std", "sys", "linux.charmi"))
        checked = 0
        for arch in ("x86_64", "aarch64"):
            libc, why = staticlink.find_libc(arch, None)
            if libc == "":
                print("skip: no " + arch + " LLVM-libc in the cache (" + why + ")", file=sys.stderr)
                if os.environ.get("CHARMI_CI", "") == "1":
                    self.fail("no " + arch + " LLVM-libc in the cache; ci.sh's static stage builds it")
                continue
            lines: list[str] = []
            for name, v in shared + linux:
                if name in NOT_C:
                    continue
                expr = SPECIAL["linux"].get(name) or SPECIAL["any"].get(name)
                cname = C_NAME.get(name, name)
                if name in self.TIME64_ALIAS:
                    # LLVM-libc (main, D-500) names the kernel's 64-bit-time
                    # option; on these 64-bit targets it is the same option as
                    # std's (both take a 64-bit `struct timeval`)
                    alt = self.TIME64_ALIAS[name]
                    lines.append(f"#ifdef {cname}\n_Static_assert((long long)({cname}) == {v} || (long long)({cname})"
                                 f" == {alt}, \"{name} = {v} or {alt}\");\n#endif")
                elif expr is None:
                    lines.append(f"#ifdef {cname}\n_Static_assert((long long)({cname}) == {v}, \"{name} = {v}\");\n#endif")
                else:
                    lines.append(f"_Static_assert({expr.format(v=v)}, \"{name} = {v}\");")
            for fact in ("sizeof(pthread_attr_t) <= " + str(codegen.ATTR_WORDS * 8), "sizeof(pthread_t) == 8",
                         "offsetof(struct dirent, d_type) == 18", "offsetof(struct dirent, d_name) == 19",
                         "sizeof(struct sockaddr_in) == 16", "sizeof(struct sockaddr_in6) == 28",
                         "offsetof(struct sockaddr_in, sin_port) == 2", "offsetof(struct sockaddr_in6, sin6_addr) == 8",
                         "sizeof(struct timespec) == 16"):
                lines.append(f"_Static_assert({fact}, \"{fact}\");")
            # LLVM-libc's headers have no `struct sockaddr_in` / `sockaddr_in6`
            # (its <netinet/in.h> holds macros only) and no `struct statx`:
            # those are the kernel's ABI, checked against the kernel headers
            # of the install (<linux/in.h>, <linux/in6.h>, <linux/stat.h>) in
            # a file of their own, as the two sets of headers do not mix.
            # `struct addrinfo` is the patched LLVM-libc's (<netdb.h>, D-456).
            kernel_lines = [ln for ln in lines if "sockaddr_in" in ln or "statx" in ln]
            libc_lines = [ln for ln in lines if ln not in kernel_lines]
            self.assertTrue(any("addrinfo" in ln for ln in libc_lines))
            self.assertGreater(len(kernel_lines), 4)
            heads = ["<stddef.h>", "<errno.h>", "<fcntl.h>", "<dirent.h>", "<pthread.h>", "<poll.h>", "<signal.h>",
                     "<sys/mman.h>", "<sys/socket.h>", "<sys/stat.h>", "<sys/wait.h>", "<time.h>", "<unistd.h>",
                     "<netinet/in.h>", "<netinet/tcp.h>", "<netdb.h>"]
            kernel_heads = ["<stddef.h>", "<linux/in.h>", "<linux/in6.h>", "<linux/stat.h>"]
            resource = subprocess.run([clang, "-print-resource-dir"], capture_output=True, text=True).stdout.strip()
            with tempfile.TemporaryDirectory() as tmp:
                for name, hs, ls in (("probe", heads, libc_lines), ("kernel", kernel_heads, kernel_lines)):
                    src = os.path.join(tmp, name + ".c")
                    with open(src, "w", encoding="utf-8") as f:
                        for h in hs:
                            f.write("#if __has_include(" + h + ")\n#include " + h + "\n#endif\n")
                        f.write("\n".join(ls) + "\n")
                    r = subprocess.run([clang, "--target=" + arch + "-unknown-linux-llvm", "-nostdinc", "-isystem",
                                        os.path.join(libc, "include"), "-isystem", resource + "/include", "-c", src,
                                        "-o", os.path.join(tmp, name + ".o")],
                                       capture_output=True, text=True, timeout=300)
                    with self.subTest(arch=arch, part=name):
                        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                checked += 1
        if checked == 0:
            self.skipTest("no LLVM-libc in the cache")

    def test_repr_c_layouts_match_c(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = os.path.join(tmp, "repr.charmi")
            with open(src, "w", encoding="utf-8") as f:
                f.write(REPR_PROGRAM)
            for t in TRIPLES:
                ll = os.path.join(tmp, t + ".ll")
                r = charmi0(["build", src, "--target", t, "--emit-llvm=" + ll, "--emit-obj",
                             os.path.join(tmp, t + ".o")])
                self.assertEqual(r.returncode, 0, r.stderr)
                with open(ll, encoding="utf-8") as f:
                    nums = [int(x) for x in re.findall(r"@printf\(ptr [^,]+, i64 (\d+)\)", f.read())]
                lines = [REPR_C]
                k = 0
                for cname, fields in REPR_SHAPES:
                    lines.append(f"_Static_assert(sizeof({cname}) == {nums[k]}, \"{cname} size\");")
                    lines.append(f"_Static_assert(_Alignof({cname}) == {nums[k + 1]}, \"{cname} align\");")
                    k += 2
                    for fname in fields:
                        lines.append(f"_Static_assert(offsetof({cname}, {fname}) == {nums[k]}, \"{cname}.{fname}\");")
                        k += 1
                self.assertEqual(k, len(nums))
                c = os.path.join(tmp, "repr-" + t + ".c")
                with open(c, "w", encoding="utf-8") as f:
                    f.write("\n".join(lines) + "\n")
                z = zig()
                assert z is not None
                p = subprocess.run([z, "cc", "-target", ZIG_HEADERS[t], "-c", c, "-o", os.path.join(tmp, "r.o")],
                                   capture_output=True, text=True, timeout=300)
                with self.subTest(triple=t):
                    self.assertEqual(p.returncode, 0, p.stdout + p.stderr)


@unittest.skipUnless(host_is_x86_linux(), "the cross checks are written for an x86-64 Linux host")
class StdTests(unittest.TestCase):
    def test_std_tests_build_for_macos(self):
        if zig() is None:
            print("skip: zig is not installed", file=sys.stderr)
            self.skipTest("zig is not installed")
        with tempfile.TemporaryDirectory() as tmp:
            t = "aarch64-apple-darwin"
            stub = stub_crypto(tmp, t)
            r = charmi0(["test", os.path.join(REPO, "std"), "--target", t, "--no-run", "--link-arg", "-L" + stub],
                        {"CC": zig_cc(t)}, timeout=1200)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertRegex(r.stdout, r"built \d+ tests \(not run: --no-run\)")

    def test_std_tests_build_for_aarch64_linux(self):
        if zig() is None:
            print("skip: zig is not installed", file=sys.stderr)
            self.skipTest("zig is not installed")
        with tempfile.TemporaryDirectory() as tmp:
            t = "aarch64-unknown-linux-gnu"
            stub = stub_crypto(tmp, t)
            r = charmi0(["test", os.path.join(REPO, "std"), "--target", t, "--no-run", "--link-arg", "-L" + stub],
                        {"CC": zig_cc(t)}, timeout=1200)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertRegex(r.stdout, r"built \d+ tests \(not run: --no-run\)")

    def test_std_tests_run_on_aarch64_linux_static(self):
        # LLVM-libc, no sysroot: the AArch64 std tests run under qemu, the
        # OpenSSL-backed modules too (libcrypto built against LLVM-libc, D-459)
        if zig() is None or not can_run_static_aarch64_openssl():
            print("skip: zig, qemu-aarch64 or the AArch64 LLVM-libc / OpenSSL cache is missing", file=sys.stderr)
            self.skipTest("zig, qemu-aarch64 or the AArch64 LLVM-libc / OpenSSL cache is missing")
        if not os.path.exists("/proc/sys/fs/binfmt_misc/qemu-aarch64"):
            self.skipTest("`charmi0 test` runs the executable directly: needs qemu-aarch64's binfmt_misc entry")
        t = "aarch64-unknown-linux-llvm"
        r = charmi0(["test", os.path.join(REPO, "std"), "--target", t], {"CC": zig_cc(t)}, timeout=1800)
        self.assertEqual(r.returncode, 0, r.stdout[-3000:] + r.stderr[-2000:])
        self.assertRegex(r.stdout, r"test result: ok\. (\d+) passed")
        self.assertNotIn("skipping the OpenSSL-backed modules", r.stderr)

    def test_no_hard_coded_page_size(self):
        found: list[str] = []
        std = os.path.join(REPO, "std")
        for root, _dirs, files in os.walk(std):
            for name in files:
                if not name.endswith(".charmi"):
                    continue
                path = os.path.join(root, name)
                with open(path, encoding="utf-8") as f:
                    for i, line in enumerate(f):
                        code = line.split("//")[0]
                        if re.search(r"\bpage\w*\b[^\n]*\b(4096|0x1000)\b|\b(4096|0x1000)\b[^\n]*\bpage", code):
                            found.append(f"{os.path.relpath(path, REPO)}:{i + 1}: {line.strip()}")
        # The one sanctioned literal: `page_size`'s fallback when the OS
        # reports nothing usable (16 KiB on macOS).
        self.assertEqual([x for x in found if "fallback" not in x and "Linux => 4096" not in x], [])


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


def cross_one(item: tuple[str, str, str, bool]) -> tuple[str, str]:
    """Build ``path`` for ``triple`` with ``cc`` (``cross_build``) and, when
    ``run``, run it and compare its output and exit status: ("ok" |
    "build" | "run", detail)."""
    path, triple, cc, run = item
    t0 = time.monotonic()
    try:
        return cross_one_timed(path, triple, cc, run)
    finally:
        out = os.environ.get("CHARMI_SHARD_TIMES", "")
        if out != "":
            with open(out, "a", encoding="utf-8") as f:
                f.write(f"{time.monotonic() - t0:.1f}\tcross {os.path.basename(path)} {triple}\n")


def cross_one_timed(path: str, triple: str, cc: str, run: bool) -> tuple[str, str]:
    with open(path, encoding="utf-8") as f:
        exp = parse_expectations(f.read())
    tmp = tempfile.mkdtemp(prefix="charmi-cross-")
    try:
        args: list[str] = []
        inc: list[str] = []
        if triple.endswith("-llvm"):
            # a static build's C sources see LLVM-libc's headers (the `-none`
            # target of zig cc has none of its own; D-455)
            from charmi0 import staticlink
            libc = staticlink.find_libc(triple.split("-")[0], None)[0]
            inc = ["-isystem", os.path.join(libc, "include")]
        for k, c in enumerate(exp.c_sources):
            obj = os.path.join(tmp, f"c{k}.o")
            p = subprocess.run(cc.split() + ["-c", "-fPIC"] + inc + [os.path.join(os.path.dirname(path), c), "-o", obj],
                               capture_output=True, text=True, timeout=300)
            if p.returncode != 0:
                return ("build", "c-source: " + p.stdout + p.stderr)
            args.append("--link-arg=" + obj)
        exe = os.path.join(tmp, "prog")
        code, out = cross_build(["build", path, "--target", triple, "-o", exe, "--error-format=short"] + args, cc,
                                tmp)
        if code != 0 or not os.path.exists(exe):
            return ("build", out[-3000:])
        if not run:
            return ("ok", "")
        env = dict(os.environ)
        for k2, v2 in exp.run_env:
            env[k2] = v2
        try:
            p = subprocess.run(run_argv(triple, exe) + exp.run_args, input=exp.stdin if exp.stdin is not None else "",
                               capture_output=True, text=True, timeout=120, env=env, cwd=tmp)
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


@unittest.skipUnless(host_is_x86_linux(), "the cross checks are written for an x86-64 Linux host")
@unittest.skipIf(os.environ.get("CHARMI_CROSS", "") == "skip",
                 "CHARMI_CROSS=skip: ./ci.sh runs the cross corpus in its own `cross` stage")
class CorpusTests(unittest.TestCase):
    @corpus_wide
    def test_corpus_links_and_runs(self):
        if zig() is None:
            print("skip: zig is not installed (the cross links need `zig cc`)", file=sys.stderr)
            self.skipTest("zig is not installed")
        run_arm = can_run_static_aarch64()
        if not run_arm:
            print("skip: qemu-aarch64 or the AArch64 LLVM-libc cache is missing: the aarch64 Linux programs are "
                  "linked (-gnu, by zig), not run", file=sys.stderr)
        items: list[tuple[str, str, str, bool]] = []
        for path in corpus_programs():
            items.append((path, "aarch64-unknown-linux-gnu", zig_cc("aarch64-unknown-linux-gnu"), False))
            if run_arm:
                # static (LLVM-libc), run under qemu: the same output as the dynamic x86-64 run
                items.append((path, "aarch64-unknown-linux-llvm", zig_cc("aarch64-unknown-linux-llvm"), True))
            items.append((path, "aarch64-apple-darwin", zig_cc("aarch64-apple-darwin"), False))
        self.assertGreater(len(items), 400)
        for item, get in cross_results(items):
            with self.subTest(program=os.path.relpath(item[0], REPO), triple=item[1]):
                status, detail = get()
                self.assertEqual(status, "ok", detail)


def cross_results(items: list[tuple[str, str, str, bool]]):
    """(item, get) per item in order, ``get()`` giving ``cross_one(item)``:
    with ``os.fork``, ``CHARMI_TEST_PROCS`` threads of this process share
    one compile server (every compile and run is a process of its own
    anyway, so no worker processes are needed); else ``each_result``."""
    global _SERVER
    if not forkserver.available():
        yield from each_result(cross_one, items)
        return
    items = corpus_slice(items)
    if compiler.is_charmi0():
        _SERVER = server()

    def one(item: tuple[str, str, str, bool]) -> tuple[str, str]:
        with jobserver.token(low=True):  # ./ci.sh's job server (tests/jobserver.py)
            return cross_one(item)

    with jobserver.lend(), ThreadPoolExecutor(max_workers=max(1, workers())) as pool:
        futures = [pool.submit(one, item) for item in items]
        try:
            for item, fut in zip(items, futures):
                yield item, fut.result
        finally:
            for fut in futures:
                fut.cancel()


@unittest.skipUnless(host_is_x86_linux(), "the cross checks are written for an x86-64 Linux host")
class DeterminismTests(unittest.TestCase):
    def test_macos_ir_is_deterministic(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = os.path.join(tmp, "prog.charmi")
            with open(src, "w", encoding="utf-8") as f:
                f.write(STD_PROGRAM)
            texts = []
            for k, seed in enumerate(("1", "4242", "4242")):
                ll = os.path.join(tmp, f"{k}.ll")
                r = charmi0(["build", src, "--target", "aarch64-apple-darwin", "--emit-llvm=" + ll, "--emit-obj",
                             os.path.join(tmp, f"{k}.o")], {"PYTHONHASHSEED": seed})
                self.assertEqual(r.returncode, 0, r.stderr)
                with open(ll, encoding="utf-8") as f:
                    texts.append(f.read())
            self.assertEqual(texts[0], texts[1])
            self.assertEqual(texts[1], texts[2])


if __name__ == "__main__":
    unittest.main()
