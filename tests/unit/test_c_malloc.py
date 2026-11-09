"""Phase 7g: `--c-malloc=scudo|charmi`, Charmi's allocator for the C code of a
static build (decisions D-507..D-513; spec 8.3; docs/checklists/phase7g-c-allocator.md).

Without a built LLVM-libc:

* InterfaceTests: the flag (both spellings) and `[build] c-malloc`, the flag
  wins, bad values (usage error, D004), D014 for a dynamic build and for
  `--leak-check=all` without `charmi`, `--target ...-llvm` implies static,
  the object defines the whole family exactly when `charmi`, an `extern` of
  a malloc-family name calls the export (and T026 for a different
  signature), the build-cache key, `charmi0 test std` leaves the exporting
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
import shutil
import subprocess
import tempfile
import unittest

from charmi0 import driver
from charmi0 import staticlink
from charmi0 import testrun
from tests.unit.test_cross import can_run_aarch64, charmi0
from tests.unit.test_static import (CI_MODE, HELLO, QUICK, expected_output, make_fake_cc,
                                    make_fake_libc, real_libc, run_with_timeout, write)

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
CM = os.path.join(REPO, "tests", "c_malloc")
slow = unittest.skipIf(QUICK, "quick tier: the full ./ci.sh runs these")

USES_STD = "import std.heap\npub fn main() void { let _ = heap.page() }\n"
FAMILY = set(staticlink.C_MALLOC_FAMILY)


def object_defines(path: str) -> set[str]:
    with open(path, "rb") as f:
        return staticlink.elf_symbols(f.read())[0]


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
        return o, charmi0(args, cwd=cwd)

    def test_flag_spellings_define_the_family(self):
        for extra in (["--static", "--c-malloc=charmi"], ["--static", "--c-malloc", "charmi"],
                      ["--target", "x86_64-unknown-linux-llvm", "--c-malloc=charmi"],
                      ["--target", "aarch64-unknown-linux-llvm", "--c-malloc=charmi"]):
            with self.subTest(extra=extra):
                o, r = self.obj(extra)
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertLessEqual(FAMILY, object_defines(o))

    def test_scudo_and_the_default_define_nothing(self):
        for extra in (["--static"], ["--static", "--c-malloc=scudo"], ["--c-malloc=scudo"], []):
            with self.subTest(extra=extra):
                o, r = self.obj(extra)
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertEqual(FAMILY & object_defines(o), set())

    @slow
    def test_manifest_key_and_the_flag_wins(self):
        pkg = os.path.join(self.d, "pkg")
        write(os.path.join(pkg, "src", "main.charmi"), USES_STD)
        for key, flag, want in (('"charmi"', [], True), ('"scudo"', [], False), ('"charmi"', ["--c-malloc=scudo"], False),
                                ('"scudo"', ["--c-malloc=charmi"], True)):
            with self.subTest(key=key, flag=flag):
                write(os.path.join(pkg, "charmi.toml"),
                      '[package]\nname = "p"\nversion = "0.1.0"\n\n[build]\nstatic = true\nc-malloc = ' + key + "\n")
                o, r = self.obj(flag, cwd=pkg)
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertEqual(FAMILY <= object_defines(o), want)

    def test_bad_values(self):
        r = charmi0(["build", self.src, "--static", "--c-malloc=jemalloc"])
        self.assertEqual(r.returncode, 2)
        self.assertIn("expected `scudo` or `charmi`", r.stderr)
        r = charmi0(["build", self.src, "--leak-check=some"])
        self.assertEqual(r.returncode, 2)
        self.assertIn("`--leak-check=all`", r.stderr)
        pkg = os.path.join(self.d, "pkg2")
        write(os.path.join(pkg, "src", "main.charmi"), USES_STD)
        write(os.path.join(pkg, "charmi.toml"), '[package]\nname = "p"\nversion = "0.1.0"\n\n[build]\nc-malloc = "glibc"\n'
              'leak_check = "some"\n')
        r = charmi0(["check"], cwd=pkg)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("error[D004]: `build.c-malloc`", r.stderr)
        self.assertIn('write `c-malloc = "scudo"` or `c-malloc = "charmi"`', r.stderr)
        self.assertIn("error[D004]: `build.leak_check`", r.stderr)

    def test_charmi_in_a_dynamic_build_is_d014(self):
        for extra in (["--c-malloc=charmi"], ["--no-static", "--c-malloc=charmi"],
                      ["--target", "aarch64-apple-darwin", "--c-malloc=charmi"]):
            with self.subTest(extra=extra):
                _, r = self.obj(extra)
                self.assertEqual(r.returncode, 1, r.stderr)
                self.assertIn("error[D014]: the Charmi allocator for C code (`--c-malloc=charmi`) needs a static build",
                              r.stderr)
                self.assertIn("build with `--static`", r.stderr)

    def test_leak_check_all_needs_charmi(self):
        for extra in (["--leak-check=all"], ["--static", "--leak-check=all"],
                      ["--static", "--c-malloc=scudo", "--leak-check=all"]):
            with self.subTest(extra=extra):
                _, r = self.obj(extra)
                self.assertEqual(r.returncode, 1, r.stderr)
                self.assertIn("error[D014]: `--leak-check=all` needs `--c-malloc=charmi`", r.stderr)
        o, r = self.obj(["--static", "--c-malloc=charmi", "--leak-check=all"])
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_extern_of_a_family_name_calls_the_export(self):
        # item 6(g): a program (or std) declaring `malloc` for its own use
        src = write(os.path.join(self.d, "e.charmi"), """extern "c" {
    @stack_hint(512)
    fn malloc(n: usize) ?*mut u8
    @stack_hint(512)
    fn free(p: *mut u8) void
}
pub fn main() void {
    match unsafe { malloc(8) } { Some(p) => unsafe { free(p) }, None => {} }
}
""")
        ll = os.path.join(self.d, "e.ll")
        o, r = self.obj(["--static", "--c-malloc=charmi", "--emit-llvm=" + ll], src)
        self.assertEqual(r.returncode, 0, r.stderr)
        with open(ll, encoding="utf-8") as f:
            text = f.read()
        self.assertIn("define ptr @malloc(", text.replace("dso_local ", ""))
        self.assertNotIn("declare ptr @malloc(", text)
        o, r = self.obj(["--static"], src)  # and Scudo's otherwise
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("malloc", object_defines(o))

    def test_extern_with_another_c_signature_is_t026(self):
        src = write(os.path.join(self.d, "t.charmi"), """extern "c" {
    @stack_hint(512)
    fn malloc(n: u32) ?*mut u8
}
pub fn main() void { let _ = unsafe { malloc(8) } }
""")
        _, r = self.obj(["--static", "--c-malloc=charmi"], src)
        self.assertEqual(r.returncode, 1)
        self.assertIn("error[T026]: conflicting declarations of extern fn `malloc`", r.stderr)
        _, r = self.obj(["--static"], src)
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_an_own_export_of_malloc_is_still_n002(self):
        src = write(os.path.join(self.d, "x.charmi"), """@export("malloc")
