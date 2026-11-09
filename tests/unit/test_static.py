"""Phase 7d: static executables linked against LLVM-libc (decisions D-447 to
D-453; spec 8.3; docs/checklists/phase7d-static-llvm-libc.md).

Everything here but `RealLibcTests` runs without a built LLVM-libc: a FAKE
libc directory (`make_fake_libc`: an `ar` archive of empty functions made with
clang, empty crt files) is enough to exercise discovery, the undefined-symbol
check (D012) and the link command, and `$CC` is a script that records its
arguments.  `RealLibcTests` needs the cache `tools/llvm_libc_build.py` fills
(~10 minutes, run by ci.sh's `static` stage): it is skipped with a printed
reason without it (in CI mode, `CHARMI_CI=1`, a missing cache fails).

* TargetTests: the `-llvm` environment, `-musl` is not a target,
  `make_static`, `std.target.is_static()` per build.
* InterfaceTests: `--static` / `--no-static` / `--llvm-libc`, `[build] static`
  and `llvm-libc` (D004 for a wrong type), `--target ...-llvm` implies static,
  macOS is D012, `-musl` is D005 with the help, no libc is D012 with the build
  command, `$CC` that is not clang is D012.
* LinkTests: the exact command list for both architectures (no `-pthread`, no
  `-Wl,-z,now`, crt order), `@link` libraries, user `--link-arg`s, and a
  static build equals itself (same bytes, two runs and two hash seeds).
* SymbolTests: the ELF and `ar` readers, the D012 for a function the libc
  lacks (`dlopen`, `gethostbyname`) naming the declaring line, and a program
  that only uses what the archive defines links.
* ProbeTests: tools/llvm_libc_probe.py (the symbol list from std, hand-made
  archive, `--entrypoints`), and the constants it shares with codegen.
* StartupTests: the static start-up is the dynamic one (it maps the main
  thread's stack itself with POSIX calls, D-458), and `errno`, the
  `addchdir` file action and `struct stat` are what the libc's headers say
  (D-457, D-458).
* RealLibcTests: with the cache, hello, threads, fibers, sockets, spawn,
  files, epoll, deep recursion run statically on x86-64 and (qemu) AArch64
  with the dynamic build's output, and are really static executables.
"""

from __future__ import annotations

import json
import struct
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

from charmi0 import codegen
from charmi0 import staticlink
from charmi0 import targets
from tests.unit.test_cross import can_run_aarch64, charmi0

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
CI_MODE = os.environ.get("CHARMI_CI", "") == "1"
HELLO = os.path.join(REPO, "examples", "01_hello.charmi")
ENV_IO = os.path.join(REPO, "examples", "29_env_io.charmi")  # uses std.sys.errno_slot


def clang() -> str | None:
    return shutil.which("clang")


def ar_archive(members: list[tuple[str, bytes]]) -> bytes:
    """A GNU `ar` archive (short names)."""
    out = b"!<arch>\n"
    for name, body in members:
        hdr = (name + "/").ljust(16).encode() + b"0".ljust(12) + b"0".ljust(6) + b"0".ljust(6) + b"100644".ljust(8)
        hdr += str(len(body)).ljust(10).encode() + b"`\n"
        out += hdr + body
        if len(body) % 2 == 1:
            out += b"\n"
    return out


def compile_c(tmp: str, name: str, source: str, arch: str = "x86_64") -> bytes:
    c = os.path.join(tmp, name + ".c")
    o = os.path.join(tmp, name + ".o")
    with open(c, "w", encoding="utf-8") as f:
        f.write(source)
    triple = "x86_64-unknown-linux-gnu" if arch == "x86_64" else "aarch64-unknown-linux-gnu"
    subprocess.run(["clang", "--target=" + triple, "-ffreestanding", "-fno-pic", "-c", c, "-o", o], check=True,
                   capture_output=True, timeout=120)
    with open(o, "rb") as f:
        return f.read()


def make_fake_libc(path: str, arch: str = "x86_64", extra: tuple[str, ...] = (), skip: tuple[str, ...] = ()) -> str:
    """A directory with the layout of an LLVM-libc install whose libc.a defines
    the functions the static start-up needs, `puts` and ``extra`` as empty
    functions (not ``skip``); the crt files are empty objects."""
    lib = os.path.join(path, "lib")
    os.makedirs(lib, exist_ok=True)
    os.makedirs(os.path.join(path, "include"), exist_ok=True)
    sys.path.insert(0, os.path.join(REPO, "tools"))
    import llvm_libc_probe
    listed = llvm_libc_probe.symbol_list(os.path.join(REPO, "std"))["libc"]
    names = [n for n in listed + list(staticlink.STARTUP_C_FUNCTIONS)
             + ["puts", "__llvm_libc_errno", "posix_spawn_file_actions_addchdir"] + list(extra) if n not in skip]
    names = sorted(set(names))
    body = "".join(f"void {n}(void) {{}}\n" for n in names)
    obj = compile_c(path, "libc", body, arch)
    empty = compile_c(path, "empty", "int charmi_empty_object;\n", arch)
    with open(os.path.join(lib, "libc.a"), "wb") as f:
        f.write(ar_archive([("libc.o", obj)]))
    with open(os.path.join(lib, "libm.a"), "wb") as f:
        f.write(b"!<arch>\n")
    with open(os.path.join(lib, staticlink.builtins_name(arch)), "wb") as f:
        f.write(ar_archive([("builtins.o", empty)]))
    for crt in ("crt1.o", "crti.o", "crtn.o"):
        with open(os.path.join(lib, crt), "wb") as f:
            f.write(empty)
    with open(os.path.join(path, "VERSION"), "w", encoding="utf-8") as f:
        f.write("fake\n")
    # LLVM-libc's errno macro, <spawn.h>'s file actions and the layouts,
    # which the compiler reads (D-457, D-458)
    for rel, text in FAKE_HEADERS.items():
        write(os.path.join(path, "include", rel), text)
    return path


FAKE_HEADERS = {
    # the C malloc probe (phase 7h, D-519): `free` only, so `free_sized` is not used
    "stdlib.h": "#include <stddef.h>\nvoid *malloc(size_t);\nvoid free(void *);\n",
    "errno.h": "int *__llvm_libc_errno(void);\n#define errno (*__llvm_libc_errno())\n",
    "spawn.h": ("typedef struct { void *a; } posix_spawn_file_actions_t;\nint posix_spawn(void);\n"
                "int posix_spawn_file_actions_addchdir(posix_spawn_file_actions_t *, const char *);\n"),
    "sys/stat.h": ("struct timespec { long tv_sec; long tv_nsec; };\n"
                   "struct stat { unsigned long st_dev, st_ino; unsigned st_mode; unsigned long st_nlink;\n"
                   "  unsigned st_uid, st_gid; unsigned long st_rdev; long st_size;\n"
                   "  struct timespec st_atim, st_mtim, st_ctim; long st_blksize, st_blocks; };\n"),
    "pthread.h": "typedef struct { char b[32]; } pthread_mutex_t;\ntypedef struct { char b[24]; } pthread_cond_t;\n",
}


FAKE_CC = """#!/bin/sh
printf '%s\\n' "$@" > "$FAKE_CC_LOG"
out=""
while [ $# -gt 0 ]; do
    if [ "$1" = "-o" ]; then out=$2; fi
    shift
done
# the output is a copy of `$FAKE_CC_COPY`, else of the hand-made static-PIE
# image `make_fake_cc` writes beside the script (the static-PIE check of
# phase 7f reads it, D-504)
[ -n "$out" ] && cp "${FAKE_CC_COPY:-$(dirname "$0")/fake-cc-image}" "$out"
exit ${FAKE_CC_STATUS:-0}
"""


def make_fake_cc(tmp: str, name: str = "fake-clang") -> str:
    p = os.path.join(tmp, name)
    with open(p, "w", encoding="utf-8") as f:
        f.write(FAKE_CC)
    os.chmod(p, 0o755)
    with open(os.path.join(tmp, "fake-cc-image"), "wb") as f:
        f.write(fake_elf(rela_types=(0,)))  # `NONE` only: an image for either architecture
    return p


MACHINE = {"x86_64": 62, "aarch64": 183}


def fake_elf(arch: str = "x86_64", e_type: int = 3, interp: bool = False, needed: bool = False,
             textrel: bool = False, rela_types: tuple[int, ...] = (8, 8, 0), dynamic: bool = True) -> bytes:
    """A minimal ELF64 executable image for ``staticlink.check_static_pie``
    (phase 7f): one ``PT_LOAD`` at offset 0 covering the file, ``PT_DYNAMIC``
    and optionally ``PT_INTERP``; ``DT_RELA`` with one entry per
    ``rela_types``."""
    phnum = 2 + (1 if interp else 0)
    phoff = 64
    dyn_off = phoff + 56 * phnum
    tags: list[tuple[int, int]] = []
    if needed:
        tags.append((1, 0))
    if textrel:
        tags.append((22, 0))
    rela_off = dyn_off + 16 * 8
    tags += [(7, rela_off), (8, 24 * len(rela_types)), (9, 24), (0, 0)]
    dyn = b"".join(struct.pack("<QQ", t, v) for t, v in tags).ljust(16 * 8, b"\0")
    rela = b"".join(struct.pack("<QQq", 0, t, 0) for t in rela_types)
    total = rela_off + len(rela) + 16
    ph = [struct.pack("<IIQQQQQQ", 1, 5, 0, 0, 0, total, total, 0x1000)]
    if dynamic:
        ph.append(struct.pack("<IIQQQQQQ", 2, 6, dyn_off, dyn_off, dyn_off, len(dyn), len(dyn), 8))
    else:
        ph.append(struct.pack("<IIQQQQQQ", 4, 4, dyn_off, dyn_off, dyn_off, 0, 0, 8))  # PT_NOTE
    if interp:
        ph.append(struct.pack("<IIQQQQQQ", 3, 4, total - 16, total - 16, total - 16, 16, 16, 1))
    ident = b"\x7fELF" + bytes([2, 1, 1]) + b"\0" * 9
    hdr = ident + struct.pack("<HHIQQQIHHHHHH", e_type, MACHINE[arch], 1, 0, phoff, 0, 0, 64, 56, phnum, 64, 0, 0)
    out = (hdr + b"".join(ph)).ljust(dyn_off, b"\0") + dyn + rela
    return out.ljust(total, b"\0")


