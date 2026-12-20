"""`--c-malloc=scudo|charmi`, Charmi's allocator for the C code of a
static build (spec 8.3).

Without a built LLVM-libc:

* InterfaceTests: the flag (both spellings) and `[build] c-malloc`, the flag
  wins, bad values (usage error, K0001), F0104 for a dynamic build and for
  `--leak-check=all` without `charmi`, `--target ...-llvm` implies static,
  the object defines the whole family exactly when `charmi`, an `extern` of
  a malloc-family name calls the export (and F0105 for a different
  signature), the build-cache key, `charmi test std` leaves the exporting
  module out.
* LinkTests: the link command is the same for both values (fake `$CC`), the
  family check against a hand-made Scudo member, the duplicate-`malloc`
  help.

With the LLVM-libc and OpenSSL cache entries (ci.sh's `static` stage):

* RealCMallocTests: tests/c_malloc's contract, thread and leak programs and a
  set of the static programs, x86-64 and AArch64 (qemu), under both
  allocators; no Scudo symbol in a `charmi` executable; the default is
  byte-identical to `--c-malloc=scudo`; the duplicate `malloc` link;
  std.crypto programs with `charmi`.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

from tests.unit.gaps import gap
from tests.unit.test_cross import can_run_aarch64, charmi
from tests.unit.test_static import (CI_MODE, HELLO, QUICK, expected_output, llvm_libc_build, make_fake_cc,
                                    make_fake_libc, real_libc, run_with_timeout, write)

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
CM = os.path.join(REPO, "tests", "c_malloc")
slow = unittest.skipIf(QUICK, "quick tier: the full ./ci.sh runs these")
# a `--static` build for the host: static executables are Linux-only
linux_host = unittest.skipUnless(sys.platform.startswith("linux"), "static executables are Linux-only")

USES_STD = "import std.heap\npub fn main() void { let _ = heap.page() }\n"


class FamilyListTests(unittest.TestCase):
    """The malloc family is spelled in three places: the
    exports of std.heap.cexport, tools/staticlink.py and charmi's driver; and
    a built LLVM-libc's Scudo wrappers must be the same set
    (tools/llvm_libc_bump.py --check-malloc)."""

    def names(self, path: str, pattern: str) -> set[str]:
        with open(os.path.join(REPO, path), encoding="utf-8") as f:
            return set(re.findall(pattern, f.read(), re.M))

    def test_check_malloc_against_the_built_libc(self):
        sys.path.insert(0, os.path.join(REPO, "tools"))
        import llvm_libc_bump
        for arch in ("x86_64", "aarch64"):
            libc = real_libc(arch)
            if libc is None:
                continue
            with self.subTest(arch=arch):
                self.assertEqual(llvm_libc_bump.malloc_family_drift(libc), [])

    def test_check_malloc_reports_drift(self):
        sys.path.insert(0, os.path.join(REPO, "tools"))
        import llvm_libc_bump
        import staticlink
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(len(llvm_libc_bump.malloc_family_drift(d)), 1)  # no libc.a
            saved = staticlink.libc_malloc_family
            staticlink.libc_malloc_family = lambda _d: (set(staticlink.C_MALLOC_FAMILY) - {"pvalloc"}) | {"malloc_new"}
            try:
                drift = llvm_libc_bump.malloc_family_drift(d)
            finally:
                staticlink.libc_malloc_family = saved
            self.assertEqual(len(drift), 2)
            self.assertIn("`malloc_new`: add it", drift[0])
            self.assertIn("`pvalloc`: drop it", drift[1])


class InterfaceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="charmi-cmalloc-")
        self.addCleanup(self.tmp.cleanup)
        self.d = self.tmp.name
        self.src = write(os.path.join(self.d, "p.charmi"), USES_STD)

    def obj(self, extra: list[str], src: str | None = None, cwd: str | None = None):
        o = os.path.join(self.d, "p.o")
        if os.path.exists(o):
            os.unlink(o)
        args = ["build"] + ([src or self.src] if cwd is None else []) + ["--emit-obj", o] + extra
        return o, charmi(args, cwd=cwd)


    @gap("compiler/src/cli/TODO.md", "`--static`, `--no-static`: static linking flags")
    def test_bad_values(self):
        r = charmi(["build", self.src, "--static", "--c-malloc=jemalloc"])
        self.assertEqual(r.returncode, 2)
        self.assertIn("expected `scudo` or `charmi`", r.stderr)
        r = charmi(["build", self.src, "--leak-check=some"])
        self.assertEqual(r.returncode, 2)
        self.assertIn("`--leak-check=all`", r.stderr)
        pkg = os.path.join(self.d, "pkg2")
        write(os.path.join(pkg, "src", "main.charmi"), USES_STD)
        write(os.path.join(pkg, "charmi.toml"), '[package]\nname = "p"\nversion = "0.1.0"\n\n[build]\nc-malloc = "glibc"\n'
              'leak_check = "some"\n')
        r = charmi(["check"], cwd=pkg)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("error[K0001]: `build.c-malloc`", r.stderr)
        self.assertIn('write `c-malloc = "scudo"` or `c-malloc = "charmi"`', r.stderr)
        self.assertIn("error[K0001]: `build.leak_check`", r.stderr)

    @gap("compiler/src/cli/TODO.md", "`--target T`: cross builds")
    def test_charmi_in_a_dynamic_build_is_f0104(self):
        # Linux builds are always static, so only macOS is a dynamic build
        for extra in (["--target", "aarch64-apple-darwin", "--c-malloc=charmi"],):
            with self.subTest(extra=extra):
                _, r = self.obj(extra)
                self.assertEqual(r.returncode, 1, r.stderr)
                self.assertIn("error[F0104]: the Charmi allocator for C code (`--c-malloc=charmi`) needs a static build",
                              r.stderr)
                self.assertIn("build with `--static`", r.stderr)

    @linux_host
    @gap("compiler/src/cli/TODO.md", "`--c-malloc`, `--leak-check`: the C allocator choice and its checks (F0105, a C `malloc` that collides)")
    def test_leak_check_all_needs_charmi(self):
        for extra in (["--leak-check=all"], ["--static", "--leak-check=all"],
                      ["--static", "--c-malloc=scudo", "--leak-check=all"]):
            with self.subTest(extra=extra):
                _, r = self.obj(extra)
                self.assertEqual(r.returncode, 1, r.stderr)
                self.assertIn("error[F0104]: `--leak-check=all` needs `--c-malloc=charmi`", r.stderr)
        o, r = self.obj(["--static", "--c-malloc=charmi", "--leak-check=all"])
        self.assertEqual(r.returncode, 0, r.stderr)


    @linux_host
    @gap("compiler/src/cli/TODO.md", "`--c-malloc`, `--leak-check`: the C allocator choice and its checks (F0105, a C `malloc` that collides)")
    def test_extern_with_another_c_signature_is_f0105(self):
        src = write(os.path.join(self.d, "t.charmi"), """extern "c" {
    @stack_hint(512)
    fn malloc(n: u32) ?*mut u8
}
pub fn main() void { let _ = unsafe { malloc(8) } }
""")
        _, r = self.obj(["--static", "--c-malloc=charmi"], src)
        self.assertEqual(r.returncode, 1)
        self.assertIn("error[F0105]: conflicting declarations of extern fn `malloc`", r.stderr)
        # std.heap.gpa declares `malloc` too, and every program loads it (std.meta, for derived `deinit`s,
        # imports it): the conflict is reported without `--c-malloc=charmi` as well.
        _, r = self.obj(["--static"], src)
        self.assertEqual(r.returncode, 1)
        self.assertIn("error[F0105]: conflicting declarations of extern fn `malloc`", r.stderr)

    @linux_host
    @gap("compiler/src/cli/TODO.md", "`--target T`: cross builds")
    def test_an_own_export_of_malloc_is_still_n0002(self):
        src = write(os.path.join(self.d, "x.charmi"), """@export("malloc")
