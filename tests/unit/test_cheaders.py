"""`errno`, the `addchdir` file action and `struct stat` from the C headers
(decisions D-457, D-458; charmi0/cheaders.py).

* ParseTests: the expansion parser on the shapes of glibc / musl
  (`(*__errno_location ())`), LLVM-libc (`(*__llvm_libc_errno())`), macOS
  (`(*__error())`), Bionic, extra parentheses, casts, attributes and
  `__extension__`, and the shapes that are refused.
* FixtureTests: the preprocessor run on fixture `errno.h` files of each shape
  (`-nostdinc`, an LLVM-libc-like directory), the answer cache (a hit, and a
  changed header invalidating it), a missing preprocessor.
* RealHeaderTests: the host's glibc, the LLVM-libc cache entry when there is
  one, macOS through the zig fallback, and the compiler's D013.
* SpawnChdirTests / LayoutTests (D-458): the declared-function scan and the
  assembly reader on each assembler's spelling, fixture headers (the
  standard name, `_np` only, neither; a `struct stat` too large), and the
  real headers of glibc, LLVM-libc and macOS (zig).
"""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
import time
import unittest

from charmi0 import cheaders, staticlink
from tests.unit.test_cross import charmi0

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def clang() -> str | None:
    return shutil.which("clang")


class ParseTests(unittest.TestCase):
    def name(self, text: str) -> str:
        return cheaders.errno_function_of_tokens(cheaders.tokens_of(text))[0]

    def test_known_shapes(self):
        self.assertEqual(self.name("(*__errno_location ())"), "__errno_location")  # glibc, musl
        self.assertEqual(self.name("(*__llvm_libc_errno())"), "__llvm_libc_errno")  # LLVM-libc
        self.assertEqual(self.name("(*__error())"), "__error")  # macOS
        self.assertEqual(self.name("(*__errno())"), "__errno")  # Bionic
        self.assertEqual(self.name("(*_errno())"), "_errno")  # the Windows CRT

    def test_decorations(self):
        self.assertEqual(self.name("((*__errno_location ()))"), "__errno_location")
        self.assertEqual(self.name("(* (int *) __errno_location ())"), "__errno_location")
        self.assertEqual(self.name("(*(volatile int *)(__errno_location)())"), "__errno_location")
        self.assertEqual(self.name("(* __extension__ (__errno_location ()))"), "__errno_location")
        self.assertEqual(self.name("(*__attribute__((const)) __errno_location ())"), "__errno_location")
        self.assertEqual(self.name("(*__errno_location (void))"), "__errno_location")

    def test_refused_shapes(self):
        for text in ("errno", "(errno)", "(__errno_location ())", "(*f(1))", "(*a.b())", "(*p)", "(*f()())",
                     "(* f () + 1)", ""):
            name, why = cheaders.errno_function_of_tokens(cheaders.tokens_of(text))
            self.assertEqual(name, "", text)
            self.assertIn("`errno` expands to", why)

    def test_text_with_line_markers(self):
        text = ('# 1 "<stdin>"\n# 1 "/usr/include/errno.h" 1 3 4\nextern int *__errno_location (void);\n'
                '# 2 "<stdin>" 2\n' + cheaders.MARKER + " (*__errno_location ())\n")
        self.assertEqual(cheaders.errno_function_of_text(text), ("__errno_location", ""))
        self.assertEqual(cheaders.headers_read(text), ["/usr/include/errno.h"])
        self.assertIn("not a macro", cheaders.errno_function_of_text(cheaders.MARKER + " errno\n")[1])
        self.assertIn("no `" + cheaders.MARKER, cheaders.errno_function_of_text("int x;\n")[1])

    def test_parse_target(self):
        self.assertEqual(cheaders.parse_target("x86_64-unknown-linux-gnu"), ("x86_64", "linux", "gnu"))
        self.assertEqual(cheaders.parse_target("arm64-apple-macosx11.0.0"), ("aarch64", "macos", ""))
        self.assertEqual(cheaders.parse_target("aarch64-unknown-linux-llvm"), ("aarch64", "linux", "llvm"))


