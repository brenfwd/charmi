"""Static executables linked against LLVM-libc (spec 8.3).

Everything here but `RealLibcTests` runs without a built LLVM-libc: a FAKE
libc directory (`make_fake_libc`: an `ar` archive of empty functions made with
clang, empty crt files) is enough to exercise discovery, the undefined-symbol
check (F0202) and the link command, and `$CC` is a script that records its
arguments.  `RealLibcTests` needs the cache `tools/llvm_libc_build.py` fills
(~10 minutes, run by ci.sh's `static` stage): it is skipped with a printed
reason without it (in CI mode, `CHARMI_CI=1`, a missing cache fails).

* TargetTests: the `-llvm` environment, `-musl` is not a target,
  `make_static`, `std.target.is_static()` per build.
* InterfaceTests: `--static` / `--no-static` / `--llvm-libc`, `[build] static`
  and `llvm-libc` (K0001 for a wrong type), `--target ...-llvm` implies static,
  macOS is F0202, `-musl` is F0204 with the help, no libc is F0202 with the build
  command, `$CC` that is not clang is F0202.
* LinkTests: the exact command list for both architectures (no `-pthread`, no
  `-Wl,-z,now`, crt order), `@link` libraries, user `--link-arg`s, and a
  static build equals itself (same bytes, two runs and two hash seeds).
* SymbolTests: the ELF and `ar` readers, the F0202 for a function the libc
  lacks (`dlopen`, `gethostbyname`) naming the declaring line, and a program
  that only uses what the archive defines links.
* ProbeTests: tools/llvm_libc_probe.py (the symbol list from std, hand-made
  archive, `--entrypoints`), and the constants it shares with codegen.
* StartupTests: the static start-up is the dynamic one (it maps the main
  thread's stack itself with POSIX calls), and `errno`, the
  `addchdir` file action and `struct stat` are what the libc's headers say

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

from tests.unit.gaps import gap
from tests.unit.test_cross import can_run_aarch64, charmi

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


STARTUP_C_FUNCTIONS = ("getauxval", "mmap", "mprotect", "munmap", "pthread_attr_destroy", "pthread_attr_init",
                       "pthread_attr_setstack", "pthread_create", "pthread_join", "signal", "write")


def builtins_name(arch: str) -> str:
    return "libclang_rt.builtins-" + arch + ".a"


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
    names = [n for n in listed + list(STARTUP_C_FUNCTIONS)
             + ["puts", "__llvm_libc_errno", "posix_spawn_file_actions_addchdir"] + list(extra) if n not in skip]
    names = sorted(set(names))
    body = "".join(f"void {n}(void) {{}}\n" for n in names)
    obj = compile_c(path, "libc", body, arch)
    empty = compile_c(path, "empty", "int charmi_empty_object;\n", arch)
    with open(os.path.join(lib, "libc.a"), "wb") as f:
        f.write(ar_archive([("libc.o", obj)]))
    with open(os.path.join(lib, "libm.a"), "wb") as f:
        f.write(b"!<arch>\n")
    with open(os.path.join(lib, builtins_name(arch)), "wb") as f:
        f.write(ar_archive([("builtins.o", empty)]))
    for crt in ("crt1.o", "crti.o", "crtn.o"):
        with open(os.path.join(lib, crt), "wb") as f:
            f.write(empty)
    with open(os.path.join(path, "VERSION"), "w", encoding="utf-8") as f:
        f.write("fake\n")
    # LLVM-libc's errno macro, <spawn.h>'s file actions and the layouts,
    # which the compiler reads
    for rel, text in FAKE_HEADERS.items():
        write(os.path.join(path, "include", rel), text)
    return path


FAKE_HEADERS = {
    # the C malloc probe: `free` only, so `free_sized` is not used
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
# image `make_fake_cc` writes beside the script (the static-PIE check
# reads it)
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
    one ``PT_LOAD`` at offset 0 covering the file, ``PT_DYNAMIC``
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


@slow
class InterfaceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="charmi-static-")
        self.addCleanup(self.tmp.cleanup)
        self.d = self.tmp.name

    @gap("compiler/src/cli/TODO.md", "`--emit-llvm`: the IR printer")
    def test_flag_makes_the_triple_llvm(self):
        src = write(os.path.join(self.d, "p.charmi"), USES_STD)
        ll = os.path.join(self.d, "p.ll")
        for flags in ([], ["--static"], ["--target", "x86_64-unknown-linux-llvm"], ["--target", "x86_64-linux"]):
            r = charmi(["build", src, "--emit-obj", os.path.join(self.d, "p.o"), "--emit-llvm=" + ll] + flags)
            self.assertEqual(r.returncode, 0, r.stderr)
            with open(ll, encoding="utf-8") as f:
                self.assertIn('target triple = "x86_64-unknown-linux-llvm"\n', f.read())

    @gap("compiler/src/cli/TODO.md", "`--emit-llvm`: the IR printer")
    def test_aarch64_flag_keeps_the_architecture(self):
        src = write(os.path.join(self.d, "p.charmi"), USES_STD)
        ll = os.path.join(self.d, "p.ll")
        r = charmi(["build", src, "--emit-obj", os.path.join(self.d, "p.o"), "--emit-llvm=" + ll, "--static",
                     "--target", "aarch64-linux"])
        self.assertEqual(r.returncode, 0, r.stderr)
        with open(ll, encoding="utf-8") as f:
            self.assertIn('target triple = "aarch64-unknown-linux-llvm"\n', f.read())

    @gap("compiler/src/cli/TODO.md", "`--static`, `--no-static`: static linking flags")
    def test_no_static_with_an_llvm_target_is_f0204(self):
        r = charmi(["check", HELLO, "--no-static", "--target", "x86_64-unknown-linux-llvm"])
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn("error[F0204]: `--no-static` / `[build] static = false` asks for a dynamic Linux executable",
                      r.stderr)
        self.assertEqual(r.stderr.count("error["), 1, r.stderr)

    @gap("compiler/src/cli/TODO.md", "`--emit-llvm`: the IR printer")
    def test_std_target_is_static(self):
        src = write(os.path.join(self.d, "p.charmi"),
                    "import std.target\npub fn main() i32 {\n    if target.is_static() { return 7 }\n    3\n}\n")
        ll = os.path.join(self.d, "p.ll")
        for flags, expect in (([], "ret i32 3"), (["--static"], "ret i32 7")):
            r = charmi(["build", src, "--emit-obj", os.path.join(self.d, "p.o"), "--emit-llvm=" + ll] + flags)
            self.assertEqual(r.returncode, 0, r.stderr)
            with open(ll, encoding="utf-8") as f:
                text = f.read()
            self.assertIn(expect, text.split("define i32 @\"charmi.main\"")[1] if "charmi.main" in text else text)


    @gap("compiler/src/cli/TODO.md", "`--static`, `--no-static`: static linking flags")
    def test_macos_and_windows_are_f0202(self):
        src = write(os.path.join(self.d, "p.charmi"), MINI)
        for triple in ("aarch64-apple-darwin", "x86_64-pc-windows-msvc"):
            r = charmi(["build", src, "--static", "--target", triple, "--emit-obj", os.path.join(self.d, "p.o")])
            self.assertEqual(r.returncode, 1, r.stderr)
            self.assertIn("error[F0202]: static executables are not available for the target `" + triple + "`",
                          r.stderr)
            self.assertNotIn("Traceback", r.stderr)
            self.assertEqual(r.stderr.count("error["), 1, r.stderr)

    @gap("compiler/src/cli/TODO.md", "`--target T`: cross builds")
    def test_musl_target_is_f0204_with_the_help(self):
        src = write(os.path.join(self.d, "p.charmi"), USES_STD)
        r = charmi(["build", src, "--target", "aarch64-unknown-linux-musl", "--emit-obj",
                     os.path.join(self.d, "p.o")])
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn("error[F0204]: there is no `-musl` Linux target: Charmi links Linux executables statically "
                      "against LLVM-libc", r.stderr)
        self.assertIn("use `--target x86_64-linux` or `--target aarch64-linux`", r.stderr)
        self.assertEqual(r.stderr.count("error["), 1, r.stderr)

    @gap("compiler/src/cli/TODO.md", "`--static`, `--no-static`: static linking flags")
    def test_no_libc_is_f0202_with_the_build_command(self):
        src = write(os.path.join(self.d, "p.charmi"), MINI)
        env = {"XDG_CACHE_HOME": os.path.join(self.d, "empty-cache"), "CHARMI_LLVM_LIBC_CACHE": "",
               "CHARMI_LLVM_LIBC": ""}
        r = charmi(["build", src, "--static", "-o", os.path.join(self.d, "p")], env_extra=env)
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn("error[F0202]: no LLVM-libc for `x86_64-unknown-linux-llvm`", r.stderr)
        self.assertIn("tools/llvm_libc_build.py", r.stderr)
        self.assertIn("--llvm-libc DIR", r.stderr)
        self.assertEqual(r.stderr.count("error["), 1, r.stderr)
        # an incomplete directory says what is missing
        os.makedirs(os.path.join(self.d, "half", "lib"))
        r = charmi(["build", src, "--static", "--llvm-libc", os.path.join(self.d, "half"), "-o",
                     os.path.join(self.d, "p")], env_extra=env)
        self.assertIn("has no `lib/libc.a`", r.stderr)

    @gap("compiler/src/cli/TODO.md", "`--emit-llvm`: the IR printer")
    def test_manifest_static_and_llvm_libc(self):
        pkg = os.path.join(self.d, "pkg")
        write(os.path.join(pkg, "charmi.toml"),
              '[package]\nname = "pkg"\n\n[build]\nstatic = true\nllvm-libc = "libc-here"\n')
        write(os.path.join(pkg, "src", "main.charmi"), USES_STD)
        ll = os.path.join(pkg, "p.ll")
        r = charmi(["build", "--emit-obj", os.path.join(pkg, "p.o"), "--emit-llvm=" + ll], cwd=pkg)
        self.assertEqual(r.returncode, 0, r.stderr)
        with open(ll, encoding="utf-8") as f:
            self.assertIn('target triple = "x86_64-unknown-linux-llvm"\n', f.read())
        # Linux is always static: `--no-static` is F0204
        r = charmi(["build", "--no-static", "--emit-obj", os.path.join(pkg, "p.o"), "--emit-llvm=" + ll], cwd=pkg)
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn("error[F0204]", r.stderr)
        # the directory is relative to charmi.toml
        r = charmi(["build", "-o", os.path.join(pkg, "p")], cwd=pkg,
                    env_extra={"XDG_CACHE_HOME": os.path.join(self.d, "c"), "CHARMI_LLVM_LIBC_CACHE": ""})
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn("libc-here", r.stderr)

    def test_a_long_import_chain_to_openssl_checks_clean(self):
        # nesting 1..N: std.crypto.aead (aws-lc) is available in static builds
        # , however deep the importing chain is; the failure, if any, is the link's
        pkg = os.path.join(self.d, "chain")
        write(os.path.join(pkg, "charmi.toml"), '[package]\nname = "chain"\n\n[build]\nstatic = true\n')
        n = 60
        for k in range(n):
            nxt = "import m" + str(k + 1) + "\n" if k + 1 < n else "import std.crypto.aead\n"
            write(os.path.join(pkg, "src", f"m{k}.charmi"), nxt + f"pub fn step{k}() u32 {{ {k} }}\n")
        write(os.path.join(pkg, "src", "main.charmi"), "import m0\npub fn main() i32 {\n    let _ = m0.step0()\n    0\n}\n")
        r = charmi(["check"], cwd=pkg)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("F0202", r.stderr)
        self.assertNotIn("Traceback", r.stderr)

    @gap("compiler/src/cli/TODO.md", "`--static`, `--no-static`: static linking flags")
    def test_manifest_values_are_checked(self):
        for text, expect in (('static = "yes"', "`build.static`"), ('static = 1', "`build.static`"),
                             ('llvm-libc = 3', "`build.llvm-libc`"), ('llvm-libc = ""', "`build.llvm-libc`")):
            pkg = os.path.join(self.d, "bad")
            shutil.rmtree(pkg, ignore_errors=True)
            write(os.path.join(pkg, "charmi.toml"), '[package]\nname = "bad"\n\n[build]\n' + text + "\n")
            write(os.path.join(pkg, "src", "main.charmi"), MINI)
            r = charmi(["check"], cwd=pkg)
            self.assertEqual(r.returncode, 1, r.stderr)
            self.assertIn("error[K0001]", r.stderr)
            self.assertIn(expect, r.stderr)
            self.assertNotIn("Traceback", r.stderr)


@unittest.skipIf(clang() is None, "no clang to make a fake libc")
class LinkTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="charmi-static-link-")
        self.addCleanup(self.tmp.cleanup)
        self.d = self.tmp.name
        self.cc = make_fake_cc(self.d)
        self.log = os.path.join(self.d, "cc.log")
        self.env = {"CC": self.cc, "FAKE_CC_LOG": self.log, "CHARMI_LINKER": "cc"}  # the `$CC` link's command (charmi links in process unless `CHARMI_LINKER=cc`)

    def build(self, arch: str, src: str, extra: list[str] | None = None, libc_extra: tuple[str, ...] = (),
              skip: tuple[str, ...] = (), env: dict[str, str] | None = None):
        libc = make_fake_libc(os.path.join(self.d, "libc-" + arch + str(len(libc_extra)) + str(len(skip))), arch,
                              libc_extra, skip)
        args = ["build", src, "--static", "--llvm-libc", libc, "-o", os.path.join(self.d, "out-" + arch)]
        if arch == "aarch64":
            args += ["--target", "aarch64-linux"]
        e = dict(self.env)
        if env is not None:
            e.update(env)
        return libc, charmi(args + (extra or []), env_extra=e)

    def command(self) -> list[str]:
        with open(self.log, encoding="utf-8") as f:
            return f.read().split("\n")[:-1]

    @gap("compiler/src/cli/TODO.md", "`--static`, `--no-static`: static linking flags")
    def test_command_list_x86_64(self):
        src = write(os.path.join(self.d, "p.charmi"), USES_STD)
        libc, r = self.build("x86_64", src)
        self.assertEqual(r.returncode, 0, r.stderr)
        args = self.command()
        lib = os.path.join(libc, "lib")
        out = os.path.join(self.d, "out-x86_64")
        self.assertEqual(args[0], "--target=x86_64-unknown-linux-llvm")
        # a static-PIE by default (test_static_pie.py has the `--no-pie` command)
        self.assertEqual(args[1:5], ["-static-pie", "-nostdlib", "-nostartfiles", "-Wl,-e,__charmi_rstart"])
        self.assertNotIn("-no-pie", args)  # `-static` alone gives ET_EXEC; clang warns about -no-pie
        self.assertEqual(args[args.index("-o") + 1], out)
        crt = [a for a in args if a.endswith(".o")]
        self.assertEqual([os.path.basename(a) for a in crt], ["rstart.o", "crt1.o", "crti.o", "main.o", "crtn.o"])
        self.assertEqual(args[-1], os.path.join(lib, "crtn.o"))
        self.assertEqual(args[-2], os.path.join(lib, "libclang_rt.builtins-x86_64.a"))
        # by path, not `-lc -lm`, which `zig cc` takes as its own libc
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

    @gap("compiler/src/cli/TODO.md", "`--static`, `--no-static`: static linking flags")
    @slow
    def test_command_list_aarch64(self):
        src = write(os.path.join(self.d, "p.charmi"), USES_STD)
        libc, r = self.build("aarch64", src)
        self.assertEqual(r.returncode, 0, r.stderr)
        args = self.command()
        self.assertEqual(args[0], "--target=aarch64-unknown-linux-llvm")
        self.assertEqual(args[-2], os.path.join(libc, "lib", "libclang_rt.builtins-aarch64.a"))

    @gap("compiler/src/cli/TODO.md", "`--static`, `--no-static`: static linking flags")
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

    @gap("compiler/src/cli/TODO.md", "`--static`, `--no-static`: static linking flags")
    @slow
    def test_dl_library_is_refused(self):
        for lib in ("dl",):
            src = write(os.path.join(self.d, lib + ".charmi"), f"""@link("{lib}")