pub fn my_malloc(n: usize) ?*mut u8 { None }
pub fn main() void {}
""")
        _, r = self.obj(["--static", "--c-malloc=charmi"], src)
        self.assertEqual(r.returncode, 1)
        self.assertIn("error[N002]", r.stderr)  # the C library's symbol, cexport's export or not
        self.assertIn("`malloc`", r.stderr)

    def test_cache_key_holds_the_option(self):
        from charmi0 import buildcache
        keys = []
        for v in (None, "scudo", "charmi"):
            o = driver.Options(target_triple="x86_64-unknown-linux-llvm")
            o.static = True
            o.c_malloc = v
            keys.append(buildcache.build_key(HELLO, o))
        self.assertEqual(len(set(keys)), 3)
        self.assertIn("c_malloc", buildcache.OPTION_KEYED)

    def test_test_std_leaves_cexport_out(self):
        std = os.path.join(REPO, "std")
        cexport = os.path.join(std, "heap", "cexport.charmi")
        self.assertNotIn(cexport, testrun.std_target(std, tests_only=True).files)
        self.assertIn(cexport, testrun.std_target(std).files)  # `audit std` audits it
        self.assertIn(os.path.join(std, "heap", "cmalloc.charmi"), testrun.std_target(std, tests_only=True).files)

    @slow
    def test_audit_lists_the_exports_with_cexport_only(self):
        # item 9(g): `audit std` has std.heap.cexport, a program's audit does not
        import json
        r = charmi0(["audit", "std", "--format=json"])
        self.assertEqual(r.returncode, 0, r.stderr)
        doc = json.loads(r.stdout)
        exports = sorted(x["name"] for x in doc["ffi"] if x["kind"] == "export")
        self.assertEqual(exports, sorted(FAMILY))
        self.assertTrue(all(x["module"] == "std.heap.cexport" for x in doc["ffi"] if x["kind"] == "export"))
        self.assertEqual(doc["violations"], [])
        r = charmi0(["audit", self.src, "--include-std", "--format=json"])
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual([x for x in json.loads(r.stdout)["ffi"] if x["kind"] == "export"], [])

    def test_duplicate_malloc_reading(self):
        self.assertEqual(driver.duplicate_malloc("x.c:(.text+0x0): multiple definition of `malloc'; y.o: first"),
                         "malloc")
        self.assertEqual(driver.duplicate_malloc("ld.lld: error: duplicate symbol: calloc\n"), "calloc")
        self.assertEqual(driver.duplicate_malloc("multiple definition of `mymalloc'"), "")


class LinkTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="charmi-cmalloc-link-")
        self.addCleanup(self.tmp.cleanup)
        self.d = self.tmp.name
        fake = make_fake_cc(self.d)
        # the header probe (`-S`, D-457) needs a real compiler: std.sys's parking lot reads `pthread_*_t` sizes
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
        r = charmi0(["build", self.src, "--static", "--llvm-libc", libc, "-o", os.path.join(self.d, "out")] + extra,
                    env_extra={"CC": self.cc, "FAKE_CC_LOG": self.log})
        cmd: list[str] = []
        if os.path.exists(self.log):
            with open(self.log, encoding="utf-8") as f:
                cmd = f.read().split("\n")[:-1]
            os.unlink(self.log)
        return r, cmd

    def test_the_command_is_the_same_for_both(self):
        libc = self.fake_libc()
        r1, c1 = self.link(libc, ["--c-malloc=scudo"])
        self.assertEqual(r1.returncode, 0, r1.stderr)
        r2, c2 = self.link(libc, ["--c-malloc=charmi"])
        self.assertEqual(r2.returncode, 0, r2.stderr)
        # the temporary directory of the object differs; the shape does not
        self.assertEqual([os.path.basename(a) for a in c1], [os.path.basename(a) for a in c2])

    @slow
    def test_family_check_against_a_hand_made_scudo_member(self):
        libc = self.fake_libc()
        from tests.unit.test_static import compile_c
        names = list(staticlink.C_MALLOC_FAMILY) + ["malloc_trim_extra"]
        body = "".join(f"__attribute__((weak)) void {n}(void) {{}}\n" for n in names)
        body += "__attribute__((weak)) void _ZN5scudo4initEv(void) {}\nvoid __scudo_print_stats(void) {}\n"
        member = compile_c(self.d, "wrappers_c", body)
        mdir = os.path.join(self.d, "members")
        os.makedirs(mdir)
        with open(os.path.join(mdir, staticlink.MALLOC_MEMBER), "wb") as f:
            f.write(member)  # a long member name: `ar` writes the GNU name table
        ar = shutil.which("llvm-ar") or shutil.which("ar")
        if ar is None:
            self.skipTest("no ar")
        subprocess.run([ar, "rcs", os.path.join(libc, "lib", "libc.a"), staticlink.MALLOC_MEMBER], cwd=mdir,
                       check=True, capture_output=True, timeout=60)
        self.assertEqual(staticlink.libc_malloc_family(libc), FAMILY | {"malloc_trim_extra"})
        r, cmd = self.link(libc, ["--c-malloc=charmi"])
        self.assertEqual(r.returncode, 1)
        self.assertIn("error[D002]: `--c-malloc=charmi` does not define `malloc_trim_extra` of LLVM-libc's malloc "
                      "family", r.stderr)
        self.assertNotIn("-static-pie", cmd)  # no link was tried
        r, cmd = self.link(libc, ["--c-malloc=scudo"])
        self.assertEqual(r.returncode, 0, r.stderr)


def zig_cc() -> str | None:
    z = shutil.which("zig")
    return None if z is None else z + " cc -target aarch64-linux-none"


class RealCMallocTests(unittest.TestCase):
    """Need the LLVM-libc cache (and the OpenSSL entries for the crypto
    programs); x86-64 natively, AArch64 under qemu."""

    PROGRAMS = ("examples/01_hello.charmi", "examples/29_env_io.charmi", "examples/37_threads.charmi",
                "examples/44_fibers.charmi", "tests/run/net_resolve.charmi", "tests/run/process_spawn.charmi",
                "tests/run/fs_dirs.charmi", "tests/run/thread_tss_churn.charmi")
    CRYPTO = ("examples/40_crypto.charmi", "tests/run/std_crypto_threads.charmi",
              "tests/run/std_crypto_thread_churn.charmi", "tests/run/std_crypto_exit_main.charmi",
              "tests/run/std_crypto_exit_process.charmi", "tests/run/std_crypto_connection.charmi",
              "tests/run/std_crypto_leak.charmi")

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

    def build(self, arch: str, prog: str, mode: str, extra: list[str] | None = None) -> str:
        self.libc_or_skip(arch)
        self.n = getattr(self, "n", 0) + 1
        exe = os.path.join(self.d, str(self.n) + "-" + os.path.basename(prog.rstrip("/")) + "-" + mode + "-" + arch)
        env = {"CC": zig_cc() or ""} if arch == "aarch64" else {}
        args = ["build", "--target", arch + "-unknown-linux-llvm", "--c-malloc=" + mode, "-o", exe] + (extra or [])
        path = os.path.join(REPO, prog)
        if os.path.isdir(path):
            r = charmi0(args, env_extra=env, cwd=path)
        else:
            r = charmi0([args[0], path] + args[1:], env_extra=env)
        self.assertEqual(r.returncode, 0, r.stderr)
        return exe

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
aligned_alloc(64, 100): null=%d
posix_memalign(3): 22 untouched=1
posix_memalign(4096, 100): 0 aligned=1
memalign/valloc: aligned=1 1
large: kept=1
strdup: hello
asprintf: 5 as-42
fopen: 1
opendir: 1
"""

    def test_contract_both_allocators_both_arches(self):
        for arch in ("x86_64", "aarch64"):
            for mode in ("scudo", "charmi"):
                with self.subTest(arch=arch, mode=mode):
                    exe = self.build(arch, "tests/c_malloc/contract.charmi", mode)
                    p = self.run_exe(arch, exe)
                    self.assertEqual(p.returncode, 0, p.stderr)
                    # Scudo refuses a size that is no multiple of the alignment; Charmi's accepts it, as glibc
                    self.assertEqual(p.stdout, self.CONTRACT % (1 if mode == "scudo" else 0))
                    self.assertEqual(self.scudo_symbols(exe) == 0, mode == "charmi")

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

    def test_crypto_programs_with_charmi(self):
        from tests.run_tests import parse_expectations
        for arch in ("x86_64", "aarch64"):
            libc = self.libc_or_skip(arch)
            if staticlink.find_openssl(arch, libc, None)[0] == "":
                if CI_MODE:
                    self.fail("no OpenSSL entry for " + arch)
                self.skipTest("no OpenSSL entry for " + arch)
            for prog in self.CRYPTO:
                with self.subTest(arch=arch, prog=prog):
                    with open(os.path.join(REPO, prog), encoding="utf-8") as f:
                        exp = parse_expectations(f.read())
                    exe = self.build(arch, prog, "charmi")
                    self.assertEqual(self.scudo_symbols(exe), 0)
                    p = self.run_exe(arch, exe, exp.run_args, 180)
                    self.assertEqual(p.returncode, exp.exit_code, p.stdout + p.stderr)
                    if exp.output is not None:
                        self.assertEqual(p.stdout, exp.output, p.stderr)

    def test_default_is_scudo_byte_for_byte(self):
        self.libc_or_skip("x86_64")
        a = os.path.join(self.d, "a")
        b = os.path.join(self.d, "b")
        for exe, extra in ((a, []), (b, ["--c-malloc=scudo"])):
            r = charmi0(["build", HELLO, "--static", "-o", exe] + extra)
            self.assertEqual(r.returncode, 0, r.stderr)
        with open(a, "rb") as f, open(b, "rb") as g:
            self.assertEqual(f.read(), g.read())
        self.assertGreater(self.scudo_symbols(a), 0)

    @unittest.expectedFailure  # charmc gap (docs/backlog.md, M4 port): a C definition of malloc under --c-malloc=charmi gives D002 `linking failed`, not the friendly help
    def test_a_c_definition_of_malloc_collides(self):
        self.libc_or_skip("x86_64")
        c = write(os.path.join(self.d, "m.c"), "typedef unsigned long size_t;\nvoid *malloc(size_t n) { return 0; }\n")
        o = os.path.join(self.d, "m.o")
        subprocess.run(["clang", "-fPIE", "-ffreestanding", "-c", c, "-o", o], check=True, capture_output=True,
                       timeout=120)
        src = write(os.path.join(self.d, "p.charmi"), "pub fn main() void {}\n")
        r = charmi0(["build", src, "--static", "--c-malloc=charmi", "--link-arg", o, "-o", os.path.join(self.d, "p")])
        self.assertEqual(r.returncode, 1)
        self.assertIn("error[D002]: linking failed", r.stderr)
        self.assertIn("`--c-malloc=charmi` already defines the malloc family (`malloc`); drop the C definition or "
                      "use `--c-malloc=scudo`", r.stderr)
        r = charmi0(["build", src, "--static", "--link-arg", o, "-o", os.path.join(self.d, "p")])
        self.assertEqual(r.returncode, 0, r.stderr)  # Scudo's are weak: the C one wins

    def test_the_real_family_is_what_cexport_defines(self):
        for arch in ("x86_64", "aarch64"):
            with self.subTest(arch=arch):
                libc = real_libc(arch)
                if libc is None:
                    if CI_MODE:
                        self.fail("no LLVM-libc for " + arch)
                    self.skipTest("no LLVM-libc for " + arch)
                assert libc is not None
                self.assertEqual(staticlink.libc_malloc_family(libc), FAMILY)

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
