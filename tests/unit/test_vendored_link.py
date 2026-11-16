"""std's vendored dependencies link with no flags (docs/internals.md "Vendored dependencies").

tests/vendored/main.charmi imports std.db.sqlite (SQLite) and std.awslc / std.crypto (aws-lc).  charmc finds
their static archives in the LLVM-libc cache itself: a `--static` build for x86_64 and for aarch64 runs (aarch64
under qemu-aarch64 when present) and has no NEEDED entry; a dynamic build needs neither libsqlite3 nor libcrypto.
A missing entry is charmc's D012 naming the build command: a failure, never a skip.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from tests import compiler  # noqa: E402

PROGRAM = os.path.join(ROOT, "tests", "vendored", "main.charmi")
TIMEOUT = 900
RUN_TIMEOUT = 60


def run(cmd: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=TIMEOUT, cwd=ROOT)


@unittest.skipUnless(sys.platform.startswith("linux"), "static executables are Linux-only")
class VendoredLinkTests(unittest.TestCase):
    def build(self, tmp: str, name: str, *flags: str) -> str:
        exe = os.path.join(tmp, name)
        built = run(compiler.command() + ["build", PROGRAM, "--stdlib", os.path.join(ROOT, "std"), *flags, "-o", exe])
        self.assertEqual(built.returncode, 0, built.stdout + built.stderr)
        return exe

    def needed(self, exe: str) -> str:
        return "\n".join(line for line in run(["readelf", "-d", exe]).stdout.splitlines() if "(NEEDED)" in line)

    def test_static_x86_64_runs_with_no_needed_entry(self):
        with tempfile.TemporaryDirectory(prefix="charmi-vendored-") as tmp:
            exe = self.build(tmp, "x86_64", "--static", "--target", "x86_64-linux")
            self.assertEqual(self.needed(exe), "")
            self.assertEqual(subprocess.run([exe], timeout=RUN_TIMEOUT).returncode, 0)

    def test_static_aarch64_cross_build(self):
        with tempfile.TemporaryDirectory(prefix="charmi-vendored-") as tmp:
            exe = self.build(tmp, "aarch64", "--static", "--target", "aarch64-linux")
            self.assertEqual(self.needed(exe), "")
            qemu = shutil.which("qemu-aarch64")
            if qemu:
                self.assertEqual(subprocess.run([qemu, exe], timeout=RUN_TIMEOUT).returncode, 0)

    def test_dynamic_links_neither_libsqlite3_nor_libcrypto(self):
        with tempfile.TemporaryDirectory(prefix="charmi-vendored-") as tmp:
            exe = self.build(tmp, "dynamic")
            self.assertNotRegex(self.needed(exe), r"lib(sqlite3|crypto|ssl)")
            self.assertEqual(subprocess.run([exe], timeout=RUN_TIMEOUT).returncode, 0)

    def test_a_missing_entry_names_the_command_that_builds_it(self):
        with tempfile.TemporaryDirectory(prefix="charmi-vendored-") as tmp:
            cmd = compiler.command() + ["build", PROGRAM, "--stdlib", os.path.join(ROOT, "std"), "-o",
                                        os.path.join(tmp, "x")]
            env = dict(os.environ, CHARMI_LLVM_LIBC_CACHE=os.path.join(tmp, "empty-cache"))
            r = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=TIMEOUT,
                               cwd=ROOT, env=env)
            self.assertNotEqual(r.returncode, 0)
            self.assertIn("D012", r.stdout + r.stderr)
            self.assertRegex(r.stdout + r.stderr, r"uv run python tools/(sqlite|awslc)_build\.py --host")


    def build_in_cache(self, cache: str, *flags: str) -> str:
        """charmc build of the vendored program against a hand-made cache root; its output."""
        with tempfile.TemporaryDirectory(prefix="charmi-vendored-") as tmp:
            cmd = compiler.command() + ["build", PROGRAM, "--stdlib", os.path.join(ROOT, "std"), *flags, "-o",
                                        os.path.join(tmp, "x")]
            env = dict(os.environ, CHARMI_LLVM_LIBC_CACHE=cache)
            r = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=TIMEOUT,
                               cwd=ROOT, env=env)
        return r.stdout + r.stderr

    def entry(self, cache: str, name: str, *files: str) -> None:
        for f in ("COMPLETE", *files):
            os.makedirs(os.path.dirname(os.path.join(cache, name, f)), exist_ok=True)
            open(os.path.join(cache, name, f), "w").close()

    def awslc_entry(self, cache: str) -> None:
        self.entry(cache, "awslc-1-host-system", "lib/libcrypto.a", "lib/libssl.a", "include/openssl/opensslv.h")

    def test_an_entry_without_its_archive_is_not_accepted(self):
        with tempfile.TemporaryDirectory(prefix="charmi-vendored-") as cache:
            self.awslc_entry(cache)
            self.entry(cache, "sqlite-1-host-system")  # COMPLETE alone
            self.assertIn("libsqlite3.a", self.build_in_cache(cache))

    def test_an_entry_is_matched_by_its_target_field(self):
        with tempfile.TemporaryDirectory(prefix="charmi-vendored-") as cache:
            # "-host-" occurs in the name, but the target field is "1"
            self.awslc_entry(cache)
            self.entry(cache, "sqlite-host-1-system", "lib/libsqlite3.a")
            self.assertIn("vendored `libsqlite3.a`", self.build_in_cache(cache))

    def test_a_cross_or_wasi_dynamic_link_does_not_look_for_the_host_entry(self):
        with tempfile.TemporaryDirectory(prefix="charmi-vendored-") as cache:
            for target in ("wasm32-wasi",):
                self.assertNotIn("vendored `libsqlite3.a`", self.build_in_cache(cache, "--target", target))

    def test_the_message_names_the_host_triple_and_builder(self):
        with tempfile.TemporaryDirectory(prefix="charmi-vendored-") as cache:
            out = self.build_in_cache(cache)
            self.assertRegex(out, r"vendored `lib(sqlite3|crypto)\.a` for `host` \(\w+-")
            self.assertRegex(out, r"tools/(sqlite|awslc)_build\.py --host")


if __name__ == "__main__":
    unittest.main()