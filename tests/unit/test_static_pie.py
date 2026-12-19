"""Static-PIE executables
.

The tests without a libc (the readers, the post-link check on hand-made ELF
files, the self-relocation entry's object, the command lines with a fake
`$CC`, the interface) run in every tier; `RealPieTests` needs the LLVM-libc
cache and runs in ci.sh's `static` stage (the programs of
tests/unit/test_static.py's `RealLibcTests` run static-PIE there too).
"""

from __future__ import annotations

import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest


from tests.unit.gaps import gap
from tests.unit.test_static import (CI_MODE, HELLO, QUICK, USES_STD, ar_archive, can_run_aarch64, charmi, clang,
                                    fake_elf, make_fake_cc, make_fake_libc, real_libc, run_with_timeout, slow,
                                    write)

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
TRIPLES = {"x86_64": "x86_64-unknown-linux-llvm", "aarch64": "aarch64-unknown-linux-llvm"}


@unittest.skipIf(clang() is None, "no clang to compile the test objects")
class RelocationReaderTests(unittest.TestCase):
    """``elf_relocations`` / ``position_dependent_relocations``."""

    SRC = "extern int g; int *p = &g; int get(void) { return g; }\nstatic const char *s = \"x\"; const char *t(void) { return s; }\n"

    def compile(self, tmp: str, arch: str, flags: list[str]) -> str:
        c = write(os.path.join(tmp, "a.c"), self.SRC)
        o = os.path.join(tmp, arch + "-" + "".join(flags).replace("-", "") + ".o")
        subprocess.run([str(clang()), "--target=" + arch + "-linux-gnu", "-O1", "-c", "-mcmodel=small", "-o", o, c]
                       + flags, check=True, timeout=120)
        return o


def setUpModule() -> None:
    if not sys.platform.startswith("linux"):
        raise unittest.SkipTest("static executables are Linux-only")


class StubTests(unittest.TestCase):
    """The self-relocation entry's object."""

    ALLOWED = {"x86_64": {2, 4}, "aarch64": {275, 277, 283, 282}}  # PC32 PLT32 / ADR_PREL_PG_HI21 ADD_ABS_LO12_NC CALL26 JUMP26


