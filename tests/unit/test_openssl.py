"""Phase 7e: OpenSSL built from source against LLVM-libc, `std.crypto` in
`--static` builds (decisions D-459; docs/checklists/phase7e-openssl-llvm-libc.md).

Everything but `RealOpensslTests` runs without a built cache: the build script
runs with fake `perl` / `make` / `clang` shell scripts and a fake tarball, the
compiler with a fake `$CC` and fake LLVM-libc / OpenSSL directories.

* ScriptTests: tools/openssl_build.py -- the Configure and make command lists,
  `SOURCE_DATE_EPOCH`, the out-of-tree build directory, the recipe hash (every
  input changes it; `--jobs` and the cache location do not), no shim (the
  patched libc entry declares what libcrypto calls), the tarball's sha256, `COMPLETE` written last
  and an interrupted build rebuilt, the undefined-symbol audit, the rand-seed
  check.
* FindTests: `staticlink.find_openssl` pairs an entry with the libc recipe it
  was built against and ignores incomplete ones.
* LinkTests: `link_flags` / `static_link_command` with and without an OpenSSL
  directory, and `charmi0 build --static` with fake directories: D012 "no
  OpenSSL" for each import form, `@link("ssl")`, the link line.
* RealOpensslTests (need the cache `tools/openssl_build.py` fills; skipped with
  a printed reason, a failure in CI mode): the audit reproduces the probe's
  undefined lists, the headers say 3.5.9 and std's `extern` block matches them,
  the distribution archive is the negative control, each std.crypto program
  runs statically with the dynamic output on x86-64 and (qemu) AArch64, exit
  and threads (item 5), and the objects link as `-static-pie`.
"""

from __future__ import annotations

import hashlib
import io
import os
import re
import shutil
import struct
import subprocess
import sys
import tarfile
import tempfile
import unittest

from tests import compiler
from unittest import mock

import staticlink
from tests.unit.test_cross import can_run_aarch64, charmi0
from tests.unit.test_static import (CI_MODE, OPENSSL_PROGRAMS, REPO, ar_archive, compile_c, expected_output, make_fake_cc,
                                    make_fake_libc, run_with_timeout, write)

sys.path.insert(0, os.path.join(REPO, "tools"))
import openssl_build as ob  # noqa: E402

QUICK = os.environ.get("CHARMI_QUICK", "") == "1"
slow = unittest.skipIf(QUICK, "quick tier: the full ./ci.sh runs the OpenSSL interface tests")

FAKE_PERL = """#!/bin/sh
printf '%s\\n' "$PWD" > "$FAKE_LOG.cwd"
printf '%s\\n' "$@" > "$FAKE_LOG.perl"
printf '%s\\n%s\\n%s\\n' "$SOURCE_DATE_EPOCH" "$ARFLAGS" "$CC" > "$FAKE_LOG.env"
mkdir -p include/openssl
if [ -n "$FAKE_SEEDS" ]; then
    for s in $FAKE_SEEDS; do printf '# define %s\\n' "$s" >> include/openssl/configuration.h; done
else
    printf '# ifndef OPENSSL_RAND_SEED_GETRANDOM\\n#  define OPENSSL_RAND_SEED_GETRANDOM\\n# endif\\n' > include/openssl/configuration.h
fi
"""
FAKE_MAKE = """#!/bin/sh
printf '%s\\n' "$*" >> "$FAKE_LOG.make"
[ -n "$FAKE_MAKE_FAIL" ] && exit 2
mkdir -p include/openssl
case "$*" in
*build_generated*) printf '#define OPENSSL_VERSION_STR "3.5.9"\\n' > include/openssl/opensslv.h ;;
*libcrypto.a*) cp "$FAKE_ARCHIVE" libcrypto.a; cp "$FAKE_ARCHIVE" libssl.a ;;
esac
exit 0
"""
FAKE_CLANG = """#!/bin/sh
case "$1" in
--version) echo "fake clang version 1.0" ;;
-print-resource-dir) echo /nonexistent-resource-dir ;;
esac
"""


def script(path: str, text: str) -> str:
    write(path, text)
    os.chmod(path, 0o755)
    return path


