"""Static-PIE executables (phase 7f, decisions D-501..D-506;
docs/checklists/phase7f-static-pie.md).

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
import tempfile
import unittest

from charmi0 import codegen, staticlink

from tests.unit.test_static import (CI_MODE, HELLO, QUICK, USES_STD, ar_archive, can_run_aarch64, charmi0, clang,
                                    fake_elf, make_fake_cc, make_fake_libc, real_libc, run_with_timeout, slow,
                                    write)

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
TRIPLES = {"x86_64": "x86_64-unknown-linux-llvm", "aarch64": "aarch64-unknown-linux-llvm"}
class CheckStaticPieTests(unittest.TestCase):
    """``staticlink.check_static_pie`` on hand-made images (D-504)."""

    def check(self, data: bytes, arch: str = "x86_64") -> str:
        with tempfile.TemporaryDirectory(prefix="charmi-pie-check-") as tmp:
            p = os.path.join(tmp, "exe")
            with open(p, "wb") as f:
                f.write(data)
            return staticlink.check_static_pie(p, arch)

    def test_relative_and_none_are_accepted(self):
        self.assertEqual(self.check(fake_elf()), "")
        self.assertEqual(self.check(fake_elf("aarch64", rela_types=(1027, 0)), "aarch64"), "")

    def test_what_is_refused(self):
        self.assertIn("not position-independent", self.check(fake_elf(e_type=2)))
        self.assertIn("PT_INTERP", self.check(fake_elf(interp=True)))
        self.assertIn("DT_NEEDED", self.check(fake_elf(needed=True)))
        self.assertIn("DT_TEXTREL", self.check(fake_elf(textrel=True)))
        self.assertIn("no dynamic section", self.check(fake_elf(dynamic=False)))
        self.assertEqual(self.check(fake_elf(rela_types=(8, 37))), "needs the relocation `R_X86_64_IRELATIVE`")
        self.assertEqual(self.check(fake_elf("aarch64", rela_types=(1032,)), "aarch64"),
                         "needs the relocation `R_AARCH64_IRELATIVE`")
        self.assertEqual(self.check(fake_elf(rela_types=(1,))), "needs the relocation `R_X86_64_64`")
        # x86-64's RELATIVE is not AArch64's
        self.assertIn("relocation type 8", self.check(fake_elf("aarch64", rela_types=(8,)), "aarch64"))
        self.assertIn("not an ELF64", self.check(b"fake\n"))


@unittest.skipIf(clang() is None, "no clang to compile the test objects")
class RelocationReaderTests(unittest.TestCase):
    """``elf_relocations`` / ``position_dependent_relocations`` (item 1)."""

    SRC = "extern int g; int *p = &g; int get(void) { return g; }\nstatic const char *s = \"x\"; const char *t(void) { return s; }\n"

    def compile(self, tmp: str, arch: str, flags: list[str]) -> str:
        c = write(os.path.join(tmp, "a.c"), self.SRC)
        o = os.path.join(tmp, arch + "-" + "".join(flags).replace("-", "") + ".o")
        subprocess.run([str(clang()), "--target=" + arch + "-linux-gnu", "-O1", "-c", "-mcmodel=small", "-o", o, c]
                       + flags, check=True, timeout=120)
        return o

    def test_fno_pic_vs_fpie(self):
        for arch in ("x86_64", "aarch64"):
            with self.subTest(arch=arch), tempfile.TemporaryDirectory(prefix="charmi-pie-rel-") as tmp:
                nopic = self.compile(tmp, arch, ["-fno-pic"])
                pie = self.compile(tmp, arch, ["-fPIE", "-g"])
                if arch == "x86_64":
                    self.assertTrue(staticlink.position_dependent_relocations(nopic, arch))
                    self.assertIn("R_X86_64_32", [k for _, k in staticlink.position_dependent_relocations(nopic, arch)])
                self.assertEqual(staticlink.position_dependent_relocations(pie, arch), [])
                with open(pie, "rb") as f:
                    rels = staticlink.elf_relocations(f.read())
                self.assertTrue(rels)
                self.assertFalse([n for n, _ in rels if "debug" in n])  # debug info is never loaded
                # an archive of both: the non-PIC member is named
                if arch == "x86_64":
                    with open(nopic, "rb") as f:
                        a = f.read()
                    with open(pie, "rb") as f:
                        b = f.read()
                    ar = os.path.join(tmp, "lib.a")
                    with open(ar, "wb") as f:
                        f.write(ar_archive([("nopic.o", a), ("pie.o", b)]))
                    self.assertEqual(sorted(set(m for m, _ in staticlink.position_dependent_relocations(ar, arch))),
                                     ["nopic.o"])

    def test_aarch64_absolute_movw_is_position_dependent(self):
        with tempfile.TemporaryDirectory(prefix="charmi-pie-rel-") as tmp:
            o = self.compile(tmp, "aarch64", ["-fno-pic", "-mcmodel=large"])
            kinds = [k for _, k in staticlink.position_dependent_relocations(o, "aarch64")]
            self.assertTrue([k for k in kinds if k.startswith("R_AARCH64_MOVW_UABS")], kinds)


class StubTests(unittest.TestCase):
    """The self-relocation entry's object (item 4, D-501)."""

    ALLOWED = {"x86_64": {2, 4}, "aarch64": {275, 277, 283, 282}}  # PC32 PLT32 / ADR_PREL_PG_HI21 ADD_ABS_LO12_NC CALL26 JUMP26

    def test_only_pc_relative_relocations_and_one_entry_symbol(self):
        for arch, triple in TRIPLES.items():
            with self.subTest(arch=arch):
                obj = codegen.self_relocation_object(triple)
                types = {t for _, t in staticlink.elf_relocations(obj)}
                self.assertTrue(types)
                self.assertLessEqual(types, self.ALLOWED[arch], types)
                defined, undefined = staticlink.elf_symbols(obj)
                self.assertEqual(defined, {staticlink.RSTART_SYMBOL})
                self.assertEqual(undefined, {"_start", "__ehdr_start", "_DYNAMIC"})
                self.assertEqual(codegen.RSTART_SYMBOL, staticlink.RSTART_SYMBOL)
                self.assertEqual(obj, codegen.self_relocation_object(triple))  # deterministic

    def test_dynamic_and_ehdr_are_hidden_not_weak(self):
        # a weak `_DYNAMIC` is read through the GOT, which is not relocated yet
        text = codegen.self_relocation_ir(TRIPLES["x86_64"])
        self.assertIn("@_DYNAMIC = external hidden global", text)
        self.assertIn("@__ehdr_start = external hidden global", text)
        self.assertNotIn("weak", text)
        self.assertIn('"stackrealign"', text)
        self.assertNotIn('"stackrealign"', codegen.self_relocation_ir(TRIPLES["aarch64"]))
        self.assertIn("musttail call void @_start()", text)


