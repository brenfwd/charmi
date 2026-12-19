"""The supported targets, checked on this host
.

The supported targets are x86-64 and aarch64 Linux and aarch64 macOS
(`targets.SUPPORTED`).  Everything here runs on one x86-64 Linux machine:
LLVM (llvmlite) emits every target, `zig cc -target ...` links them (and
ships the macOS SDK headers the probes compile against), and
an aarch64 Linux executable built with `--static` (LLVM-libc)
runs under qemu-user (binfmt_misc or `qemu-aarch64`) once `tools/llvm_libc_build.py`
has filled the cache.  A test whose tool is missing is skipped with a printed
reason.  Nothing here runs macOS code: that needs a Mac
(`tools/target_smoke.sh`).

* TripleTests: the triple parser (3- and 4-part triples, unknown vendors,
  garbage) never raises; the LLVM triple of a darwin target is
  `arm64-apple-macosx11.0.0`; `target_supported`; F0204 for x86-64 macOS and
  Windows (driver-level, no span) and for garbage; `test --target` needs
  `--no-run` unless the OS is the host's.
* IrTests (per triple, `--emit-llvm`): the triple and data layout
  (`i128:128`, Mach-O mangling), the per-OS symbols and constants (the
  `open` flags of `File.create`, `__error` vs `__errno_location`), the
  `var_arg` call of a variadic extern on Apple arm64, DWARF in a Mach-O
  object, P0202's frame sizes read from each target's object, and that an
  extern of the other OS that nothing calls is no symbol of the object.
* HeaderTests: the linked executable's ELF / Mach-O header (format and
  machine), for each triple.
* ProbeTests: every integer constant of std/sys.charmi, std/sys/linux.charmi
  and std/sys/macos.charmi, the struct layouts std relies on, and a set of
  `@repr(c)` structs (sizes, alignments, offsets as the compiler lays them out
  for the triple) are `_Static_assert`ed against the C headers of each
  triple (`zig cc -c`, compile only).
* StdTests: `charmi test std --target aarch64-apple-darwin --no-run`
  builds and links std's tests (against stubs of the libraries std `@link`s); the aarch64
  Linux std tests run under qemu (only the aws-lc ones fail, against the
  stub); no std file assumes a 4096-byte page.
* InteractionTests: a handle leaked on one OS's path is L0001 under that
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

import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor

pass
import targets
from tests.unit.gaps import gap
from tests import compiler, jobserver
from tests.procs import corpus_slice, corpus_wide, scaled, workers
from tests.run_tests import host_skip, parse_expectations
from tests.stdgraph import reaches

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
TRIPLES = ("x86_64-unknown-linux-llvm", "aarch64-unknown-linux-llvm", "aarch64-apple-darwin")
# zig's names of each triple: the C headers / libc to compile and link with.
ZIG_TARGET = {"x86_64-unknown-linux-llvm": "x86_64-linux-none", "aarch64-unknown-linux-llvm": "aarch64-linux-none",
              "aarch64-apple-darwin": "aarch64-macos"}
ZIG_HEADERS = {"x86_64-unknown-linux-llvm": "x86_64-linux-gnu", "aarch64-unknown-linux-llvm": "aarch64-linux-gnu",
               "aarch64-apple-darwin": "aarch64-macos"}
OS_OF = {"x86_64-unknown-linux-llvm": "linux", "aarch64-unknown-linux-llvm": "linux", "aarch64-apple-darwin": "macos"}
HOST = "x86_64-unknown-linux-llvm"


def host_is_x86_linux() -> bool:
    return sys.platform.startswith("linux") and targets.arch_of_triple(targets.host_triple_guess()) == "x86_64"


def charmi(args: list[str], env_extra: dict[str, str] | None = None, cwd: str | None = None,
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
    """The `$CC` that links for ``triple``: a Linux triple is the static build
    (LLVM-libc, which needs only clang's driver and lld, here zig's)."""
    z = zig()
    assert z is not None
    return z + " cc -target " + ZIG_TARGET[triple]


def can_run_aarch64() -> bool:
    if os.path.exists("/proc/sys/fs/binfmt_misc/qemu-aarch64"):
        return True
    return shutil.which("qemu-aarch64") is not None


def static_libc_aarch64() -> bool:
    """LLVM-libc for AArch64 is in the cache (`tools/llvm_libc_build.py`)."""
    import staticlink
    return staticlink.find_libc("aarch64", None)[0] != ""


def static_awslc_aarch64() -> bool:
    """...and the aws-lc built against it (`tools/awslc_build.py`)."""
    import staticlink
    libc = staticlink.find_libc("aarch64", None)[0]
    return libc != "" and staticlink.find_awslc("aarch64", libc)[0] != ""


def static_vendored_aarch64() -> bool:
    """Every vendored library of an AArch64 Linux build is in the cache (`tools/vendored.py`; the std tests link
    them all, wamr included)."""
    import vendored
    return all(found != "" for _, found, _ in vendored.report(["aarch64-linux"], "x86_64-linux"))


def can_run_static_aarch64() -> bool:
    return can_run_aarch64() and static_libc_aarch64()


def can_run_static_aarch64_awslc() -> bool:
    return can_run_static_aarch64() and static_awslc_aarch64()


def run_argv(triple: str, exe: str) -> list[str]:
    if triple.startswith("aarch64") and "linux" in triple and not os.path.exists(
            "/proc/sys/fs/binfmt_misc/qemu-aarch64"):
        q = shutil.which("qemu-aarch64")
        assert q is not None
        return [q, exe]
    return [exe]


# `@link` libraries every cross sysroot already provides (no stub needed).
SYSTEM_LINK_LIBS = {"m", "c"}


def std_link_libs() -> dict[str, list[str]]:
    """Every library a std module names in `@link("lib") extern "c" { ... }`,
    with the functions that block declares (aws-lc's libcrypto and SQLite
    today; a module that adds one is stubbed without editing this test)."""
    libs: dict[str, list[str]] = {}
    for root, _, files in os.walk(os.path.join(REPO, "std")):
        for name in sorted(files):
            if not name.endswith(".charmi"):
                continue
            lib: str | None = None
            with open(os.path.join(root, name), encoding="utf-8") as f:
                for line in f:
                    m = re.match(r'^@link\("([^"]+)"\)', line)
                    if m:
                        lib = m.group(1)
                        libs.setdefault(lib, [])  # an empty block (std.awslc's libssl) still needs its library
                    elif lib is not None and line.startswith("}"):
                        lib = None
                    elif lib is not None and (m := re.match(r"^\s+fn (\w+)\(", line)):
                        libs.setdefault(lib, []).append(m.group(1))
    return {lib: fns for lib, fns in libs.items() if lib not in SYSTEM_LINK_LIBS}


def stub_link_libs(tmp: str, triple: str) -> str:
    """A directory with a stub of every non-system library std links
    (`std_link_libs`: each function doing nothing) for ``triple``: links only."""
    d = os.path.join(tmp, "stub-" + triple)
    os.makedirs(d, exist_ok=True)
    z = zig()
    assert z is not None
    libs = std_link_libs()
    # std links aws-lc (libssl, libcrypto: std.awslc) and SQLite (std.sqlite3), both vendored; a module that adds a
    # library is stubbed here without editing this test.
    for lib, fns in libs.items():
        src = os.path.join(d, lib + ".c")
        with open(src, "w", encoding="utf-8") as f:
            for n in fns:
                f.write(f"void {n}(void) {{}}\n")
        if triple == "aarch64-apple-darwin":
            subprocess.run([z, "cc", "-target", ZIG_TARGET[triple], "-shared", "-o",
                            os.path.join(d, f"lib{lib}.dylib"), src], check=True, capture_output=True, timeout=300)
        else:
            obj = os.path.join(d, lib + ".o")
            subprocess.run([z, "cc", "-target", ZIG_TARGET[triple], "-c", src, "-o", obj], check=True,
                           capture_output=True, timeout=300)
            subprocess.run([z, "ar", "rcs", os.path.join(d, f"lib{lib}.a"), obj], check=True, capture_output=True,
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

    @gap("compiler/src/cli/TODO.md", "`--target T`: cross builds")
    def test_f0204_names_the_supported_list(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = os.path.join(tmp, "p.charmi")
            with open(src, "w", encoding="utf-8") as f:
                f.write("import std.heap\npub fn main() void { let _ = heap.page() }\n")
            for triple in ("x86_64-apple-darwin", "x86_64-pc-windows-msvc", "aarch64-pc-windows-msvc",
                           "aarch64-apple-ios"):
                r = charmi(["build", src, "--target", triple, "--emit-obj", os.path.join(tmp, "p.o")])
                self.assertEqual(r.returncode, 1, r.stderr)
                self.assertIn("error[F0204]: the standard library does not support the target `" + triple + "`",
                              r.stderr)
                self.assertIn("`aarch64-apple-darwin`", r.stderr)
                self.assertNotIn("-->", r.stderr)  # driver-level: no span
                self.assertNotIn("Traceback", r.stderr)
                self.assertEqual(r.stderr.count("error["), 1, r.stderr)
            # An unknown name: one F0203 at the driver level (fix19c C5).
            r = charmi(["build", src, "--target", "garbage", "--emit-obj", os.path.join(tmp, "p.o")])
            self.assertEqual(r.returncode, 2, r.stderr)  # a usage error
            self.assertIn("error[F0203]: unknown target triple `garbage`", r.stderr)
            self.assertNotIn("-->", r.stderr)
            self.assertEqual(r.stderr.count("error["), 1, r.stderr)

    @gap("compiler/src/cli/TODO.md", "`--target T`: cross builds")
    def test_unknown_target_names_the_nearest_spelling(self):
        # fix19c C5 (phase12j): the help names the nearest known target and lists them all.
        with tempfile.TemporaryDirectory() as tmp:
            src = os.path.join(tmp, "p.charmi")
            with open(src, "w", encoding="utf-8") as f:
                f.write("pub fn main() void {}\n")
            r = charmi(["build", src, "--target", "aarch64-linx", "--emit-obj", os.path.join(tmp, "p.o")])
            self.assertEqual(r.returncode, 2, r.stderr)
            self.assertIn("error[F0203]: unknown target triple `aarch64-linx`", r.stderr)
            self.assertIn("= help: did you mean `aarch64-linux`?  known aliases: aarch64-linux, x86_64-linux, "
                          "aarch64-macos, wasm32-wasi; supported triples: x86_64-unknown-linux-gnu, "
                          "aarch64-unknown-linux-gnu, aarch64-apple-darwin, x86_64-unknown-linux-llvm, "
                          "aarch64-unknown-linux-llvm, wasm32-wasi (`charmi target list` describes them", r.stderr)
            # `charmi target add` takes the same help.
            r = charmi(["target", "add", "aarch64-linx"])
            self.assertIn("did you mean `aarch64-linux`?", r.stderr)
            r = charmi(["build", src, "--target", "garbage", "--emit-obj", os.path.join(tmp, "p.o")])
            self.assertNotIn("did you mean", r.stderr)

    @gap("compiler/src/cli/TODO.md", "`--target T`: cross builds")
    def test_riscv64_is_a_known_unsupported_target(self):
        # phase12j item 17's `riscv64-unknown-linux-llvm` -> F0202 (fix19c C5): a known architecture name
        # charmi has no backend for is not "unknown".
        with tempfile.TemporaryDirectory() as tmp:
            src = os.path.join(tmp, "p.charmi")
            with open(src, "w", encoding="utf-8") as f:
                f.write("pub fn main() void {}\n")
            r = charmi(["build", src, "--target", "riscv64-unknown-linux-llvm", "--emit-obj",
                         os.path.join(tmp, "p.o")])
            self.assertEqual(r.returncode, 1, r.stderr)
            self.assertNotIn("unknown target triple", r.stderr)
            self.assertEqual(r.stderr.count("error["), 1, r.stderr)
            self.assertIn("error[F0202]", r.stderr)

    @gap("compiler/src/cli/TODO.md", "`--target T`: cross builds")
    def test_triple_is_stripped_once(self):
        # 6h review: surrounding whitespace is stripped before F0204, LLVM
        # and the linker see the triple (one spelling everywhere).
        with tempfile.TemporaryDirectory() as tmp:
            src = os.path.join(tmp, "p.charmi")
            with open(src, "w", encoding="utf-8") as f:
                f.write("import std.heap\npub fn main() void { let _ = heap.page() }\n")
            ll = os.path.join(tmp, "p.ll")
            for form in (["--target", " x86_64-unknown-linux-llvm "], ["--target=x86_64-unknown-linux-llvm\t"]):
                r = charmi(["build", src] + form + ["--emit-llvm=" + ll, "--emit-obj", os.path.join(tmp, "p.o")])
                self.assertEqual(r.returncode, 0, r.stderr)
                with open(ll, encoding="utf-8") as f:
                    self.assertIn('target triple = "x86_64-unknown-linux-llvm"\n', f.read())

    @gap("compiler/src/cli/TODO.md", "`--target T`: cross builds")
    def test_garbage_without_std_is_a_diagnostic(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = os.path.join(tmp, "p.charmi")
            with open(src, "w", encoding="utf-8") as f:
                f.write("import std.target\npub fn main() i32 {\n"
                        "    match target.os { .Linux => 0, .Macos => 1, .Windows => 2 }\n}\n")
            for triple in ("garbage", "x86_64-unknown-nonsense", "zz-yy-xx-ww"):
                r = charmi(["build", src, "--target", triple, "--emit-obj", os.path.join(tmp, "p.o")])
                self.assertNotEqual(r.returncode, 0)
                self.assertNotIn("Traceback", r.stderr)
                self.assertNotIn("I0001", r.stderr)
                self.assertRegex(r.stderr, r"error\[F0(201|203|204)\]")

    @gap("compiler/src/cli/TODO.md", "`--target T`: cross builds")
    def test_test_target_flags(self):
        foreign = "x86_64-linux" if sys.platform == "darwin" else "aarch64-apple-darwin"  # not the host
        r = charmi(["test", os.path.join(REPO, "std", "target.charmi"), "--target", foreign])
        self.assertEqual(r.returncode, 2)
        self.assertIn("needs `--no-run`", r.stderr)


@unittest.skipUnless(host_is_x86_linux(), "the cross checks are written for an x86-64 Linux host")
class IrTests(unittest.TestCase):
    @gap("compiler/src/cli/TODO.md", "`--target T`: cross builds")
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
            r = charmi(["build", cls.src, "--target", t, "--emit-llvm=" + ll, "--emit-obj", o])
            assert r.returncode == 0, r.stderr
            with open(ll, encoding="utf-8") as f:
                cls.ir[t] = f.read()
            with open(o, "rb") as f:
                cls.obj[t] = f.read()

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_triple_and_layout(self):
        want = {"x86_64-unknown-linux-llvm": "x86_64-unknown-linux-llvm",
                "aarch64-unknown-linux-llvm": "aarch64-unknown-linux-llvm",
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
                self.assertIn("__llvm_libc_errno", calls)  # static: LLVM-libc's errno
                for name in ("__error", "__errno_location", "statx", "nanosleep", "syscall", "pthread_getattr_np",
                             "pthread_get_stackaddr_np"):
                    self.assertNotIn(name, calls, t)
                # POSIX stat / fstat and the start-up's own stack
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
        # `syscall\0`: the symbol, not the end of charmi's `charmi_seal_syscalls`.
        never = (b"statx", b"syscall\x00", b"pthread_getattr_np", b"pthread_get_stackaddr_np", b"addinherit_np")
        for t in TRIPLES:
            data = self.obj[t]
            others = mac_only if OS_OF[t] == "linux" else linux_only
            for name in others + never:
                self.assertNotIn(name, data, f"{t} object names {name!r}")
        self.assertEqual(self.obj["aarch64-apple-darwin"][:4], b"\xcf\xfa\xed\xfe")  # Mach-O 64
        self.assertEqual(self.obj["aarch64-unknown-linux-llvm"][:4], b"\x7fELF")

    def test_large_hfa_slot(self):
        # An AArch64 HFA of four f64 (32 bytes) crosses in d0..d3 through a
        # 32-byte scratch slot (a 16-byte one lost f2 / f3).
        prog = ("const E4 = @repr(c) struct { a: f64, b: f64, c: f64, d: f64 }\n"
                "extern \"c\" { fn echo(x: E4) E4 }\n"
                "pub fn main() void {\n"
                "    let r = unsafe { echo(E4 { a: 1.0, b: 2.0, c: 3.0, d: 4.0 }) }\n"
                "    let _ = r.d\n}\n")
        with tempfile.TemporaryDirectory() as tmp:
            src = os.path.join(tmp, "hfa.charmi")
            with open(src, "w", encoding="utf-8") as f:
                f.write(prog)
            for t in ("aarch64-unknown-linux-llvm", "aarch64-apple-darwin"):
                ll = os.path.join(tmp, t + ".ll")
                r = charmi(["build", src, "--target", t, "--emit-llvm=" + ll, "--emit-obj", os.path.join(tmp, "h.o")])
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
        # no target spawns with POSIX_SPAWN_CLOEXEC_DEFAULT or names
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
                    r = charmi(["build", src, "--target", t, "--emit-llvm=" + ll, "--emit-obj", o])
                    self.assertEqual(r.returncode, 0, r.stderr)
                    with open(ll, encoding="utf-8") as f:
                        text = f.read()
                    with open(o, "rb") as f:
                        data = f.read()
                    self.assertNotIn("addinherit_np", text, t)
                    self.assertNotIn(b"addinherit_np", data, t)
                    if name == "process_inherit_stdio":
                        # the spawn's flags are POSIX_SPAWN_SETSIGDEF (4), plus POSIX_SPAWN_SETPGROUP (2) only
                        # for a `Command.new_group` child: a constant 4, or 4 or 6 chosen at run time
                        self.assertRegex(text, r"@posix_spawnattr_setflags\(ptr [^,]+, i16 (signext |zeroext )?(4|%[\w.]+)\)")
                        self.assertNotRegex(text, r"@posix_spawnattr_setflags\(ptr [^,]+, i16 (signext |zeroext )?(?!4\b|6\b)\d+\)")
                        m = re.search(r'^define [^\n]*std\.sys\.spawnp_locked"\(.*?^}', text, re.M | re.S)
                        assert m is not None
                        self.assertIn("std.sys.fd_lock_take", m.group(0))  # taken on macOS only
                    if OS_OF[t] == "linux":
                        continue
                    if name != "net_nonblocking":
                        continue
                    m = re.search(r'^define [^\n]*std\.sys\.macos\.accept_fd"\(.*?^}', text, re.M | re.S)
                    assert m is not None
                    self.assertIn("std.sys.macos.set_nonblocking", m.group(0))
                    m = re.search(r'^define [^\n]*std\.sys\.macos\.set_nonblocking"\(.*?^}', text, re.M | re.S)
                    assert m is not None
                    self.assertIn("@fcntl(i32 %", m.group(0))
                    self.assertRegex(m.group(0), r"@fcntl\(i32 %[\w.]+, i32 4, i32 %")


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
        want_decl = {"aarch64-unknown-linux-llvm": "float, [2 x float] alignstack(8))",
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
                r = charmi(["build", src, "--target", t, "--emit-llvm=" + ll, "--emit-obj", os.path.join(tmp, "h.o")])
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
            r = charmi(["build", self.src, "--target", "aarch64-apple-darwin", "-g", "--emit-obj", o])
            self.assertEqual(r.returncode, 0, r.stderr)
            with open(o, "rb") as f:
                data = f.read()
            self.assertIn(b"__debug_info", data)
            self.assertIn(b"__debug_line", data)
            self.assertIn(b"__DWARF", data)


@unittest.skipUnless(host_is_x86_linux(), "the cross checks are written for an x86-64 Linux host")
class HeaderTests(unittest.TestCase):
    @gap("compiler/src/cli/TODO.md", "`--target T`: cross builds")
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
                r = charmi(["build", src, "--target", t, "-o", exe], extra)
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
                r = charmi(["build", src, "--target", st, "-o", exe], {"CC": zig_cc(st)})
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
# must fit, which the compiler checks) and orderings; <sys/ulock.h> is private (not
# in the SDK), so its three values are taken from it as published.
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


    # SO_RCVTIMEO_OLD / _NEW and SO_SNDTIMEO_OLD / _NEW of <asm-generic/socket.h>:
    # glibc's 64-bit headers name the old numbers, LLVM-libc's the new ones;
    # the kernel treats them alike where `time_t` is 64 bits.
    TIME64_ALIAS = {"SO_RCVTIMEO": 66, "SO_SNDTIMEO": 67}


    @gap("compiler/src/cli/TODO.md", "`--target T`: cross builds")
    def test_repr_c_layouts_match_c(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = os.path.join(tmp, "repr.charmi")
            with open(src, "w", encoding="utf-8") as f:
                f.write(REPR_PROGRAM)
            for t in TRIPLES:
                ll = os.path.join(tmp, t + ".ll")
                r = charmi(["build", src, "--target", t, "--emit-llvm=" + ll, "--emit-obj",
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

    TIME64_ALIAS = {"SO_RCVTIMEO": 66, "SO_SNDTIMEO": 67}

    def test_sys_constants_match_llvm_libc_headers(self):
        # the same constants and layouts, against the
        # headers of an LLVM-libc install (`<install>/include`, compiled with
        # `clang --target=ARCH-unknown-linux-llvm -nostdinc -isystem`).  A macro
        # LLVM-libc does not define is skipped (`#ifdef`), a layout std relies on
        # in a static build is checked.  Skipped without the cache.
        import staticlink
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
                    # LLVM-libc (main) names the kernel's 64-bit-time
                    # option; on these 64-bit targets it is the same option as
                    # std's (both take a 64-bit `struct timeval`)
                    alt = self.TIME64_ALIAS[name]
                    lines.append(f"#ifdef {cname}\n_Static_assert((long long)({cname}) == {v} || (long long)({cname})"
                                 f" == {alt}, \"{name} = {v} or {alt}\");\n#endif")
                elif expr is None:
                    lines.append(f"#ifdef {cname}\n_Static_assert((long long)({cname}) == {v}, \"{name} = {v}\");\n#endif")
                else:
                    lines.append(f"_Static_assert({expr.format(v=v)}, \"{name} = {v}\");")
            for fact in ("sizeof(pthread_attr_t) <= " + str(16 * 8), "sizeof(pthread_t) == 8",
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
            # `struct addrinfo` is the patched LLVM-libc's (<netdb.h>).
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


@unittest.skipUnless(host_is_x86_linux(), "the cross checks are written for an x86-64 Linux host")
class CharmiTests(unittest.TestCase):
    @gap("compiler/src/cli/TODO.md", "`--target T`: cross builds")
    def test_charmi_checks_for_macos(self):
        # charmi's own macOS-only code (`comptime if target.is_macos()` bodies: libproc, `_NSGetExecutablePath`) is
        # checked on Linux too; a type error there broke the Mac's bootstrap at stage 0 (`list_child_pids`, 2026-11-24)
        main = os.path.join(REPO, "compiler", "src", "main.charmi")
        r = charmi(["check", "--target", "aarch64-apple-darwin", main], timeout=scaled(900))
        self.assertEqual(r.returncode, 0, r.stdout[-3000:] + r.stderr[-3000:])


@unittest.skipUnless(host_is_x86_linux(), "the cross checks are written for an x86-64 Linux host")
class StdTests(unittest.TestCase):
    @gap("compiler/src/cli/TODO.md", "`--target T`: cross builds")
    def test_std_tests_build_for_macos(self):
        if zig() is None:
            print("skip: zig is not installed", file=sys.stderr)
            self.skipTest("zig is not installed")
        with tempfile.TemporaryDirectory() as tmp:
            t = "aarch64-apple-darwin"
            stub = stub_link_libs(tmp, t)
            r = charmi(["test", os.path.join(REPO, "std"), "--target", t, "--no-run", "--link-arg", "-L" + stub],
                        {"CC": zig_cc(t)}, timeout=scaled(1200))
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertRegex(r.stdout, r"built \d+ tests \(not run: --no-run\)")

    def test_std_tests_build_for_aarch64_linux(self):
        if zig() is None:
            print("skip: zig is not installed", file=sys.stderr)
            self.skipTest("zig is not installed")
        if not static_vendored_aarch64():
            self.skipTest("the AArch64 vendored libraries are not all built (`tools/vendored.py --targets aarch64-linux`)")
        with tempfile.TemporaryDirectory() as tmp:
            t = "aarch64-unknown-linux-llvm"
            stub = stub_link_libs(tmp, t)
            r = charmi(["test", os.path.join(REPO, "std"), "--target", t, "--no-run", "--link-arg", "-L" + stub],
                        {"CC": zig_cc(t)}, timeout=scaled(1200))
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertRegex(r.stdout, r"built \d+ tests \(not run: --no-run\)")

    def test_std_tests_run_on_aarch64_linux_static(self):
        # LLVM-libc, no sysroot: the AArch64 std tests run under qemu, the
        # aws-lc-backed modules too (libcrypto built against LLVM-libc)
        if zig() is None or not can_run_static_aarch64_awslc() or not static_vendored_aarch64():
            print("skip: zig, qemu-aarch64 or the AArch64 LLVM-libc / aws-lc cache is missing", file=sys.stderr)
            self.skipTest("zig, qemu-aarch64 or the AArch64 LLVM-libc / aws-lc cache is missing")
        if not os.path.exists("/proc/sys/fs/binfmt_misc/qemu-aarch64"):
            self.skipTest("`charmi test` runs the executable directly: needs qemu-aarch64's binfmt_misc entry")
        t = "aarch64-unknown-linux-llvm"
        r = charmi(["test", os.path.join(REPO, "std"), "--target", t], {"CC": zig_cc(t)}, timeout=scaled(1800))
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
    same code is checked identically for every target."""

    def errors(self, path: str, triple: str) -> list[tuple[str, int]]:
        r = charmi(["check", path, "--target", triple, "--error-format=short"])
        self.assertNotIn("Traceback", r.stderr)
        return sorted((m.group(2), int(m.group(1))) for m in re.finditer(r":(\d+):\d+: error\[(\w+)\]", r.stderr))

    @gap("compiler/src/cli/TODO.md", "`--target T`: cross builds")
    def test_branch_leak_per_target(self):
        path = os.path.join(REPO, "tests", "reject", "target_os_branch_leak.charmi")
        self.assertEqual(self.errors(path, "x86_64-unknown-linux-llvm"), [("L0001", 23)])
        self.assertEqual(self.errors(path, "aarch64-unknown-linux-llvm"), [("L0001", 23)])
        self.assertEqual(self.errors(path, "aarch64-apple-darwin"), [("L0001", 34)])

    @gap("compiler/src/cli/TODO.md", "`--target T`: cross builds")
    def test_untaken_names_after_a_returning_branch(self):
        # The code after a taken `comptime if` that returns is never evaluated but still name-resolved
        # (spec 6.1): on macOS `target_os_untaken_name`'s first branch returns; on Linux the second file's does.
        for name, line in (("target_os_untaken_name", 18), ("target_os_dead_tail_name", 17)):
            path = os.path.join(REPO, "tests", "reject", name + ".charmi")
            for triple in ("x86_64-unknown-linux-llvm", "aarch64-apple-darwin"):
                with self.subTest(name=name, triple=triple):
                    self.assertEqual(self.errors(path, triple), [("N0001", line)])

    @gap("compiler/src/cli/TODO.md", "`--target T`: cross builds")
    def test_example_leak_only_on_linux(self):
        path = os.path.join(REPO, "examples", "rejected", "target_branch_leak.charmi")
        self.assertEqual(self.errors(path, "x86_64-unknown-linux-llvm"), [("L0001", 19)])
        self.assertEqual(self.errors(path, "aarch64-apple-darwin"), [])

    @gap("compiler/src/cli/TODO.md", "`--target T`: cross builds")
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
# (architecture, OS) of each cross triple, as `// run-hosts:` names them: a program
# whose annotation excludes the triple is not built for it (simd_abi: `x86_64`).
TRIPLE_HOSTS = {
    "aarch64-unknown-linux-llvm": ("aarch64", "linux"),
    "aarch64-apple-darwin": ("aarch64", "macos"),
}


