"""std's vendored dependencies link with no flags.

tests/vendored/main.charmi imports std.db.sqlite (SQLite) and std.awslc / std.crypto (aws-lc).  charmi finds
their static archives in the LLVM-libc cache itself: a `--static` build for x86_64 and for aarch64 runs (aarch64
under qemu-aarch64 when present) and has no NEEDED entry; a dynamic build needs neither libsqlite3 nor libcrypto.
A missing LLVM-libc or vendored archive is charmi's F0202 naming the build command: a failure, never a skip.
(The `host` entries serve a dynamic link, which only macOS has: Linux builds are static.)
"""

from __future__ import annotations

import fcntl
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
for p in (ROOT, os.path.join(ROOT, "tools")):
    if p not in sys.path:
        sys.path.insert(0, p)

import cdep_build  # noqa: E402
from tests.unit.gaps import gap
from tests import compiler  # noqa: E402
from tests.unit.test_static import real_libc  # noqa: E402

PROGRAM = os.path.join(ROOT, "tests", "vendored", "main.charmi")
TIMEOUT = 900
RUN_TIMEOUT = 60


HASHING = (
    "import std.crypto.algo\nimport std.crypto.hash\n\n"
    "pub fn main() i32 {\n    let d = hash.digest(algo.HashAlgo.Sha256, \"abc\")\n"
    "    if d.as_bytes()[0] == 0xba { 0 } else { 1 }\n}\n"
)


def c_lib_entries(libc: str, arch: str) -> list[str]:
    """The complete entries for `arch` of the `c-sources` libraries (tools/cdep_build.py), built against `libc` (the
    LLVM-libc aws-lc was built against; a no-op when cached): std.crypto links BLAKE2's beside aws-lc."""
    root = os.path.dirname(libc)
    return [cdep_build.build(lib.name, arch, root, libc) for lib in cdep_build.c_libs()]