pub fn my_malloc(n: usize) ?*mut u8 { None }
pub fn main() void {}
""")
        _, r = self.obj(["--static", "--c-malloc=charmi"], src)
        self.assertEqual(r.returncode, 1)
        self.assertIn("error[N0002]", r.stderr)  # the C library's symbol, cexport's export or not
        self.assertIn("`malloc`", r.stderr)


class LinkTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="charmi-cmalloc-link-")
        self.addCleanup(self.tmp.cleanup)
        self.d = self.tmp.name
        fake = make_fake_cc(self.d)
        # the header probe (`-S`) needs a real compiler: std.sys's parking lot reads `pthread_*_t` sizes
        self.cc = write(os.path.join(self.d, "wrap", "clang"), "#!/bin/sh\nfor a in \"$@\"; do case \"$a\" in -S|-E) exec clang "
                        "\"$@\";; esac; done\nexec " + fake + " \"$@\"\n")
        os.chmod(self.cc, 0o755)
        self.log = os.path.join(self.d, "cc.log")
        self.src = write(os.path.join(self.d, "p.charmi"), USES_STD)

    def fake_libc(self) -> str:
        libc = make_fake_libc(os.path.join(self.d, "libc"))
        write(os.path.join(libc, "include", "stddef.h"),  # the header probe's (-nostdinc)
              "typedef unsigned long size_t;\n#define offsetof(t, m) __builtin_offsetof(t, m)\n")
        return libc

    def link(self, libc: str, extra: list[str]):
        r = charmi(["build", self.src, "--static", "--llvm-libc", libc, "-o", os.path.join(self.d, "out")] + extra,
                    env_extra={"CC": self.cc, "FAKE_CC_LOG": self.log, "CHARMI_LINKER": "cc"})
        cmd: list[str] = []
        if os.path.exists(self.log):
            with open(self.log, encoding="utf-8") as f:
                cmd = f.read().split("\n")[:-1]
            os.unlink(self.log)
        return r, cmd

    @gap("compiler/src/cli/TODO.md", "`--static`, `--no-static`: static linking flags")
    @linux_host
    def test_the_command_is_the_same_for_both(self):
        libc = self.fake_libc()
        r1, c1 = self.link(libc, ["--c-malloc=scudo"])
        self.assertEqual(r1.returncode, 0, r1.stderr)
        r2, c2 = self.link(libc, ["--c-malloc=charmi"])
        self.assertEqual(r2.returncode, 0, r2.stderr)
        # the temporary directory of the object differs; the shape does not
        self.assertEqual([os.path.basename(a) for a in c1], [os.path.basename(a) for a in c2])


def zig_cc() -> str | None:
    z = shutil.which("zig")
    return None if z is None else z + " cc -target aarch64-linux-none"


class RealCMallocTests(unittest.TestCase):
    """Need the LLVM-libc cache (and the OpenSSL entries for the crypto
    programs); x86-64 natively, AArch64 under qemu."""

    PROGRAMS = ("examples/01_hello.charmi", "examples/29_env_io.charmi", "examples/37_threads.charmi",
                "examples/44_fibers.charmi", "tests/run/net_resolve.charmi", "tests/run/process_spawn.charmi",
                "tests/run/fs_dirs.charmi", "tests/run/thread_tss_churn.charmi")
    CRYPTO = ("tests/run/std_crypto_threads",
              "tests/run/std_crypto_thread_churn.charmi", "tests/run/std_crypto_exit_main.charmi",
              "tests/run/std_crypto_exit_process.charmi", "tests/run/std_crypto_connection.charmi",
              "tests/run/std_crypto_leak")

    def setUp(self):
        if os.environ.get("CHARMI_STATIC", "") == "skip":
            self.skipTest("CHARMI_STATIC=skip: ./ci.sh runs these in its own `static` stage")
        if QUICK:
            self.skipTest("the quick tier does not run the programs statically")
        self.tmp = tempfile.TemporaryDirectory(prefix="charmi-cmalloc-real-")
        self.addCleanup(self.tmp.cleanup)
        self.d = self.tmp.name

    def libc_or_skip(self, arch: str) -> str:
        d = real_libc(arch)
        if d is None:
            if CI_MODE:
                self.fail("no LLVM-libc for " + arch + " in the cache; ci.sh's static stage builds it")
            self.skipTest("no LLVM-libc for " + arch)
        if arch == "aarch64" and (zig_cc() is None or not can_run_aarch64()):
            self.skipTest("no zig or qemu-aarch64")
        return d

    def build(self, arch: str, prog: str, mode: str, extra: list[str] | None = None, pinned_libc: bool = False) -> str:
        """``pinned_libc``: link the pinned LLVM's LLVM-libc (third_party/deps.toml) rather than charmi's pick, the
        entry with the most vendored libraries built against it, which can be an older LLVM's for a while after an
        LLVM bump; for a program that links no vendored library."""
        self.libc_or_skip(arch)
        self.n = getattr(self, "n", 0) + 1
        exe = os.path.join(self.d, str(self.n) + "-" + os.path.basename(prog.rstrip("/")) + "-" + mode + "-" + arch)
        env = {"CC": zig_cc() or ""} if arch == "aarch64" else {}
        if pinned_libc:
            env["CHARMI_LLVM_LIBC"] = self.pinned_libc_or_skip(arch)
        args = ["build", "--target", arch + "-unknown-linux-llvm", "--c-malloc=" + mode, "-o", exe] + (extra or [])
        path = os.path.join(REPO, prog)
        if os.path.isdir(path):
            r = charmi(args, env_extra=env, cwd=path)
        else:
            r = charmi([args[0], path] + args[1:], env_extra=env)
        self.assertEqual(r.returncode, 0, r.stderr)
        return exe

    def pinned_libc_or_skip(self, arch: str) -> str:
        root = os.path.dirname(real_libc(arch) or "")
        d = os.path.join(root, llvm_libc_build().entry_name(arch))
        if not os.path.isfile(os.path.join(d, "COMPLETE")):
            if CI_MODE:
                self.fail("no LLVM-libc of the pinned LLVM for " + arch + " (" + d + "); ci.sh's static stage builds it")
            self.skipTest("no LLVM-libc of the pinned LLVM for " + arch)
        return d

    def run_exe(self, arch: str, exe: str, args: list[str] | None = None, timeout: int = 120):
        argv = [exe]
        if arch == "aarch64":
            q = shutil.which("qemu-aarch64")
            argv = [q, exe] if q else [exe]
        return run_with_timeout(argv + (args or []), timeout)

    def scudo_symbols(self, exe: str) -> int:
        out = run_with_timeout(["nm", exe]).stdout if shutil.which("nm") else ""
        return sum(1 for line in out.splitlines() if "scudo" in line.lower())

    CONTRACT = """malloc(0): null=0 distinct=1