def runs_on(path: str, triple: str) -> bool:
    """Whether `path`'s `// run-hosts:` admits `triple`."""
    with open(path, encoding="utf-8") as f:
        return host_skip(parse_expectations(f.read()), TRIPLE_HOSTS[triple]) == ""


def corpus_programs() -> list[str]:
    out: list[str] = []
    d = os.path.join(REPO, "tests", "run")
    for name in sorted(os.listdir(d)):
        if not name.endswith(".charmi"):
            continue
        path = os.path.join(d, name)
        with open(path, encoding="utf-8") as f:
            text = f.read()
        exp = parse_expectations(text)
        if exp.output is None and not exp.has_exit:
            continue
        if len(exp.errors) > 0 or len(exp.bindgens) > 0:
            continue
        if reaches(path, "awslc"):
            continue  # aws-lc is built for Linux x86_64 / aarch64 and wasm32 only (tools/awslc_build.py): none for darwin
        out.append(path)
    return out


def cross_build(args: list[str], cc: str, tmp: str) -> tuple[int, str]:
    """``charmi ARGS`` with ``$CC`` = ``cc``, as ``charmi`` runs it (a
    process of its own, so memory is returned after each program), forked
    from this worker's compile server when ``os.fork`` exists: (exit status,
    stdout + stderr)."""
    # charmi is the compiler: one process per program
    env = dict(os.environ)
    env["CC"] = cc
    try:
        b = subprocess.run(compiler.command() + args, cwd=REPO, env=env, stdin=subprocess.DEVNULL,
                           capture_output=True, text=True, timeout=scaled(600))
    except subprocess.TimeoutExpired:
        return 1, f"timed out after {scaled(600):.0f} s\n"
    return b.returncode, b.stdout + b.stderr