class PieLinkTests(unittest.TestCase):
    """The link command with a fake `$CC` (item 5) and the interface (item 2)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="charmi-pie-link-")
        self.addCleanup(self.tmp.cleanup)
        self.d = self.tmp.name
        self.cc = make_fake_cc(self.d)
        self.log = os.path.join(self.d, "cc.log")
        self.image = os.path.join(self.d, "image")
        with open(self.image, "wb") as f:
            f.write(fake_elf())
        self.env = {"CC": self.cc, "FAKE_CC_LOG": self.log, "FAKE_CC_COPY": self.image}
        self.libc = make_fake_libc(os.path.join(self.d, "libc"), "x86_64")
        self.src = write(os.path.join(self.d, "p.charmi"), USES_STD)

    def build(self, extra: list[str], env: dict[str, str] | None = None, src: str | None = None,
              cwd: str | None = None) -> subprocess.CompletedProcess:
        e = dict(self.env)
        e.update(env or {})
        args = ["build"] + ([src or self.src] if cwd is None else []) + ["--static", "--llvm-libc", self.libc,
                                                                         "-o", os.path.join(self.d, "out")]
        return charmi0(args + extra, env_extra=e, cwd=cwd)

    def command(self) -> list[str]:
        with open(self.log, encoding="utf-8") as f:
            return f.read().split("\n")[:-1]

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
        self.assertFalse([a for a in args if "pack-relative-relocs" in a])

    def test_no_pie_is_7d_command(self):
        for how in (["--no-pie"], ["--pie", "--no-pie"]):
            r = self.build(how)
            self.assertEqual(r.returncode, 0, r.stderr)
            args = self.command()
            self.assertEqual(args[1:4], ["-static", "-nostdlib", "-nostartfiles"])
            self.assertNotIn("-static-pie", args)
            self.assertFalse([a for a in args if a.startswith("-Wl,-e,")])
            self.assertEqual([os.path.basename(a) for a in args if a.endswith(".o")],
                             ["crt1.o", "crti.o", "main.o", "crtn.o"])

    @slow
    def test_zig_cc_gets_static_pie_as_two_flags(self):
        zdir = os.path.join(self.d, "zigbin")
        os.makedirs(zdir)
        zig = make_fake_cc(zdir, "zig")
        with open(self.image, "wb") as f:
            f.write(fake_elf("aarch64", rela_types=(1027,)))
        libc = make_fake_libc(os.path.join(self.d, "libc-a64"), "aarch64")
        r = charmi0(["build", self.src, "--target", "aarch64-unknown-linux-llvm", "--llvm-libc", libc,
                     "-o", os.path.join(self.d, "out")],
                    env_extra={"CC": zig + " cc -target aarch64-linux-none", "FAKE_CC_LOG": self.log,
                               "FAKE_CC_COPY": self.image})
        self.assertEqual(r.returncode, 0, r.stderr)
        args = self.command()
        self.assertEqual(args[:3], ["cc", "-target", "aarch64-linux-none"])
        self.assertEqual(args[3:8], ["-static", "-pie", "-nostdlib", "-nostartfiles", "-Wl,-e,__charmi_rstart"])
        self.assertNotIn("-static-pie", args)
        self.assertFalse([a for a in args if a.startswith("--target")])
        self.assertNotIn("-lc", args)

    @slow
    def test_a_link_that_is_not_a_static_pie_is_d012(self):
        with open(self.image, "wb") as f:
            f.write(fake_elf(rela_types=(8, 37)))
        r = self.build([])
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn("error[D012]: the static-pie executable needs the relocation `R_X86_64_IRELATIVE`", r.stderr)
        self.assertIn("build with `--no-pie`", r.stderr)
        self.assertFalse(os.path.exists(os.path.join(self.d, "out")))
        # `--no-pie` does not check it
        r = self.build(["--no-pie"])
        self.assertEqual(r.returncode, 0, r.stderr)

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
        self.assertIn("error[D004]: `build.pie`", r.stderr)
        self.assertIn("must be `true` or `false`", r.stderr)

    def test_no_pie_with_macos_is_a_usage_error(self):
        r = charmi0(["build", self.src, "--target", "aarch64-apple-macos", "--no-pie"])
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertIn("macOS executables are always position-independent", r.stderr)

    @slow
    def test_dynamic_link_no_pie_adds_the_flag(self):
        for flags, want in (([], False), (["--pie"], False), (["--no-pie"], True)):
            r = charmi0(["build", self.src, "-o", os.path.join(self.d, "dyn")] + flags,
                        env_extra={"CC": self.cc, "FAKE_CC_LOG": self.log})
            self.assertEqual(r.returncode, 0, r.stderr)
            args = self.command()
            self.assertEqual("-no-pie" in args, want, flags)
            self.assertNotIn("-static-pie", args)

    @slow
    def test_a_cache_hit_relinks_the_other_kind(self):
        env = {"XDG_CACHE_HOME": os.path.join(self.d, "cache")}
        for flags, pie in (([], True), (["--no-pie"], False), ([], True)):
            r = self.build(flags, env=env)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual("-static-pie" in self.command(), pie, flags)

    @slow
    def test_static_object_is_pic_with_local_exec_tls(self):
        with open(os.path.join(REPO, "examples", "44_fibers.charmi"), encoding="utf-8") as f:
            src = write(os.path.join(self.d, "f.charmi"), f.read())
        for arch, triple in TRIPLES.items():
            with self.subTest(arch=arch):
                libc = make_fake_libc(os.path.join(self.d, "libc-" + arch), arch)
                obj = os.path.join(self.d, arch + ".o")
                ll = os.path.join(self.d, arch + ".ll")
                r = charmi0(["build", src, "--target", triple, "--llvm-libc", libc, "--emit-obj", obj,
                             "--emit-llvm=" + ll])
                self.assertEqual(r.returncode, 0, r.stderr)
                with open(ll, encoding="utf-8") as f:
                    text = f.read()
                self.assertRegex(text, r'@"charmi:fiber_slot" = internal thread_local\(localexec\)')
                self.assertNotRegex(text, r"thread_local global")  # every thread-local is local-exec
                self.assertEqual(staticlink.position_dependent_relocations(obj, arch), [])
                with open(obj, "rb") as f:
                    data = f.read()
                rels = staticlink.elf_relocations(data)
                bad = [t for _, t in rels if t in staticlink.NON_LOCAL_EXEC_TLS[arch]]
                self.assertEqual(bad, [])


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

    def test_aslr(self):
        prog = os.path.join(REPO, "tests", "run", "static_pie_aslr.charmi")
        for arch in ("x86_64", "aarch64"):
            with self.subTest(arch=arch), tempfile.TemporaryDirectory(prefix="charmi-pie-aslr-") as tmp:
                self.libc_or_skip(arch)
                pre, env = self.runner(arch)
                pie = os.path.join(tmp, "pie")
                fixed = os.path.join(tmp, "fixed")
                for out, flags in ((pie, []), (fixed, ["--no-pie"])):
                    r = charmi0(["build", prog, "--target", TRIPLES[arch], "-o", out] + flags, env_extra=env)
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

    def test_relro_is_read_only(self):
        prog = os.path.join(REPO, "tests", "run", "static_pie_aslr.charmi")
        libc = self.libc_or_skip("x86_64")
        del libc
        with tempfile.TemporaryDirectory(prefix="charmi-pie-relro-") as tmp:
            for flags in ([], ["--no-pie"]):
                exe = os.path.join(tmp, "p" + "".join(flags))
                r = charmi0(["build", prog, "--static", "-o", exe] + flags)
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

    def hand_link(self, arch: str, tmp: str, obj: str, extra: list[str]) -> str:
        libc = self.libc_or_skip(arch)
        pre, env = self.runner(arch)
        del pre
        lib = os.path.join(libc, "lib")
        stub = os.path.join(tmp, "rstart.o")
        with open(stub, "wb") as f:
            f.write(codegen.self_relocation_object(TRIPLES[arch]))
        exe = os.path.join(tmp, "hand-" + arch)
        cc = env["CC"].split() if "CC" in env else [str(clang())]
        cmd = staticlink.static_link_command(cc, libc, TRIPLES[arch], arch, obj, exe, extra, [], "", stub)
        p = run_with_timeout(cmd, 300)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        return exe

    def lld_link_relr(self, tmp: str, obj: str, libc: str) -> str:
        lib = os.path.join(libc, "lib")
        stub = os.path.join(tmp, "rstart.o")
        with open(stub, "wb") as f:
            f.write(codegen.self_relocation_object(TRIPLES["aarch64"]))
        exe = os.path.join(tmp, "relr-aarch64")
        cmd = [str(shutil.which("zig")), "ld.lld", "-static", "-pie", "--no-dynamic-linker", "-z", "text", "-z",
               "pack-relative-relocs", "-e", staticlink.RSTART_SYMBOL, "-o", exe, stub] + \
            [os.path.join(lib, n) for n in ("crt1.o", "crti.o")] + [obj] + \
            [os.path.join(lib, n) for n in ("libc.a", "libm.a", staticlink.builtins_name("aarch64"), "crtn.o")]
        p = run_with_timeout(cmd, 300)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        return exe

    def test_rela_and_relr_hand_links_run(self):
        cc = clang()
        if cc is None:
            self.skipTest("no clang")
        src = ("#include <stdio.h>\nstatic const char *names[] = {\"a\", \"bb\", \"ccc\", \"dddd\", \"eeeee\"};\n"
               "static int (*fn)(const char *, ...) = printf;\n"
               "int main(void) { for (int i = 0; i < 5; i++) fn(\"%s\\n\", names[i]); return 0; }\n")
        for arch in ("x86_64", "aarch64"):
            for relr in (False, True):
                with self.subTest(arch=arch, relr=relr), tempfile.TemporaryDirectory(prefix="charmi-pie-hand-") as tmp:
                    libc = self.libc_or_skip(arch)
                    pre, _ = self.runner(arch)
                    c = write(os.path.join(tmp, "t.c"), src)
                    obj = os.path.join(tmp, "t.o")
                    subprocess.run([cc, "--target=" + TRIPLES[arch], "-O1", "-fPIE", "-nostdinc", "-isystem",
                                    os.path.join(libc, "include"), "-isystem",
                                    subprocess.run([cc, "-print-resource-dir"], capture_output=True, text=True,
                                                   check=True).stdout.strip() + "/include", "-c", c, "-o", obj],
                                   check=True, timeout=120)
                    if arch == "aarch64" and relr:
                        # `zig cc` filters `-z pack-relative-relocs` out: zig's ld.lld itself
                        exe = self.lld_link_relr(tmp, obj, libc)
                    else:
                        exe = self.hand_link(arch, tmp, obj, ["-Wl,-z,pack-relative-relocs"] if relr else [])
                    dyn = run_with_timeout(["readelf", "-dW", exe]).stdout
                    if relr:
                        self.assertIn("RELR", dyn)
                    self.assertEqual(staticlink.check_static_pie(exe, arch), "")
                    p = run_with_timeout(pre + [exe], 60)
                    self.assertEqual((p.returncode, p.stdout), (0, "a\nbb\nccc\ndddd\neeeee\n"), p.stderr)

    def test_unsupported_relocation_stops_the_entry(self):
        libc = self.libc_or_skip("x86_64")
        del libc
        with tempfile.TemporaryDirectory(prefix="charmi-pie-bad-") as tmp:
            exe = os.path.join(tmp, "h")
            r = charmi0(["build", HELLO, "--static", "-o", exe])
            self.assertEqual(r.returncode, 0, r.stderr)
            with open(exe, "rb") as f:
                data = bytearray(f.read())
            # the first R_X86_64_RELATIVE of .rela.dyn becomes type 37 (IRELATIVE)
            rel = run_with_timeout(["readelf", "-SW", exe]).stdout
            m = re.search(r"\.rela\.dyn\s+RELA\s+[0-9a-f]+ ([0-9a-f]+)", rel)
            self.assertIsNotNone(m, rel)
            assert m is not None
            off = int(m.group(1), 16)
            self.assertEqual(struct.unpack_from("<Q", data, off + 8)[0] & 0xFFFFFFFF, 8)
            struct.pack_into("<Q", data, off + 8, 37)
            with open(exe, "wb") as f:
                f.write(data)
            self.assertIn("IRELATIVE", staticlink.check_static_pie(exe, "x86_64"))
            p = run_with_timeout([exe], 60)
            self.assertEqual(p.returncode, codegen.RSTART_FAILED, p.stderr)
            self.assertEqual(p.stderr, codegen.RSTART_MESSAGE)
            self.assertEqual(p.stdout, "")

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
            r = charmi0(["build", src, "--static", "--link-arg", ifunc, "-o", os.path.join(tmp, "x")])
            self.assertEqual(r.returncode, 1, r.stderr)
            self.assertIn("error[D012]: the static-pie executable needs the relocation `R_X86_64_IRELATIVE`",
                          r.stderr)
            self.assertIn(ifunc, r.stderr)
            self.assertIn("build with `--no-pie`", r.stderr)
            c2 = write(os.path.join(tmp, "n.c"), "int arr[4] = {1, 2, 3, 4};\nint twice(int x) { return arr[x & 3]; }\n")
            nopic = os.path.join(tmp, "nopic.o")
            subprocess.run([cc, "--target=x86_64-unknown-linux-llvm", "-O1", "-fno-pic", "-c", c2, "-o", nopic],
                           check=True, timeout=120)
            r = charmi0(["build", src, "--static", "--link-arg", nopic, "-o", os.path.join(tmp, "y")])
            self.assertEqual(r.returncode, 1, r.stderr)
            self.assertIn("error[D002]: linking failed", r.stderr)
            self.assertIn("recompile with -fPIE", r.stderr)
            self.assertIn("this input is not position-independent", r.stderr)
            r = charmi0(["build", src, "--static", "--no-pie", "--link-arg", nopic, "-o", os.path.join(tmp, "z")])
            self.assertEqual(r.returncode, 0, r.stderr)
            p = run_with_timeout([os.path.join(tmp, "z")], 60)
            self.assertEqual(p.returncode, 1)


if __name__ == "__main__":
    unittest.main()
