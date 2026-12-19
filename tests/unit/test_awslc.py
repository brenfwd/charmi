"""std.awslc: the vendored aws-lc, built by tools/awslc_build.py.

* Always run: the pin (version, sha256, URL), the recipe hash and the entry name.
* The package tests/awslc (known-answer tests of the raw bindings) is built ``--static`` with no
  other flag (charmi links the aws-lc entry of the LLVM-libc cache; a missing one fails with the
  ``tools/awslc_build.py`` command) and run, and its test binary has no DT_NEEDED entry, so no
  dynamic libcrypto or libssl.
* std/awslc.charmi is current: tools/gen_std_awslc.sh into a temporary file equals it
  (``CHARMI_AWSLC_REGEN=1``, with the source tree of the build cache).
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
for p in (ROOT, os.path.join(ROOT, "tools")):
    if p not in sys.path:
        sys.path.insert(0, p)

import awslc_build  # noqa: E402
import deps  # noqa: E402
from tests.unit.gaps import gap
from tests import compiler  # noqa: E402

TIMEOUT = 900


def run(cmd: list[str], **kw) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=TIMEOUT, **kw)


class CmakeSystemTests(unittest.TestCase):
    """The host build is native: naming Linux there made aws-lc add -D_XOPEN_SOURCE=700 on macOS,
    hiding CLOCK_UPTIME_RAW from jitterentropy (2026-11-17)."""

    def system_names(self, arch: str) -> list[str]:
        return [a for a in awslc_build.option_args(arch) if a.startswith("-DCMAKE_SYSTEM_NAME=")]

    def test_host_and_wasm32_leave_the_system_to_cmake(self):
        self.assertEqual(self.system_names(awslc_build.HOST), [])
        self.assertEqual(self.system_names(awslc_build.WASM32), [])

    def test_cross_builds_name_linux(self):
        cross = [a for a in awslc_build.TRIPLE if a not in (awslc_build.HOST, awslc_build.WASM32)]
        self.assertTrue(cross)
        for arch in cross:
            self.assertEqual(self.system_names(arch), ["-DCMAKE_SYSTEM_NAME=Linux"])


class PathMapTests(unittest.TestCase):
    """The archives name no builder's directory: aws-lc's assertions keep ``__FILE__``, and the wasm seed held the
    builder's home directory through them (2026-12-11)."""

    SRC = "/home/someone/.cache/charmi/deps/aws-lc-0/tree/aws-lc"
    BUILD = "/home/someone/.cache/llvm-libc/awslc.build/aws-lc"

    def flag_args(self, arch: str) -> list[str]:
        with mock.patch.object(awslc_build.llvm_libc_wasm_build, "find_archiver", lambda name: "/bin/" + name), \
                mock.patch.object(awslc_build, "perl_available", lambda: True):
            args = awslc_build.cmake_args(arch, self.SRC, self.BUILD, "/libc", "/rt", "/bin/ninja", "/cxx")
        return [a for a in args if a.startswith("-DCMAKE_") and a.split("=")[0].endswith("_FLAGS")]

    def test_every_compile_maps_the_source_and_build_trees(self):
        for arch in list(awslc_build.TRIPLE) + [awslc_build.HOST, awslc_build.WASM32]:
            flags = self.flag_args(arch)
            self.assertTrue(flags, arch)
            for a in flags:
                self.assertIn("-ffile-prefix-map=" + self.SRC + "=aws-lc-" + awslc_build.AWSLC_VERSION, a)
                self.assertIn("-ffile-prefix-map=" + self.BUILD + "=aws-lc-build", a)

    def test_the_cache_key_changes_with_the_map(self):
        self.assertIn(awslc_build.ob.PATH_MAP_RECIPE, awslc_build.recipe_text("x86_64", "a", "clang 21"))