def cross_one(item: tuple[str, str, str, bool] | tuple[str, str, str, bool, list[str]]) -> tuple[str, str]:
    """Build ``path`` for ``triple`` with ``cc`` (``cross_build``) and, when
    ``run``, run it and compare its output and exit status: ("ok" |
    "build" | "run", detail)."""
    path, triple, cc, run = item[0], item[1], item[2], item[3]
    extra = item[4] if len(item) > 4 else []
    t0 = time.monotonic()
    try:
        return cross_one_timed(path, triple, cc, run, extra)
    finally:
        out = os.environ.get("CHARMI_SHARD_TIMES", "")
        if out != "":
            with open(out, "a", encoding="utf-8") as f:
                f.write(f"{time.monotonic() - t0:.1f}\tcross {os.path.basename(path)} {triple}\n")


def cross_one_timed(
    path: str, triple: str, cc: str, run: bool, extra_args: list[str] | None = None,
) -> tuple[str, str]:
    with open(path, encoding="utf-8") as f:
        exp = parse_expectations(f.read())
    tmp = tempfile.mkdtemp(prefix="charmi-cross-")
    try:
        args: list[str] = list(extra_args or [])
        inc: list[str] = []
        if triple.endswith("-llvm"):
            # a static build's C sources see LLVM-libc's headers (the `-none`
            # target of zig cc has none of its own); if the exact recipe hash
            # is not built yet, fall back to the pinned-LLVM entry charmi uses
            import staticlink
            arch = triple.split("-")[0]
            libc, why = staticlink.find_libc(arch, None)
            if libc == "":
                label = staticlink.pinned_llvm_label()
                got = [d for d in staticlink.cache_entries(arch)
                       if label == "" or os.path.basename(d).startswith(label + "-" + arch + "-")]
                if got:
                    libc = staticlink.most_vendored(arch, got)
            if libc == "":
                return ("build", why)
            inc = ["-isystem", os.path.join(libc, "include")]
        for k, c in enumerate(exp.c_sources):
            obj = os.path.join(tmp, f"c{k}.o")
            p = subprocess.run(cc.split() + ["-c", "-fPIC"] + inc + [os.path.join(os.path.dirname(path), c), "-o", obj],
                               capture_output=True, text=True, timeout=scaled(300))
            if p.returncode != 0:
                return ("build", "c-source: " + p.stdout + p.stderr)
            args.append("--link-arg=" + obj)
        exe = os.path.join(tmp, "a.out")  # the corpus harness names programs a.out too (usage lines print argv[0])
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
                               capture_output=True, text=True, timeout=scaled(120), env=env, cwd=tmp)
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
    @gap("compiler/src/cli/TODO.md", "`--target T`: cross builds")
    @corpus_wide
    def test_corpus_links_and_runs(self):
        if zig() is None:
            print("skip: zig is not installed (the cross links need `zig cc`)", file=sys.stderr)
            self.skipTest("zig is not installed")
        run_arm = can_run_static_aarch64()
        if not run_arm:
            print("skip: qemu-aarch64 or the AArch64 LLVM-libc cache is missing: the aarch64 Linux programs are "
                  "linked, not run", file=sys.stderr)
        with tempfile.TemporaryDirectory(prefix="charmi-cross-stubs-") as stub_dir:
            mac_stubs = stub_link_libs(stub_dir, "aarch64-apple-darwin")
            items: list[tuple[str, str, str, bool, list[str]]] = []
            for path in corpus_programs():
                # static (LLVM-libc); run under qemu when it can: the same output as the x86-64 run
                if runs_on(path, "aarch64-unknown-linux-llvm"):
                    items.append((path, "aarch64-unknown-linux-llvm", zig_cc("aarch64-unknown-linux-llvm"), run_arm, []))
                mac_args = ["--link-arg=-L" + mac_stubs] if reaches(path, "sqlite3") else []
                if runs_on(path, "aarch64-apple-darwin"):
                    items.append((path, "aarch64-apple-darwin", zig_cc("aarch64-apple-darwin"), False, mac_args))
            self.assertGreater(len(items), 400)
            items = oracle_filter(items)
            record = os.environ.get("CHARMI_IRHASH_RECORD", "")  # a master run's results (tools/irhash.py publish)
            for item, get in cross_results(items):
                with self.subTest(program=os.path.relpath(item[0], REPO), triple=item[1]):
                    status, detail = get()
                    if record != "":
                        with open(record, "a", encoding="utf-8") as f:
                            f.write(f"{os.path.relpath(item[0], REPO)}\t{item[1]}\t{status}\n")
                    self.assertEqual(status, "ok", detail)