FIXTURES = {
    "glibc": ("extern int *__errno_location (void) __attribute__ ((__const__));\n"
              "# define errno (*__errno_location ())\n", "__errno_location"),
    "llvm": ("int *__llvm_libc_errno(void);\n#define errno (*__llvm_libc_errno())\n", "__llvm_libc_errno"),
    "macos": ("extern int * __error(void);\n#define errno (*__error())\n", "__error"),
    "nested": ("#define __ERRNO_FN __my_errno\nint *__my_errno(void);\n"
               "#define errno (*(int *)(__ERRNO_FN()))\n", "__my_errno"),
}


@unittest.skipIf(clang() is None, "no clang")
class FixtureTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="charmi-cheaders-")
        self.addCleanup(self.tmp.cleanup)
        self.d = self.tmp.name
        cheaders.clear_memo()
        self.addCleanup(cheaders.clear_memo)

    def libc_dir(self, name: str, text: str) -> str:
        d = os.path.join(self.d, name)
        os.makedirs(os.path.join(d, "include"), exist_ok=True)
        with open(os.path.join(d, "include", "errno.h"), "w", encoding="utf-8") as f:
            f.write(text)
        return d

    def test_each_shape(self):
        for name, (text, want) in FIXTURES.items():
            with self.subTest(name):
                d = self.libc_dir(name, text)
                got = cheaders.errno_function("x86_64-unknown-linux-llvm", ["clang"], d)
                self.assertEqual(got, (want, ""))

    def test_an_object_is_refused(self):
        d = self.libc_dir("obj", "extern int errno;\n")
        name, why = cheaders.errno_function("x86_64-unknown-linux-llvm", ["clang"], d)
        self.assertEqual(name, "")
        self.assertIn("not a macro", why)

    def test_no_header_is_reported(self):
        d = os.path.join(self.d, "empty")
        os.makedirs(os.path.join(d, "include"))
        name, why = cheaders.errno_function("x86_64-unknown-linux-llvm", ["clang"], d)
        self.assertEqual(name, "")
        self.assertIn("errno.h", why)

    def test_cache_hit_and_invalidation(self):
        d = self.libc_dir("c", FIXTURES["llvm"][0])
        cache = os.path.join(self.d, "cache")
        self.assertEqual(cheaders.errno_function("x86_64-unknown-linux-llvm", ["clang"], d, cache)[0],
                         "__llvm_libc_errno")
        entries = os.listdir(os.path.join(cache, "cheaders"))
        self.assertEqual(len(entries), 1)
        # a hit does not run the preprocessor
        cheaders.clear_memo()
        real = cheaders.run_probe
        cheaders.run_probe = lambda cmd, probe="": ("", "must not run")  # type: ignore[assignment]
        try:
            self.assertEqual(cheaders.errno_function("x86_64-unknown-linux-llvm", ["clang"], d, cache)[0],
                             "__llvm_libc_errno")
        finally:
            cheaders.run_probe = real  # type: ignore[assignment]
        # a changed header is read again
        time.sleep(0.01)
        with open(os.path.join(d, "include", "errno.h"), "w", encoding="utf-8") as f:
            f.write(FIXTURES["macos"][0] + "/* changed */\n")
        cheaders.clear_memo()
        self.assertEqual(cheaders.errno_function("x86_64-unknown-linux-llvm", ["clang"], d, cache)[0], "__error")

    def test_missing_preprocessor(self):
        # (a target zig is not asked for, so no fallback)
        name, why = cheaders.errno_function("riscv64-unknown-linux-gnu", ["/nonexistent/cc"])
        self.assertEqual(name, "")
        self.assertIn("/nonexistent/cc", why)