def write(path: str, text: str) -> str:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
    return path


QUICK = os.environ.get("CHARMI_QUICK", "") == "1"
# The quick tier (`./ci.sh --quick`) keeps the command-list tests and the pure
# readers; the tests that run the compiler many times wait for the full tier.
slow = unittest.skipIf(QUICK, "quick tier: the full ./ci.sh runs the static interface tests")

MINI = "pub fn main() i32 { 3 }\n"
USES_STD = "import std.heap\npub fn main() void { let _ = heap.page() }\n"


class TargetTests(unittest.TestCase):
    def test_llvm_environment(self):
        t = targets.parse_triple("x86_64-unknown-linux-llvm")
        self.assertEqual((t.arch, t.os, t.env), ("x86_64", "linux", "llvm"))
        for triple in ("x86_64-unknown-linux-llvm", "aarch64-unknown-linux-llvm"):
            self.assertTrue(targets.target_supported(triple), triple)
            self.assertTrue(triple in targets.SUPPORTED_TRIPLES)
            self.assertTrue(targets.is_static_triple(triple))
        self.assertFalse(targets.is_static_triple("x86_64-unknown-linux-gnu"))
        # macOS and Windows have no static environment
        self.assertFalse(targets.target_supported("aarch64-apple-darwin-llvm"))
        self.assertFalse(targets.target_supported("x86_64-pc-windows-llvm"))

    def test_musl_is_not_a_target(self):
        t = targets.parse_triple("aarch64-unknown-linux-musl")
        self.assertEqual((t.arch, t.os, t.env), ("aarch64", "linux", "musl"))
        self.assertFalse(targets.target_supported("aarch64-unknown-linux-musl"))
        self.assertFalse(targets.target_supported("x86_64-unknown-linux-musl"))
        self.assertFalse(targets.target_supported("x86_64-unknown-linux-gnux32"))
        self.assertTrue(targets.target_supported("x86_64-unknown-linux-gnu"))
        self.assertTrue(targets.target_supported("x86_64-linux"))

    def test_static_triple_and_make_static(self):
        self.assertEqual(targets.static_triple("x86_64-unknown-linux-gnu"), "x86_64-unknown-linux-llvm")
        self.assertEqual(targets.static_triple("aarch64-unknown-linux-musl"), "aarch64-unknown-linux-llvm")
        self.assertEqual(targets.static_triple("x86_64-linux"), "x86_64-unknown-linux-llvm")
        self.assertEqual(targets.static_triple("aarch64-apple-darwin"), "")
        self.assertEqual(targets.static_triple("x86_64-pc-windows-msvc"), "")
        self.assertEqual(targets.static_triple("garbage"), "")
        t = targets.resolve_target("x86_64-unknown-linux-gnu", "x86-64-v3", "+aes")
        s = targets.make_static(t)
        assert s is not None
        self.assertTrue(s.static and s.triple == "x86_64-unknown-linux-llvm")
        self.assertEqual((s.cpu, s.features, s.llvm_cpu, s.llvm_features), (t.cpu, t.features, t.llvm_cpu, t.llvm_features))
        self.assertFalse(t.static)
        self.assertIsNone(targets.make_static(targets.resolve_target("aarch64-apple-darwin", None, None)))
        self.assertTrue(targets.resolve_target("aarch64-unknown-linux-llvm", None, None).static)

    def test_cache_key_parts_hold_static(self):
        from charmi0 import buildcache
        a = buildcache.target_parts(targets.resolve_target("x86_64-unknown-linux-gnu", None, None))
        b = buildcache.target_parts(targets.resolve_target("x86_64-unknown-linux-llvm", None, None))
        self.assertNotEqual(a, b)
        self.assertEqual(b[-1], "True")


@slow
class InterfaceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="charmi-static-")
        self.addCleanup(self.tmp.cleanup)
        self.d = self.tmp.name

    def test_flag_makes_the_triple_llvm(self):
        src = write(os.path.join(self.d, "p.charmi"), USES_STD)
        ll = os.path.join(self.d, "p.ll")
        for flags in (["--static"], ["--target", "x86_64-unknown-linux-llvm"],
                      ["--static", "--target", "x86_64-unknown-linux-gnu"]):
            r = charmi0(["build", src, "--emit-obj", os.path.join(self.d, "p.o"), "--emit-llvm=" + ll] + flags)
            self.assertEqual(r.returncode, 0, r.stderr)
            with open(ll, encoding="utf-8") as f:
                self.assertIn('target triple = "x86_64-unknown-linux-llvm"\n', f.read())

    def test_aarch64_flag_keeps_the_architecture(self):
        src = write(os.path.join(self.d, "p.charmi"), USES_STD)
        ll = os.path.join(self.d, "p.ll")
        r = charmi0(["build", src, "--emit-obj", os.path.join(self.d, "p.o"), "--emit-llvm=" + ll, "--static",
                     "--target", "aarch64-unknown-linux-gnu"])
        self.assertEqual(r.returncode, 0, r.stderr)
        with open(ll, encoding="utf-8") as f:
            self.assertIn('target triple = "aarch64-unknown-linux-llvm"\n', f.read())

    def test_no_static_with_an_llvm_target_is_a_usage_error(self):
        r = charmi0(["check", HELLO, "--no-static", "--target", "x86_64-unknown-linux-llvm"])
        self.assertEqual(r.returncode, 2)
        self.assertIn("`--no-static` contradicts", r.stderr)

    def test_std_target_is_static(self):
        src = write(os.path.join(self.d, "p.charmi"),
                    "import std.target\npub fn main() i32 {\n    if target.is_static() { return 7 }\n    3\n}\n")
        ll = os.path.join(self.d, "p.ll")
        for flags, expect in (([], "ret i32 3"), (["--static"], "ret i32 7")):
            r = charmi0(["build", src, "--emit-obj", os.path.join(self.d, "p.o"), "--emit-llvm=" + ll] + flags)
            self.assertEqual(r.returncode, 0, r.stderr)
            with open(ll, encoding="utf-8") as f:
                text = f.read()
            self.assertIn(expect, text.split("define i32 @\"charmi.main\"")[1] if "charmi.main" in text else text)

    def test_untaken_branch_references_no_symbol(self):
        # `comptime if target.is_static()` leaves the other branch's extern out of the object
        src = write(os.path.join(self.d, "p.charmi"), """import std.target
extern "c" {
    fn dlopen(path: *u8, flags: i32) *u8
    fn getpid() i32
}
pub fn main() i32 {
    comptime if target.is_static() {
        // SAFETY: getpid takes no arguments
        return unsafe { getpid() }
    }
    // SAFETY: the library is never loaded in this program
    let h = unsafe { dlopen("x\\x00".ptr, 0) }
    let _ = h
    0
}
""")
        obj = os.path.join(self.d, "p.o")
        r = charmi0(["build", src, "--emit-obj", obj, "--static"])
        self.assertEqual(r.returncode, 0, r.stderr)
        with open(obj, "rb") as f:
            defined, undefined = staticlink.elf_symbols(f.read())
        self.assertIn("getpid", undefined)
        self.assertNotIn("dlopen", undefined)
        r = charmi0(["build", src, "--emit-obj", obj])
        with open(obj, "rb") as f:
            defined, undefined = staticlink.elf_symbols(f.read())
        self.assertIn("dlopen", undefined)
        self.assertNotIn("getpid", undefined)

    def test_macos_and_windows_are_d012(self):
        src = write(os.path.join(self.d, "p.charmi"), MINI)
        for triple in ("aarch64-apple-darwin", "x86_64-pc-windows-msvc"):
            r = charmi0(["build", src, "--static", "--target", triple, "--emit-obj", os.path.join(self.d, "p.o")])
            self.assertEqual(r.returncode, 1, r.stderr)
            self.assertIn("error[D012]: static executables are not available for the target `" + triple + "`",
                          r.stderr)
            self.assertNotIn("Traceback", r.stderr)
            self.assertEqual(r.stderr.count("error["), 1, r.stderr)

    def test_musl_target_is_d005_with_the_help(self):
        src = write(os.path.join(self.d, "p.charmi"), USES_STD)
        r = charmi0(["build", src, "--target", "aarch64-unknown-linux-musl", "--emit-obj",
                     os.path.join(self.d, "p.o")])
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn("error[D005]: the standard library does not support the target `aarch64-unknown-linux-musl`",
                      r.stderr)
        self.assertIn("use `--static` for a static executable", r.stderr)
        self.assertIn("there is no musl target", r.stderr)

    def test_no_libc_is_d012_with_the_build_command(self):
        src = write(os.path.join(self.d, "p.charmi"), MINI)
        env = {"XDG_CACHE_HOME": os.path.join(self.d, "empty-cache"), "CHARMI0_LLVM_LIBC_CACHE": "",
               "CHARMI0_LLVM_LIBC": ""}
        r = charmi0(["build", src, "--static", "-o", os.path.join(self.d, "p")], env_extra=env)
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn("error[D012]: no LLVM-libc for `x86_64-unknown-linux-llvm`", r.stderr)
        self.assertIn("tools/llvm_libc_build.py", r.stderr)
        self.assertIn("--llvm-libc DIR", r.stderr)
        self.assertEqual(r.stderr.count("error["), 1, r.stderr)
        # an incomplete directory says what is missing
        os.makedirs(os.path.join(self.d, "half", "lib"))
        r = charmi0(["build", src, "--static", "--llvm-libc", os.path.join(self.d, "half"), "-o",
                     os.path.join(self.d, "p")], env_extra=env)
        self.assertIn("has no `lib/libc.a`", r.stderr)

    @unittest.expectedFailure  # charmc gap (docs/backlog.md, M4 port): a relative `[build] llvm-libc` of a manifest is not resolved against the manifest's directory (D012)
    def test_manifest_static_and_llvm_libc(self):
        pkg = os.path.join(self.d, "pkg")
        write(os.path.join(pkg, "charmi.toml"),
              '[package]\nname = "pkg"\n\n[build]\nstatic = true\nllvm-libc = "libc-here"\n')
        write(os.path.join(pkg, "src", "main.charmi"), USES_STD)
        ll = os.path.join(pkg, "p.ll")
        r = charmi0(["build", "--emit-obj", os.path.join(pkg, "p.o"), "--emit-llvm=" + ll], cwd=pkg)
        self.assertEqual(r.returncode, 0, r.stderr)
        with open(ll, encoding="utf-8") as f:
            self.assertIn('target triple = "x86_64-unknown-linux-llvm"\n', f.read())
        # the flag wins
        r = charmi0(["build", "--no-static", "--emit-obj", os.path.join(pkg, "p.o"), "--emit-llvm=" + ll], cwd=pkg)
        self.assertEqual(r.returncode, 0, r.stderr)
        with open(ll, encoding="utf-8") as f:
            self.assertIn('target triple = "x86_64-unknown-linux-gnu"\n', f.read())
        # the directory is relative to charmi.toml
        r = charmi0(["build", "-o", os.path.join(pkg, "p")], cwd=pkg,
                    env_extra={"XDG_CACHE_HOME": os.path.join(self.d, "c"), "CHARMI0_LLVM_LIBC_CACHE": ""})
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn("libc-here", r.stderr)

    def test_a_long_import_chain_to_openssl_checks_clean(self):
        # nesting 1..N: std.crypto.aes is available in static builds (phase 7e,
        # D-459), however deep the importing chain is; the failure, if any, is the link's
        pkg = os.path.join(self.d, "chain")
        write(os.path.join(pkg, "charmi.toml"), '[package]\nname = "chain"\n\n[build]\nstatic = true\n')
        n = 60
        for k in range(n):
            nxt = "import m" + str(k + 1) + "\n" if k + 1 < n else "import std.crypto.aes\n"
            write(os.path.join(pkg, "src", f"m{k}.charmi"), nxt + f"pub fn step{k}() u32 {{ {k} }}\n")
        write(os.path.join(pkg, "src", "main.charmi"), "import m0\npub fn main() i32 {\n    let _ = m0.step0()\n    0\n}\n")
        r = charmi0(["check"], cwd=pkg)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("D012", r.stderr)
        self.assertNotIn("Traceback", r.stderr)

    def test_manifest_values_are_checked(self):
        for text, expect in (('static = "yes"', "`build.static`"), ('static = 1', "`build.static`"),
                             ('llvm-libc = 3', "`build.llvm-libc`"), ('llvm-libc = ""', "`build.llvm-libc`")):
            pkg = os.path.join(self.d, "bad")
            shutil.rmtree(pkg, ignore_errors=True)
            write(os.path.join(pkg, "charmi.toml"), '[package]\nname = "bad"\n\n[build]\n' + text + "\n")
            write(os.path.join(pkg, "src", "main.charmi"), MINI)
            r = charmi0(["check"], cwd=pkg)
            self.assertEqual(r.returncode, 1, r.stderr)
            self.assertIn("error[D004]", r.stderr)
            self.assertIn(expect, r.stderr)
            self.assertNotIn("Traceback", r.stderr)

    def test_link_arg_static_stays_a_plain_flag(self):
        # `--link-arg -static` is not `--static`: no -llvm triple, no LLVM-libc
        src = write(os.path.join(self.d, "p.charmi"), USES_STD)
        ll = os.path.join(self.d, "p.ll")
        r = charmi0(["build", src, "--link-arg", "-static", "--emit-obj", os.path.join(self.d, "p.o"),
                     "--emit-llvm=" + ll])
        self.assertEqual(r.returncode, 0, r.stderr)
        with open(ll, encoding="utf-8") as f:
            self.assertIn("-gnu", f.read())