def oracle_filter(items: list[tuple[str, str, str, bool]]) -> list[tuple[str, str, str, bool]]:
    """``items`` without those the IR-hash oracle (tools/irhash.py) skips: with
    ``CHARMI_IRHASH_MASTER`` (a master run's published keys and results) and ``CHARMI_IRHASH_KEYS`` (this
    tree's keys, which ./ci.sh --affected computes beside the stages), the items master passed whose program
    has the same key here."""
    master, keys = os.environ.get("CHARMI_IRHASH_MASTER", ""), os.environ.get("CHARMI_IRHASH_KEYS", "")
    if master == "" or keys == "":
        return items
    import irhash
    scale = max(1.0, float(os.environ.get("CHARMI_TIMEOUT_SCALE", "1") or "1"))
    mine = irhash.wait_for(keys, 1800 * scale)
    if mine is None:
        print("cross: no IR keys (tools/irhash.py keys failed or timed out): every item runs", file=sys.stderr)
        return items
    skips = irhash.cross_skips(irhash.read_json(master), mine)
    kept = [it for it in items if (os.path.relpath(it[0], REPO), it[1]) not in skips]
    print(f"cross: {len(items) - len(kept)} of {len(items)} items skipped: their IR is unchanged since master "
          f"passed them ({os.path.basename(master)}; tools/irhash.py)", file=sys.stderr)
    if len(kept) == 0:
        print("CI-SKIP: IR unchanged vs master", file=sys.stderr)
    return kept