class PinTests(unittest.TestCase):
    def test_a_wrong_checksum_fails_closed(self):
        with tempfile.TemporaryDirectory(prefix="charmi-deps-") as tmp:
            blob = os.path.join(tmp, "x.tar.gz")
            with open(blob, "wb") as f:
                f.write(b"not what was pinned")
            table = {"x": {"version": "1", "url": "file://" + blob, "sha256": "0" * 64}}
            with self.assertRaises(SystemExit) as caught:
                deps.fetch("x", table, os.path.join(tmp, "cache"))
            self.assertIn("refusing to unpack", str(caught.exception))
            self.assertEqual(os.listdir(os.path.join(tmp, "cache", "x-" + "0" * 12)), [])

    def test_every_manifest_entry_is_well_formed(self):
        for name, d in deps.primary(deps.manifest()).items():
            # A `fetch = "git"` table (the [llvm] pin) names a repo and commit instead of an archive url.
            url = d["repo"] if d.get("fetch") == "git" else d["url"]
            self.assertTrue(url.startswith("https://"), name)

    def test_the_pin_is_a_checked_release(self):
        self.assertRegex(awslc_build.AWSLC_VERSION, r"^\d+\.\d+\.\d+$")
        self.assertRegex(awslc_build.TARBALL_SHA256, r"^[0-9a-f]{64}$")
        self.assertTrue(awslc_build.TARBALL_URL.startswith("https://github.com/aws/aws-lc/archive/refs/tags/v"))
        self.assertIn(awslc_build.AWSLC_VERSION, awslc_build.TARBALL_URL)

    def test_the_options_are_static_libcrypto_without_go_or_tests(self):
        opts = dict(awslc_build.OPTIONS)
        self.assertEqual(opts["BUILD_SHARED_LIBS"], "OFF")
        self.assertEqual(opts["BUILD_LIBSSL"], "ON")
        self.assertEqual(opts["BUILD_TESTING"], "OFF")
        self.assertEqual(opts["DISABLE_GO"], "ON")

    def test_the_recipe_names_the_libc_and_the_compiler(self):
        a = awslc_build.recipe_hash("x86_64", "aaaaaaaaaaaa", "clang 21")
        self.assertNotEqual(a, awslc_build.recipe_hash("x86_64", "bbbbbbbbbbbb", "clang 21"))
        self.assertNotEqual(a, awslc_build.recipe_hash("aarch64", "aaaaaaaaaaaa", "clang 21"))
        self.assertIn(awslc_build.llvm_libc_build.LLVM_COMMIT, awslc_build.recipe_text("x86_64", "a", "clang 21"))
        self.assertTrue(awslc_build.entry_name("x86_64", a).startswith("awslc-" + awslc_build.AWSLC_VERSION + "-x86_64-"))

    def test_libssl_needs_no_cxx_runtime(self):
        self.assertIn("-fno-exceptions", awslc_build.CXX_ONLY_FLAGS)
        self.assertIn("-fno-rtti", awslc_build.CXX_ONLY_FLAGS)
        self.assertEqual(dict(awslc_build.LIBCXX_OPTIONS)["RUNTIMES_USE_LIBC"], "llvm-libc")


@unittest.skipUnless(sys.platform.startswith("linux"), "static executables are Linux-only")
class SmokeTests(unittest.TestCase):
    @gap("compiler/src/cli/TODO.md", "`--static`, `--no-static`: static linking flags")
    def test_known_answers_and_no_dynamic_libcrypto(self):
        with tempfile.TemporaryDirectory(prefix="charmi-awslc-") as tmp:
            exe = os.path.join(tmp, "smoke")
            args = ["--static"]  # charmi finds the aws-lc and LLVM-libc entries itself
            pkg = os.path.join(ROOT, "tests", "awslc")
            built = run(compiler.command() + ["build"] + args + ["-o", exe], cwd=pkg)
            self.assertEqual(built.returncode, 0, built.stdout + built.stderr)
            tests = run(compiler.command() + ["test"] + args, cwd=pkg)
            self.assertEqual(tests.returncode, 0, tests.stdout + tests.stderr)
            self.assertIn("0 failed", tests.stdout)
            self.assertNotIn(" 0 passed", tests.stdout)
            ran = run([exe])
            self.assertEqual(ran.returncode, 0, "the TLS 1.3 handshake failed at step " + str(ran.returncode))
            dyn = run(["readelf", "-d", exe]).stdout
            self.assertNotIn("(NEEDED)", dyn)
            self.assertNotRegex(dyn, r"lib(crypto|ssl)")
            interp = run(["readelf", "-l", exe]).stdout
            self.assertNotIn("INTERP", interp)
            self.assertIn("SSL_do_handshake", run(["nm", exe]).stdout)  # a TLS program links libssl

    @gap("compiler/src/cli/TODO.md", "`--static`, `--no-static`: static linking flags")
    def test_a_hashing_program_does_not_link_libssl(self):
        # std.crypto without std.awslc.ssl (std.crypto.tls): no `-lssl`, no libssl objects in the binary.
        source = (
            "import std.crypto.algo\nimport std.crypto.hash\n\n"
            "pub fn main() i32 {\n    let d = hash.digest(algo.HashAlgo.Sha256, \"abc\")\n    if d.as_bytes()[0] == 0xba { 0 } else { 1 }\n}\n"
        )
        with tempfile.TemporaryDirectory(prefix="charmi-awslc-hash-") as tmp:
            src, exe = os.path.join(tmp, "hashing.charmi"), os.path.join(tmp, "hashing")
            with open(src, "w") as f:
                f.write(source)
            built = run(compiler.command() + ["build", "--static", src, "-o", exe], cwd=tmp)
            self.assertEqual(built.returncode, 0, built.stdout + built.stderr)
            self.assertEqual(run([exe]).returncode, 0)
            symbols = run(["nm", exe]).stdout
            self.assertIn("SHA256_Init", symbols)
            self.assertNotRegex(symbols, r"\sSSL_")  # not OPENSSL_*


@unittest.skipUnless(os.environ.get("CHARMI_AWSLC_REGEN") == "1", "needs the downloaded aws-lc source tree")
class RegenTests(unittest.TestCase):
    def test_the_committed_bindings_are_current(self):
        with tempfile.TemporaryDirectory(prefix="charmi-awslc-gen-") as tmp:
            out = os.path.join(tmp, "awslc.charmi")
            r = run(["sh", os.path.join(ROOT, "tools", "gen_std_awslc.sh"), out], cwd=ROOT)
            self.assertEqual(r.returncode, 0, r.stderr)
            with open(out, encoding="utf-8") as a, open(os.path.join(ROOT, "std", "awslc.charmi"), encoding="utf-8") as b:
                self.assertEqual(a.read(), b.read())


if __name__ == "__main__":
    unittest.main()