class RealHeaderTests(unittest.TestCase):
    def setUp(self):
        cheaders.clear_memo()

    @unittest.skipIf(not sys.platform.startswith("linux") or clang() is None, "no Linux host with clang")
    def test_host_glibc(self):
        if not os.path.isfile("/usr/include/errno.h"):
            self.skipTest("no host C headers")
        self.assertEqual(cheaders.errno_function("x86_64-unknown-linux-gnu", ["clang"]), ("__errno_location", ""))

    @unittest.skipIf(clang() is None, "no clang")
    def test_llvm_libc_entry(self):
        for arch in ("x86_64", "aarch64"):
            d, _ = staticlink.find_libc(arch, None)
            if d == "":
                continue
            with self.subTest(arch):
                self.assertEqual(cheaders.errno_function(arch + "-unknown-linux-llvm", ["clang"], d),
                                 ("__llvm_libc_errno", ""))

    @unittest.skipIf(shutil.which("zig") is None, "no zig: the macOS fallback needs its headers")
    def test_macos_through_the_zig_fallback(self):
        # The host's clang has no macOS SDK here: the first command fails and
        # zig's bundled macOS headers answer (D-457).
        name, why = cheaders.errno_function("arm64-apple-macosx11.0.0", ["/nonexistent/cc"])
        self.assertEqual((name, why), ("__error", ""))
        cmds = cheaders.preprocessor_commands("arm64-apple-macosx11.0.0", ["clang"])
        self.assertEqual(cmds[-1][1:4], ["cc", "-target", "aarch64-macos"])

    @unittest.expectedFailure  # charmc gap (docs/backlog.md, M4 port): D013 is not raised: charmc exits 0
    def test_d013_names_the_reason(self):
        with tempfile.TemporaryDirectory(prefix="charmi-d013-") as tmp:
            # a C compiler that fails, and no zig on PATH
            cc = os.path.join(tmp, "nocc")
            with open(cc, "w", encoding="utf-8") as f:
                f.write("#!/bin/sh\necho 'nocc: no headers' >&2\nexit 1\n")
            os.chmod(cc, 0o755)
            r = charmi0(["build", os.path.join(REPO, "examples", "29_env_io.charmi"), "--emit-obj",
                         os.path.join(tmp, "p.o"), "--no-cache"],
                        env_extra={"CC": cc, "PATH": os.path.dirname(sys.executable) + os.pathsep + "/usr/bin/nozig"})
            self.assertEqual(r.returncode, 1, r.stderr)
            # the first fact asked for names itself; the D013 is reported once
            self.assertRegex(r.stderr, r"error\[D013\]: cannot determine (what `errno` is|which "
                                       r"`posix_spawn_file_actions_addchdir` it has|the layout of `struct stat`) "
                                       r"for the target")
            self.assertIn("nocc: no headers", r.stderr)
            self.assertEqual(r.stderr.count("error["), 1, r.stderr)


SPAWN_STD = ("typedef struct { void *a; } posix_spawn_file_actions_t;\nint posix_spawn(void);\n"
             "int posix_spawn_file_actions_addchdir(posix_spawn_file_actions_t *, const char *);\n"
             "int posix_spawn_file_actions_addchdir_np(posix_spawn_file_actions_t *, const char *);\n")
SPAWN_NP = ("typedef struct { void *a; } posix_spawn_file_actions_t;\nextern int posix_spawn (void);\n"
            "extern int posix_spawn_file_actions_addchdir_np (posix_spawn_file_actions_t *__restrict,\n"
            "    const char *__restrict) __attribute__ ((__nonnull__ (1, 2)));\n")
STAT_H = ("struct timespec { long tv_sec; long tv_nsec; };\n"
          "struct stat { unsigned long st_dev, st_ino; unsigned st_mode; unsigned long st_nlink;\n"
          "  unsigned st_uid, st_gid; unsigned long st_rdev; long st_size;\n"
          "  struct timespec st_atim, st_mtim, st_ctim; long st_blksize, st_blocks; PAD };\n")
