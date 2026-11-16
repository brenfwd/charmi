"""std.awslc (decision awslc-vendor): the vendored aws-lc, built by tools/awslc_build.py.

* Always run: the pin (version, sha256, URL), the recipe hash and the entry name.
* With an aws-lc entry (``$CHARMI_AWSLC_ENTRY``, else the newest ``build/awslc/awslc-*-x86_64-*``
  with COMPLETE; skipped without one, ``./x run -- uv run python tools/awslc_build.py`` makes it)
  and an LLVM-libc entry: the package tests/awslc (known-answer tests of the raw bindings and a
  TLS 1.3 handshake through libssl) is built ``--static`` against it and run; its binary, which
  runs the handshake, has no DT_NEEDED entry and no INTERP, so no dynamic libcrypto or libssl.
* std/awslc.charmi is current: tools/gen_std_awslc.sh into a temporary file equals it
  (``CHARMI_AWSLC_REGEN=1``, with the source tree of the build cache).
"""

from __future__ import annotations

import glob
import os
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
for p in (ROOT, os.path.join(ROOT, "tools")):
    if p not in sys.path:
        sys.path.insert(0, p)

import awslc_build  # noqa: E402
import deps  # noqa: E402
import staticlink  # noqa: E402
from tests import compiler  # noqa: E402

TIMEOUT = 900


def x86_entry() -> str:
    env = os.environ.get("CHARMI_AWSLC_ENTRY", "")
    if env:
        return env
    found = sorted(glob.glob(os.path.join(awslc_build.cache_root(), "awslc-*-x86_64-*", "COMPLETE")), key=os.path.getmtime)
    return os.path.dirname(found[-1]) if found else ""


def run(cmd: list[str], **kw) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=TIMEOUT, **kw)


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
        for name, d in deps.manifest().items():
            self.assertTrue(d["url"].startswith("https://"), name)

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
    def setUp(self):
        self.entry = x86_entry()
        if not self.entry:
            self.skipTest("no aws-lc entry: ./x run -- uv run python tools/awslc_build.py --arch x86_64")
        self.libc, why = staticlink.find_libc("x86_64", None)
        if not self.libc:
            self.skipTest("no LLVM-libc: " + why)

    def test_known_answers_and_no_dynamic_libcrypto(self):
        with tempfile.TemporaryDirectory(prefix="charmi-awslc-") as tmp:
            exe = os.path.join(tmp, "smoke")
            args = ["--static", "--openssl", self.entry, "--llvm-libc", self.libc]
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