@unittest.skipIf(clang() is None, "no clang to make a fake libc")
class LinkTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="charmi-static-link-")
        self.addCleanup(self.tmp.cleanup)
        self.d = self.tmp.name
        self.cc = make_fake_cc(self.d)
        self.log = os.path.join(self.d, "cc.log")
        self.env = {"CC": self.cc, "FAKE_CC_LOG": self.log}

    def build(self, arch: str, src: str, extra: list[str] | None = None, libc_extra: tuple[str, ...] = (),
              skip: tuple[str, ...] = (), env: dict[str, str] | None = None):
        libc = make_fake_libc(os.path.join(self.d, "libc-" + arch + str(len(libc_extra)) + str(len(skip))), arch,
                              libc_extra, skip)
        args = ["build", src, "--static", "--llvm-libc", libc, "-o", os.path.join(self.d, "out-" + arch)]
        if arch == "aarch64":
            args += ["--target", "aarch64-unknown-linux-gnu"]
        e = dict(self.env)
        if env is not None:
            e.update(env)
        return libc, charmi0(args + (extra or []), env_extra=e)

    def command(self) -> list[str]:
        with open(self.log, encoding="utf-8") as f:
            return f.read().split("\n")[:-1]

    def test_command_list_x86_64(self):
        src = write(os.path.join(self.d, "p.charmi"), USES_STD)
        libc, r = self.build("x86_64", src)
        self.assertEqual(r.returncode, 0, r.stderr)
        args = self.command()
        lib = os.path.join(libc, "lib")
        out = os.path.join(self.d, "out-x86_64")
        self.assertEqual(args[0], "--target=x86_64-unknown-linux-llvm")
        # a static-PIE by default (phase 7f, D-503; test_static_pie.py has the `--no-pie` command)
        self.assertEqual(args[1:5], ["-static-pie", "-nostdlib", "-nostartfiles", "-Wl,-e,__charmi_rstart"])
        self.assertNotIn("-no-pie", args)  # `-static` alone gives ET_EXEC; clang warns about -no-pie (D-455)
        self.assertEqual(args[args.index("-o") + 1], out)
        crt = [a for a in args if a.endswith(".o")]
        self.assertEqual([os.path.basename(a) for a in crt], ["rstart.o", "crt1.o", "crti.o", "main.o", "crtn.o"])
        self.assertEqual(args[-1], os.path.join(lib, "crtn.o"))
        self.assertEqual(args[-2], os.path.join(lib, "libclang_rt.builtins-x86_64.a"))
        # by path, not `-lc -lm`, which `zig cc` takes as its own libc (D-455)
        self.assertEqual(args[-4:-2], [os.path.join(lib, "libc.a"), os.path.join(lib, "libm.a")])
        self.assertNotIn("-lc", args)
        self.assertIn("-L" + lib, args)
        self.assertNotIn("-pthread", args)
        self.assertNotIn("-Wl,-z,now", args)
        self.assertFalse([a for a in args if "macosx" in a])
        self.assertTrue(os.path.isfile(out))
        # order: crt1, crti, object, then libs, then crtn
        self.assertLess(args.index(os.path.join(lib, "crt1.o")), args.index(os.path.join(lib, "crti.o")))
        self.assertLess(args.index(os.path.join(lib, "crti.o")), [i for i, a in enumerate(args) if a.endswith("main.o")][0])

    @slow
    def test_command_list_aarch64(self):
        src = write(os.path.join(self.d, "p.charmi"), USES_STD)
        libc, r = self.build("aarch64", src)
        self.assertEqual(r.returncode, 0, r.stderr)
        args = self.command()
        self.assertEqual(args[0], "--target=aarch64-unknown-linux-llvm")
        self.assertEqual(args[-2], os.path.join(libc, "lib", "libclang_rt.builtins-aarch64.a"))

    @slow
    def test_dynamic_link_is_unchanged(self):
        src = write(os.path.join(self.d, "p.charmi"), USES_STD)
        r = charmi0(["build", src, "-o", os.path.join(self.d, "dyn")], env_extra=self.env)
        self.assertEqual(r.returncode, 0, r.stderr)
        args = self.command()
        self.assertIn("-pthread", args)
        self.assertIn("-Wl,-z,now", args)
        self.assertNotIn("-nostdlib", args)
        self.assertNotIn("-static", args)

    @slow
    def test_link_libraries_and_user_args(self):
        src = write(os.path.join(self.d, "p.charmi"), """@link("m")
@link("pthread")
@link("z")
extern "c" { fn zlibVersion() *u8 }
pub fn main() i32 {
    // SAFETY: zlibVersion takes no arguments
    let v = unsafe { zlibVersion() }
    let _ = v
    0
}
""")
        libc, r = self.build("x86_64", src, ["--link-arg", "-L/opt/z", "--link-arg", "-Wl,--gc-sections"],
                             libc_extra=("zlibVersion",))
        self.assertEqual(r.returncode, 0, r.stderr)
        args = self.command()
        self.assertNotIn("-lm", args)  # `m` maps to nothing: the closing libm.a is the math
        self.assertNotIn("-lpthread", args)
        self.assertIn("-lz", args)
        self.assertLess(args.index("-L/opt/z"), args.index("-lz"))
        self.assertLess(args.index("-lz"), args.index(os.path.join(libc, "lib", "libc.a")))
        self.assertIn("-Wl,--gc-sections", args)

    @slow
    def test_dl_and_ssl_libraries_are_refused(self):
        for lib in ("dl", "ssl"):
            src = write(os.path.join(self.d, lib + ".charmi"), f"""@link("{lib}")
extern "c" {{ fn puts(s: *u8) i32 }}
pub fn main() i32 {{
    // SAFETY: a NUL-terminated literal
    unsafe {{ puts("x\\x00".ptr) }}
}}
""")
            libc, r = self.build("x86_64", src, libc_extra=())
            self.assertEqual(r.returncode, 1, r.stderr)
            self.assertIn(f"error[D012]: `@link(\"{lib}\")` is not available in static builds", r.stderr)

    @slow
    def test_cc_that_is_not_clang_is_d012(self):
        src = write(os.path.join(self.d, "p.charmi"), USES_STD)
        gcc = make_fake_cc(self.d, "gcc-fake")
        libc, r = self.build("x86_64", src, env={"CC": gcc})
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn("error[D012]: static builds need clang", r.stderr)

    def test_zig_cc_counts_as_clang_and_gets_no_target_flag(self):
        self.assertTrue(staticlink.is_clang(["zig", "cc", "-target", "aarch64-linux-none"]))
        self.assertFalse(staticlink.uses_triple_flag(["zig", "cc"]))
        self.assertTrue(staticlink.uses_triple_flag(["clang-21"]))
        self.assertFalse(staticlink.is_clang(["cc"]))
        self.assertFalse(staticlink.is_clang([]))

    @slow
    def test_linker_failure_is_d002_with_the_command(self):
        src = write(os.path.join(self.d, "p.charmi"), USES_STD)
        libc, r = self.build("x86_64", src, env={"FAKE_CC_STATUS": "1"})
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn("error[D002]: linking failed", r.stderr)
        self.assertIn("command: " + self.cc, r.stderr)

    @slow
    def test_same_inputs_same_bytes(self):
        src = write(os.path.join(self.d, "p.charmi"), USES_STD)
        outs = []
        for seed in ("1", "2"):
            ll = os.path.join(self.d, "s" + seed + ".ll")
            obj = os.path.join(self.d, "s" + seed + ".o")
            r = charmi0(["build", src, "--static", "--emit-obj", obj, "--emit-llvm=" + ll, "--no-cache"],
                        env_extra={"PYTHONHASHSEED": seed})
            self.assertEqual(r.returncode, 0, r.stderr)
            with open(ll, encoding="utf-8") as f:
                a = f.read()
            with open(obj, "rb") as f:
                b = f.read()
            outs.append((a, b))
        self.assertEqual(outs[0], outs[1])

    @slow
    def test_build_cache_replays_a_static_link(self):
        src = write(os.path.join(self.d, "p.charmi"), USES_STD)
        cache = os.path.join(self.d, "cache")
        env = {"XDG_CACHE_HOME": cache}
        for k in range(2):
            libc, r = self.build("x86_64", src, env=env)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(self.command()[0], "--target=x86_64-unknown-linux-llvm")
            os.unlink(os.path.join(self.d, "out-x86_64"))