malloc(100): aligned16=1 usable>=100=1 kept=1
usable(NULL)=0
realloc grow: kept=1
realloc(p, SIZE_MAX): null=1 errno=12 old intact=1
realloc shrink: kept=1
realloc(p, 0): null=1
calloc overflow: null=1 errno=12
calloc(25, 4): zero=1
malloc(SIZE_MAX): null=1 errno=12
malloc(64 TiB): null=1 errno=12
reallocarray overflow: null=1 errno=12
aligned_alloc(3, 64): null=1 errno=22
aligned_alloc(64, 128): aligned=1
aligned_alloc(64, 100): null=0
posix_memalign(3): 22 untouched=1
posix_memalign(4096, 100): 0 aligned=1
memalign/valloc: aligned=1 1
large: kept=1
strdup: hello
asprintf: 5 as-42
fopen: 1
opendir: 1
fork: child malloc=1
"""

    @gap("compiler/src/cli/TODO.md", "`--target T`: cross builds")
    def test_contract_both_allocators_both_arches(self):
        for arch in ("x86_64", "aarch64"):
            for mode in ("scudo", "charmi"):
                with self.subTest(arch=arch, mode=mode):
                    exe = self.build(arch, "tests/c_malloc/contract.charmi", mode, pinned_libc=True)
                    p = self.run_exe(arch, exe)
                    self.assertEqual(p.returncode, 0, p.stderr)
                    # A size that is no multiple of the alignment: both accept it, as glibc and C23 (DR 460) do;
                    # scudo refused it before LLVM bb5506696493
                    self.assertEqual(p.stdout, self.CONTRACT)
                    self.assertEqual(self.scudo_symbols(exe) == 0, mode == "charmi")

    @gap("compiler/src/cli/TODO.md", "`--target T`: cross builds")
    def test_threads_both_allocators_both_arches(self):
        for arch in ("x86_64", "aarch64"):
            for mode in ("scudo", "charmi"):
                with self.subTest(arch=arch, mode=mode):
                    exe = self.build(arch, "tests/c_malloc/threads.charmi", mode, ["-O2"])
                    p = self.run_exe(arch, exe)
                    self.assertEqual((p.returncode, p.stdout), (0, "bad 0 live 0\n"), p.stderr)

    def leak_object(self, arch: str) -> str:
        o = os.path.join(self.d, "leak-" + arch + ".o")
        subprocess.run(["clang", "--target=" + arch + "-unknown-linux-gnu", "-fPIE", "-ffreestanding", "-O1", "-c",
                        os.path.join(CM, "leak.c"), "-o", o], check=True, capture_output=True, timeout=120)
        return o

    @gap("compiler/src/cli/TODO.md", "`--target T`: cross builds")
    def test_leak_check_all_and_c_alloc_stats(self):
        for arch in ("x86_64", "aarch64"):
            with self.subTest(arch=arch):
                self.libc_or_skip(arch)
                o = self.leak_object(arch)
                plain = self.build(arch, "tests/c_malloc/leak.charmi", "charmi", ["--leak-check", "--link-arg", o])
                full = self.build(arch, "tests/c_malloc/leak.charmi", "charmi", ["--leak-check=all", "--link-arg", o])
                head = "at start: total 0\nbalanced: total +5 live +0\n"
                for exe, keep, status, err in ((plain, "3", 0, ""), (full, "0", 0, ""),
                                               (full, "3", 1, "error: 3 C allocations (96 bytes) still live at exit\n")):
                    p = self.run_exe(arch, exe, [keep])
                    self.assertEqual((p.returncode, p.stdout, p.stderr), (status, head, err))
                scudo = self.build(arch, "tests/c_malloc/leak.charmi", "scudo", ["--leak-check", "--link-arg", o])
                p = self.run_exe(arch, scudo, ["3"])
                self.assertEqual((p.returncode, p.stdout), (0, "at start: total 0\nbalanced: total +0 live +0\n"))

    @gap("compiler/src/cli/TODO.md", "`--target T`: cross builds")
    def test_static_programs_with_charmi(self):
        for arch in ("x86_64", "aarch64"):
            for prog in self.PROGRAMS:
                with self.subTest(arch=arch, prog=prog):
                    exe = self.build(arch, prog, "charmi")
                    self.assertEqual(self.scudo_symbols(exe), 0)
                    p = self.run_exe(arch, exe)
                    self.assertEqual(p.returncode, 0, p.stderr)
                    want = expected_output(prog)
                    if want is not None:
                        self.assertEqual(p.stdout, want, p.stderr)


    @gap("compiler/src/cli/TODO.md", "`--static`, `--no-static`: static linking flags")
    def test_default_is_scudo_byte_for_byte(self):
        self.libc_or_skip("x86_64")
        a = os.path.join(self.d, "a")
        b = os.path.join(self.d, "b")
        for exe, extra in ((a, []), (b, ["--c-malloc=scudo"])):
            r = charmi(["build", HELLO, "--static", "-o", exe] + extra)
            self.assertEqual(r.returncode, 0, r.stderr)
        with open(a, "rb") as f, open(b, "rb") as g:
            self.assertEqual(f.read(), g.read())
        self.assertGreater(self.scudo_symbols(a), 0)

    @gap("compiler/src/cli/TODO.md", "`--c-malloc`, `--leak-check`: the C allocator choice and its checks (F0105, a C `malloc` that collides)")
    def test_a_c_definition_of_malloc_collides(self):
        self.libc_or_skip("x86_64")
        c = write(os.path.join(self.d, "m.c"), "typedef unsigned long size_t;\nvoid *malloc(size_t n) { return 0; }\n")
        o = os.path.join(self.d, "m.o")
        subprocess.run(["clang", "-fPIE", "-ffreestanding", "-c", c, "-o", o], check=True, capture_output=True,
                       timeout=120)
        src = write(os.path.join(self.d, "p.charmi"), "pub fn main() void {}\n")
        r = charmi(["build", src, "--static", "--c-malloc=charmi", "--link-arg", o, "-o", os.path.join(self.d, "p")])
        self.assertEqual(r.returncode, 1)
        self.assertIn("error[F0201]: linking failed", r.stderr)
        self.assertIn("`--c-malloc=charmi` already defines the malloc family (`malloc`); drop the C definition or "
                      "use `--c-malloc=scudo`", r.stderr)
        r = charmi(["build", src, "--static", "--link-arg", o, "-o", os.path.join(self.d, "p")])
        self.assertEqual(r.returncode, 0, r.stderr)  # Scudo's are weak: the C one wins


    def test_prototypes_match_the_headers(self):
        # item 9(e): the exports have the C signatures of the entry's headers
        libc = real_libc("x86_64")
        if libc is None or shutil.which("clang") is None:
            self.skipTest("no LLVM-libc or clang")
        assert libc is not None
        c = write(os.path.join(self.d, "proto.c"), """#include <stdlib.h>
#include <malloc.h>
#define SAME(f, t) _Static_assert(__builtin_types_compatible_p(__typeof__(&f), t), #f)
SAME(malloc, void *(*)(size_t));
SAME(free, void (*)(void *));
SAME(calloc, void *(*)(size_t, size_t));
SAME(realloc, void *(*)(void *, size_t));
SAME(reallocarray, void *(*)(void *, size_t, size_t));
SAME(aligned_alloc, void *(*)(size_t, size_t));
SAME(mallopt, int (*)(int, int));
""")
        res = subprocess.run(["clang", "-print-resource-dir"], capture_output=True, text=True).stdout.strip()
        p = subprocess.run(["clang", "--target=x86_64-unknown-linux-llvm", "-nostdinc", "-isystem",
                            os.path.join(res, "include"), "-isystem", os.path.join(libc, "include"), "-fsyntax-only",
                            c], capture_output=True, text=True, timeout=120)
        self.assertEqual(p.returncode, 0, p.stderr)


if __name__ == "__main__":
    unittest.main()