def sha256(path: str) -> str:
    with open(path, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


class Fixture(unittest.TestCase):
    """A temporary world for the build script: fake tools, a fake tarball, a
    fake LLVM-libc directory, a cache."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="charmi-ossl-script-")
        self.addCleanup(self.tmp.cleanup)
        self.d = self.tmp.name
        self.bin = os.path.join(self.d, "bin")
        os.makedirs(self.bin)
        self.log = os.path.join(self.d, "log")
        self.tools = ob.Tools(script(os.path.join(self.bin, "make"), FAKE_MAKE),
                              script(os.path.join(self.bin, "perl"), FAKE_PERL),
                              script(os.path.join(self.bin, "clang"), FAKE_CLANG), "ar", "ranlib")
        src = os.path.join(self.d, "src-tree", "openssl-3.5.9")
        write(os.path.join(src, "Configure"), "# fake\n")
        write(os.path.join(src, "LICENSE.txt"), "Apache-2.0\n")
        write(os.path.join(src, "include", "openssl", "aes.h"), "/* aes */\n")
        write(os.path.join(src, "include", "openssl", "x509.h.in"), "/* template */\n")
        self.tarball = os.path.join(self.d, "openssl-3.5.9.tar.gz")
        with tarfile.open(self.tarball, "w:gz") as tf:
            tf.add(src, arcname="openssl-3.5.9")
        self.cache = os.path.join(self.d, "cache")
        self.libc = make_fake_libc(os.path.join(self.d, "libc-0123456789ab"))
        obj = compile_c(self.d, "crypto", "extern int puts(const char *);\nint charmi_probe(void) { return puts(\"x\"); }\n")
        self.archive = os.path.join(self.d, "libcrypto-fake.a")
        with open(self.archive, "wb") as f:
            f.write(ar_archive([("fake.o", obj)]))
        env = {"FAKE_LOG": self.log, "FAKE_ARCHIVE": self.archive}
        p = mock.patch.dict(os.environ, env)
        p.start()
        self.addCleanup(p.stop)
        q = mock.patch.object(sys, "stderr", io.StringIO())  # the script's progress lines
        q.start()
        self.addCleanup(q.stop)
        for name, value in (("TARBALL_URL", "file://" + self.tarball), ("TARBALL_SHA256", sha256(self.tarball))):
            q = mock.patch.object(ob, name, value)
            q.start()
            self.addCleanup(q.stop)

    def build(self, arch: str = "x86_64", jobs: int = 3, cache: str | None = None, libc: str | None = None) -> str:
        os.makedirs(cache or self.cache, exist_ok=True)
        return ob.build(arch, cache or self.cache, jobs, False, libc or self.libc, self.tools)

    def lines(self, suffix: str) -> list[str]:
        with open(self.log + suffix, encoding="utf-8") as f:
            return f.read().split("\n")[:-1]


class ScriptTests(Fixture):
    def test_configure_and_make_command_lists(self):
        entry = self.build()
        perl = self.lines(".perl")
        build_dir = entry + ".build"
        src = os.path.join(self.cache, "src")
        self.assertTrue(perl[0].startswith(src), perl[0])  # Configure of the extracted tree
        self.assertTrue(perl[0].endswith(os.path.join("openssl-3.5.9", "Configure")), perl[0])
        # the libc is named relative to the build directory, so the bytes do not name the cache (D-460)
        rel_libc = os.path.relpath(os.path.realpath(self.libc), os.path.realpath(os.path.join(build_dir, "obj")))
        self.assertFalse(rel_libc.startswith("/"))
        want = ob.configure_args("x86_64", rel_libc, "/nonexistent-resource-dir")
        self.assertEqual(perl[1:], want)
        # the option table comes first, in order, then the compiler flags
        self.assertEqual(perl[1], "linux-x86_64")
        opts = [o for o, _ in ob.OPTIONS]
        self.assertEqual(perl[2:2 + len(opts)], opts)
        self.assertNotIn("no-atexit", perl)  # LLVM main clears TSS slots before the destructor (D-460, D-500)
        self.assertIn("--with-rand-seed=getrandom", perl)
        self.assertIn("-fPIE", perl)
        self.assertIn("-nostdinc", perl)
        self.assertEqual([a for a in perl if a.startswith("-include") or "shim" in a], [])  # no shim header
        self.assertIn('-DDEVRANDOM=\\"/dev/urandom\\"', perl)
        self.assertIn("-isystem" + os.path.join(rel_libc, "include"), perl)
        self.assertEqual([a for a in perl[1:] if self.d in a or self.cache in a], [])  # no absolute path of the cache
        self.assertIn("--target=x86_64-unknown-linux-llvm", perl)
        # out-of-tree: Configure ran in the entry's build directory, not in the source tree
        cwd = self.lines(".cwd")[0]
        self.assertEqual(os.path.realpath(cwd), os.path.realpath(os.path.join(build_dir, "obj")))
        self.assertFalse(cwd.startswith(os.path.join(self.cache, "src")))
        # SOURCE_DATE_EPOCH, ARFLAGS=qcD, $CC the clang
        env = self.lines(".env")
        self.assertEqual(env[0], "1700000000")
        self.assertEqual(env[1], "qcD")
        self.assertEqual(env[2], self.tools.cc)
        # `build_generated` before `libcrypto.a`, in two make runs, -j N (D-459)
        self.assertEqual(self.lines(".make"), ["-j 3 build_generated", "-j 3 libcrypto.a libssl.a"])
        for f in ("lib/libcrypto.a", "lib/libssl.a", "include/openssl/aes.h", "include/openssl/opensslv.h",
                  "include/openssl/configuration.h", "LICENSE.txt", "VERSION", "UNDEFINED", "COMPLETE"):
            self.assertTrue(os.path.isfile(os.path.join(entry, f)), f)
        self.assertFalse(os.path.exists(os.path.join(entry, "include", "openssl", "x509.h.in")))
        self.assertFalse(os.path.exists(build_dir))  # removed unless --keep-build
        with open(os.path.join(entry, "VERSION"), encoding="utf-8") as f:
            text = f.read()
        self.assertIn("OpenSSL 3.5.9 (x86_64, built against LLVM-libc", text)
        self.assertIn("recipe " + os.path.basename(entry).rsplit("-", 1)[1], text)

    def test_second_build_is_a_no_op(self):
        entry = self.build()
        os.unlink(self.log + ".make")
        self.assertEqual(self.build(), entry)
        self.assertFalse(os.path.exists(self.log + ".make"))

    def test_aarch64_target(self):
        libc = make_fake_libc(os.path.join(self.d, "libc-a64-ba9876543210"), "aarch64")
        entry = self.build("aarch64", libc=libc)
        perl = self.lines(".perl")
        self.assertEqual(perl[1], "linux-aarch64")
        self.assertIn("--target=aarch64-unknown-linux-llvm", perl)
        self.assertIn("-aarch64-", os.path.basename(entry))

    def test_recipe_hash_changes_with_each_input_and_not_with_jobs_or_cache(self):
        base = ob.recipe_hash("x86_64", "aaaaaaaaaaaa", "clang 21")
        self.assertEqual(base, ob.recipe_hash("x86_64", "aaaaaaaaaaaa", "clang 21"))
        self.assertNotEqual(base, ob.recipe_hash("aarch64", "aaaaaaaaaaaa", "clang 21"))
        self.assertNotEqual(base, ob.recipe_hash("x86_64", "bbbbbbbbbbbb", "clang 21"))  # the libc recipe
        self.assertNotEqual(base, ob.recipe_hash("x86_64", "aaaaaaaaaaaa", "clang 22"))
        with mock.patch.object(ob, "OPENSSL_VERSION", "3.5.10"):
            self.assertNotEqual(base, ob.recipe_hash("x86_64", "aaaaaaaaaaaa", "clang 21"))
        with mock.patch.object(ob, "TARBALL_SHA256", "0" * 64):
            self.assertNotEqual(base, ob.recipe_hash("x86_64", "aaaaaaaaaaaa", "clang 21"))
        with mock.patch.object(ob, "OPTIONS", ob.OPTIONS + (("no-dh", "x"),)):
            self.assertNotEqual(base, ob.recipe_hash("x86_64", "aaaaaaaaaaaa", "clang 21"))
        with mock.patch.object(ob, "SOURCE_DATE_EPOCH", "1"):
            self.assertNotEqual(base, ob.recipe_hash("x86_64", "aaaaaaaaaaaa", "clang 21"))
        # --jobs and the cache location are not inputs
        a = self.build(jobs=2, cache=os.path.join(self.d, "c1"))
        b = self.build(jobs=7, cache=os.path.join(self.d, "c2"))
        self.assertEqual(os.path.basename(a), os.path.basename(b))

    def test_entry_follows_the_libc_recipe(self):
        a = self.build()
        other = make_fake_libc(os.path.join(self.d, "libc-ffffffffffff"))
        b = self.build(libc=other)
        self.assertNotEqual(a, b)
        with open(os.path.join(b, "VERSION"), encoding="utf-8") as f:
            self.assertIn("built against LLVM-libc ffffffffffff", f.read())

    def test_the_real_libc_declares_what_libcrypto_calls(self):
        # No shim (D-459, D-460): LLVM-libc at the pinned main commit (D-500; `stat` on x86-64 with
        # tools/llvm-libc-patches 0002) declares the functions LLVM-libc 22.1.2 lacked and libcrypto calls.
        for arch in ("x86_64", "aarch64"):
            with self.subTest(arch=arch):
                libc, _ = staticlink.find_libc(arch, None)
                if libc == "":
                    self.skipTest("no LLVM-libc for " + arch)
                inc = os.path.join(libc, "include")
                with open(os.path.join(inc, "unistd.h"), encoding="utf-8") as f:
                    unistd = f.read()
                with open(os.path.join(inc, "pthread.h"), encoding="utf-8") as f:
                    pthread = f.read()
                with open(os.path.join(inc, "sys", "stat.h"), encoding="utf-8") as f:
                    stat = f.read()
                for fn in ("getgid", "getegid", "usleep"):
                    self.assertRegex(unistd, r"\b" + fn + r"\s*\(", fn)
                for fn in ("pthread_cond_init", "pthread_cond_wait", "pthread_cond_signal", "pthread_cond_broadcast",
                           "pthread_cond_destroy"):
                    self.assertRegex(pthread, r"\b" + fn + r"\s*\(", fn)
                self.assertRegex(stat, r"(?<![\w])stat\s*\(")

    def test_tarball_sha256_mismatch_is_fatal_and_leaves_no_entry(self):
        with mock.patch.object(ob, "TARBALL_SHA256", "0" * 64):
            with self.assertRaises(SystemExit) as cm:
                self.build()
        self.assertIn("sha256", str(cm.exception))
        self.assertEqual([n for n in os.listdir(self.cache) if n.startswith("openssl-")], [])
        src = os.path.join(self.cache, "src")
        self.assertEqual([n for n in os.listdir(src) if n.endswith(".part") or n.endswith(".tar.gz")], [])

    def test_complete_is_last_and_an_interrupted_build_is_rebuilt(self):
        with mock.patch.dict(os.environ, {"FAKE_MAKE_FAIL": "1"}):
            with self.assertRaises(SystemExit):
                self.build()
        entries = [n for n in os.listdir(self.cache) if n.startswith("openssl-") and not n.endswith(".build")]
        self.assertEqual(entries, [])  # nothing half-installed
        # an entry directory without COMPLETE (killed after copying) is removed and rebuilt
        entry = self.build()
        os.unlink(os.path.join(entry, "COMPLETE"))
        os.unlink(os.path.join(entry, "UNDEFINED"))
        self.assertEqual(self.build(), entry)
        self.assertTrue(os.path.isfile(os.path.join(entry, "COMPLETE")))
        self.assertTrue(os.path.isfile(os.path.join(entry, "UNDEFINED")))
        # COMPLETE is written after everything else
        t = {n: os.path.getmtime(os.path.join(entry, n)) for n in ("VERSION", "UNDEFINED", "COMPLETE")}
        self.assertLessEqual(max(t["VERSION"], t["UNDEFINED"]), t["COMPLETE"])

    def test_a_libc_without_the_pieces_fails_clearly(self):
        with self.assertRaises(SystemExit) as cm:
            self.build(libc=os.path.join(self.d, "no-libc"))
        self.assertIn("tools/llvm_libc_build.py", str(cm.exception))

    def test_audit_lists_what_the_libc_lacks(self):
        obj = compile_c(self.d, "bad", "extern int dlopen_missing(void);\nextern int puts(const char *);\n"
                        "int g(void) { return dlopen_missing() + puts(\"x\"); }\n")
        arc = os.path.join(self.d, "bad.a")
        with open(arc, "wb") as f:
            f.write(ar_archive([("bad.o", obj)]))
        needs, missing = ob.archive_audit(arc, self.libc, "x86_64")
        self.assertEqual(needs, ["dlopen_missing", "puts"])
        self.assertEqual(missing, ["dlopen_missing"])
        with mock.patch.dict(os.environ, {"FAKE_ARCHIVE": arc}):
            with self.assertRaises(SystemExit) as cm:
                self.build()
        self.assertIn("dlopen_missing", str(cm.exception))
        self.assertNotIn("puts --", str(cm.exception))
        self.assertEqual([n for n in os.listdir(self.cache) if n.startswith("openssl-") and not n.endswith(".build")], [])

    def test_audit_names_a_missing_allocator(self):
        obj = compile_c(self.d, "m", "extern void *malloc(unsigned long);\nvoid *g(void) { return malloc(1); }\n")
        arc = os.path.join(self.d, "m.a")
        with open(arc, "wb") as f:
            f.write(ar_archive([("m.o", obj)]))
        libc = make_fake_libc(os.path.join(self.d, "libc-nomalloc-ccccccccccc1"), "x86_64", (), ("malloc",))
        needs, missing = ob.archive_audit(arc, libc, "x86_64")
        self.assertEqual(missing, ["malloc"])
        self.assertIn("entrypoint", ob.entrypoint_note("x86_64", "malloc"))
        with mock.patch.dict(os.environ, {"FAKE_ARCHIVE": arc}):
            with self.assertRaises(SystemExit) as cm:
                self.build(libc=libc)
        self.assertIn("Scudo", str(cm.exception))

    def test_undefined_file_lists_what_the_archive_needs(self):
        entry = self.build()
        with open(os.path.join(entry, "UNDEFINED"), encoding="utf-8") as f:
            self.assertEqual(f.read(), "puts\n")

    def test_rand_seed_getrandom_only(self):
        for k, (seeds, ok) in enumerate((("", True), ("OPENSSL_RAND_SEED_GETRANDOM", True),
                          ("OPENSSL_RAND_SEED_GETRANDOM OPENSSL_RAND_SEED_OS", False),
                          ("OPENSSL_RAND_SEED_DEVRANDOM", False))):
            with self.subTest(seeds=seeds):
                with mock.patch.dict(os.environ, {"FAKE_SEEDS": seeds}):
                    cache = os.path.join(self.d, "k" + str(k))
                    if ok:
                        entry = self.build(cache=cache)
                        with open(os.path.join(entry, "include", "openssl", "configuration.h"), encoding="utf-8") as f:
                            self.assertEqual(staticlink.rand_seed_problem(f.read(), "configuration.h"), "")
                    else:
                        with self.assertRaises(SystemExit) as cm:
                            self.build(cache=cache)
                        self.assertIn("OPENSSL_RAND_SEED_GETRANDOM", str(cm.exception))

    def test_missing_perl_and_make_are_named(self):
        with mock.patch.dict(os.environ, {"PATH": self.bin + "-none"}):
            with mock.patch.object(shutil, "which", lambda name, *a, **k: None):
                with self.assertRaises(SystemExit) as cm:
                    ob.find_tools()
        self.assertIn("perl", str(cm.exception))
        with mock.patch.object(shutil, "which", lambda name, *a, **k: "/usr/bin/" + name if name != "make" else None):
            with mock.patch.object(os.path, "isfile", lambda p: False):
                with self.assertRaises(SystemExit) as cm:
                    ob.venv_tool("make")
        self.assertIn("gnumake", str(cm.exception))

    def test_main_usage(self):
        with mock.patch.object(sys, "stderr"):
            self.assertEqual(ob.main(["--bogus"]), 2)
            self.assertEqual(ob.main(["--arch", "riscv64"]), 2)
            self.assertEqual(ob.main(["--libc", self.libc]), 2)  # two architectures, one libc

    def test_jobs_must_be_a_positive_integer(self):
        # review finding (D-460): a traceback for `abc`, make's usage text for 0
        for bad in ("abc", "0", "-3", ""):
            with self.subTest(jobs=bad):
                err = io.StringIO()
                with mock.patch.object(sys, "stderr", err):
                    self.assertEqual(ob.main(["--arch", "x86_64", "--jobs", bad]), 2)
                self.assertEqual(err.getvalue(), "openssl_build: --jobs needs a positive integer, not `" + bad + "`\n")
                err = io.StringIO()
                if bad != "":
                    with mock.patch.dict(os.environ, {"CHARMI_CI_JOBS": bad}), mock.patch.object(sys, "stderr", err):
                        self.assertEqual(ob.main(["--arch", "x86_64"]), 2)
                    self.assertIn("$CHARMI_CI_JOBS needs a positive integer", err.getvalue())
        self.assertEqual(ob.parse_jobs("12"), 12)
        sys.path.insert(0, os.path.join(REPO, "tools"))
        import llvm_libc_build
        with mock.patch.object(sys, "stderr", io.StringIO()):
            self.assertEqual(llvm_libc_build.main(["--jobs", "abc"]), 2)
            self.assertEqual(llvm_libc_build.main(["--jobs", "0"]), 2)

    def test_a_second_build_of_the_same_entry_waits_for_the_first(self):
        # review finding (D-460): two runs shared `<entry>.build` and the first died in Configure
        entry = os.path.join(self.cache, "openssl-3.5.9-x86_64-000000000000")
        os.makedirs(self.cache, exist_ok=True)
        fd = ob.lock_entry(entry)
        try:
            lock = os.path.join(self.cache, ".openssl-3.5.9-x86_64-000000000000.lock")
            self.assertTrue(os.path.isfile(lock))
            code = ("import fcntl, os, sys; fd = os.open(sys.argv[1], os.O_RDWR)\n"
                    "try:\n    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)\n    print('free')\n"
                    "except OSError:\n    print('held')\n")
            r = subprocess.run([sys.executable, "-c", code, lock], capture_output=True, text=True, timeout=60)
            self.assertEqual(r.stdout.strip(), "held")
        finally:
            os.close(fd)
        r = subprocess.run([sys.executable, "-c", code, lock], capture_output=True, text=True, timeout=60)
        self.assertEqual(r.stdout.strip(), "free")
        # a build that finds the entry complete once it has the lock does not rebuild it
        first = self.build()
        calls = len(self.lines(".perl"))
        with mock.patch.object(ob, "fetch_source", side_effect=AssertionError("rebuilt")):
            self.assertEqual(ob.build_locked("x86_64", self.cache, 3, False, self.libc, self.tools,
                                             ob.libc_recipe(self.libc), os.path.basename(first).rsplit("-", 1)[1], first),
                             first)
        self.assertEqual(len(self.lines(".perl")), calls)


class FindTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="charmi-ossl-find-")
        self.addCleanup(self.tmp.cleanup)
        self.d = self.tmp.name
        p = mock.patch.dict(os.environ, {staticlink.CACHE_ENV: os.path.join(self.d, "cache")})
        p.start()
        self.addCleanup(p.stop)
        os.environ.pop(staticlink.OPENSSL_ENV, None)
        p = mock.patch.object(staticlink, "own_openssl_recipe", return_value="")
        p.start()
        self.addCleanup(p.stop)

    def entry(self, name: str, libc_recipe: str, complete: bool = True, files: bool = True) -> str:
        d = os.path.join(self.d, "cache", name)
        if files:
            for archive in ob.ARCHIVES:
                write(os.path.join(d, "lib", archive), "!<arch>\n")
            write(os.path.join(d, "include", "openssl", "opensslv.h"), "/* v */\n")
        else:
            os.makedirs(d)
        write(os.path.join(d, "VERSION"),
              "OpenSSL 3.5.9 (x86_64, built against LLVM-libc " + libc_recipe + ", recipe 123456789abc)\n")
        if complete:
            write(os.path.join(d, "COMPLETE"), "ok\n")
        return d

    def libc(self, recipe: str) -> str:
        d = os.path.join(self.d, "libc-" + recipe)
        write(os.path.join(d, "VERSION"), "LLVM-libc 22.1.2 (x86_64, full build, recipe " + recipe + ")\n")
        return d

    def test_libc_recipe(self):
        self.assertEqual(staticlink.libc_recipe(self.libc("c6d7d2a2a956")), "c6d7d2a2a956")
        bare = os.path.join(self.d, "22.1.2-x86_64-4638d31609ac")
        os.makedirs(bare)
        self.assertEqual(staticlink.libc_recipe(bare), "4638d31609ac")  # from the name, without a VERSION
        self.assertEqual(staticlink.libc_recipe(os.path.join(self.d, "somewhere")), "")

    def test_skips_an_entry_another_tree_built_from_another_recipe(self):
        mine = self.entry("openssl-3.5.9-x86_64-aaaaaaaaaaaa", "111111111111")
        other = self.entry("openssl-3.5.9-x86_64-bbbbbbbbbbbb", "111111111111")
        os.utime(os.path.join(other, "COMPLETE"), (2**31, 2**31))  # the newest, so it won without the check
        for d, rhash in ((mine, "aaaaaaaaaaaa"), (other, "bbbbbbbbbbbb")):
            write(os.path.join(d, "VERSION"),
                  "OpenSSL 3.5.9 (x86_64, built against LLVM-libc 111111111111, recipe " + rhash + ")\n")
        with mock.patch.object(staticlink, "own_openssl_recipe", return_value="aaaaaaaaaaaa"):
            self.assertEqual(staticlink.find_openssl("x86_64", self.libc("111111111111"), None), (mine, ""))
        with mock.patch.object(staticlink, "own_openssl_recipe", return_value="cccccccccccc"):
            got, why = staticlink.find_openssl("x86_64", self.libc("111111111111"), None)
        self.assertEqual(got, "")
        self.assertIn("openssl-3.5.9-x86_64-bbbbbbbbbbbb", why)

    def test_picks_the_entry_built_against_the_libc_in_use(self):
        a = self.entry("openssl-3.5.9-x86_64-aaaaaaaaaaaa", "111111111111")
        b = self.entry("openssl-3.5.9-x86_64-bbbbbbbbbbbb", "222222222222")
        self.assertEqual(staticlink.find_openssl("x86_64", self.libc("111111111111"), None), (a, ""))
        self.assertEqual(staticlink.find_openssl("x86_64", self.libc("222222222222"), None), (b, ""))
        got, why = staticlink.find_openssl("x86_64", self.libc("333333333333"), None)
        self.assertEqual(got, "")
        self.assertIn("another LLVM-libc", why)
        self.assertIn("openssl-3.5.9-x86_64-aaaaaaaaaaaa", why)

    def test_ignores_incomplete_and_other_architectures(self):
        self.entry("openssl-3.5.9-x86_64-aaaaaaaaaaaa", "111111111111", complete=False)
        self.entry("openssl-3.5.9-x86_64-cccccccccccc", "111111111111", files=False)
        self.entry("openssl-3.5.9-aarch64-dddddddddddd", "111111111111")
        got, why = staticlink.find_openssl("x86_64", self.libc("111111111111"), None)
        self.assertEqual(got, "")
        self.assertIn("no complete OpenSSL entry for `x86_64`", why)
        self.assertEqual(staticlink.find_openssl("aarch64", self.libc("111111111111"), None)[1], "")

    def test_a_libc_entry_is_never_an_openssl_entry_and_the_reverse(self):
        self.entry("openssl-3.5.9-x86_64-aaaaaaaaaaaa", "111111111111")
        self.assertEqual(staticlink.cache_entries("x86_64"), [])  # no libc.a in it, and named openssl-

    def test_a_libc_without_a_recipe_pairs_with_the_newest(self):
        a = self.entry("openssl-3.5.9-x86_64-aaaaaaaaaaaa", "111111111111")
        plain = os.path.join(self.d, "fakelibc")
        write(os.path.join(plain, "VERSION"), "fake\n")
        self.assertEqual(staticlink.find_openssl("x86_64", plain, None), (a, ""))

    def test_explicit_and_environment(self):
        a = self.entry("openssl-3.5.9-x86_64-aaaaaaaaaaaa", "111111111111")
        other = os.path.join(self.d, "mine")
        for archive in ob.ARCHIVES:
            write(os.path.join(other, "lib", archive), "!<arch>\n")
        write(os.path.join(other, "include", "openssl", "opensslv.h"), "\n")
        libc = self.libc("999999999999")
        self.assertEqual(staticlink.find_openssl("x86_64", libc, other), (other, ""))  # as named, whatever its libc
        got, why = staticlink.find_openssl("x86_64", libc, os.path.join(self.d, "nope"))
        self.assertEqual(got, "")
        self.assertIn("is not a directory", why)
        with mock.patch.dict(os.environ, {staticlink.OPENSSL_ENV: other}):
            self.assertEqual(staticlink.find_openssl("x86_64", libc, None), (other, ""))
            self.assertEqual(staticlink.find_openssl("x86_64", libc, a), (a, ""))  # the flag wins
        with mock.patch.dict(os.environ, {staticlink.OPENSSL_ENV: os.path.join(self.d, "nope")}):
            got, why = staticlink.find_openssl("x86_64", libc, None)
            self.assertEqual(got, "")
            self.assertIn("$" + staticlink.OPENSSL_ENV, why)
        d = os.path.join(self.d, "half")
        for archive in ob.ARCHIVES:
            write(os.path.join(d, "lib", archive), "!<arch>\n")
        self.assertIn("has no `include/openssl/opensslv.h`", staticlink.find_openssl("x86_64", libc, d)[1])


def fake_openssl(path: str) -> str:
    """An OpenSSL directory whose libcrypto.a defines every function of
    packages/crypto/src/openssl.charmi as an empty one."""
    names: list[str] = []
    with open(os.path.join(REPO, "packages", "crypto", "src", "openssl.charmi"), encoding="utf-8") as f:
        for line in f:
            m = re.match(r"^\s+fn (\w+)\(", line)
            if m:
                names.append(m.group(1))
    os.makedirs(path, exist_ok=True)
    obj = compile_c(path, "ossl", "".join(f"void {n}(void) {{}}\n" for n in names))
    write(os.path.join(path, "include", "openssl", "opensslv.h"), "/* v */\n")
    os.makedirs(os.path.join(path, "lib"), exist_ok=True)
    with open(os.path.join(path, "lib", "libcrypto.a"), "wb") as f:
        f.write(ar_archive([("ossl.o", obj)]))
    with open(os.path.join(path, "lib", "libssl.a"), "wb") as f:  # required beside libcrypto (std.tls, T35)
        f.write(ar_archive([("ossl.o", obj)]))
    write(os.path.join(path, "VERSION"), "OpenSSL 3.5.9 (x86_64, built against LLVM-libc fake, recipe 0)\n")
    return path


CRYPTO_DEPENDENCY = '[dependencies]\ncrypto = { path = "' + os.path.join(REPO, "packages", "crypto") + '" }\n'


def crypto_app(root: str, name: str, text: str) -> str:
    """A package `name` under `root` that depends on the package `crypto` (RSA and TLS live there, not in std)
    and has `text` as its `main` module; its directory."""
    pkg = os.path.join(root, name + ".pkg")
    write(os.path.join(pkg, "charmi.toml"), '[package]\nname = "' + name + '"\n\n' + CRYPTO_DEPENDENCY)
    write(os.path.join(pkg, "src", "main.charmi"), text)
    return pkg


# A program that links libcrypto: the package `crypto`'s rsa (AES and the AEADs are native since D-3044).
OPENSSL_USE = """import crypto.rsa
fn run() rsa.CryptoError!void {
    let k = rsa.RsaPublicKey.from_der("x")?
    k.deinit()
    Ok({})
}
pub fn main() i32 {
    match run() {
        Ok(_) => 0,
        Err(_) => 1,
    }
}
"""
ITEM_USE = """import crypto.rsa.RsaPublicKey
pub fn main() i32 {
    match RsaPublicKey.from_der("x") {
        Ok(k) => {
            k.deinit()
            0
        },
        Err(_) => 1,
    }
}
"""
MACRO_USE = """import crypto.rsa
fn parse_key(comptime ok: Ast(.Expr)) Tokens {
    quote {
        let k = rsa.RsaPublicKey.from_der("x")?
        k.deinit()
        $ok = true
    }
}
fn run() rsa.CryptoError!bool {
    var ok = false
    parse_key({ ok })
    Ok(ok)
}
pub fn main() i32 {
    match run() {
        Ok(_) => 0,
        Err(_) => 1,
    }
}
"""


@unittest.skipUnless(sys.platform.startswith("linux"), "static executables are Linux-only (decisions D-447)")
class LinkTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="charmi-ossl-link-")
        self.addCleanup(self.tmp.cleanup)
        self.d = self.tmp.name
        self.cc = make_fake_cc(self.d)
        self.log = os.path.join(self.d, "cc.log")
        self.libc = make_fake_libc(os.path.join(self.d, "libc"))
        self.env = {"CC": self.cc, "FAKE_CC_LOG": self.log, "CHARMI_OPENSSL": "", "CHARMI_LLVM_LIBC_CACHE": "",
                    "XDG_CACHE_HOME": os.path.join(self.d, "xdg")}

    def command(self) -> list[str]:
        with open(self.log, encoding="utf-8") as f:
            return f.read().split("\n")[:-1]

    def build(self, text: str, extra: list[str] | None = None, name: str = "p", env: dict[str, str] | None = None):
        e = dict(self.env)
        if env is not None:
            e.update(env)
        args = ["--static", "--llvm-libc", self.libc, "-o", os.path.join(self.d, name + ".out")] + (extra or [])
        if "import crypto." in text:
            return charmi0(["build"] + args, cwd=crypto_app(self.d, name, text), env_extra=e)
        return charmi0(["build", write(os.path.join(self.d, name + ".charmi"), text)] + args, env_extra=e)

    def test_link_flags_crypto_and_ssl_are_linked_dl_is_refused(self):
        flags, refused = staticlink.link_flags(["crypto", "m", "z"])
        self.assertEqual(flags, ["-lcrypto", "-lz"])
        self.assertEqual(refused, [])
        flags, refused = staticlink.link_flags(["ssl", "dl", "crypto"])
        self.assertEqual(flags, ["-lssl", "-lcrypto"])
        self.assertEqual([r[0] for r in refused], ["dl"])
        self.assertNotIn("crypto", staticlink.LIBS_REFUSED)
        self.assertNotIn("ssl", staticlink.LIBS_REFUSED)

    def test_command_with_and_without_openssl(self):
        base = staticlink.static_link_command(["clang"], "/libc", "x86_64-unknown-linux-llvm", "x86_64", "o.o", "out",
                                              ["-L/x"], ["m"])
        self.assertNotIn("-lcrypto", base)
        self.assertEqual(base, staticlink.static_link_command(["clang"], "/libc", "x86_64-unknown-linux-llvm", "x86_64",
                                                              "o.o", "out", ["-L/x"], ["m"], ""))
        cmd = staticlink.static_link_command(["clang"], "/libc", "x86_64-unknown-linux-llvm", "x86_64", "o.o", "out",
                                             [], ["crypto"], "/ossl")
        i = cmd.index("-L/ossl/lib")
        j = cmd.index("-lcrypto")
        k = cmd.index("/libc/lib/libc.a")
        self.assertLess(i, j)
        self.assertLess(j, k)  # libcrypto before libc
        self.assertLess(cmd.index("o.o"), i)
        self.assertEqual(cmd[-1], "/libc/lib/crtn.o")

    def test_the_link_line_of_a_program_using_openssl(self):
        ossl = fake_openssl(os.path.join(self.d, "ossl"))
        r = self.build(OPENSSL_USE, ["--openssl", ossl])
        self.assertEqual(r.returncode, 0, r.stderr)
        args = self.command()
        self.assertIn("-L" + os.path.join(ossl, "lib"), args)
        self.assertLess(args.index("-lcrypto"), args.index(os.path.join(self.libc, "lib", "libc.a")))
        self.assertLess(args.index("-L" + os.path.join(ossl, "lib")), args.index("-lcrypto"))

    def test_a_program_without_crypto_links_no_libcrypto_and_needs_no_openssl(self):
        r = self.build("pub fn main() i32 { 0 }\n")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("-lcrypto", self.command())
        r = self.build("import std.crypto.random\nimport std.crypto.ct\npub fn main() i32 { 0 }\n", name="q")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("-lcrypto", self.command())

    @slow
    def test_every_import_form_reaches_the_link_and_reports_no_openssl(self):
        for name, text in (("module", OPENSSL_USE), ("item", ITEM_USE), ("macro", MACRO_USE)):
            with self.subTest(form=name):
                r = self.build(text, name=name)
                self.assertEqual(r.returncode, 1, r.stderr)
                self.assertEqual(r.stderr.count("error[D012]"), 1, r.stderr)
                self.assertIn("error[D012]: no OpenSSL for `x86_64-unknown-linux-llvm`", r.stderr)
                self.assertIn("tools/openssl_build.py", r.stderr)
                self.assertIn("--openssl DIR", r.stderr)
                self.assertNotIn("not available in static builds", r.stderr)  # no cascade
                self.assertNotIn("$", r.stderr.replace("`$CHARMI_OPENSSL`", ""))

    @slow
    def test_a_named_directory_that_is_no_openssl_is_d012(self):
        r = self.build(OPENSSL_USE, ["--openssl", os.path.join(self.d, "nowhere")])
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn("error[D012]: no OpenSSL", r.stderr)
        self.assertIn("is not a directory", r.stderr)

    @slow
    def test_openssl_from_manifest_and_environment(self):
        ossl = fake_openssl(os.path.join(self.d, "ossl"))
        pkg = os.path.join(self.d, "pkg")
        write(os.path.join(pkg, "charmi.toml"),
              '[package]\nname = "pkg"\n\n[build]\nstatic = true\nllvm-libc = "' + self.libc + '"\nopenssl = "../ossl"\n\n'
              + CRYPTO_DEPENDENCY)
        write(os.path.join(pkg, "src", "main.charmi"), OPENSSL_USE)
        r = charmi0(["build", "-o", os.path.join(pkg, "p")], cwd=pkg, env_extra=self.env)
        self.assertEqual(r.returncode, 0, r.stderr)
        dirs = [os.path.realpath(os.path.join(pkg, a[2:])) for a in self.command() if a.startswith("-L")]
        self.assertIn(os.path.realpath(os.path.join(ossl, "lib")), dirs)
        # the flag wins over the manifest; `$CHARMI_OPENSSL` is below the manifest
        other = fake_openssl(os.path.join(self.d, "other"))
        r = charmi0(["build", "--openssl", other, "-o", os.path.join(pkg, "p")], cwd=pkg, env_extra=self.env)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("-L" + os.path.join(other, "lib"), self.command())
        self.assertNotIn(os.path.join(ossl, "lib"), [a[2:] for a in self.command() if a.startswith("-L")])
        r = self.build(OPENSSL_USE, name="e", env={"CHARMI_OPENSSL": ossl})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("-L" + os.path.join(ossl, "lib"), self.command())
        # a wrong `[build] openssl` is D004
        for text in ("openssl = 3", 'openssl = ""'):
            write(os.path.join(pkg, "charmi.toml"), '[package]\nname = "pkg"\n\n[build]\nstatic = true\n' + text + "\n")
            r = charmi0(["check"], cwd=pkg, env_extra=self.env)
            self.assertEqual(r.returncode, 1, r.stderr)
            self.assertIn("`build.openssl`", r.stderr)

    @slow
    def test_user_link_crypto_extern_is_checked_against_libcrypto(self):
        ossl = fake_openssl(os.path.join(self.d, "ossl"))
        prog = """@link("crypto")
extern "c" {
    fn OpenSSL_version_num() u64
    fn EVP_nonexistent_function() i32
}
pub fn main() i32 {
    // SAFETY: both are plain C calls without arguments.
    let v = unsafe { OpenSSL_version_num() }
    let w = unsafe { EVP_nonexistent_function() }
    if v == 0 { return w }
    0
}
"""
        r = self.build(prog, ["--openssl", ossl])
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertEqual(r.stderr.count("error[D012]"), 1, r.stderr)
        self.assertIn("`EVP_nonexistent_function` is not available in static builds", r.stderr)
        self.assertIn("p.charmi:4", r.stderr.replace(self.d + "/", ""))
        # without an OpenSSL entry the user's @link("crypto") is the same D012 as std's
        r = self.build(prog, name="q")
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn("error[D012]: no OpenSSL", r.stderr)

    @slow
    def test_an_openssl_directory_of_another_architecture_is_d012(self):
        # review finding (D-460): an aarch64 entry named for an x86-64 build was
        # a D012 for an unrelated `stat` at std/sys/macos.charmi
        ossl = fake_openssl(os.path.join(self.d, "ossl"))
        arch_dir = os.path.join(self.d, "ossl-a64")
        shutil.copytree(ossl, arch_dir)
        with open(os.path.join(ossl, "lib", "libcrypto.a"), "rb") as f:
            members = staticlink.ar_members(f.read())
        patched = []
        for name, body in members:
            patched.append((name, body[:18] + struct.pack("<H", 183) + body[20:]))
        with open(os.path.join(arch_dir, "lib", "libcrypto.a"), "wb") as f:
            f.write(ar_archive(patched))
        r = self.build(OPENSSL_USE, ["--openssl", arch_dir])
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertEqual(r.stderr.count("error[D012]"), 1, r.stderr)
        self.assertIn("error[D012]: the OpenSSL in `" + arch_dir + "` cannot be used for `x86_64-unknown-linux-llvm`",
                      r.stderr)
        self.assertIn("is built for aarch64, not x86_64", r.stderr)
        self.assertNotIn("not available in static builds", r.stderr)
        self.assertNotIn("-->", r.stderr)  # no source line

    @slow
    def test_a_damaged_libcrypto_archive_is_d012_naming_it(self):
        for name, data in (("garbage", b"garbage\n"), ("empty", b""), ("header", b"!<arch>\n")):
            with self.subTest(archive=name):
                ossl = fake_openssl(os.path.join(self.d, "ossl-" + name))
                with open(os.path.join(ossl, "lib", "libcrypto.a"), "wb") as f:
                    f.write(data)
                r = self.build(OPENSSL_USE, ["--openssl", ossl], name=name)
                self.assertEqual(r.returncode, 1, r.stderr)
                self.assertEqual(r.stderr.count("error[D012]"), 1, r.stderr)
                self.assertIn("libcrypto.a` is not an archive with symbols (damaged or truncated)", r.stderr)
                self.assertNotIn("not available in static builds", r.stderr)

    @slow
    def test_an_unused_crypto_import_needs_no_openssl(self):
        # review finding (D-460): only a program whose object needs libcrypto links it
        for name, text in (("aes", "import std.crypto.aes\npub fn main() i32 { 0 }\n"),
                           ("facade", "import std.crypto\nimport std.crypto.random\npub fn main() i32 { 0 }\n"),
                           ("block", '@link("crypto")\nextern "c" { fn OpenSSL_version_num() u64 }\n'
                                     'pub fn main() i32 { 0 }\n'),
                           ("item", "import crypto.rsa.RsaPublicKey\nfn f(k: RsaPublicKey) void { k.deinit() }\n"
                                    "pub fn main() i32 { 0 }\n")):
            with self.subTest(form=name):
                r = self.build(text, name=name)
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertNotIn("-lcrypto", self.command())
        # a `-lcrypto` link argument still asks for the entry
        r = self.build("import std.crypto.aes\npub fn main() i32 { 0 }\n", ["--link-arg", "-lcrypto"], name="arg")
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn("error[D012]: no OpenSSL", r.stderr)

    @slow
    def test_a_libcrypto_function_without_link_crypto_gets_the_hint(self):
        cache = os.path.join(self.d, "cache")
        entry = fake_openssl(os.path.join(cache, "openssl-3.5.9-x86_64-000000000000"))
        write(os.path.join(entry, "COMPLETE"), "ok\n")
        prog = """const X = @repr(c) struct {}
extern "c" {
    fn EVP_CIPHER_CTX_new() ?*X
}
pub fn main() i32 {
    // SAFETY: a plain C call without arguments
    let p = unsafe { EVP_CIPHER_CTX_new() }
    if p == null { return 1 }
    0
}
"""
        r = self.build(prog, env={"CHARMI_LLVM_LIBC_CACHE": cache})
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertEqual(r.stderr.count("error[D012]"), 1, r.stderr)
        self.assertIn("`EVP_CIPHER_CTX_new` is a libcrypto function: put its `extern` in an `@link(\"crypto\")` block",
                      r.stderr)
        self.assertNotIn("call `std` instead", r.stderr)
        self.assertIn("p.charmi:3", r.stderr.replace(self.d + "/", ""))

    @slow
    def test_a_symbol_an_archive_needs_is_not_blamed_on_a_same_named_extern(self):
        ossl = fake_openssl(os.path.join(self.d, "ossl"))
        obj = compile_c(self.d, "needs", "extern int charmi_absent_fn(void);\nint charmi_uses(void) "
                        "{ return charmi_absent_fn(); }\n")
        with open(os.path.join(ossl, "lib", "libcrypto.a"), "rb") as f:
            members = staticlink.ar_members(f.read())
        with open(os.path.join(ossl, "lib", "libcrypto.a"), "wb") as f:
            f.write(ar_archive(members + [("needs.o", obj)]))
        prog = OPENSSL_USE + """extern "c" {
    fn charmi_absent_fn() i32
}
"""
        r = self.build(prog, ["--openssl", ossl])
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertEqual(r.stderr.count("error[D012]"), 1, r.stderr)
        self.assertIn("`charmi_absent_fn` is not available in static builds", r.stderr)
        self.assertIn("an object or archive of the link arguments refers to it", r.stderr)
        self.assertNotIn("-->", r.stderr)

    @slow
    def test_dl_is_refused_with_its_reason(self):
        for lib, reason in (("dl", "dynamic loader"),):
            with self.subTest(lib=lib):
                src = f"""@link("{lib}")
extern "c" {{ fn puts(s: *u8) i32 }}
pub fn main() i32 {{
    // SAFETY: a NUL-terminated literal
    unsafe {{ puts("x\\x00".ptr) }}
}}
"""
                r = self.build(src, name=lib)
                self.assertEqual(r.returncode, 1, r.stderr)
                self.assertEqual(r.stderr.count("error[D012]"), 1, r.stderr)
                self.assertIn(f"`@link(\"{lib}\")` is not available in static builds", r.stderr)
                self.assertIn(reason, r.stderr)

    @slow
    def test_crypto_in_a_dynamic_build_is_untouched(self):
        # --no-static: the host's libcrypto, no OpenSSL entry asked for
        pkg = crypto_app(self.d, "d", OPENSSL_USE)
        r = charmi0(["build", "--no-static", "--emit-obj", os.path.join(self.d, "d.o")], cwd=pkg, env_extra=self.env)
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_help_documents_openssl(self):
        r = charmi0(["help", "build"])
        self.assertIn("--openssl DIR", r.stdout + r.stderr)
        self.assertIn("tools/openssl_build.py", r.stdout + r.stderr)
        r = charmi0(["build", "x.charmi", "--openssl"])
        self.assertEqual(r.returncode, 2)
        r = charmi0(["build", "x.charmi", "--openssl="])
        self.assertEqual(r.returncode, 2)


# -- with the built cache ---------------------------------------------------------------

DATA = os.path.join(REPO, "tests", "data")
# Every program that links libcrypto, each run statically with the output (and
# exit status) the corpus runner expects of the dynamic build.
def real_pair(arch: str) -> tuple[str, str]:
    libc, _ = staticlink.find_libc(arch, None)
    if libc == "":
        return "", ""
    ossl, _ = staticlink.find_openssl(arch, libc, None)
    return libc, ossl


def read_names(path: str) -> list[str]:
    with open(path, encoding="utf-8") as f:
        return [ln.strip() for ln in f if ln.strip() != "" and not ln.startswith("#")]


class RealOpensslTests(unittest.TestCase):
    """Need the LLVM-libc and OpenSSL entries of `tools/llvm_libc_build.py` and
    `tools/openssl_build.py` (ci.sh's `static` stage builds both)."""

    def pair_or_skip(self, arch: str) -> tuple[str, str]:
        if os.environ.get("CHARMI_STATIC", "") == "skip":
            self.skipTest("CHARMI_STATIC=skip: ./ci.sh runs these in its own `static` stage")
        if QUICK:
            self.skipTest("the quick tier does not run the real OpenSSL tests")
        libc, ossl = real_pair(arch)
        if ossl == "":
            if CI_MODE:
                self.fail("no LLVM-libc / OpenSSL entry for " + arch + "; ci.sh's static stage builds them")
            self.skipTest("no OpenSSL entry for " + arch + " (run `uv run python tools/openssl_build.py`)")
        return libc, ossl

    def test_the_audit_reproduces_the_recorded_lists_and_leaves_nothing_undefined(self):
        for arch in ("x86_64", "aarch64"):
            with self.subTest(arch=arch):
                libc, ossl = self.pair_or_skip(arch)
                needs, missing = ob.archives_audit(os.path.join(ossl, "lib"), libc, arch)
                self.assertEqual(missing, [])
                self.assertEqual(needs, read_names(os.path.join(DATA, "openssl_undefined_" + arch + ".txt")))
                self.assertEqual(needs, read_names(os.path.join(ossl, "UNDEFINED")))
                self.assertIn("atexit", needs)  # OPENSSL_cleanup is registered (no `no-atexit`, D-460)
                self.assertNotIn("dlopen", needs)

    def test_a_distribution_libcrypto_is_the_negative_control(self):
        dist = "/usr/lib/x86_64-linux-gnu/libcrypto.a"
        if not os.path.isfile(dist):
            self.skipTest("no distribution libcrypto.a")
        libc, ossl = self.pair_or_skip("x86_64")
        _, missing = ob.archive_audit(dist, libc, "x86_64")
        self.assertGreater(len(missing), 20)
        self.assertIn("__memcpy_chk", missing)  # glibc's fortify functions (LLVM main has __errno_location now)
        self.assertIn("__ctype_b_loc", missing)

    def test_the_headers_say_3_5_9_seed_from_getrandom_and_match_std(self):
        for arch in ("x86_64", "aarch64"):
            with self.subTest(arch=arch):
                libc, ossl = self.pair_or_skip(arch)
                inc = os.path.join(ossl, "include", "openssl")
                with open(os.path.join(inc, "opensslv.h"), encoding="utf-8") as f:
                    self.assertRegex(f.read(), r'#\s*define OPENSSL_VERSION_STR "3\.5\.9"')
                with open(os.path.join(inc, "configuration.h"), encoding="utf-8") as f:
                    self.assertEqual(staticlink.rand_seed_problem(f.read(), "configuration.h"), "")
                with open(os.path.join(ossl, "VERSION"), encoding="utf-8") as f:
                    text = f.read()
                self.assertIn("OpenSSL 3.5.9 (" + arch + ", built against LLVM-libc " + staticlink.libc_recipe(libc), text)
                self.assertTrue(os.path.isfile(os.path.join(ossl, "LICENSE.txt")))
        _, ossl = self.pair_or_skip("x86_64")
        from tests.unit.test_std_crypto import OPENSSL_SRC, extern_signatures
        with open(os.path.join(OPENSSL_SRC, "openssl.charmi"), encoding="utf-8") as fh:
            text = fh.read()
        block = text[text.index('extern "c" {'):]
        ours = extern_signatures(block[:block.index("\n}")])
        libc, _ = real_pair("x86_64")
        with tempfile.TemporaryDirectory(prefix="charmi-ossl-sig-") as tmp:
            hdr = write(os.path.join(tmp, "ossl.h"), "#include <openssl/evp.h>\n#include <openssl/err.h>\n"
                        "#include <openssl/rsa.h>\n#include <openssl/x509.h>\n#include <openssl/crypto.h>\n")
            res = subprocess.run(["clang", "-print-resource-dir"], capture_output=True, text=True)
            args = [*compiler.command(), "bindgen", hdr, "--allow", "|".join(sorted(ours)),
                    "--target", "x86_64-unknown-linux-llvm", "--clang-arg=-nostdinc",
                    "--clang-arg=-isystem" + os.path.join(res.stdout.strip(), "include"),
                    "--clang-arg=-isystem" + os.path.join(libc, "include"),
                    "--clang-arg=-I" + os.path.join(ossl, "include")]
            p = subprocess.run(args, cwd=REPO, capture_output=True, text=True, timeout=300)
            if p.returncode == 2:
                self.skipTest("no libclang: " + p.stderr.strip()[:200])
            self.assertEqual(p.returncode, 0, p.stderr)
            theirs = extern_signatures(p.stdout[p.stdout.index('extern "c" {'):])
        for name, sig in ours.items():
            self.assertIn(name, theirs, "bindgen found no `%s`" % name)
            self.assertEqual(sig, theirs[name], name)

    def check_static(self, exe: str) -> None:
        # a static-PIE, the default of `--static` (phase 7f, D-503)
        if shutil.which("readelf"):
            self.assertNotIn("INTERP", run_with_timeout(["readelf", "-l", exe]).stdout)
            self.assertIn("DYN (Position-Independent", run_with_timeout(["readelf", "-h", exe]).stdout)
        self.assertEqual(staticlink.check_static_pie(exe, "aarch64" if exe.endswith("aarch64") else "x86_64"), "")
        if shutil.which("file"):
            self.assertIn("static-pie linked", run_with_timeout(["file", exe]).stdout)

    def run_program(self, arch: str, prog: str, tmp: str) -> None:
        from tests.run_tests import parse_expectations
        is_package = os.path.isdir(os.path.join(REPO, prog))  # a package test: its directives are in src/main.charmi
        with open(os.path.join(REPO, prog, "src", "main.charmi") if is_package else os.path.join(REPO, prog),
                  encoding="utf-8") as f:
            exp = parse_expectations(f.read())
        exe = os.path.join(tmp, os.path.basename(prog) + "-" + arch)
        env: dict[str, str] = {}
        triple = arch + "-unknown-linux-llvm"
        argv_run = [exe]
        if arch == "aarch64":
            z = shutil.which("zig")
            if z is None:
                self.skipTest("no zig to link AArch64 (CC=zig cc -target aarch64-linux-none)")
            if not can_run_aarch64():
                self.skipTest("no qemu-aarch64")
            env["CC"] = z + " cc -target aarch64-linux-none"
            q = shutil.which("qemu-aarch64")
            argv_run = [q, exe] if q else [exe]
        if is_package:
            r = charmi0(["build", "--target", triple, "-o", exe], cwd=os.path.join(REPO, prog), env_extra=env)
        else:
            r = charmi0(["build", os.path.join(REPO, prog), "--target", triple, "-o", exe], env_extra=env)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.check_static(exe)
        p = run_with_timeout(argv_run + exp.run_args, 180)
        self.assertEqual(p.returncode, exp.exit_code, p.stdout + p.stderr)
        if exp.output is not None:
            self.assertEqual(p.stdout, exp.output, p.stderr)

    def test_programs_x86_64(self):
        self.pair_or_skip("x86_64")
        with tempfile.TemporaryDirectory(prefix="charmi-ossl-real-") as tmp:
            for prog in OPENSSL_PROGRAMS:
                with self.subTest(prog=prog):
                    self.run_program("x86_64", prog, tmp)

    def test_programs_aarch64(self):
        self.pair_or_skip("aarch64")
        with tempfile.TemporaryDirectory(prefix="charmi-ossl-real-") as tmp:
            for prog in OPENSSL_PROGRAMS:
                with self.subTest(prog=prog):
                    self.run_program("aarch64", prog, tmp)

    def test_the_executable_with_openssl_is_deterministic(self):
        self.pair_or_skip("x86_64")
        with tempfile.TemporaryDirectory(prefix="charmi-ossl-det-") as tmp:
            sums = []
            for k in range(2):
                exe = os.path.join(tmp, f"c{k}")
                r = charmi0(["build", "--static", "-o", exe, "--no-cache"], cwd=os.path.join(REPO, "examples", "packages", "crypto_rsa"),
                            env_extra={"PYTHONHASHSEED": str(k + 1)})
                self.assertEqual(r.returncode, 0, r.stderr)
                with open(exe, "rb") as f:
                    sums.append(f.read())
            self.assertEqual(sums[0], sums[1])

    def test_a_program_without_crypto_stays_small(self):
        self.pair_or_skip("x86_64")
        with tempfile.TemporaryDirectory(prefix="charmi-ossl-size-") as tmp:
            exe = os.path.join(tmp, "hello")
            r = charmi0(["build", os.path.join(REPO, "examples", "01_hello.charmi"), "--static", "-O2", "-o", exe])
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertLess(os.path.getsize(exe), 1024 * 1024)  # libcrypto is linked only when std.crypto.aes / rsa is
            exe2 = os.path.join(tmp, "random")
            r = charmi0(["build", os.path.join(REPO, "tests", "run", "std_crypto_random.charmi"), "--static", "-O2",
                         "-o", exe2])
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertLess(os.path.getsize(exe2), 1024 * 1024)

    def test_the_objects_link_as_static_pie(self):
        # item 9(b): libcrypto is position-independent.  A C program compiled
        # with -fPIE and linked with it as `-static-pie` (the same crt files
        # and libraries as a static link) has only *_RELATIVE relocations of
        # data and no text relocation; running it is the PIE slice's job
        # (LLVM-libc's crt1.o does not self-relocate).
        if not (shutil.which("readelf") and shutil.which("clang")):
            self.skipTest("no readelf or clang")
        resource = subprocess.run(["clang", "-print-resource-dir"], capture_output=True, text=True).stdout.strip()
        for arch in ("x86_64", "aarch64"):
            with self.subTest(arch=arch):
                libc, ossl = self.pair_or_skip(arch)
                relative = {"x86_64": "R_X86_64_RELATIVE", "aarch64": "R_AARCH64_RELATIVE"}[arch]
                zig = shutil.which("zig")
                if arch == "aarch64" and zig is None:
                    self.skipTest("no zig to link AArch64")
                with tempfile.TemporaryDirectory(prefix="charmi-ossl-pie-") as tmp:
                    c = write(os.path.join(tmp, "p.c"), PIE_PROGRAM)
                    obj = os.path.join(tmp, "p.o")
                    cc = subprocess.run(["clang", "--target=" + arch + "-unknown-linux-llvm", "-O1", "-fPIE", "-nostdinc",
                                         "-isystem" + os.path.join(resource, "include"),
                                         "-isystem" + os.path.join(libc, "include"),
                                         "-isystem" + os.path.join(ossl, "include"), "-c", c, "-o", obj],
                                        capture_output=True, text=True, timeout=300)
                    self.assertEqual(cc.returncode, 0, cc.stderr)
                    lib = os.path.join(libc, "lib")
                    driver = [zig, "cc", "-target", "aarch64-linux-none"] if arch == "aarch64" else \
                        ["clang", "--target=x86_64-unknown-linux-llvm", "-Wl,-z,text"]
                    exe = os.path.join(tmp, "pie")
                    # zig cc reads `-static-pie` as a static non-PIE link
                    pie = ["-static", "-pie"] if arch == "aarch64" else ["-static-pie"]
                    cmd = driver + pie + ["-nostdlib", "-nostartfiles", "-o", exe,
                                    os.path.join(lib, "crt1.o"), os.path.join(lib, "crti.o"), obj,
                                    "-L" + os.path.join(ossl, "lib"), "-lcrypto", os.path.join(lib, "libc.a"),
                                    os.path.join(lib, "libm.a"), os.path.join(lib, staticlink.builtins_name(arch)),
                                    os.path.join(lib, "crtn.o")]
                    link = run_with_timeout(cmd, 300)
                    self.assertEqual(link.returncode, 0, link.stderr)
                    dyn = run_with_timeout(["readelf", "-d", exe]).stdout
                    self.assertNotIn("TEXTREL", dyn)
                    self.assertRegex(dyn, r"FLAGS_1.*PIE")
                    rel = run_with_timeout(["readelf", "-rW", exe]).stdout
                    kinds = set(re.findall(r"\b(R_[A-Z0-9_]+)\b", rel))
                    self.assertEqual(kinds, {relative}, kinds)
                    count = len(re.findall(relative, rel))
                    self.assertGreater(count, 1000)
                    sys.stderr.write(f"[openssl pie: {arch} {count} {relative}]\n")


# Pulls in the default provider's algorithm tables (and so most of libcrypto).
PIE_PROGRAM = """#include <openssl/evp.h>
#include <openssl/rsa.h>
#include <openssl/rand.h>
#include <openssl/err.h>
int main(void) {
  EVP_CIPHER_CTX *c = EVP_CIPHER_CTX_new();
  unsigned char key[32] = {1}, iv[16] = {2};
  EVP_CipherInit_ex(c, EVP_aes_256_gcm(), 0, key, iv, 1);
  EVP_CIPHER_CTX_free(c);
  EVP_PKEY_CTX *k = EVP_PKEY_CTX_new_id(EVP_PKEY_RSA, 0);
  EVP_PKEY_keygen_init(k);
  EVP_PKEY_free(0);
  EVP_PKEY_CTX_free(k);
  RAND_bytes(key, 8);
  ERR_clear_error();
  return 0;
}
"""