class PieLinkTests(unittest.TestCase):
    """The link command with a fake `$CC` and the interface."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="charmi-pie-link-")
        self.addCleanup(self.tmp.cleanup)
        self.d = self.tmp.name
        self.cc = make_fake_cc(self.d)
        self.log = os.path.join(self.d, "cc.log")
        self.image = os.path.join(self.d, "image")
        with open(self.image, "wb") as f:
            f.write(fake_elf())
        # the `$CC` link's command (charmi links in process unless `CHARMI_LINKER=cc`)
        self.env = {"CC": self.cc, "FAKE_CC_LOG": self.log, "FAKE_CC_COPY": self.image, "CHARMI_LINKER": "cc"}
        self.libc = make_fake_libc(os.path.join(self.d, "libc"), "x86_64")
        self.src = write(os.path.join(self.d, "p.charmi"), USES_STD)

    def build(self, extra: list[str], env: dict[str, str] | None = None, src: str | None = None,
              cwd: str | None = None) -> subprocess.CompletedProcess:
        e = dict(self.env)
        e.update(env or {})
        args = ["build"] + ([src or self.src] if cwd is None else []) + ["--static", "--llvm-libc", self.libc,
                                                                         "-o", os.path.join(self.d, "out")]
        return charmi(args + extra, env_extra=e, cwd=cwd)

    def command(self) -> list[str]:
        with open(self.log, encoding="utf-8") as f:
            return f.read().split("\n")[:-1]

    @gap("compiler/src/cli/TODO.md", "`--static`, `--no-static`: static linking flags")
    def test_static_pie_is_the_default(self):
        r = self.build([])
        self.assertEqual(r.returncode, 0, r.stderr)
        args = self.command()
        lib = os.path.join(self.libc, "lib")
        self.assertEqual(args[0], "--target=x86_64-unknown-linux-llvm")
        self.assertEqual(args[1:5], ["-static-pie", "-nostdlib", "-nostartfiles", "-Wl,-e,__charmi_rstart"])
        self.assertNotIn("-static", args)
        self.assertNotIn("-no-pie", args)
        objs = [os.path.basename(a) for a in args if a.endswith(".o")]
        self.assertEqual(objs, ["rstart.o", "crt1.o", "crti.o", "main.o", "crtn.o"])  # the entry first
        self.assertEqual(args[-4:-2], [os.path.join(lib, "libc.a"), os.path.join(lib, "libm.a")])
        self.assertNotIn("-pthread", args)
        self.assertNotIn("-Wl,-z,now", args)
        self.assertIn("-Wl,-z,pack-relative-relocs", args)  # RELR
        self.assertIn("-Wl,--gc-sections", args)  # output size
        self.assertIn("-Wl,--strip-debug", args)  # no `-g`: the vendored archives' debug information goes

    @gap("compiler/src/cli/TODO.md", "`--static`, `--no-static`: static linking flags")
    def test_debug_build_keeps_debug_information(self):
        r = self.build(["-g"])
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("-Wl,--strip-debug", self.command())

    @gap("compiler/src/cli/TODO.md", "`--static`, `--no-static`: static linking flags")
    def test_no_pie_is_7d_command(self):
        for how in (["--no-pie"], ["--pie", "--no-pie"]):
            r = self.build(how)
            self.assertEqual(r.returncode, 0, r.stderr)
            args = self.command()
            self.assertEqual(args[1:4], ["-static", "-nostdlib", "-nostartfiles"])
            self.assertIn("-Wl,--gc-sections", args)
            self.assertNotIn("-static-pie", args)
            self.assertFalse([a for a in args if a.startswith("-Wl,-e,")])
            self.assertEqual([os.path.basename(a) for a in args if a.endswith(".o")],
                             ["crt1.o", "crti.o", "main.o", "crtn.o"])

    @gap("compiler/src/cli/TODO.md", "`--target T`: cross builds")
    @slow
    def test_zig_cc_is_replaced_by_zig_ld_lld_for_relr(self):
        zdir = os.path.join(self.d, "zigbin")
        os.makedirs(zdir)
        zig = make_fake_cc(zdir, "zig")
        with open(self.image, "wb") as f:
            f.write(fake_elf("aarch64", rela_types=(1027,)))
        libc = make_fake_libc(os.path.join(self.d, "libc-a64"), "aarch64")
        r = charmi(["build", self.src, "--target", "aarch64-unknown-linux-llvm", "--llvm-libc", libc,
                     "-o", os.path.join(self.d, "out")],
                    env_extra={"CC": zig + " cc -target aarch64-linux-none", "FAKE_CC_LOG": self.log,
                               "FAKE_CC_COPY": self.image, "CHARMI_LINKER": "cc"})
        self.assertEqual(r.returncode, 0, r.stderr)
        # `zig cc` refuses `-z pack-relative-relocs`, so the link is `zig ld.lld`
        args = self.command()
        self.assertEqual(args[:11], ["ld.lld", "-static", "-pie", "--no-dynamic-linker", "-z", "text", "-z",
                                     "pack-relative-relocs", "-e", "__charmi_rstart", "--gc-sections"])
        self.assertNotIn("cc", args)
        self.assertEqual([a for a in args if a.startswith("-") and (a.startswith("-Wl,") or a.startswith("--target")
                                                                    or a in ("-nostdlib", "-static-pie"))], [])
        self.assertNotIn("-lc", args)

    def zig_link(self, wrapper: str | None, sub: str, link_args: list[str]) -> list[str]:
        """The argv the fake program gets for a static-PIE link whose `$CC` is `[WRAPPER [FOO=1]] zig SUB`: the
        fake is `zig` itself, or the wrapper (then `zig` need not exist)."""
        zdir = os.path.join(self.d, "zigbin-" + str(wrapper) + sub.replace("+", "p"))
        os.makedirs(zdir)
        zig = os.path.join(zdir, "zig")
        if wrapper is None:
            make_fake_cc(zdir, "zig")
            cc = zig
        else:
            cc = make_fake_cc(zdir, wrapper) + (" FOO=1" if wrapper == "env" else "") + " " + zig
        r = self.build([a for w in link_args for a in ("--link-arg", w)],
                       env={"CC": cc + " " + sub + " -target x86_64-linux-none"})
        self.assertEqual(r.returncode, 0, r.stderr)
        return self.command()

    @gap("compiler/src/cli/TODO.md", "`--static`, `--no-static`: static linking flags")
    def test_wrapped_zig_cc_and_zig_cxx_take_the_lld_path(self):
        for wrapper in (None, "ccache", "env"):
            for sub in ("cc", "c++"):
                with self.subTest(wrapper=wrapper, sub=sub):
                    args = self.zig_link(wrapper, sub, [])
                    k = args.index("ld.lld")  # after the wrapper's own words: `[FOO=1] zig`
                    self.assertEqual(args[:k], ([] if wrapper is None else ["FOO=1"] if wrapper == "env" else [])
                                     + ([] if wrapper is None else [args[k - 1]]))
                    self.assertEqual(os.path.basename(args[k - 1]) if wrapper else "zig", "zig")
                    self.assertEqual(args[k + 1:k + 4], ["-static", "-pie", "--no-dynamic-linker"])
                    self.assertNotIn(sub, args)
                    self.assertNotIn("-target", args)
                    self.assertNotIn("-Wl,-z,pack-relative-relocs", args)
                    self.assertIn("--gc-sections", args)
                    self.assertIn("--strip-debug", args)

    @gap("compiler/src/cli/TODO.md", "`--static`, `--no-static`: static linking flags")
    def test_zig_link_args_are_split_like_clang_does(self):
        args = self.zig_link(None, "cc", ["-Wl,-z,relro", "-Wl,--opt=a,b", "-Xlinker", "-static", "-Xlinker",
                                          "--gc-sections", "-pthread", "-Wl,,x,"])
        # clang splits `-Wl,` on every comma (also inside `--opt=a,b`); `-Xlinker W` is `W` (even `-static`,
        # which the driver-only list drops); empty pieces are dropped
        main = [i for i, a in enumerate(args) if a.endswith("main.o")][0]
        # (then the driver's own `--strip-debug`: no `-g`)
        self.assertEqual(args[main + 1:main + 10],
                         ["-z", "relro", "--opt=a", "b", "-static", "--gc-sections", "x", "--strip-debug",
                          "-L" + os.path.join(self.libc, "lib")])
        self.assertNotIn("-pthread", args)

    @gap("compiler/src/cli/TODO.md", "`--static`, `--no-static`: static linking flags")
    @slow
    def test_a_link_that_is_not_a_static_pie_is_f0202(self):
        with open(self.image, "wb") as f:
            f.write(fake_elf(rela_types=(8, 37)))
        r = self.build([])
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn("error[F0202]: the static-pie executable needs the relocation `R_X86_64_IRELATIVE`", r.stderr)
        self.assertIn("build with `--no-pie`", r.stderr)
        self.assertFalse(os.path.exists(os.path.join(self.d, "out")))
        # `--no-pie` does not check it
        r = self.build(["--no-pie"])
        self.assertEqual(r.returncode, 0, r.stderr)

    @gap("compiler/src/cli/TODO.md", "`--static`, `--no-static`: static linking flags")
    @slow
    def test_manifest_pie_and_the_flag_wins(self):
        pkg = os.path.join(self.d, "pkg")
        write(os.path.join(pkg, "charmi.toml"), '[package]\nname = "p"\n\n[build]\npie = false\n')
        write(os.path.join(pkg, "src", "main.charmi"), USES_STD)
        r = self.build([], cwd=pkg)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("-static-pie", self.command())
        r = self.build(["--pie"], cwd=pkg)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("-static-pie", self.command())
        write(os.path.join(pkg, "charmi.toml"), '[package]\nname = "p"\n\n[build]\npie = "no"\n')
        r = self.build([], cwd=pkg)
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn("error[K0001]: `build.pie`", r.stderr)
        self.assertIn("must be `true` or `false`", r.stderr)

    @gap("compiler/src/cli/TODO.md", "`--target T`: cross builds")
    def test_no_pie_with_macos_is_a_usage_error(self):
        r = charmi(["build", self.src, "--target", "aarch64-apple-macos", "--no-pie"])
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertIn("macOS executables are always position-independent", r.stderr)

    @gap("compiler/src/cli/TODO.md", "`--static`, `--no-static`: static linking flags")
    @slow
    def test_a_cache_hit_relinks_the_other_kind(self):
        env = {"XDG_CACHE_HOME": os.path.join(self.d, "cache")}
        for flags, pie in (([], True), (["--no-pie"], False), ([], True)):
            r = self.build(flags, env=env)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual("-static-pie" in self.command(), pie, flags)


class RealPieTests(unittest.TestCase):
    """Needs the LLVM-libc cache (ci.sh's `static` stage)."""

    def libc_or_skip(self, arch: str) -> str:
        if os.environ.get("CHARMI_STATIC", "") == "skip":
            self.skipTest("CHARMI_STATIC=skip: ./ci.sh runs these in its own `static` stage")
        if QUICK:
            self.skipTest("the quick tier does not link with the real libc")
        d = real_libc(arch)
        if d is None:
            if CI_MODE:
                self.fail("no LLVM-libc for " + arch + " in the cache; ci.sh's static stage builds it")
            self.skipTest("no LLVM-libc for " + arch)
        assert d is not None
        return d

    def runner(self, arch: str) -> tuple[list[str], dict[str, str]]:
        if arch == "x86_64":
            return [], {}
        z = shutil.which("zig")
        if z is None:
            self.skipTest("no zig to link AArch64")
        if not can_run_aarch64():
            self.skipTest("no qemu-aarch64")
        q = shutil.which("qemu-aarch64")
        return ([q] if q else []), {"CC": z + " cc -target aarch64-linux-none"}

    def aslr_line(self, exe: str, pre: list[str]) -> str:
        p = run_with_timeout(pre + [exe, "addr"], 60)
        self.assertEqual(p.returncode, 0, p.stderr)
        return p.stdout.strip()

    @gap("compiler/src/cli/TODO.md", "`--target T`: cross builds")
    def test_aslr(self):
        prog = os.path.join(REPO, "tests", "run", "static_pie_aslr.charmi")
        for arch in ("x86_64", "aarch64"):
            with self.subTest(arch=arch), tempfile.TemporaryDirectory(prefix="charmi-pie-aslr-") as tmp:
                self.libc_or_skip(arch)
                pre, env = self.runner(arch)
                pie = os.path.join(tmp, "pie")
                fixed = os.path.join(tmp, "fixed")
                for out, flags in ((pie, []), (fixed, ["--no-pie"])):
                    r = charmi(["build", prog, "--target", TRIPLES[arch], "-o", out] + flags, env_extra=env)
                    self.assertEqual(r.returncode, 0, r.stderr)
                a, b = self.aslr_line(pie, pre), self.aslr_line(pie, pre)
                c, d = self.aslr_line(fixed, pre), self.aslr_line(fixed, pre)
                self.assertRegex(a, r"^[0-9a-f]+$")
                self.assertEqual(c, d)
                # the non-PIE build is where its first PT_LOAD says
                ph = run_with_timeout(["readelf", "-lW", fixed]).stdout
                first = re.search(r"LOAD\s+0x0+ 0x([0-9a-f]+)", ph)
                assert first is not None
                self.assertEqual(int(c, 16), int(first.group(1), 16))
                if arch == "aarch64":
                    # qemu-user chooses the guest's load address itself: informative only
                    print(f"[aarch64 under qemu: static-pie at {a}, {b}; the kernel's ASLR is checked on x86-64]")
                    continue
                try:
                    with open("/proc/sys/kernel/randomize_va_space", encoding="ascii") as f:
                        aslr = f.read().strip()
                except OSError:
                    aslr = ""
                if aslr == "0":
                    self.skipTest("randomize_va_space is 0: no ASLR on this host")
                self.assertNotEqual(a, b)
                self.assertNotEqual(int(a, 16), 0x400000)

    CTOR = r'''
    /* A constructor probing whether RELRO is read-only: the kernel's read(2) into a read-only page is EFAULT. */
    static void *const table[1] = {(void *)&table};
    static long sys3(long n, long a, long b, long c) {
        long r;
        __asm__ volatile("syscall" : "=a"(r) : "0"(n), "D"(a), "S"(b), "d"(c) : "rcx", "r11", "memory");
        return r;
    }
    __attribute__((constructor)) static void probe(void) {
        long fd = sys3(2, (long)"/dev/zero", 0, 0);   /* open */
        long r = sys3(0, fd, (long)&table[0], 8);     /* read into the RELRO word */
        if (r == -14) sys3(1, 2, (long)"relro-ro\n", 9); else sys3(1, 2, (long)"relro-rw\n", 9);
    }
    '''

    @gap("compiler/src/cli/TODO.md", "`--static`, `--no-static`: static linking flags")
    def test_relro_is_read_only_before_init_array(self):
        """The static-PIE entry protects RELRO before `_start` runs the constructors (T21)."""
        prog = os.path.join(REPO, "tests", "run", "static_pie_aslr.charmi")
        self.libc_or_skip("x86_64")
        cc = clang()
        if cc is None:
            self.skipTest("no clang to compile the constructor")
        with tempfile.TemporaryDirectory(prefix="charmi-pie-ctor-") as tmp:
            src = write(os.path.join(tmp, "ctor.c"), self.CTOR)
            obj = os.path.join(tmp, "ctor.o")
            subprocess.run([str(cc), "--target=x86_64-linux-gnu", "-O1", "-fPIC", "-ffreestanding", "-c", src, "-o", obj],
                           check=True, timeout=120)
            exe = os.path.join(tmp, "p")
            r = charmi(["build", prog, "--static", "--link-arg", obj, "-o", exe])
            self.assertEqual(r.returncode, 0, r.stderr)
            p = run_with_timeout([exe, "addr"], 60)
            self.assertEqual(p.returncode, 0, p.stderr)
            self.assertEqual(p.stderr.strip(), "relro-ro")

    @gap("compiler/src/cli/TODO.md", "`--static`, `--no-static`: static linking flags")
    def test_relro_is_read_only(self):
        prog = os.path.join(REPO, "tests", "run", "static_pie_aslr.charmi")
        libc = self.libc_or_skip("x86_64")
        del libc
        with tempfile.TemporaryDirectory(prefix="charmi-pie-relro-") as tmp:
            for flags in ([], ["--no-pie"]):
                exe = os.path.join(tmp, "p" + "".join(flags))
                r = charmi(["build", prog, "--static", "-o", exe] + flags)
                self.assertEqual(r.returncode, 0, r.stderr)
                hdr = run_with_timeout(["readelf", "-lW", exe]).stdout
                m = re.search(r"GNU_RELRO\s+0x[0-9a-f]+ 0x([0-9a-f]+) 0x[0-9a-f]+ 0x[0-9a-f]+ 0x([0-9a-f]+)", hdr)
                self.assertIsNotNone(m, hdr)
                assert m is not None
                start, size = int(m.group(1), 16), int(m.group(2), 16)
                p = run_with_timeout([exe, "relro"], 60)
                self.assertEqual(p.returncode, 0, p.stderr)
                lines = p.stdout.split("\n")
                bias = 0 if flags else int(lines[0], 16)  # a PIE's first PT_LOAD is at 0
                addr = bias + start + size - 1  # the segment's last byte: GNU ld pads it to a whole page
                perms = ""
                for line in lines[1:]:
                    f = line.split()
                    if len(f) < 2:
                        continue
                    lo, hi = (int(x, 16) for x in f[0].split("-"))
                    if lo <= addr < hi:
                        perms = f[1]
                self.assertEqual(perms, "r--p", p.stdout)


    @gap("compiler/src/cli/TODO.md", "`--target T`: cross builds")
    def test_static_pie_packs_relative_relocations_as_relr(self):
        """Both architectures link with DT_RELR and the entry applies it (T31)."""
        prog = os.path.join(REPO, "tests", "run", "static_pie_aslr.charmi")
        for arch in ("x86_64", "aarch64"):
            with self.subTest(arch=arch), tempfile.TemporaryDirectory(prefix="charmi-pie-relr-") as tmp:
                self.libc_or_skip(arch)
                pre, env = self.runner(arch)
                exe = os.path.join(tmp, "p")
                r = charmi(["build", prog, "--target", TRIPLES[arch], "-o", exe], env_extra=env)
                self.assertEqual(r.returncode, 0, r.stderr)
                dyn = run_with_timeout(["readelf", "-dW", exe]).stdout
                self.assertRegex(dyn, r"\(RELR\)")
                self.assertRegex(dyn, r"\(RELRSZ\)")
                self.assertRegex(self.aslr_line(exe, pre), r"^[0-9a-f]+$")  # it runs: its pointers were relocated

    @gap("compiler/src/cli/TODO.md", "`--static`, `--no-static`: static linking flags")
    def test_ifunc_and_non_pic_inputs_are_refused(self):
        self.libc_or_skip("x86_64")
        cc = clang()
        if cc is None:
            self.skipTest("no clang")
        with tempfile.TemporaryDirectory(prefix="charmi-pie-refuse-") as tmp:
            src = write(os.path.join(tmp, "p.charmi"), 'extern "c" { fn twice(x: i32) i32 }\n'
                        "pub fn main() i32 {\n    // SAFETY: a plain C function\n    unsafe { twice(0) }\n}\n")
            c = write(os.path.join(tmp, "i.c"), "static int impl(int x) { return 2 * x; }\n"
                      "static void *resolve(void) { return (void *)impl; }\n"
                      "int twice(int x) __attribute__((ifunc(\"resolve\")));\n")
            ifunc = os.path.join(tmp, "ifunc.o")
            subprocess.run([cc, "--target=x86_64-unknown-linux-llvm", "-O1", "-fPIE", "-c", c, "-o", ifunc],
                           check=True, timeout=120)
            r = charmi(["build", src, "--static", "--link-arg", ifunc, "-o", os.path.join(tmp, "x")])
            self.assertEqual(r.returncode, 1, r.stderr)
            self.assertIn("error[F0202]: the static-pie executable needs the relocation `R_X86_64_IRELATIVE`",
                          r.stderr)
            self.assertIn(ifunc, r.stderr)
            self.assertIn("build with `--no-pie`", r.stderr)
            c2 = write(os.path.join(tmp, "n.c"), "int arr[4] = {1, 2, 3, 4};\nint twice(int x) { return arr[x & 3]; }\n")
            nopic = os.path.join(tmp, "nopic.o")
            subprocess.run([cc, "--target=x86_64-unknown-linux-llvm", "-O1", "-fno-pic", "-c", c2, "-o", nopic],
                           check=True, timeout=120)
            r = charmi(["build", src, "--static", "--link-arg", nopic, "-o", os.path.join(tmp, "y")])
            self.assertEqual(r.returncode, 1, r.stderr)
            self.assertIn("error[F0201]: linking failed", r.stderr)
            self.assertIn("recompile with -fPI", r.stderr)  # lld 24 (in process) says -fPIC, the host lld -fPIE
            self.assertIn("this input is not position-independent", r.stderr)
            r = charmi(["build", src, "--static", "--no-pie", "--link-arg", nopic, "-o", os.path.join(tmp, "z")])
            self.assertEqual(r.returncode, 0, r.stderr)
            p = run_with_timeout([os.path.join(tmp, "z")], 60)
            self.assertEqual(p.returncode, 1)


class ZigDetectionMirrorTests(unittest.TestCase):
    """tools/staticlink.py's `is_zig_cc` / `linker_args` (the mirror of charmi's, which
    `PieLinkTests` drives through a fake `$CC`)."""

    def test_is_zig_cc(self):
        sys.path.insert(0, os.path.join(REPO, "tools"))
        import staticlink
        for cc, want in ((["zig", "cc"], True), (["zig", "c++", "-target", "x"], True), (["/u/zig", "cc"], True),
                         (["ccache", "zig", "cc"], True), (["env", "A=1", "ccache", "/u/zig", "c++"], True),
                         (["A=1", "zig", "cc"], True), (["zig", "build"], False), (["zig"], False),
                         (["ccache", "clang"], False), (["clang"], False), ([], False), (["ccache"], False)):
            self.assertEqual(staticlink.is_zig_cc(cc), want, cc)
        self.assertTrue(staticlink.is_clang(["ccache", "clang-21"]))
        self.assertTrue(staticlink.uses_triple_flag(["ccache", "clang"]))
        self.assertFalse(staticlink.uses_triple_flag(["ccache", "zig", "cc"]))

    def test_linker_args_split_like_clang(self):
        sys.path.insert(0, os.path.join(REPO, "tools"))
        import staticlink
        self.assertEqual(staticlink.linker_args(["-Wl,-z,relro", "-Wl,--opt=a,b", "-Xlinker", "-static", "-pthread",
                                                 "-Xlinker", "--x", "-Wl,,y,", "-Xlinker"]),
                         ["-z", "relro", "--opt=a", "b", "-static", "--x", "y"])
        cmd = staticlink.static_link_command(["ccache", "zig", "cc", "-target", "x"], "/l", "x86_64-linux", "x86_64",
                                             "o.o", "out", [], [], stub_path="s.o")
        self.assertEqual(cmd[:3], ["ccache", "zig", "ld.lld"])


if __name__ == "__main__":
    unittest.main()