extern "c" {{ fn puts(s: *u8) i32 }}
pub fn main() i32 {{
    // SAFETY: a NUL-terminated literal
    unsafe {{ puts("x\\x00".ptr) }}
}}
""")
            libc, r = self.build("x86_64", src, libc_extra=())
            self.assertEqual(r.returncode, 1, r.stderr)
            self.assertIn(f"error[F0202]: `@link(\"{lib}\")` is not available in static builds", r.stderr)

    @gap("compiler/src/cli/TODO.md", "`--static`, `--no-static`: static linking flags")
    @slow
    def test_cc_that_is_not_clang_is_f0202(self):
        src = write(os.path.join(self.d, "p.charmi"), USES_STD)
        gcc = make_fake_cc(self.d, "gcc-fake")
        libc, r = self.build("x86_64", src, env={"CC": gcc})
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn("error[F0202]: static builds need clang", r.stderr)


    @gap("compiler/src/cli/TODO.md", "`--static`, `--no-static`: static linking flags")
    @slow
    def test_linker_failure_is_f0201_with_the_command(self):
        src = write(os.path.join(self.d, "p.charmi"), USES_STD)
        libc, r = self.build("x86_64", src, env={"FAKE_CC_STATUS": "1"})
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn("error[F0201]: linking failed", r.stderr)
        self.assertIn("command: " + self.cc, r.stderr)

    @gap("compiler/src/cli/TODO.md", "`--static`, `--no-static`: static linking flags")
    @slow
    def test_same_inputs_same_bytes(self):
        src = write(os.path.join(self.d, "p.charmi"), USES_STD)
        outs = []
        for seed in ("1", "2"):
            ll = os.path.join(self.d, "s" + seed + ".ll")
            obj = os.path.join(self.d, "s" + seed + ".o")
            r = charmi(["build", src, "--static", "--emit-obj", obj, "--emit-llvm=" + ll, "--no-cache"],
                        env_extra={"PYTHONHASHSEED": seed})
            self.assertEqual(r.returncode, 0, r.stderr)
            with open(ll, encoding="utf-8") as f:
                a = f.read()
            with open(obj, "rb") as f:
                b = f.read()
            outs.append((a, b))
        self.assertEqual(outs[0], outs[1])

    @gap("compiler/src/cli/TODO.md", "`--static`, `--no-static`: static linking flags")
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
        self.env = {"CC": self.cc, "FAKE_CC_LOG": os.path.join(self.d, "cc.log"), "CHARMI_LINKER": "cc"}  # the `$CC` link's command (charmi links in process unless `CHARMI_LINKER=cc`)


    @gap("compiler/src/cli/TODO.md", "`--static`, `--no-static`: static linking flags")
    @slow
    def test_extern_the_libc_lacks_is_f0202_at_compile_time(self):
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
        r = charmi(["build", src, "--static", "--llvm-libc", libc, "-o", os.path.join(self.d, "p")],
                    env_extra=self.env)
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn("error[F0202]: `dlopen` is not available in static builds", r.stderr)
        self.assertIn("p.charmi:2:", r.stderr)  # the declaring line
        self.assertIn("static executables have no dynamic loader", r.stderr)
        self.assertEqual(r.stderr.count("error["), 1, r.stderr)  # puts is defined: no cascade
        self.assertNotIn("Traceback", r.stderr)
        self.assertFalse(os.path.exists(os.path.join(self.d, "p")))  # nothing was linked

    @gap("compiler/src/cli/TODO.md", "`--static`, `--no-static`: static linking flags")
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
        r = charmi(["build", src, "--static", "--llvm-libc", libc, "-o", os.path.join(self.d, "p")],
                    env_extra=self.env)
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn("error[F0202]: `gethostbyname` is not available in static builds", r.stderr)
        self.assertIn("getaddrinfo", r.stderr)

    @gap("compiler/src/cli/TODO.md", "`--static`, `--no-static`: static linking flags")
    @slow
    def test_a_program_that_uses_only_defined_functions_links(self):
        src = write(os.path.join(self.d, "p.charmi"), USES_STD)
        libc = make_fake_libc(os.path.join(self.d, "libc"))
        r = charmi(["build", src, "--static", "--llvm-libc", libc, "-o", os.path.join(self.d, "p")],
                    env_extra=self.env)
        self.assertEqual(r.returncode, 0, r.stderr)

    @gap("compiler/src/cli/TODO.md", "`--static`, `--no-static`: static linking flags")
    @slow
    def test_missing_startup_function_is_reported_once_each(self):
        src = write(os.path.join(self.d, "p.charmi"), MINI)
        libc = make_fake_libc(os.path.join(self.d, "libc"), skip=("pthread_attr_setstack", "mprotect"))
        r = charmi(["build", src, "--static", "--llvm-libc", libc, "-o", os.path.join(self.d, "p")],
                    env_extra=self.env)
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertEqual(r.stderr.count("error[F0202]"), 2, r.stderr)
        self.assertIn("`pthread_attr_setstack`", r.stderr)
        self.assertIn("`mprotect`", r.stderr)

    @gap("compiler/src/cli/TODO.md", "`--static`, `--no-static`: static linking flags")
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
        r = charmi(["build", src, "--static", "--llvm-libc", libc, "--link-arg", o, "-o", os.path.join(self.d, "p")],
                    env_extra=self.env)
        self.assertEqual(r.returncode, 0, r.stderr)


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
    third_party/patches/llvm-libc (the upstream list plus the `+` lines, minus the
    `-` lines, of the hunks that change that architecture's list)."""
    have = entrypoints_of(ENTRYPOINTS[arch])
    target = "libc/config/linux/" + arch + "/entrypoints.txt"
    added: set[str] = set()
    removed: set[str] = set()
    pdir = os.path.join(REPO, "third_party", "patches", "llvm-libc")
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
    # a name a patch moves (out of the experimental list) is both
    # removed and added: the removals go first
    return (have - removed) | added