PTHREAD_H = "typedef struct { char b[32]; } pthread_mutex_t;\ntypedef struct { char b[24]; } pthread_cond_t;\n"


class SpawnChdirTests(unittest.TestCase):
    def test_declared_functions(self):
        text = '# 1 "spawn.h"\nextern int f (int);\nint (g)(void);\n#define h(x) x\nint x = (1);\n'
        names = cheaders.declared_functions(text)
        self.assertIn("f", names)
        self.assertNotIn("h", names)  # a line marker / directive line is skipped
        self.assertEqual(cheaders.spawn_chdir_of_text(SPAWN_STD), (cheaders.SPAWN_CHDIR, ""))
        self.assertEqual(cheaders.spawn_chdir_of_text(SPAWN_NP), (cheaders.SPAWN_CHDIR_NP, ""))
        self.assertIn("neither", cheaders.spawn_chdir_of_text("int posix_spawn(void);\n")[1])
        self.assertIn("does not declare `posix_spawn`", cheaders.spawn_chdir_of_text("int x;\n")[1])


ASM = {
    "elf-x86_64": "\t.globl\tcharmi_c_layout\n\t.p2align\t4\ncharmi_c_layout:\n" + "".join(
        f"\t.quad\t{v}\n" for v in range(1, 12)) + "\t.size\tcharmi_c_layout, 88\n",
    "elf-aarch64": "charmi_c_layout:\n" + "".join(f"\t.xword\t{v}\n" for v in range(1, 12)),
    "mach-o": "\t.p2align\t3, 0x0\n_charmi_c_layout:\n" + "".join(
        f"\t.quad\t{v}                             ; 0x{v:x}\n" for v in range(1, 12)),
}


