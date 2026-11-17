"""std's vendored dependencies link with no flags (docs/internals.md "Vendored dependencies").

tests/vendored/main.charmi imports std.db.sqlite (SQLite) and std.awslc / std.crypto (aws-lc).  charmc finds
their static archives in the LLVM-libc cache itself: a `--static` build for x86_64 and for aarch64 runs (aarch64
under qemu-aarch64 when present) and has no NEEDED entry; a dynamic build needs neither libsqlite3 nor libcrypto.
A missing LLVM-libc or vendored archive is charmc's D012 naming the build command: a failure, never a skip.
(The `host` entries serve a dynamic link, which only macOS has: Linux builds are static.)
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
from tests.unit.test_static import real_libc  # noqa: E402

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

    def build_in_cache(self, cache: str, *flags: str) -> str:
        """charmc build of the vendored program against a hand-made cache root; its output."""
        with tempfile.TemporaryDirectory(prefix="charmi-vendored-") as tmp:
            cmd = compiler.command() + ["build", PROGRAM, "--stdlib", os.path.join(ROOT, "std"), *flags, "-o",
                                        os.path.join(tmp, "x")]
            env = dict(os.environ, CHARMI_LLVM_LIBC_CACHE=cache)
            r = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=TIMEOUT,
                               cwd=ROOT, env=env)
        return r.stdout + r.stderr

    def link_libc_entries(self, cache: str) -> None:
        """A cache root holding the real LLVM-libc entries for x86_64 and no vendored archive."""
        libc = real_libc("x86_64")
        if libc is None:
            self.skipTest("no LLVM-libc for x86_64")
        root = os.path.dirname(libc)
        for name in os.listdir(root):
            if "-x86_64-" in name and os.path.isfile(os.path.join(root, name, "lib", "libc.a")):
                os.symlink(os.path.join(root, name), os.path.join(cache, name))

    def test_a_missing_libc_names_the_command_that_builds_it(self):
        with tempfile.TemporaryDirectory(prefix="charmi-vendored-") as cache:
            out = self.build_in_cache(cache)
            self.assertIn("error[D012]: no LLVM-libc for `x86_64-unknown-linux-llvm`", out)
            self.assertIn("uv run python tools/llvm_libc_build.py", out)

    def test_a_missing_archive_names_the_arch_and_builder(self):
        with tempfile.TemporaryDirectory(prefix="charmi-vendored-") as cache:
            self.link_libc_entries(cache)
            out = self.build_in_cache(cache)
            self.assertRegex(out, r"error\[D012\]: no vendored `lib(sqlite3|crypto)\.a` for `x86_64`")
            self.assertRegex(out, r"uv run python tools/(sqlite|awslc)_build\.py --arch x86_64")

    def test_a_cross_or_wasi_dynamic_link_does_not_look_for_the_host_entry(self):
        with tempfile.TemporaryDirectory(prefix="charmi-vendored-") as cache:
            for target in ("wasm32-wasi",):
                self.assertNotIn("vendored `libsqlite3.a`", self.build_in_cache(cache, "--target", target))


if __name__ == "__main__":
    unittest.main()