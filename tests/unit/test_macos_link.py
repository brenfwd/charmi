"""charmi links Mach-O in process (lld's Mach-O port): no ld64, no clang, no SDK headers on PATH; ad-hoc signed;
only libSystem; `--release` is full LTO."""

import os
import re
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
CHARMI = os.environ.get("CHARMI") or os.path.join(ROOT, "build", "bin", "charmi")
TIMEOUT = 300
HELLO = """import std.io

pub fn main(env: Env) !void {
    defer env.finish()
    io.println(&mut env.stdout(), "hello {}", 6 * 7)
}
"""
def sdk() -> str:
    return subprocess.run(["xcrun", "--sdk", "macosx", "--show-sdk-path"], capture_output=True, text=True,
                          check=True, timeout=TIMEOUT).stdout.strip()


def dylibs(path: str) -> list[str]:
    out = subprocess.run(["otool", "-L", path], capture_output=True, text=True, check=True, timeout=TIMEOUT).stdout
    return [line.split()[0] for line in out.splitlines()[1:] if line.strip()]


@unittest.skipUnless(sys.platform == "darwin" and os.path.isfile(CHARMI), "macOS with a built charmi only")
class MacOSInProcessLinkTests(unittest.TestCase):
    def build(self, d: str, name: str, *flags: str) -> str:
        src, exe = os.path.join(d, "h.charmi"), os.path.join(d, name)
        with open(src, "w", encoding="utf-8") as f:
            f.write(HELLO)
        # PATH holds no clang, ld or xcrun: the link must be charmi's own lld.
        env = dict(os.environ, PATH="/bin", SDKROOT=sdk())
        env.pop("CC", None)
        r = subprocess.run([CHARMI, "build", *flags, src, "-o", exe], capture_output=True, text=True, env=env,
                           timeout=TIMEOUT)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return exe

    def check_exe(self, exe: str) -> None:
        run = subprocess.run([exe], capture_output=True, text=True, timeout=TIMEOUT)
        self.assertEqual((run.returncode, run.stdout), (0, "hello 42\n"))
        self.assertEqual(dylibs(exe), ["/usr/lib/libSystem.B.dylib"])
        sig = subprocess.run(["codesign", "-dv", exe], capture_output=True, text=True, timeout=TIMEOUT).stderr
        self.assertIn("adhoc", sig)

    def test_debug_link_needs_no_external_toolchain(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            self.check_exe(self.build(d, "h"))

    def test_posix_addchdir_comes_from_the_overlay(self) -> None:
        # charmi names only the POSIX `posix_spawn_file_actions_addchdir`; libSystem exports it only from macOS 26,
        # so the LLVM-libc overlay defines it (forwarding to libSystem's `_np` form, macOS 10.15+).
        with tempfile.TemporaryDirectory() as d:
            src, exe = os.path.join(d, "c.charmi"), os.path.join(d, "c")
            with open(src, "w", encoding="utf-8") as f:
                f.write("import std.io\n"
                        "extern \"c\" {\n"
                        "    fn posix_spawn_file_actions_init(fa: *mut u8) i32\n"
                        "    fn posix_spawn_file_actions_addchdir(fa: *mut u8, path: *u8) i32\n"
                        "}\n"
                        "pub fn main(env: Env) !void {\n"
                        "    defer env.finish()\n"
                        "    var fa: [64]u8 = [0u8] ** 64\n"
                        "    let a = unsafe { posix_spawn_file_actions_init(&mut fa[0] as *mut u8) }\n"
                        "    let b = unsafe { posix_spawn_file_actions_addchdir(&mut fa[0] as *mut u8, \"/tmp\\0\".ptr) }\n"
                        "    io.println(&mut env.stdout(), \"{} {}\", a, b)\n"
                        "}\n")
            env = dict(os.environ, PATH="/bin", SDKROOT=sdk())
            r = subprocess.run([CHARMI, "build", src, "-o", exe], capture_output=True, text=True, env=env,
                               timeout=TIMEOUT)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            run = subprocess.run([exe], capture_output=True, text=True, timeout=TIMEOUT)
            self.assertEqual((run.returncode, run.stdout), (0, "0 0\n"))
            undefined = subprocess.run(["nm", "-u", exe], capture_output=True, text=True, check=True,
                                       timeout=TIMEOUT).stdout.split()
            self.assertIn("_posix_spawn_file_actions_addchdir_np", undefined)
            self.assertNotIn("_posix_spawn_file_actions_addchdir", undefined)

    def test_release_is_full_lto(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            exe = self.build(d, "hr", "--release")
            self.check_exe(exe)
            # LTO across the program and the LLVM-libc overlay: no libc string routine is left as a stub call.
            syms = subprocess.run(["nm", "-u", exe], capture_output=True, text=True, check=True,
                                  timeout=TIMEOUT).stdout
            self.assertNotIn("_strlen", syms)


if __name__ == "__main__":
    unittest.main()