@unittest.skipIf(clang() is None, "no clang to make a fake libc")
class SymbolTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="charmi-static-sym-")
        self.addCleanup(self.tmp.cleanup)
        self.d = self.tmp.name
        self.cc = make_fake_cc(self.d)
        self.env = {"CC": self.cc, "FAKE_CC_LOG": os.path.join(self.d, "cc.log")}

    def test_elf_reader(self):
        o = compile_c(self.d, "a", "int defined_a(void) { return 1; }\nint needs_b(void);\n"
                      "int call(void) { return needs_b() + defined_a(); }\n")
        defined, undefined = staticlink.elf_symbols(o)
        self.assertEqual(sorted(defined), ["call", "defined_a"])
        self.assertEqual(sorted(undefined), ["needs_b"])
        self.assertEqual(staticlink.elf_symbols(b"not an object"), (set(), set()))
        self.assertEqual(staticlink.elf_symbols(o[:40]), (set(), set()))
        self.assertEqual(staticlink.elf_symbols(b""), (set(), set()))

    def test_ar_reader_and_archive_symbols(self):
        a = compile_c(self.d, "a", "int one(void) { return 1; }\n")
        b = compile_c(self.d, "b", "int two(void);\nint three(void) { return two(); }\n")
        arch = ar_archive([("a.o", a), ("b.o", b), ("odd.o", a + b"\x00")])
        members = staticlink.ar_members(arch)
        self.assertEqual([m[0] for m in members], ["a.o", "b.o", "odd.o"])
        defined, undefined = staticlink.archive_symbols(arch)
        self.assertEqual(sorted(defined), ["one", "three"])
        self.assertEqual(sorted(undefined), ["two"])
        # damaged archives end the walk, never raise
        self.assertEqual(staticlink.ar_members(arch[:20]), [])
        self.assertEqual(staticlink.ar_members(arch[:-5])[:2], members[:2])
        self.assertEqual(staticlink.ar_members(b"!<arch>\n" + b"x" * 60), [])
        self.assertEqual(staticlink.ar_members(b""), [])

    @slow
    def test_extern_the_libc_lacks_is_d012_at_compile_time(self):
        src = write(os.path.join(self.d, "p.charmi"), """extern "c" {
    fn dlopen(path: *u8, flags: i32) *u8
    fn puts(s: *u8) i32
}
pub fn main() i32 {
    // SAFETY: NUL-terminated literals; the library does not exist
    let h = unsafe { dlopen("libx.so\\x00".ptr, 2) }
    let _ = h
    // SAFETY: as above
    unsafe { puts("hi\\x00".ptr) }
}
""")
        libc = make_fake_libc(os.path.join(self.d, "libc"))
        r = charmi0(["build", src, "--static", "--llvm-libc", libc, "-o", os.path.join(self.d, "p")],
                    env_extra=self.env)
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn("error[D012]: `dlopen` is not available in static builds", r.stderr)
        self.assertIn("p.charmi:2:", r.stderr)  # the declaring line
        self.assertIn("static executables have no dynamic loader", r.stderr)
        self.assertEqual(r.stderr.count("error["), 1, r.stderr)  # puts is defined: no cascade
        self.assertNotIn("Traceback", r.stderr)
        self.assertFalse(os.path.exists(os.path.join(self.d, "p")))  # nothing was linked

    @slow
    def test_gethostbyname_names_the_replacement(self):
        src = write(os.path.join(self.d, "p.charmi"), """extern "c" { fn gethostbyname(n: *u8) usize }
pub fn main() i32 {
    // SAFETY: a NUL-terminated literal
    let h = unsafe { gethostbyname("x\\x00".ptr) }
    if h == 0 { return 1 }
    0
}
""")
        libc = make_fake_libc(os.path.join(self.d, "libc"))
        r = charmi0(["build", src, "--static", "--llvm-libc", libc, "-o", os.path.join(self.d, "p")],
                    env_extra=self.env)
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn("error[D012]: `gethostbyname` is not available in static builds", r.stderr)
        self.assertIn("getaddrinfo", r.stderr)

    @slow
    def test_a_program_that_uses_only_defined_functions_links(self):
        src = write(os.path.join(self.d, "p.charmi"), USES_STD)
        libc = make_fake_libc(os.path.join(self.d, "libc"))
        r = charmi0(["build", src, "--static", "--llvm-libc", libc, "-o", os.path.join(self.d, "p")],
                    env_extra=self.env)
        self.assertEqual(r.returncode, 0, r.stderr)

    @slow
    def test_missing_startup_function_is_reported_once_each(self):
        src = write(os.path.join(self.d, "p.charmi"), MINI)
        libc = make_fake_libc(os.path.join(self.d, "libc"), skip=("pthread_attr_setstack", "mprotect"))
        r = charmi0(["build", src, "--static", "--llvm-libc", libc, "-o", os.path.join(self.d, "p")],
                    env_extra=self.env)
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertEqual(r.stderr.count("error[D012]"), 2, r.stderr)
        self.assertIn("`pthread_attr_setstack`", r.stderr)
        self.assertIn("`mprotect`", r.stderr)

    @slow
    def test_user_objects_define_what_the_program_needs(self):
        # a --link-arg object that defines `dlopen` satisfies the check
        c = os.path.join(self.d, "dl.c")
        write(c, "void *dlopen(const char *p, int f) { return 0; }\n")
        o = os.path.join(self.d, "dl.o")
        subprocess.run(["clang", "-c", "-fno-pic", c, "-o", o], check=True, capture_output=True, timeout=120)
        src = write(os.path.join(self.d, "p.charmi"), """extern "c" { fn dlopen(path: *u8, flags: i32) *u8 }
pub fn main() i32 {
    // SAFETY: a NUL-terminated literal
    let h = unsafe { dlopen("x\\x00".ptr, 2) }
    let _ = h
    0
}
""")
        libc = make_fake_libc(os.path.join(self.d, "libc"))
        r = charmi0(["build", src, "--static", "--llvm-libc", libc, "--link-arg", o, "-o", os.path.join(self.d, "p")],
                    env_extra=self.env)
        self.assertEqual(r.returncode, 0, r.stderr)

    @slow
    def test_std_static_build_needs_nothing_the_entrypoint_lists_lack(self):
        # the whole standard library, built static, refers only to functions
        # LLVM-libc's own entrypoint lists name (plus compiler-rt and the
        # OpenSSL it refuses): the measure behind decisions D-450
        have = patched_entrypoints("x86_64")
        libc = make_fake_libc(os.path.join(self.d, "libc"))
        r = charmi0(["test", "std", "--static", "--llvm-libc", libc, "--no-run",
                     "--emit-llvm=" + os.path.join(self.d, "std.ll")],
                    env_extra={"XDG_CACHE_HOME": os.path.join(self.d, "cache"), "CHARMI0_LLVM_LIBC_CACHE": self.d})
        ll = os.path.join(self.d, "std.ll")
        self.assertTrue(os.path.exists(ll), r.stderr)
        from charmi0 import driver
        from charmi0.diagnostics import Diagnostics
        code = subprocess.run([sys.executable, "-c", f"""
import sys
sys.path.insert(0, {REPO!r})
from charmi0 import codegen, staticlink
codegen.init_llvm(True)
from llvmlite import binding as llvm
m = llvm.parse_assembly(open({ll!r}).read())
tm = llvm.Target.from_triple(m.triple).create_target_machine()
open({os.path.join(self.d, 'std.o')!r}, 'wb').write(tm.emit_object(m))
"""], capture_output=True, text=True, timeout=900)
        self.assertEqual(code.returncode, 0, code.stderr[-500:])
        with open(os.path.join(self.d, "std.o"), "rb") as f:
            undefined = staticlink.elf_symbols(f.read())[1]
        missing = sorted(n for n in undefined if n not in have and not n.startswith("__") and n not in OPENSSL)
        self.assertEqual(missing, [])
        self.assertIn("__llvm_libc_errno", undefined)  # errno from the libc's <errno.h> (D-457)


