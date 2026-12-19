"""tools/llvm_libc_overlay_build.py: LLVM-libc overlay (libllvmlibc.a) for aarch64-macos,
linked ahead of libSystem so macOS matches Linux libc behaviour (math, strtod, string)."""

import os
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tools"))

from tests import compiler  # noqa: E402
import deps  # noqa: E402
import llvm_libc_overlay_build as overlay  # noqa: E402
import targets  # noqa: E402

TIMEOUT = 120


class OverlayRecipeTests(unittest.TestCase):
    def test_deps_toml_has_llvm_libc_macos(self) -> None:
        pin = deps.manifest()["llvm-libc-macos"]
        self.assertEqual(pin["source"], "llvm")
        self.assertEqual(pin["hook"], "tools/llvm_libc_overlay_build.py")

    def test_lto_is_separate_entry(self) -> None:
        plain = overlay.recipe_hash("clang 24", False)
        lto = overlay.recipe_hash("clang 24", True)
        self.assertNotEqual(plain, lto)
        self.assertIn("-lto-", overlay.entry_name(lto, True))
        self.assertNotIn("-lto", overlay.entry_name(plain, False))

    def test_cmake_args_overlay_mode(self) -> None:
        args = overlay.cmake_args("/src", "/inst", "/bin/clang", "/bin/ninja", "/sdk", True)
        d = dict(a[2:].split("=", 1) for a in args if a.startswith("-D"))
        self.assertEqual(d["LLVM_ENABLE_RUNTIMES"], "libc")
        self.assertEqual(d["LLVM_LIBC_FULL_BUILD"], "OFF")
        self.assertEqual(d["CMAKE_OSX_ARCHITECTURES"], "arm64")
        self.assertEqual(d["CMAKE_OSX_DEPLOYMENT_TARGET"], targets.MACOS_MIN)
        self.assertIn("-ffat-lto-objects", d["CMAKE_C_FLAGS"])
        self.assertIn("-flto=full", d["CMAKE_C_FLAGS"])

    def test_check_entry(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            self.assertIn("libllvmlibc.a", overlay.check_entry(d))
            os.makedirs(os.path.join(d, "lib"))
            open(os.path.join(d, "lib", "libllvmlibc.a"), "w").close()
            self.assertEqual(overlay.check_entry(d), "")


@unittest.skipUnless(sys.platform == "darwin" and overlay.find_overlay(), "macOS only, requires built llvm-libc-macos")
class OverlayEntryTests(unittest.TestCase):
    def test_archive_defines_core_libc_symbols(self) -> None:
        lib = os.path.join(overlay.find_overlay(), "lib", "libllvmlibc.a")
        nm = subprocess.run(["nm", "-gU", lib], capture_output=True, text=True, check=True, timeout=TIMEOUT).stdout
        for sym in ("_sin", "_cos", "_exp", "_log", "_strtod", "_strtol", "_memcpy", "_strlen"):
            self.assertIn(" T " + sym + "\n", nm, f"missing {sym} in {lib}")

    def test_charmi_links_overlay_and_only_libsystem(self) -> None:
        charmi = compiler.charmi_binary()
        if not os.path.isfile(charmi):
            self.skipTest("no charmi built")
        with tempfile.TemporaryDirectory() as d:
            src, exe = os.path.join(d, "m.charmi"), os.path.join(d, "m")
            with open(src, "w", encoding="utf-8") as f:
                f.write(
                    'import std.io\n'
                    'extern "c" {\n'
                    '    fn sin(x: f64) f64\n'
                    '    fn strtod(s: *u8, end: ?*mut *u8) f64\n'
                    '}\n'
                    'pub fn main(env: Env) !void {\n'
                    '    defer env.finish()\n'
                    '    let s = unsafe { sin(0.5) }\n'
                    '    let p = unsafe { strtod("3.141592653589793\0".ptr, None) }\n'
                    '    io.println(&mut env.stdout(), "{:.6} {:.6}", s, p)\n'
                    '}\n'
                )
            r = subprocess.run([charmi, "build", src, "-o", exe], capture_output=True, text=True, timeout=TIMEOUT)
            self.assertEqual(r.returncode, 0, r.stderr)
            run = subprocess.run([exe], capture_output=True, text=True, check=True, timeout=TIMEOUT)
            self.assertEqual(run.stdout.strip(), "0.479426 3.141593")
            otool = subprocess.run(["otool", "-L", exe], capture_output=True, text=True, check=True, timeout=TIMEOUT).stdout
            dylibs = [line.strip().split()[0] for line in otool.splitlines()[1:] if line.strip()]
            self.assertEqual(dylibs, ["/usr/lib/libSystem.B.dylib"])
            nm = subprocess.run(["nm", exe], capture_output=True, text=True, check=True, timeout=TIMEOUT).stdout
            self.assertNotIn(" U _sin\n", nm)
            self.assertNotIn(" U _strtod\n", nm)


if __name__ == "__main__":
    unittest.main()