def libc_with_awslc(arch: str) -> tuple[str | None, str | None]:
    """The LLVM-libc cache entry charmi links for `arch` (the pinned one) and an aws-lc entry built against it, or
    Nones: charmi never picks another libc for the aws-lc beside it."""
    libc = real_libc(arch)
    if libc is None:
        return None, None
    root = os.path.dirname(libc)
    recipes = {os.path.basename(libc)[-12:]: libc}
    for name in sorted(os.listdir(root)):
        d = os.path.join(root, name)
        if not name.startswith("awslc-") or f"-{arch}-" not in name or not os.path.isfile(os.path.join(d, "COMPLETE")):
            continue
        with open(os.path.join(d, "VERSION"), encoding="utf-8") as f:
            m = re.search(r"built against LLVM-libc ([0-9a-f]{12})", f.read())
        if m is not None and m.group(1) in recipes:
            return recipes[m.group(1)], d
    return None, None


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

    @gap("compiler/src/cli/TODO.md", "`--static`, `--no-static`: static linking flags")
    def test_static_x86_64_runs_with_no_needed_entry(self):
        with tempfile.TemporaryDirectory(prefix="charmi-vendored-") as tmp:
            exe = self.build(tmp, "x86_64", "--static", "--target", "x86_64-linux")
            self.assertEqual(self.needed(exe), "")
            self.assertEqual(subprocess.run([exe], timeout=RUN_TIMEOUT).returncode, 0)

    @gap("compiler/src/cli/TODO.md", "`--static`, `--no-static`: static linking flags")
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
        """charmi build of the vendored program against a hand-made cache root; its output."""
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

    @gap("compiler/src/driver/build/TODO.md", "linking with the vendored libraries of a target (F0201, F0202)")
    def test_a_missing_libc_names_the_command_that_builds_it(self):
        with tempfile.TemporaryDirectory(prefix="charmi-vendored-") as cache:
            out = self.build_in_cache(cache)
            self.assertIn("error[F0202]: no LLVM-libc for `x86_64-unknown-linux-llvm`", out)
            self.assertIn("uv run python tools/llvm_libc_build.py", out)

    def blocked_on(self, lock_path: str) -> bool:
        """Whether some process waits for the flock on `lock_path` (a `->` line of /proc/locks for its inode)."""
        inode = os.stat(lock_path).st_ino
        with open("/proc/locks", encoding="utf-8") as f:
            return any("->" in line and f":{inode} " in line for line in f)

    def test_a_reader_waits_for_an_entry_a_builder_is_publishing(self):
        libc = real_libc("x86_64")
        if libc is None:
            self.skipTest("no LLVM-libc for x86_64")
        root = os.path.dirname(libc)
        late = [n for n in os.listdir(root) if n.startswith("blake2-") and "-x86_64-" in n
                and os.path.isfile(os.path.join(root, n, "COMPLETE"))]
        if not late:
            self.skipTest("no blake2 entry for x86_64")
        with tempfile.TemporaryDirectory(prefix="charmi-vendored-") as cache:
            for name in os.listdir(root):
                if "-x86_64-" in name and not name.endswith(".lock") and name not in late:
                    os.symlink(os.path.join(root, name), os.path.join(cache, name))
            lock_path = os.path.join(cache, late[0] + ".lock")
            fd = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o644)
            fcntl.flock(fd, fcntl.LOCK_EX)  # the builder is publishing
            with tempfile.TemporaryDirectory(prefix="charmi-vendored-") as tmp:
                cmd = compiler.command() + ["build", PROGRAM, "--stdlib", os.path.join(ROOT, "std"), "-o",
                                            os.path.join(tmp, "x")]
                env = dict(os.environ, CHARMI_LLVM_LIBC_CACHE=cache)
                proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                        stderr=subprocess.STDOUT, text=True, cwd=ROOT, env=env)
                while proc.poll() is None and not self.blocked_on(lock_path):
                    pass  # the file barrier: charmi missed the entry and now waits on the builder's lock
                for name in late:
                    os.symlink(os.path.join(root, name), os.path.join(cache, name))
                os.close(fd)  # published; the lock goes
                out = proc.communicate(timeout=TIMEOUT)[0]
            self.assertNotIn("no vendored", out)

    @gap("compiler/src/driver/build/TODO.md", "linking with the vendored libraries of a target (F0201, F0202)")
    def test_a_missing_archive_names_the_arch_and_builder(self):
        with tempfile.TemporaryDirectory(prefix="charmi-vendored-") as cache:
            self.link_libc_entries(cache)
            out = self.build_in_cache(cache)
            self.assertRegex(out, r"error\[F0202\]: no vendored `lib(sqlite3|crypto)\.a` for `x86_64`")
            self.assertRegex(out, r"uv run python tools/(sqlite|awslc)_build\.py --arch x86_64")

    @gap("compiler/src/cli/TODO.md", "`--static`, `--no-static`: static linking flags")
    def test_a_newer_libc_built_alone_does_not_hide_the_one_aws_lc_was_built_against(self):
        # Another checkout's LLVM-libc recipe (a patch it adds) leaves a newer entry with no aws-lc beside it: charmi
        # keeps the entry aws-lc was built against instead of failing with F0202 (the static-only-3 train).
        libc, awslc = libc_with_awslc("x86_64")
        if libc is None or awslc is None:
            self.skipTest("no aws-lc entry built against an LLVM-libc for x86_64")
        with tempfile.TemporaryDirectory(prefix="charmi-vendored-") as cache:
            for entry in [libc, awslc] + c_lib_entries(libc, "x86_64"):
                os.symlink(entry, os.path.join(cache, os.path.basename(entry)))
            alone = os.path.join(cache, os.path.basename(libc)[:-12] + "0123456789ab")
            os.mkdir(alone)
            for sub in ("lib", "include"):
                os.symlink(os.path.join(libc, sub), os.path.join(alone, sub))
            with open(os.path.join(alone, "VERSION"), "w", encoding="utf-8") as f:
                f.write("LLVM-libc test (x86_64, full build, recipe 0123456789ab)\n")
            marker = os.path.join(alone, "COMPLETE")
            with open(marker, "w", encoding="utf-8") as f:
                f.write("ok\n")
            newer = os.path.getmtime(os.path.join(libc, "COMPLETE")) + 60
            os.utime(marker, (newer, newer))
            with tempfile.TemporaryDirectory(prefix="charmi-vendored-") as tmp:
                src, exe = os.path.join(tmp, "hashing.charmi"), os.path.join(tmp, "hashing")
                with open(src, "w", encoding="utf-8") as f:
                    f.write(HASHING)
                env = dict(os.environ, CHARMI_LLVM_LIBC_CACHE=cache, CHARMI_LLVM_LIBC="")
                r = subprocess.run(compiler.command() + ["build", "--static", src, "-o", exe], stdin=subprocess.DEVNULL,
                                   capture_output=True, text=True, timeout=TIMEOUT, cwd=tmp, env=env)
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                self.assertEqual(subprocess.run([exe], timeout=RUN_TIMEOUT).returncode, 0)

    def test_a_cross_or_wasi_dynamic_link_does_not_look_for_the_host_entry(self):
        with tempfile.TemporaryDirectory(prefix="charmi-vendored-") as cache:
            for target in ("wasm32-wasi",):
                self.assertNotIn("vendored `libsqlite3.a`", self.build_in_cache(cache, "--target", target))


if __name__ == "__main__":
    unittest.main()