def entrypoints_of(path: str) -> set[str]:
    out: set[str] = set()
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.split("#")[0].strip()
            if line.startswith("libc.src."):
                out.add(line.split(".")[-1])
    return out


# The upstream entrypoint lists of the pinned LLVM-libc (names only; the
# header of each file says where they come from).
ENTRYPOINTS = {
    "x86_64": os.path.join(REPO, "tests", "data", "llvm_libc_entrypoints", "x86_64.txt"),
    "aarch64": os.path.join(REPO, "tests", "data", "llvm_libc_entrypoints", "aarch64.txt"),
}


def patched_entrypoints(arch: str) -> set[str]:
    """The entrypoint names of the pinned LLVM-libc for ``arch`` after
    tools/llvm-libc-patches (the upstream list plus the `+` lines, minus the
    `-` lines, of the hunks that change that architecture's list)."""
    have = entrypoints_of(ENTRYPOINTS[arch])
    target = "libc/config/linux/" + arch + "/entrypoints.txt"
    added: set[str] = set()
    removed: set[str] = set()
    pdir = os.path.join(REPO, "tools", "llvm-libc-patches")
    for name in sorted(os.listdir(pdir)):
        if not name.endswith(".patch"):
            continue
        current = ""
        with open(os.path.join(pdir, name), encoding="utf-8") as f:
            for line in f:
                if line.startswith("+++ b/"):
                    current = line[6:].strip()
                    continue
                if current != target or line.startswith("+++") or line.startswith("---"):
                    continue
                body = line[1:].split("#")[0].strip()
                if not body.startswith("libc.src."):
                    continue
                if line.startswith("+"):
                    added.add(body.split(".")[-1])
                elif line.startswith("-"):
                    removed.add(body.split(".")[-1])
    # a name a patch moves (out of the experimental list, D-500) is both
    # removed and added: the removals go first
    return (have - removed) | added


def openssl_names() -> set[str]:
    out: set[str] = set()
    with open(os.path.join(REPO, "std", "crypto", "openssl.charmi"), encoding="utf-8") as f:
        for line in f:
            m = re.match(r"^\s+fn (\w+)\(", line)
            if m:
                out.add(m.group(1))
    return out


OPENSSL = openssl_names()


class ProbeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        sys.path.insert(0, os.path.join(REPO, "tools"))
        import llvm_libc_probe
        cls.probe = llvm_libc_probe
        cls.lists = llvm_libc_probe.symbol_list(os.path.join(REPO, "std"))

    def test_symbol_list_from_std(self):
        libc = set(self.lists["libc"])
        for n in ("read", "write", "pthread_create", "stat", "fstat", "getaddrinfo",
                  "epoll_wait", "posix_spawnp", "memcpy", "fmod", "floor", "mmap", "getauxval", "signal", "cosh",
                  "pthread_cond_timedwait", "accept4", "eventfd", "clock_nanosleep", "pthread_attr_setstack"):
            self.assertIn(n, libc)
        for n in ("statx", "syscall", "pthread_getattr_np", "pthread_attr_getstack", "pthread_attr_setstacksize",
                  "posix_spawn_file_actions_addchdir_np", "posix_spawn_file_actions_addinherit_np"):
            self.assertNotIn(n, libc)  # D-458
        self.assertNotIn("thread_main", libc)  # std's own `extern "c" fn` definition
        self.assertNotIn("EVP_CipherInit_ex", libc)
        self.assertIn("EVP_CipherInit_ex", self.lists["openssl"])
        self.assertEqual(len(self.lists["openssl"]), len(OPENSSL))
        self.assertIn("kqueue", self.lists["macos"])
        self.assertNotIn("kqueue", libc)
        self.assertNotIn("__errno_location", libc)  # errno comes from the headers (D-457)
        self.assertEqual(sorted(libc), self.lists["libc"])

    def test_extern_names(self):
        text = '''extern "c" { fn a(x: i32) i32
    // fn commented(x: i32) i32
    fn b(cb: extern "c" fn(i32) i32) i32 }
pub(package) extern "c" {
    @stack_hint(1)
    fn c() void
}
extern "c" fn thread_main(x: i32) i32 {
    x
}
extern "c" fn decl_only(x: i32) i32
'''
        self.assertEqual(self.probe.extern_names(text), ["a", "b", "c", "decl_only"])

    @unittest.skipIf(clang() is None, "no clang")
    def test_hand_made_archive(self):
        with tempfile.TemporaryDirectory() as tmp:
            o = compile_c(tmp, "x", "void read(void) {}\nvoid write(void) {}\nvoid pthread_create(void) {}\n")
            path = os.path.join(tmp, "libc.a")
            with open(path, "wb") as f:
                f.write(ar_archive([("x.o", o)]))
            r = self.probe.compare(self.lists["libc"], self.probe.archive_names(path))
            self.assertEqual(r["present"], 3)
            self.assertEqual(r["total"], len(self.lists["libc"]))
            self.assertIn("fstat", r["missing_names"])
            self.assertIn("sys/stat.h", r["by_header"])
            self.assertIn("fstat", r["by_header"]["sys/stat.h"])
            text = self.probe.render("t", r)
            self.assertTrue(text.startswith("t: 3 of "))
            p = subprocess.run([sys.executable, "-I", os.path.join(REPO, "tools", "llvm_libc_probe.py"), "--archive",
                                path, "--json"], capture_output=True, text=True, timeout=120)
            self.assertEqual(p.returncode, 0, p.stderr)
            data = json.loads(p.stdout)
            self.assertEqual(data["results"]["archive " + path]["present"], 3)
            # a directory means its lib/libc.a and lib/libm.a
            libc = make_fake_libc(os.path.join(tmp, "dir"))
            d = self.probe.archive_names(libc)
            self.assertIn("pthread_create", d)

    @unittest.skipIf(clang() is None, "no clang")
    def test_program_mode_reports_missing(self):
        with tempfile.TemporaryDirectory() as tmp:
            o = compile_c(tmp, "p", "void dlopen(void);\nvoid f(void) { dlopen(); }\n")
            path = os.path.join(tmp, "p.o")
            with open(path, "wb") as f:
                f.write(o)
            libc = make_fake_libc(os.path.join(tmp, "libc"))
            p = subprocess.run([sys.executable, "-I", os.path.join(REPO, "tools", "llvm_libc_probe.py"), "--archive",
                                libc, "--program", path], capture_output=True, text=True, timeout=120)
            self.assertEqual(p.returncode, 1)
            self.assertIn("0 of 1 present, 1 missing", p.stdout)

    @unittest.skipIf(not os.path.isfile("/usr/lib/x86_64-linux-gnu/libcrypto.a"), "no distribution libcrypto.a")
    def test_libcrypto_needs_glibc(self):
        # the negative control of tests/unit/test_openssl.py (phase 7e, D-459):
        # a distribution libcrypto.a needs glibc interfaces LLVM-libc has not
        # (D-454), which is why OpenSSL is built from source
        defined, undefined = staticlink.file_symbols("/usr/lib/x86_64-linux-gnu/libcrypto.a")
        with open(ENTRYPOINTS["x86_64"], encoding="utf-8") as f:
            have = self.probe.entrypoint_names(f.read())
        missing = [n for n in sorted(undefined - defined) if n not in have and not self.probe.is_compiler_rt(n)]
        self.assertGreater(len(missing), 0)
        self.assertIn("__errno_location", missing)

    def test_entrypoints_file(self):
        text = "set(X\n    libc.src.stdio.puts\n    # libc.src.ctype.nope\n    libc.src.unistd.write # c\n)\n"
        self.assertEqual(self.probe.entrypoint_names(text), {"puts", "write"})

    def test_startup_constants_match_codegen(self):
        with open(os.path.join(REPO, "charmi0", "codegen.py"), encoding="utf-8") as f:
            text = f.read()
        calls = set(re.findall(r'c_fn\(b, "(\w+)"', text)) | set(re.findall(r'c_function\("(\w+)"', text))
        calls |= set(re.findall(r'self\.c_fn\(\s*b, "(\w+)"', text))
        # every function the start-up calls is in one of the two lists
        listed = set(staticlink.STARTUP_C_FUNCTIONS) | set(staticlink.STARTUP_MACOS)
        for name in calls:
            if name == "sysctlbyname":
                continue  # macOS's CPU feature query
            self.assertIn(name, listed, name)
        for name in listed:
            self.assertIn(name, calls, name)
        from charmi0 import csyms
        self.assertEqual(set(csyms.RUNTIME_SYMBOLS), listed)

    def test_compiler_emitted_matches_the_libm_intrinsics(self):
        from charmi0 import driver
        for n in driver.LIBM_INTRINSICS:
            self.assertIn(n, staticlink.COMPILER_EMITTED)
            self.assertIn(n + "f", staticlink.COMPILER_EMITTED)