def cross_results(items: list[tuple[str, str, str, bool]]):
    """(item, get) per item in order, ``get()`` giving ``cross_one(item)``:
    with ``os.fork``, ``CHARMI_TEST_PROCS`` threads of this process share
    one compile server (every compile and run is a process of its own
    anyway, so no worker processes are needed); else ``each_result``."""
    items = corpus_slice(items)

    def one(item: tuple[str, str, str, bool]) -> tuple[str, str]:
        # ./ci.sh's job server (tests/jobserver.py), at the same priority as the test shards: the cross
        # stage was the full tier's tail when it took only the tokens nobody waited for
        with jobserver.token():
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
    @gap("compiler/src/cli/TODO.md", "`--target T`: cross builds")
    def test_macos_ir_is_deterministic(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = os.path.join(tmp, "prog.charmi")
            with open(src, "w", encoding="utf-8") as f:
                f.write(STD_PROGRAM)
            texts = []
            for k, seed in enumerate(("1", "4242", "4242")):
                ll = os.path.join(tmp, f"{k}.ll")
                r = charmi(["build", src, "--target", "aarch64-apple-darwin", "--emit-llvm=" + ll, "--emit-obj",
                             os.path.join(tmp, f"{k}.o")], {"PYTHONHASHSEED": seed})
                self.assertEqual(r.returncode, 0, r.stderr)
                with open(ll, encoding="utf-8") as f:
                    texts.append(f.read())
            self.assertEqual(texts[0], texts[1])
            self.assertEqual(texts[1], texts[2])


if __name__ == "__main__":
    unittest.main()