class LayoutTests(unittest.TestCase):
    def setUp(self):
        cheaders.clear_memo()
        self.addCleanup(cheaders.clear_memo)

    def test_assembly_of_each_assembler(self):
        for name, text in ASM.items():
            with self.subTest(name):
                d, why = cheaders.layout_of_asm(text)
                self.assertEqual(why, "")
                self.assertEqual([d[k] for k in cheaders.LAYOUT_FIELDS], list(range(1, 12)))
        self.assertIn("no `charmi_c_layout`", cheaders.layout_of_asm("\t.text\n")[1])
        self.assertIn("read 2 of the 11", cheaders.layout_of_asm("charmi_c_layout:\n .quad 1\n .quad 2\n")[1])

    def test_problems(self):
        good = {"stat_size": 120, "mode_at": 16, "mode_size": 4, "size_at": 48, "size_size": 8, "mtime_at": 72,
                "mtime_size": 8, "mtime_nsec_at": 80, "mtime_nsec_size": 8, "mutex_size": 32, "cond_size": 24}
        self.assertEqual(cheaders.layout_problem(good), "")
        for k, v, want in (("stat_size", 300, "more than std's 256"), ("mode_size", 8, "mode field is 8 bytes"),
                           ("mutex_size", 96, "`pthread_mutex_t` is 96 bytes"), ("mtime_nsec_at", 119, "outside")):
            with self.subTest(k):
                self.assertIn(want, cheaders.layout_problem(dict(good, **{k: v})))

    @unittest.skipIf(clang() is None, "no clang")
    def test_fixture_headers(self):
        with tempfile.TemporaryDirectory(prefix="charmi-layout-") as d:
            for rel, text in (("errno.h", FIXTURES["llvm"][0]), ("spawn.h", SPAWN_STD),
                              ("sys/stat.h", STAT_H.replace("PAD", "")), ("pthread.h", PTHREAD_H)):
                os.makedirs(os.path.dirname(os.path.join(d, "include", rel)), exist_ok=True)
                with open(os.path.join(d, "include", rel), "w", encoding="utf-8") as f:
                    f.write(text)
            t = "x86_64-unknown-linux-llvm"
            self.assertEqual(cheaders.spawn_chdir_function(t, ["clang"], d), (cheaders.SPAWN_CHDIR, ""))
            lay, why = cheaders.c_layout(t, ["clang"], d)
            self.assertEqual(why, "")
            self.assertEqual((lay["stat_size"], lay["mode_at"], lay["size_at"], lay["mtime_at"], lay["mtime_nsec_at"],
                              lay["mutex_size"], lay["cond_size"]), (120, 16, 48, 72, 80, 32, 24))
            # a `struct stat` larger than std's buffer is refused
            with open(os.path.join(d, "include", "sys", "stat.h"), "w", encoding="utf-8") as f:
                f.write(STAT_H.replace("PAD", "char pad[200];"))
            cheaders.clear_memo()
            lay, why = cheaders.c_layout(t, ["clang"], d)
            self.assertEqual(lay, {})
            self.assertIn("more than std's 256-byte buffer", why)
            with open(os.path.join(d, "include", "spawn.h"), "w", encoding="utf-8") as f:
                f.write(SPAWN_NP)
            cheaders.clear_memo()
            self.assertEqual(cheaders.spawn_chdir_function(t, ["clang"], d), (cheaders.SPAWN_CHDIR_NP, ""))

    @unittest.skipIf(not sys.platform.startswith("linux") or clang() is None, "no Linux host with clang")
    def test_host_glibc(self):
        if not os.path.isfile("/usr/include/errno.h"):
            self.skipTest("no host C headers")
        lay, why = cheaders.c_layout("x86_64-unknown-linux-gnu", ["clang"])
        self.assertEqual(why, "")
        self.assertEqual((lay["stat_size"], lay["mode_at"], lay["size_at"], lay["mtime_at"]), (144, 24, 48, 88))
        name, _ = cheaders.spawn_chdir_function("x86_64-unknown-linux-gnu", ["clang"])
        self.assertIn(name, (cheaders.SPAWN_CHDIR, cheaders.SPAWN_CHDIR_NP))

    @unittest.skipIf(clang() is None, "no clang")
    def test_llvm_libc_entry(self):
        for arch in ("x86_64", "aarch64"):
            d, _ = staticlink.find_libc(arch, None)
            if d == "":
                continue
            with self.subTest(arch):
                t = arch + "-unknown-linux-llvm"
                self.assertEqual(cheaders.spawn_chdir_function(t, ["clang"], d), (cheaders.SPAWN_CHDIR, ""))
                lay, why = cheaders.c_layout(t, ["clang"], d)
                self.assertEqual(why, "")
                self.assertEqual((lay["stat_size"], lay["mode_at"], lay["mtime_at"], lay["mtime_nsec_at"]),
                                 (120, 16, 72, 80))

    @unittest.skipIf(shutil.which("zig") is None, "no zig: the macOS headers are zig's")
    def test_macos_and_aarch64_glibc_through_zig(self):
        lay, why = cheaders.c_layout("arm64-apple-macosx11.0.0", ["/nonexistent/cc"])
        self.assertEqual(why, "")
        self.assertEqual((lay["stat_size"], lay["mode_at"], lay["mode_size"], lay["size_at"], lay["mtime_at"],
                          lay["mtime_nsec_at"]), (144, 4, 2, 96, 48, 56))
        self.assertEqual(cheaders.spawn_chdir_function("arm64-apple-macosx11.0.0", ["/nonexistent/cc"]),
                         (cheaders.SPAWN_CHDIR_NP, ""))
        lay, why = cheaders.c_layout("aarch64-unknown-linux-gnu", ["/nonexistent/cc"])
        self.assertEqual(why, "")
        self.assertEqual((lay["stat_size"], lay["mode_at"], lay["mtime_at"]), (128, 16, 88))


if __name__ == "__main__":
    unittest.main()