@unittest.skipIf(clang() is None, "no clang")
@slow
class StartupTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="charmi-static-start-")
        self.addCleanup(self.tmp.cleanup)
        self.d = self.tmp.name
        self.src = write(os.path.join(self.d, "p.charmi"), USES_STD)

    def ir(self, *flags: str) -> str:
        ll = os.path.join(self.d, "p.ll")
        r = charmi0(["build", self.src, "--emit-obj", os.path.join(self.d, "p.o"), "--emit-llvm=" + ll] + list(flags))
        self.assertEqual(r.returncode, 0, r.stderr)
        with open(ll, encoding="utf-8") as f:
            return f.read()

    def test_startup_maps_its_stack(self):
        # D-458: every start-up maps the main thread's stack (a PROT_NONE
        # guard below it) and gives it to the thread; nothing asks the C
        # library for a thread's stack, so the static start-up is the
        # dynamic one
        libc = make_fake_libc(os.path.join(self.d, "libc"))
        static = self.ir("--static", "--llvm-libc", libc)
        dynamic = self.ir()
        for text in (static, dynamic):
            main = text.split("define i32 @main(")[1].split("\n}\n")[0]
            self.assertIn("@mmap(ptr null, i64 %", main)
            self.assertRegex(main, r"@mmap\(ptr null, i64 %[\w.\"]+, i32 0, i32 34, i32 -1, i64 0\)")
            self.assertIn("@mprotect(", main)
            self.assertIn("@munmap(", main)
            self.assertIn("@pthread_attr_setstack(", main)
            self.assertNotIn("pthread_attr_setstacksize", main)
            for name in ("pthread_getattr_np", "pthread_attr_getstack", "pthread_self", "charmi:syscall"):
                self.assertNotIn(name, text)
        # the same calls, but a static start-up first makes RELRO read-only
        # (phase 7f, D-505): no loader does it
        calls = [re.findall(r"call \S+ (@[\w\".:]+)\(", t.split("define i32 @main(")[1].split("\n}\n")[0])
                 for t in (static, dynamic)]
        self.assertEqual(calls[0][0], '@"charmi:protect_relro"')
        self.assertNotIn('@"charmi:protect_relro"', calls[1])
        self.assertEqual(calls[0][2:], calls[1])  # (the second is its failure line's `write`)

    def test_stack_size_is_the_main_stack(self):
        libc = make_fake_libc(os.path.join(self.d, "libc"))
        text = self.ir("--static", "--llvm-libc", libc, "--main-stack", "64M")
        total = codegen.thread_stack_size(64 * 1024 * 1024)
        self.assertIn(f"i64 {total}", text)

    def test_errno_is_what_the_headers_say(self):
        # D-457: the static build calls LLVM-libc's function, the glibc
        # build glibc's, and neither name is in std
        libc = make_fake_libc(os.path.join(self.d, "libc"))
        self.src = ENV_IO  # a program that reads errno
        static = self.ir("--static", "--llvm-libc", libc)
        self.assertIn("call ptr @__llvm_libc_errno()", static)
        self.assertNotIn("__errno_location", static)
        if sys.platform.startswith("linux"):
            dynamic = self.ir()
            self.assertIn("call ptr @__errno_location()", dynamic)
            self.assertNotIn("__llvm_libc_errno", dynamic)
        for d, _, files in os.walk(os.path.join(REPO, "std")):
            for f in files:
                with open(os.path.join(d, f), encoding="utf-8") as fh:
                    text = "\n".join(ln.split("//")[0] for ln in fh)  # code, not comments
                for name in ("__errno_location", "__llvm_libc_errno", "fn __error"):
                    self.assertNotIn(name, text, os.path.join(d, f))

    def test_no_libc_for_errno_is_one_d012(self):
        # --emit-obj of a static build needs the libc's headers (errno);
        # without a libc it is D012 once, not a broken object
        r = charmi0(["build", ENV_IO, "--static", "--no-cache", "--emit-obj", os.path.join(self.d, "p.o")],
                    env_extra={"CHARMI0_LLVM_LIBC_CACHE": os.path.join(self.d, "none"), "CHARMI0_LLVM_LIBC": ""})
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertEqual(r.stderr.count("error[D012]"), 1, r.stderr)
        self.assertIn("no LLVM-libc", r.stderr)


@unittest.skipIf(clang() is None, "no clang to make a fake libc")
class ReviewFixTests(unittest.TestCase):
    """Regressions of the 7d review (decisions D-455)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="charmi-static-fix-")
        self.addCleanup(self.tmp.cleanup)
        self.d = self.tmp.name

    def test_std_static_runs_the_crypto_modules(self):
        # phase 7e (D-459): `charmi0 test std --static` keeps std.crypto
        from charmi0 import testrun
        std = os.path.join(REPO, "std")
        t = testrun.std_target(std)
        kept = [os.path.relpath(f, std) for f in t.files]
        for rel in ("crypto.charmi", os.path.join("crypto", "aes.charmi"), os.path.join("crypto", "openssl.charmi"),
                    os.path.join("crypto", "rsa.charmi")):
            self.assertIn(rel, kept)
        self.assertFalse(hasattr(testrun, "OPENSSL_FILES"))

    def test_llvm_environment_off_linux_is_d012_not_an_abort(self):
        # #12: the `-llvm` environment on Windows, macOS or an unknown
        # architecture is D012, never LLVM's assertion (exit 134).
        for t in ("x86_64-pc-windows-llvm", "aarch64-apple-darwin-llvm", "riscv64-unknown-linux-llvm"):
            with self.subTest(target=t):
                r = charmi0(["build", HELLO, "--target", t, "--emit-obj", os.path.join(self.d, "w.o")])
                self.assertEqual(r.returncode, 1, r.stderr)
                self.assertIn("error[D012]: static executables are not available for the target `" + t + "`",
                              r.stderr)
                self.assertNotIn("linux has no", r.stderr)

    def test_musl_is_d005_without_std_too(self):
        # #8: no musl target, whether or not std.sys is in the program.
        src = write(os.path.join(self.d, "p.charmi"), 'extern "c" {\n    fn puts(s: *u8) i32\n}\n'
                    'pub fn main() i32 {\n    // SAFETY: a NUL-terminated literal\n'
                    '    unsafe { puts("hi".ptr) }\n    0\n}\n')
        for cmd in ("build", "check"):
            with self.subTest(cmd=cmd):
                args = [cmd, src, "--target", "x86_64-unknown-linux-musl"]
                if cmd == "build":
                    args += ["--emit-obj", os.path.join(self.d, "m.o")]
                r = charmi0(args)
                self.assertEqual(r.returncode, 1, r.stderr)
                self.assertIn("error[D005]: the target `x86_64-unknown-linux-musl` is not supported", r.stderr)
                self.assertIn("use `--static`", r.stderr)
                self.assertEqual(r.stderr.count("error[D005]"), 1)

    def test_d012_keeps_its_span_on_a_warm_cache(self):
        # #11: the second (replayed) build points at the extern too.
        libc = make_fake_libc(os.path.join(self.d, "libc"))
        cc = make_fake_cc(self.d)
        src = write(os.path.join(self.d, "p06.charmi"), 'extern "c" {\n    fn getgrnam(a: *u8) ?*mut u8\n}\n'
                    'pub fn main() i32 {\n    // SAFETY: a NUL-terminated literal\n'
                    '    let _ = unsafe { getgrnam("x".ptr) }\n    0\n}\n')
        env = {"CC": cc, "FAKE_CC_LOG": os.path.join(self.d, "cc.log"),
               "XDG_CACHE_HOME": os.path.join(self.d, "xdg")}
        outs = []
        for _ in range(2):
            r = charmi0(["build", src, "--static", "--llvm-libc", libc, "-o", os.path.join(self.d, "p")],
                        env_extra=env)
            self.assertEqual(r.returncode, 1, r.stderr)
            outs.append(r.stderr)
        for out in outs:
            self.assertIn("error[D012]: `getgrnam` is not available in static builds", out)
            self.assertIn("p06.charmi:2:5", out)
            self.assertIn("not defined by LLVM-libc", out)
        self.assertEqual(outs[0], outs[1])

    def test_damaged_libc_archive_is_one_d012(self):
        # #16: an unreadable libc.a is named, not reported as every function missing.
        libc = make_fake_libc(os.path.join(self.d, "libc"))
        cc = make_fake_cc(self.d)
        env = {"CC": cc, "FAKE_CC_LOG": os.path.join(self.d, "cc.log")}
        for damage in (b"", b"!<arch>\n", b"\x7fELF garbage" * 50):
            with self.subTest(damage=damage[:8]):
                with open(os.path.join(libc, "lib", "libc.a"), "wb") as f:
                    f.write(damage)
                r = charmi0(["build", HELLO, "--static", "--llvm-libc", libc, "-o", os.path.join(self.d, "h")],
                            env_extra=env)
                self.assertEqual(r.returncode, 1, r.stderr)
                self.assertEqual(r.stderr.count("error[D012]"), 1, r.stderr)
                self.assertIn("cannot be used", r.stderr)
                self.assertIn("libc.a` is not an archive with symbols", r.stderr)

    def test_cross_hint_of_a_static_link(self):
        # #7: a failed static AArch64 link with the default linker names zig's
        # `-linux-none` (its lld; the libc is LLVM-libc's).
        from charmi0 import driver
        old = os.environ.pop("CC", None)
        try:
            hint = driver.cross_link_hint("aarch64-unknown-linux-llvm")
            self.assertIn('CC="zig cc -target aarch64-linux-none"', hint)
            self.assertIn("aarch64-linux-gnu.2.35", driver.cross_link_hint("aarch64-unknown-linux-gnu"))
        finally:
            if old is not None:
                os.environ["CC"] = old


def llvm_libc_build():
    sys.path.insert(0, os.path.join(REPO, "tools"))
    import llvm_libc_build as b
    return b


def pristine_tree() -> str | None:
    """The extracted llvm-project tree of the LLVM-libc cache, if any."""
    b = llvm_libc_build()
    d = os.path.join(staticlink.cache_root(), "src", "x", b.SRC_PREFIX.rstrip("/"))
    return d if os.path.isdir(os.path.join(d, "libc")) else None


class PatchSeriesTests(unittest.TestCase):
    """tools/llvm-libc-patches (decisions D-456): the series applies in
    order to the pinned source, a patch that does not apply stops the
    build, and the recipe hash covers every patch's name and contents."""

    def test_series_is_numbered_and_git_format(self):
        b = llvm_libc_build()
        names = [os.path.basename(p) for p in b.patch_files()]
        self.assertGreaterEqual(len(names), 7)
        for k, n in enumerate(names):
            self.assertTrue(n.startswith(f"{k + 1:04d}-"), n)
        for p in b.patch_files():
            with open(p, encoding="utf-8") as f:
                text = f.read()
            self.assertTrue(text.startswith("From 0000000000000000000000000000000000000000 "), p)
            self.assertIn("\nSubject: [PATCH] [libc]", text, p)
            self.assertNotIn("charmi", text.lower(), p)  # nothing Charmi-specific
            for path in b.patched_paths(p):
                self.assertTrue(path.startswith("libc/"), path)

    def test_recipe_hash_covers_the_patches(self):
        if shutil.which("zig") is None:
            self.skipTest("no zig (the recipe hash names its version)")
        b = llvm_libc_build()
        before = b.recipe_hash("x86_64")
        with tempfile.TemporaryDirectory(prefix="charmi-patches-") as tmp:
            for p in b.patch_files():
                shutil.copy(p, tmp)
            old = b.PATCH_DIR
            b.PATCH_DIR = tmp
            try:
                self.assertEqual(b.recipe_hash("x86_64"), before)
                last = sorted(os.listdir(tmp))[-1]
                with open(os.path.join(tmp, last), "a", encoding="utf-8") as f:
                    f.write(" \n")
                changed = b.recipe_hash("x86_64")
                self.assertNotEqual(changed, before)
                os.rename(os.path.join(tmp, last), os.path.join(tmp, "9999-" + last[5:]))
                self.assertNotEqual(b.recipe_hash("x86_64"), changed)
            finally:
                b.PATCH_DIR = old

    def test_a_patch_that_does_not_apply_stops_the_build(self):
        if shutil.which("git") is None:
            self.skipTest("no git")
        b = llvm_libc_build()
        with tempfile.TemporaryDirectory(prefix="charmi-patches-") as tmp:
            pdir = os.path.join(tmp, "patches")
            os.makedirs(pdir)
            write(os.path.join(pdir, "0001-bad.patch"), """diff --git a/libc/x.txt b/libc/x.txt
--- a/libc/x.txt
+++ b/libc/x.txt
@@ -1 +1 @@
-not what is there
+new
""")
            root = os.path.join(tmp, "src")
            os.makedirs(os.path.join(root, "libc"))
            write(os.path.join(root, "libc", "x.txt"), "something else\n")
            old = b.PATCH_DIR
            b.PATCH_DIR = pdir
            try:
                with self.assertRaises(SystemExit) as cm:
                    b.apply_patches(root)
            finally:
                b.PATCH_DIR = old
            self.assertIn("0001-bad.patch does not apply", str(cm.exception))
            self.assertIn("refusing to build", str(cm.exception))

    def test_series_applies_cleanly(self):
        tree = pristine_tree()
        if tree is None:
            if CI_MODE:
                self.fail("no extracted llvm-project tree in the LLVM-libc cache")
            self.skipTest("no extracted llvm-project tree in the LLVM-libc cache (tools/llvm_libc_build.py)")
        if shutil.which("git") is None:
            self.skipTest("no git")
        b = llvm_libc_build()
        with tempfile.TemporaryDirectory(prefix="charmi-patches-") as tmp:
            # the files the series touches, copied from the pristine tree
            for p in b.patch_files():
                for rel in b.patched_paths(p):
                    src = os.path.join(tree, rel)
                    if os.path.isfile(src) and not os.path.exists(os.path.join(tmp, rel)):
                        os.makedirs(os.path.dirname(os.path.join(tmp, rel)), exist_ok=True)
                        shutil.copy(src, os.path.join(tmp, rel))
            b.apply_patches(tmp)  # SystemExit on a failure
            ep = os.path.join(tmp, "libc", "config", "linux", "x86_64", "entrypoints.txt")
            with open(ep, encoding="utf-8") as f:
                text = f.read()
            for name in ("getaddrinfo", "posix_spawnp", "posix_spawn_file_actions_addchdir", "eventfd",
                         "pthread_cond_timedwait", "accept4", "clock_nanosleep", "sinh"):
                self.assertIn("." + name + "\n", text)
            # the series adds nothing only to match glibc (D-458); main itself
            # may list some of these (`pthread_getattr_np`, D-500)
            upstream = entrypoints_of(os.path.join(tree, "libc", "config", "linux", "x86_64", "entrypoints.txt"))
            for name in ("pthread_getattr_np", "statx", "syscall", "posix_spawn_file_actions_addchdir_np"):
                self.assertTrue(name in upstream or "." + name + "\n" not in text, name)
            added = entrypoints_of(ep) - entrypoints_of(os.path.join(tree, "libc", "config", "linux", "x86_64",
                                                                      "entrypoints.txt"))
            self.assertEqual(added, patched_entrypoints("x86_64") - entrypoints_of(ENTRYPOINTS["x86_64"]))


