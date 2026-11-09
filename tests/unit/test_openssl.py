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
*libcrypto.a*) cp "$FAKE_ARCHIVE" libcrypto.a ;;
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
        self.assertEqual(self.lines(".make"), ["-j 3 build_generated", "-j 3 libcrypto.a"])
        for f in ("lib/libcrypto.a", "include/openssl/aes.h", "include/openssl/opensslv.h",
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


def fake_openssl(path: str) -> str:
    """An OpenSSL directory whose libcrypto.a defines every function of
    std/crypto/openssl.charmi as an empty one."""
    names: list[str] = []
    with open(os.path.join(REPO, "std", "crypto", "openssl.charmi"), encoding="utf-8") as f:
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
    write(os.path.join(path, "VERSION"), "OpenSSL 3.5.9 (x86_64, built against LLVM-libc fake, recipe 0)\n")
    return path


AES_USE = """import std.crypto.aes
const KEY: [16]u8 = [1u8] ** 16
const IV: [16]u8 = [2u8] ** 16
fn run() aes.CryptoError!void {
    var c = aes.Aes128Cfb8.encryptor(&KEY, &IV)?
    c.deinit()
    Ok({})
}
pub fn main() i32 {
    match run() {
        Ok(_) => 0,
        Err(_) => 1,
    }
}
"""
ITEM_USE = """import std.crypto.rsa.RsaPublicKey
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
MACRO_USE = """import std.crypto.aes
const KEY: [16]u8 = [1u8] ** 16
const IV: [16]u8 = [2u8] ** 16
fn make_cipher(comptime ok: Ast(.Expr)) Tokens {
    quote {
        var c = aes.Aes128Cfb8.encryptor(&KEY, &IV)?
        c.deinit()
        $ok = true
    }
}
fn run() aes.CryptoError!bool {
    var ok = false
    make_cipher({ ok })
    Ok(ok)
}
pub fn main() i32 {
    match run() {
        Ok(_) => 0,
        Err(_) => 1,
    }
}
"""


class LinkTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="charmi-ossl-link-")
        self.addCleanup(self.tmp.cleanup)
        self.d = self.tmp.name
        self.cc = make_fake_cc(self.d)
        self.log = os.path.join(self.d, "cc.log")
        self.libc = make_fake_libc(os.path.join(self.d, "libc"))
        self.env = {"CC": self.cc, "FAKE_CC_LOG": self.log, "CHARMI0_OPENSSL": "", "CHARMI0_LLVM_LIBC_CACHE": "",
                    "XDG_CACHE_HOME": os.path.join(self.d, "xdg")}

    def command(self) -> list[str]:
        with open(self.log, encoding="utf-8") as f:
            return f.read().split("\n")[:-1]

    def build(self, text: str, extra: list[str] | None = None, name: str = "p", env: dict[str, str] | None = None):
        src = write(os.path.join(self.d, name + ".charmi"), text)
        e = dict(self.env)
        if env is not None:
            e.update(env)
        return charmi0(["build", src, "--static", "--llvm-libc", self.libc, "-o", os.path.join(self.d, name + ".out")]
                       + (extra or []), env_extra=e)


    def test_the_link_line_of_a_program_using_openssl(self):
        ossl = fake_openssl(os.path.join(self.d, "ossl"))
        r = self.build(AES_USE, ["--openssl", ossl])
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
        for name, text in (("module", AES_USE), ("item", ITEM_USE), ("macro", MACRO_USE)):
            with self.subTest(form=name):
                r = self.build(text, name=name)
                self.assertEqual(r.returncode, 1, r.stderr)
                self.assertEqual(r.stderr.count("error[D012]"), 1, r.stderr)
                self.assertIn("error[D012]: no OpenSSL for `x86_64-unknown-linux-llvm`", r.stderr)
                self.assertIn("tools/openssl_build.py", r.stderr)
                self.assertIn("--openssl DIR", r.stderr)
                self.assertNotIn("not available in static builds", r.stderr)  # no cascade
                self.assertNotIn("$", r.stderr.replace("`$CHARMI0_OPENSSL`", ""))

    @slow
    def test_a_named_directory_that_is_no_openssl_is_d012(self):
        r = self.build(AES_USE, ["--openssl", os.path.join(self.d, "nowhere")])
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn("error[D012]: no OpenSSL", r.stderr)
        self.assertIn("is not a directory", r.stderr)

    @slow
    def test_openssl_from_manifest_and_environment(self):
        ossl = fake_openssl(os.path.join(self.d, "ossl"))
        pkg = os.path.join(self.d, "pkg")
        write(os.path.join(pkg, "charmi.toml"),
              '[package]\nname = "pkg"\n\n[build]\nstatic = true\nllvm-libc = "' + self.libc + '"\nopenssl = "../ossl"\n')
        write(os.path.join(pkg, "src", "main.charmi"), AES_USE)
        r = charmi0(["build", "-o", os.path.join(pkg, "p")], cwd=pkg, env_extra=self.env)
        self.assertEqual(r.returncode, 0, r.stderr)
        dirs = [os.path.realpath(os.path.join(pkg, a[2:])) for a in self.command() if a.startswith("-L")]
        self.assertIn(os.path.realpath(os.path.join(ossl, "lib")), dirs)
        # the flag wins over the manifest; `$CHARMI0_OPENSSL` is below the manifest
        other = fake_openssl(os.path.join(self.d, "other"))
        r = charmi0(["build", "--openssl", other, "-o", os.path.join(pkg, "p")], cwd=pkg, env_extra=self.env)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("-L" + os.path.join(other, "lib"), self.command())
        self.assertNotIn(os.path.join(ossl, "lib"), [a[2:] for a in self.command() if a.startswith("-L")])
        r = self.build(AES_USE, name="e", env={"CHARMI0_OPENSSL": ossl})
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
    def test_a_damaged_libcrypto_archive_is_d012_naming_it(self):
        for name, data in (("garbage", b"garbage\n"), ("empty", b""), ("header", b"!<arch>\n")):
            with self.subTest(archive=name):
                ossl = fake_openssl(os.path.join(self.d, "ossl-" + name))
                with open(os.path.join(ossl, "lib", "libcrypto.a"), "wb") as f:
                    f.write(data)
                r = self.build(AES_USE, ["--openssl", ossl], name=name)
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
                           ("item", "import std.crypto.rsa.RsaPublicKey\nfn f(k: RsaPublicKey) void { k.deinit() }\n"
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
        r = self.build(prog, env={"CHARMI0_LLVM_LIBC_CACHE": cache})
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertEqual(r.stderr.count("error[D012]"), 1, r.stderr)
        self.assertIn("`EVP_CIPHER_CTX_new` is a libcrypto function: put its `extern` in an `@link(\"crypto\")` block",
                      r.stderr)
        self.assertNotIn("call `std` instead", r.stderr)
        self.assertIn("p.charmi:3", r.stderr.replace(self.d + "/", ""))


    @slow
    def test_ssl_and_dl_are_refused_with_their_reasons(self):
        for lib, reason in (("ssl", "libssl is not built"), ("dl", "dynamic loader")):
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
        src = write(os.path.join(self.d, "d.charmi"), AES_USE)
        r = charmi0(["build", src, "--no-static", "--emit-obj", os.path.join(self.d, "d.o")], env_extra=self.env)
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_help_documents_openssl(self):
        r = charmi0(["--help"])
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


def read_names(path: str) -> list[str]:
    with open(path, encoding="utf-8") as f:
        return [ln.strip() for ln in f if ln.strip() != "" and not ln.startswith("#")]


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