def setUpModule() -> None:
    if not sys.platform.startswith("linux"):
        raise unittest.SkipTest("static executables are Linux-only")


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
        # std.sys.seccomp's raw `seccomp(2)` (no libc wrapper); the start-up still makes
        # none (test_startup_maps_its_stack: it maps the main stack itself)
        self.assertIn("syscall", libc)
        for n in ("statx", "pthread_getattr_np", "pthread_attr_getstack", "pthread_attr_setstacksize",
                  "posix_spawn_file_actions_addchdir_np", "posix_spawn_file_actions_addinherit_np"):
            self.assertNotIn(n, libc)  #
        self.assertNotIn("thread_main", libc)  # std's own `extern "c" fn` definition
        self.assertNotIn("EVP_CipherInit_ex", libc)
        self.assertIn("EVP_CipherInit_ex", self.lists["awslc"])
        self.assertIn("kqueue", self.lists["macos"])
        self.assertNotIn("kqueue", libc)
        self.assertNotIn("__errno_location", libc)  # errno comes from the headers
        # std.llvm's LLVM-C API is LLVM's, not the C library's: listed apart
        for n in ("LLVMContextCreate", "LLVMInitializeX86Target", "LLVMParseCommandLineOptions"):
            self.assertNotIn(n, libc)
            self.assertIn(n, self.lists["llvm"])
        self.assertFalse(any(n.startswith("LLVM") for n in libc))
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


    def test_entrypoints_file(self):
        text = "set(X\n    libc.src.stdio.puts\n    # libc.src.ctype.nope\n    libc.src.unistd.write # c\n)\n"
        self.assertEqual(self.probe.entrypoint_names(text), {"puts", "write"})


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
        r = charmi(["build", self.src, "--emit-obj", os.path.join(self.d, "p.o"), "--emit-llvm=" + ll] + list(flags))
        self.assertEqual(r.returncode, 0, r.stderr)
        with open(ll, encoding="utf-8") as f:
            return f.read()

    @gap("compiler/src/cli/TODO.md", "`--emit-llvm`: the IR printer")
    def test_startup_maps_its_stack(self):
        # The start-up maps the main thread's stack (a PROT_NONE
        # guard below it) and gives it to the thread; nothing asks the C
        # library for a thread's stack
        libc = make_fake_libc(os.path.join(self.d, "libc"))
        static = self.ir("--static", "--llvm-libc", libc)
        for text in (static,):
            main = text.split("define i32 @main(")[1].split("\n}\n")[0]
            self.assertIn("@mmap(ptr null, i64 %", main)
            self.assertRegex(main, r"@mmap\(ptr null, i64 %[\w.\"]+, i32 0, i32 34, i32 -1, i64 0\)")
            self.assertIn("@mprotect(", main)
            self.assertIn("@munmap(", main)
            self.assertIn("@pthread_attr_setstack(", main)
            self.assertNotIn("pthread_attr_setstacksize", main)
            for name in ("pthread_getattr_np", "pthread_attr_getstack", "charmi:syscall"):
                self.assertNotIn(name, text)
            # std.sys.macos's pthread stack calls are declared on every target, like its other externs,
            # but a Linux build never calls them
            for name in ("pthread_self", "pthread_get_stackaddr_np", "pthread_attr_setstacksize"):
                self.assertNotRegex(text, r"call [^\n]*@" + name + r"\(")
        # the static start-up first makes RELRO read-only: no loader does it
        calls = re.findall(r"call \S+ (@[\w\".:]+)\(", static.split("define i32 @main(")[1].split("\n}\n")[0])
        self.assertEqual(calls[0], '@"charmi:protect_relro"')
        self.assertEqual(calls.count('@"charmi:protect_relro"'), 1)


    @gap("compiler/src/cli/TODO.md", "`--emit-llvm`: the IR printer")
    def test_errno_is_what_the_headers_say(self):
        # The static build calls LLVM-libc's function, the glibc
        # build glibc's, and neither name is in std
        libc = make_fake_libc(os.path.join(self.d, "libc"))
        self.src = ENV_IO  # a program that reads errno
        static = self.ir("--static", "--llvm-libc", libc)
        self.assertIn("call ptr @__llvm_libc_errno()", static)
        self.assertNotIn("__errno_location", static)
        for d, _, files in os.walk(os.path.join(REPO, "std")):
            for f in files:
                if not f.endswith(".charmi"):  # std also holds binary data (tzdata.bin)
                    continue
                with open(os.path.join(d, f), encoding="utf-8") as fh:
                    text = "\n".join(ln.split("//")[0] for ln in fh)  # code, not comments
                for name in ("__errno_location", "__llvm_libc_errno", "fn __error"):
                    self.assertNotIn(name, text, os.path.join(d, f))

    @gap("compiler/src/cli/TODO.md", "`--static`, `--no-static`: static linking flags")
    def test_no_libc_for_errno_is_one_f0202(self):
        # --emit-obj of a static build needs the libc's headers (errno);
        # without a libc it is F0202 once, not a broken object
        r = charmi(["build", ENV_IO, "--static", "--no-cache", "--emit-obj", os.path.join(self.d, "p.o")],
                    env_extra={"CHARMI_LLVM_LIBC_CACHE": os.path.join(self.d, "none"), "CHARMI_LLVM_LIBC": ""})
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertEqual(r.stderr.count("error[F0202]"), 1, r.stderr)
        self.assertIn("no LLVM-libc", r.stderr)