def real_libc(arch: str) -> str | None:
    d, why = staticlink.find_libc(arch, None)
    return d if d != "" else None


REAL_PROGRAMS = (
    "examples/01_hello.charmi", "examples/29_env_io.charmi", "examples/37_threads.charmi",
    "examples/44_fibers.charmi", "tests/run/net_tcp_echo.charmi", "tests/run/net_udp.charmi",
    "tests/run/net_nonblocking.charmi", "tests/run/net_resolve.charmi",
    "tests/run/process_spawn.charmi", "tests/run/process_spawn_search.charmi",
    "tests/run/process_inherit_stdio.charmi", "tests/run/fs_files.charmi",
    "tests/run/fs_dirs.charmi", "tests/run/event_poll.charmi", "tests/run/fiber_child_output.charmi",
    "tests/run/recursive_depth_limit.charmi", "tests/run/thread_spawn.charmi", "tests/run/deep_stack_pkg",
    "tests/run/target_static_interactions.charmi", "tests/run/process_child_fds.charmi",
    "tests/run/thread_tss_churn.charmi", "examples/30_math_hash.charmi", "tests/run/static_pie_aslr.charmi",
)


# The `--no-pie` subset (phase 7f, D-503): 7d's non-PIE static executable.
NO_PIE_PROGRAMS = ("examples/01_hello.charmi", "examples/44_fibers.charmi", "tests/run/deep_stack_pkg")


# The programs that link libcrypto (phase 7e, D-459): `test_openssl.RealOpensslTests`
# runs them statically; here only their object files are checked (the
# functions of libcrypto itself are the OpenSSL entry's, not LLVM-libc's).
OPENSSL_PROGRAMS = tuple("tests/run/std_crypto_" + n + ".charmi" for n in (
    "gcm", "cfb8", "rsa", "connection", "leak", "random", "user_openssl", "interactions", "exit_main",
    "exit_process", "exit_zero", "threads", "thread_churn")) + ("examples/40_crypto.charmi",)


class ProgramCoverageTests(unittest.TestCase):
    """Each program `RealLibcTests` runs, compiled for both `-llvm` triples
    (object only, no libc needed), refers only to functions the pinned
    LLVM-libc's entrypoint list names, plus compiler-rt builtins (checklist
    item 5, per area; tools/llvm_libc_probe.py --program)."""

    @classmethod
    def setUpClass(cls):
        sys.path.insert(0, os.path.join(REPO, "tools"))
        import llvm_libc_probe
        cls.probe = llvm_libc_probe
        cls.have = {}
        for arch in ENTRYPOINTS:
            cls.have[arch] = patched_entrypoints(arch) | {"__llvm_libc_errno"}

    def check_arch(self, arch: str) -> None:
        triple = arch + "-unknown-linux-llvm"
        with tempfile.TemporaryDirectory(prefix="charmi-static-cov-") as tmp:
            # the headers of a libc for `errno` (D-457); the object needs no archive
            libc = make_fake_libc(os.path.join(tmp, "libc"), arch)
            for prog in REAL_PROGRAMS + OPENSSL_PROGRAMS:
                with self.subTest(prog=prog, arch=arch):
                    obj = os.path.join(tmp, os.path.basename(prog) + ".o")
                    flags = ["--target", triple, "--llvm-libc", libc, "--emit-obj", obj]
                    if os.path.isdir(os.path.join(REPO, prog)):
                        r = charmi0(["build"] + flags, cwd=os.path.join(REPO, prog))
                    else:
                        r = charmi0(["build", os.path.join(REPO, prog)] + flags)
                    self.assertEqual(r.returncode, 0, r.stderr)
                    wanted = [n for n in self.probe.program_undefined(obj) if prog not in OPENSSL_PROGRAMS or n not in OPENSSL]
                    res = self.probe.compare(wanted, self.have[arch], True)
                    self.assertEqual(res["missing_names"], [], prog)
                    # PIC with local-exec thread-locals (phase 7f, D-502): no
                    # `__tls_get_addr`, no other TLS model, nothing absolute
                    self.assertNotIn("__tls_get_addr", self.probe.program_undefined(obj))
                    self.assertEqual(staticlink.position_dependent_relocations(obj, arch), [])
                    with open(obj, "rb") as f:
                        rels = staticlink.elf_relocations(f.read())
                    self.assertEqual([t for _, t in rels if t in staticlink.NON_LOCAL_EXEC_TLS[arch]], [])

    @slow
    def test_programs_x86_64(self):
        self.check_arch("x86_64")

    @slow
    def test_programs_aarch64(self):
        self.check_arch("aarch64")

    def test_probe_counts_errno_and_builtins(self):
        have = self.probe.entrypoint_names("libc.src.errno.errno\nlibc.src.unistd.write\n")
        self.assertIn("__llvm_libc_errno", have)
        r = self.probe.compare(["write", "__llvm_libc_errno", "__udivti3", "__tls_get_addr", "dlopen"], have, True)
        self.assertEqual(r["missing_names"], ["__tls_get_addr", "dlopen"])
        self.assertEqual(r["compiler_rt"], ["__udivti3"])
        r = self.probe.compare(["__udivti3"], have)  # an archive check counts builtins strictly
        self.assertEqual(r["missing_names"], ["__udivti3"])


def run_with_timeout(argv: list[str], timeout: int = 120, **kw) -> subprocess.CompletedProcess:
    return subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=timeout, **kw)


def expected_output(path: str) -> str | None:
    lines: list[str] = []
    seen = False
    if os.path.isdir(os.path.join(REPO, path)):
        path = os.path.join(path, "src", "main.charmi")
    with open(os.path.join(REPO, path), encoding="utf-8") as f:
        for line in f:
            if line.startswith("// expect-output:"):
                seen = True
                continue
            if seen:
                if line.startswith("// "):
                    lines.append(line[3:].rstrip("\n"))
                elif line.rstrip("\n") == "//":
                    lines.append("")
                else:
                    break
    return "\n".join(lines) + "\n" if seen else None


class RealLibcTests(unittest.TestCase):
    """Needs the LLVM-libc cache; builds each program with `--static` and runs it."""

    def libc_or_skip(self, arch: str) -> str:
        if os.environ.get("CHARMI_STATIC", "") == "skip":
            self.skipTest("CHARMI_STATIC=skip: ./ci.sh runs these in its own `static` stage")
        if os.environ.get("CHARMI_QUICK", "") == "1":
            self.skipTest("the quick tier does not run the programs statically")
        d = real_libc(arch)
        if d is None:
            if CI_MODE:
                self.fail("no LLVM-libc for " + arch + " in the cache; ci.sh's static stage builds it")
            self.skipTest("no LLVM-libc for " + arch + " (run `uv run python tools/llvm_libc_build.py`)")
        assert d is not None
        return d

    def check_static(self, exe: str, pie: bool = True) -> None:
        if pie:
            self.check_static_pie(exe)
        else:
            self.check_static_exec(exe)

    def check_static_pie(self, exe: str) -> None:
        """A static-PIE (phase 7f, D-501): position-independent, no loader,
        no library, only relative relocations."""
        if shutil.which("readelf"):
            self.assertIn("DYN (Position-Independent Executable file)",
                          run_with_timeout(["readelf", "-h", exe]).stdout)
            self.assertNotIn("INTERP", run_with_timeout(["readelf", "-lW", exe]).stdout)
            dyn = run_with_timeout(["readelf", "-dW", exe]).stdout
            self.assertRegex(dyn, r"FLAGS_1.*PIE")
            self.assertNotIn("NEEDED", dyn)
            self.assertNotIn("TEXTREL", dyn)
            kinds = set(re.findall(r"\b(R_[A-Z0-9_]+)\b", run_with_timeout(["readelf", "-rW", exe]).stdout))
            self.assertLessEqual(kinds, {"R_X86_64_RELATIVE", "R_X86_64_NONE", "R_AARCH64_RELATIVE",
                                         "R_AARCH64_NONE"}, kinds)
        self.assertEqual(staticlink.check_static_pie(exe, "aarch64" if "aarch64" in exe else "x86_64"), "")
        if shutil.which("file"):
            self.assertIn("static-pie linked", run_with_timeout(["file", exe]).stdout)
        if shutil.which("ldd") and "aarch64" not in exe:  # the host's ldd reads only its own architecture
            p = run_with_timeout(["ldd", exe])
            self.assertIn("statically linked", p.stdout + p.stderr)

    def check_static_exec(self, exe: str) -> None:
        """7d's non-PIE static executable (`--no-pie`)."""
        if shutil.which("readelf"):
            hdr = run_with_timeout(["readelf", "-l", exe]).stdout
            self.assertNotIn("INTERP", hdr)
            dyn = run_with_timeout(["readelf", "-d", exe])
            self.assertIn("There is no dynamic section", dyn.stdout + dyn.stderr)
            self.assertIn("EXEC (Executable file)", run_with_timeout(["readelf", "-h", exe]).stdout)
        if shutil.which("file"):
            self.assertIn("statically linked", run_with_timeout(["file", exe]).stdout)

    def build_run(self, arch: str, prog: str, tmp: str, extra: list[str] | None = None) -> subprocess.CompletedProcess:
        self.libc_or_skip(arch)
        exe = os.path.join(tmp, "prog-" + arch)
        triple = "x86_64-unknown-linux-llvm" if arch == "x86_64" else "aarch64-unknown-linux-llvm"
        env = {}
        if arch == "aarch64":
            z = shutil.which("zig")
            if z is None:
                self.skipTest("no zig to link AArch64 (CC=zig cc -target aarch64-linux-none)")
            env["CC"] = z + " cc -target aarch64-linux-none"
        if os.path.isdir(os.path.join(REPO, prog)):  # a package test: built from its directory
            r = charmi0(["build", "--target", triple, "-o", exe] + (extra or []), env_extra=env,
                        cwd=os.path.join(REPO, prog))
        else:
            r = charmi0(["build", os.path.join(REPO, prog), "--target", triple, "-o", exe] + (extra or []),
                        env_extra=env)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.check_static(exe, "--no-pie" not in (extra or []))
        argv = [exe]
        if arch == "aarch64":
            if not can_run_aarch64():
                self.skipTest("no qemu-aarch64")
            q = shutil.which("qemu-aarch64")
            argv = [q, exe] if q else [exe]
        return run_with_timeout(argv, 120)

    def run_program(self, arch: str, prog: str, extra: list[str] | None = None) -> None:
        want = expected_output(prog)
        with tempfile.TemporaryDirectory(prefix="charmi-static-real-") as tmp:
            p = self.build_run(arch, prog, tmp, extra)
            if want is not None:
                self.assertEqual(p.stdout, want, p.stderr)
            self.assertEqual(p.returncode, 0, p.stderr)

    def test_programs_x86_64(self):
        for prog in REAL_PROGRAMS:
            if not os.path.exists(os.path.join(REPO, prog)):
                continue
            with self.subTest(prog):
                self.run_program("x86_64", prog)

    def test_programs_aarch64(self):
        for prog in REAL_PROGRAMS:
            if not os.path.exists(os.path.join(REPO, prog)):
                continue
            with self.subTest(prog):
                self.run_program("aarch64", prog)

    def test_no_pie_programs(self):
        # `--no-pie` keeps 7d's ET_EXEC path (phase 7f, D-503) on both architectures
        for arch in ("x86_64", "aarch64"):
            for prog in NO_PIE_PROGRAMS:
                with self.subTest(prog=prog, arch=arch):
                    self.run_program(arch, prog, ["--no-pie"])

    def test_hello_size_bound(self):
        self.libc_or_skip("x86_64")
        with tempfile.TemporaryDirectory(prefix="charmi-static-size-") as tmp:
            exe = os.path.join(tmp, "hello")
            r = charmi0(["build", HELLO, "--static", "-O2", "-o", exe])
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertLess(os.path.getsize(exe), 1024 * 1024)

    def test_two_builds_are_identical(self):
        self.libc_or_skip("x86_64")
        with tempfile.TemporaryDirectory(prefix="charmi-static-det-") as tmp:
            sums = []
            for k in range(2):
                exe = os.path.join(tmp, f"h{k}")
                r = charmi0(["build", HELLO, "--static", "-o", exe, "--no-cache"],
                            env_extra={"PYTHONHASHSEED": str(k + 1)})
                self.assertEqual(r.returncode, 0, r.stderr)
                with open(exe, "rb") as f:
                    sums.append(f.read())
            self.assertEqual(sums[0], sums[1])

    def test_stack_overflow_below_the_guard_is_sigsegv(self):
        # Safe Charmi cannot overflow its stack (P007, `@recursive`), so a C
        # function (a `--link-arg` object) recurses without end on the main
        # thread's stack, which LLVM-libc's pthread_create maps with a guard
        # page below it: the overflow is SIGSEGV, not a write into other
        # memory (checklist item 4).
        libc = self.libc_or_skip("x86_64")
        cc = clang()
        if cc is None:
            self.skipTest("no clang")
        with tempfile.TemporaryDirectory(prefix="charmi-static-guard-") as tmp:
            c = write(os.path.join(tmp, "deep.c"), """int deep(int n) {
    volatile char pad[4096];
    pad[0] = (char)n;
    return deep(n + 1) + pad[0];
}
""")
            obj = os.path.join(tmp, "deep.o")
            subprocess.run([cc, "--target=x86_64-unknown-linux-llvm", "-O0", "-c", "-ffreestanding",
                            "-fno-stack-protector", "-o", obj, c], check=True, timeout=120)
            src = write(os.path.join(tmp, "g.charmi"), """extern "c" { fn deep(n: i32) i32 }
pub fn main() i32 {
    // SAFETY: deep never returns; the test expects the guard page to stop it.
    let r = unsafe { deep(0) }
    if r == 1 { return 1 }
    0
}
""")
            exe = os.path.join(tmp, "g")
            r = charmi0(["build", src, "--static", "--llvm-libc", libc, "--link-arg", obj, "-o", exe,
                         "--main-stack", "1M"])
            self.assertEqual(r.returncode, 0, r.stderr)
            self.check_static(exe)
            p = run_with_timeout([exe], 60)
            self.assertEqual(p.returncode, -11, p.stderr)

if __name__ == "__main__":
    unittest.main()