@unittest.skipIf(clang() is None, "no clang to make a fake libc")
class ReviewFixTests(unittest.TestCase):
    """Regressions of the 7d review."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="charmi-static-fix-")
        self.addCleanup(self.tmp.cleanup)
        self.d = self.tmp.name


    @gap("compiler/src/cli/TODO.md", "`--target T`: cross builds")
    def test_llvm_environment_off_linux_is_f0202_not_an_abort(self):
        # #12: the `-llvm` environment on Windows, macOS or an unknown
        # architecture is F0202, never LLVM's assertion (exit 134).
        for t in ("x86_64-pc-windows-llvm", "aarch64-apple-darwin-llvm", "riscv64-unknown-linux-llvm"):
            with self.subTest(target=t):
                r = charmi(["build", HELLO, "--target", t, "--emit-obj", os.path.join(self.d, "w.o")])
                self.assertEqual(r.returncode, 1, r.stderr)
                self.assertIn("error[F0202]: static executables are not available for the target `" + t + "`",
                              r.stderr)
                self.assertNotIn("linux has no", r.stderr)

    @gap("compiler/src/cli/TODO.md", "`--target T`: cross builds")
    def test_musl_is_f0204_without_std_too(self):
        # #8: no musl target, whether or not std.sys is in the program.
        src = write(os.path.join(self.d, "p.charmi"), 'extern "c" {\n    fn puts(s: *u8) i32\n}\n'
                    'pub fn main() i32 {\n    // SAFETY: a NUL-terminated literal\n'
                    '    unsafe { puts("hi".ptr) }\n    0\n}\n')
        for cmd in ("build", "check"):
            with self.subTest(cmd=cmd):
                args = [cmd, src, "--target", "x86_64-unknown-linux-musl"]
                if cmd == "build":
                    args += ["--emit-obj", os.path.join(self.d, "m.o")]
                r = charmi(args)
                self.assertEqual(r.returncode, 1, r.stderr)
                self.assertIn("error[F0204]: there is no `-musl` Linux target", r.stderr)
                self.assertEqual(r.stderr.count("error[F0204]"), 1)

    @gap("compiler/src/cli/TODO.md", "`--static`, `--no-static`: static linking flags")
    def test_f0202_keeps_its_span_on_a_warm_cache(self):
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
            r = charmi(["build", src, "--static", "--llvm-libc", libc, "-o", os.path.join(self.d, "p")],
                        env_extra=env)
            self.assertEqual(r.returncode, 1, r.stderr)
            outs.append(r.stderr)
        for out in outs:
            self.assertIn("error[F0202]: `getgrnam` is not available in static builds", out)
            self.assertIn("p06.charmi:2:5", out)
            self.assertIn("not defined by LLVM-libc", out)
        self.assertEqual(outs[0], outs[1])

    @gap("compiler/src/cli/TODO.md", "`--static`, `--no-static`: static linking flags")
    def test_damaged_libc_archive_is_one_f0202(self):
        # #16: an unreadable libc.a is named, not reported as every function missing.
        libc = make_fake_libc(os.path.join(self.d, "libc"))
        cc = make_fake_cc(self.d)
        env = {"CC": cc, "FAKE_CC_LOG": os.path.join(self.d, "cc.log")}
        for damage in (b"", b"!<arch>\n", b"\x7fELF garbage" * 50):
            with self.subTest(damage=damage[:8]):
                with open(os.path.join(libc, "lib", "libc.a"), "wb") as f:
                    f.write(damage)
                r = charmi(["build", HELLO, "--static", "--llvm-libc", libc, "-o", os.path.join(self.d, "h")],
                            env_extra=env)
                self.assertEqual(r.returncode, 1, r.stderr)
                self.assertEqual(r.stderr.count("error[F0202]"), 1, r.stderr)
                self.assertIn("cannot be used", r.stderr)
                self.assertIn("libc.a` is not an archive with symbols", r.stderr)


def llvm_libc_build():
    sys.path.insert(0, os.path.join(REPO, "tools"))
    import llvm_libc_build as b
    return b


class ZigEnvTests(unittest.TestCase):
    """`zig env` printed JSON up to zig 0.14 and a ZON struct since (Homebrew's zig on macOS): the kernel
    headers' directory and the recipe hash read either."""

    def test_json_and_zon(self):
        b = llvm_libc_build()
        json_out = '{\n "zig_exe": "/z/zig",\n "lib_dir": "/z/lib",\n "version": "0.14.1"\n}\n'
        zon_out = '.{\n    .zig_exe = "/z/zig",\n    .lib_dir = "/z/a \\"b\\"/lib",\n    .version = "0.17.0",\n}\n'
        self.assertEqual(b.zig_env_field(json_out, "lib_dir"), "/z/lib")
        self.assertEqual(b.zig_env_field(json_out, "version"), "0.14.1")
        self.assertEqual(b.zig_env_field(zon_out, "lib_dir"), '/z/a "b"/lib')
        self.assertEqual(b.zig_env_field(zon_out, "version"), "0.17.0")


class PatchSeriesTests(unittest.TestCase):
    """third_party/patches/llvm-libc: the series of deps.toml [llvm-libc] is numbered, git-format
    and LLVM-libc only, and is in the recipe hash (the generic rules: tests/unit/test_dep_patches.py)."""

    def test_series_is_numbered_and_git_format(self):
        import dep_patches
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
            for path in dep_patches.changed_paths(p):
                self.assertTrue(path.startswith("libc/"), path)

    def test_both_architectures_list_what_libunwind_calls(self):
        # libunwind (tools/libcxx_build.py) calls dladdr on every Unix and libc++ with localization (the `llvm`
        # profile) the locale functions, <nl_types.h> and utimes; upstream lists them for x86_64 only (0009-0011).
        for arch in ENTRYPOINTS:
            for name in ("dladdr", "newlocale", "uselocale", "strtod_l", "mbrtowc", "wcscoll", "strftime_l",
                         "catopen", "catgets", "utimes"):
                self.assertIn(name, patched_entrypoints(arch), arch)

    def test_recipe_hash_covers_the_patches(self):
        if shutil.which("zig") is None:
            self.skipTest("no zig (the recipe hash names its version)")
        b = llvm_libc_build()
        before = b.recipe_hash("x86_64")
        old = b.patch_files
        try:
            b.patch_files = lambda: old()[:-1]
            self.assertNotEqual(b.recipe_hash("x86_64"), before)
        finally:
            b.patch_files = old
        self.assertEqual(b.recipe_hash("x86_64"), before)


def real_libc(arch: str) -> str | None:
    """The LLVM-libc entry charmi links for `arch` (tools/staticlink.py `find_libc`: `$CHARMI_LLVM_LIBC`, else the
    cache entry of the [llvm] pin and recipe), or None."""
    import staticlink
    libc, _ = staticlink.find_libc(arch, None)
    return libc or None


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


# The `--no-pie` subset: 7d's non-PIE static executable.
NO_PIE_PROGRAMS = ("examples/01_hello.charmi", "examples/44_fibers.charmi", "tests/run/deep_stack_pkg")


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


    @gap("compiler/src/cli/TODO.md", "`--static`, `--no-static`: static linking flags")
    def test_hello_size_bound(self):
        self.libc_or_skip("x86_64")
        with tempfile.TemporaryDirectory(prefix="charmi-static-size-") as tmp:
            exe = os.path.join(tmp, "hello")
            r = charmi(["build", HELLO, "--static", "-O2", "-o", exe])
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertLess(os.path.getsize(exe), 1024 * 1024)

    @gap("compiler/src/cli/TODO.md", "`--static`, `--no-static`: static linking flags")
    def test_two_builds_are_identical(self):
        self.libc_or_skip("x86_64")
        with tempfile.TemporaryDirectory(prefix="charmi-static-det-") as tmp:
            sums = []
            for k in range(2):
                exe = os.path.join(tmp, f"h{k}")
                r = charmi(["build", HELLO, "--static", "-o", exe, "--no-cache"],
                            env_extra={"PYTHONHASHSEED": str(k + 1)})
                self.assertEqual(r.returncode, 0, r.stderr)
                with open(exe, "rb") as f:
                    sums.append(f.read())
            self.assertEqual(sums[0], sums[1])


class FindLibcTests(unittest.TestCase):
    """Without the pinned recipe (no zig), `staticlink.find_libc` picks the cache entry charmi's `most_vendored`
    picks among the pinned LLVM's: the LLVM-libc the most vendored dependencies were built against, the newest on
    a tie."""

    OLD, NEW = "aaaaaaaaaaaa", "bbbbbbbbbbbb"

    def setUp(self):
        import staticlink
        from unittest import mock
        self.staticlink = staticlink
        self.tmp = tempfile.TemporaryDirectory(prefix="charmi-static-find-")
        self.addCleanup(self.tmp.cleanup)
        self.root = self.tmp.name
        env = mock.patch.dict(os.environ, {staticlink.CACHE_ENV: self.root})
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop(staticlink.LIBC_ENV, None)
        for name, value in (("pinned_libc_name", lambda arch: ""), ("pinned_llvm_label", lambda: "24.0.0")):
            patch = mock.patch.object(staticlink, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        self.mtime = 1_000_000

    def entry(self, name: str, files: tuple[str, ...], version: str) -> str:
        d = os.path.join(self.root, name)
        for rel in files:
            write(os.path.join(d, rel), "")
        os.makedirs(os.path.join(d, "include"), exist_ok=True)
        write(os.path.join(d, "VERSION"), version + "\n")
        marker = write(os.path.join(d, "COMPLETE"), "")
        self.mtime += 10
        os.utime(marker, (self.mtime, self.mtime))
        return d

    def libc(self, recipe: str) -> str:
        sl = self.staticlink
        return self.entry("24.0.0-x86_64-" + recipe, sl.REQUIRED_FILES + ("lib/" + sl.builtins_name("x86_64"),),
                          "recipe " + recipe)

    def vendored(self, prefix: str, files: tuple[str, ...], recipe: str) -> str:
        return self.entry(prefix + "1.0-x86_64-" + recipe[::-1], files, "built against LLVM-libc " + recipe)

    def sqlite_entry(self) -> str:
        """A sqlite entry built against OLD, of this tree's recipe (its `INPUTS`)."""
        sl = self.staticlink
        d = self.entry("sqlite-1.0-x86_64-cccccccccccc", ("lib/libsqlite3.a",),
                       f"sqlite 1.0 (x86_64, libc {self.OLD}, recipe cccccccccccc)")
        return write(os.path.join(d, "INPUTS"), sl.recipe_inputs(sl.VENDORED[1], "x86_64") + "\n")

    def test_newer_libc_built_alone_does_not_hide_the_vendored_one(self):
        old = self.libc(self.OLD)
        self.vendored("awslc-", self.staticlink.AWSLC_REQUIRED, self.OLD)
        self.sqlite_entry()
        self.libc(self.NEW)
        self.assertEqual(self.staticlink.find_libc("x86_64", None), (old, ""))

    def test_sqlite_names_its_libc_as_libc_hash(self):
        old = self.libc(self.OLD)
        self.sqlite_entry()
        self.libc(self.NEW)
        self.assertEqual(self.staticlink.find_libc("x86_64", None), (old, ""))

    def test_newest_on_a_tie(self):
        self.libc(self.OLD)
        new = self.libc(self.NEW)
        self.assertEqual(self.staticlink.find_libc("x86_64", None), (new, ""))

    def test_a_libc_naming_no_recipe_pairs_with_no_vendored_entry(self):
        old = self.libc(self.OLD)
        self.vendored("awslc-", self.staticlink.AWSLC_REQUIRED, self.OLD)
        sl = self.staticlink
        self.entry("24.0.0-x86_64-dev", sl.REQUIRED_FILES + ("lib/" + sl.builtins_name("x86_64"),), "hand-made")
        self.assertEqual(self.staticlink.find_libc("x86_64", None), (old, ""))

    def test_an_entry_without_its_archive_does_not_count(self):
        self.libc(self.OLD)
        self.entry("sqlite-1.0-x86_64-cccccccccccc", (), "built against LLVM-libc " + self.OLD)
        new = self.libc(self.NEW)
        self.assertEqual(self.staticlink.find_libc("x86_64", None), (new, ""))

    def test_another_llvm_commit_is_never_picked_however_new(self):
        sl = self.staticlink
        old = self.libc(self.OLD)
        self.entry("25.0.0-x86_64-" + self.NEW, sl.REQUIRED_FILES + ("lib/" + sl.builtins_name("x86_64"),),
                   "recipe " + self.NEW)
        self.vendored("awslc-", sl.AWSLC_REQUIRED, self.NEW)
        self.assertEqual(sl.find_libc("x86_64", None), (old, ""))

    def test_the_pinned_recipe_wins_over_the_most_vendored_entry(self):
        from unittest import mock
        pinned = self.libc(self.OLD)
        self.libc(self.NEW)
        self.vendored("awslc-", self.staticlink.AWSLC_REQUIRED, self.NEW)
        with mock.patch.object(self.staticlink, "pinned_libc_name", lambda arch: os.path.basename(pinned)):
            self.assertEqual(self.staticlink.find_libc("x86_64", None), (pinned, ""))

    def test_a_missing_pinned_entry_names_it_and_its_build_command(self):
        from unittest import mock
        self.libc(self.NEW)
        with mock.patch.object(self.staticlink, "pinned_libc_name", lambda arch: "24.0.0-x86_64-" + self.OLD):
            got, why = self.staticlink.find_libc("x86_64", None)
        self.assertEqual(got, "")
        self.assertIn("`24.0.0-x86_64-" + self.OLD + "`", why)
        self.assertIn("tools/deps.py build llvm-libc --arch x86_64", why)


class PinnedLlvmTests(unittest.TestCase):
    """The pinned LLVM as the tools and charmi see it."""

    def test_the_label_is_the_libc_builders(self):
        import staticlink
        import llvm_libc_build
        self.assertEqual(staticlink.pinned_llvm_label(), llvm_libc_build.LLVM_LABEL)


if __name__ == "__main__":
    unittest.main()
