"""Mach-O fat LTO objects (`third_party/patches/llvm/`): clang emits `__LLVM,__lto` alongside
native machine code with `-flto=full -ffat-lto-objects`, and lld/MachO consumes it under
`--fat-lto-objects` (both direct objects and archive members) while ignoring it without the flag."""

import os
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "tools"))

import dep_patches  # noqa: E402
import deps  # noqa: E402
import llvm_config  # noqa: E402
import targets  # noqa: E402

TIMEOUT = 120


def darwin_llvm_entry() -> str:
    if sys.platform != "darwin":
        return ""
    entry = llvm_config.static_entry()
    if entry and os.path.isfile(os.path.join(entry, "bin", "clang")) and os.path.isfile(os.path.join(entry, "bin", "lld")):
        return entry
    return ""


class PatchManifestTests(unittest.TestCase):
    def test_llvm_static_hooks_macho_fat_lto_patches(self) -> None:
        pin = deps.manifest()["llvm-static"]
        files = dep_patches.files(pin)
        names = [os.path.basename(p) for p in files]
        self.assertTrue(any("MachO-FatLTO" in n for n in names), names)
        self.assertTrue(any("lld-MachO" in n for n in names), names)


@unittest.skipUnless(darwin_llvm_entry(), "macOS only, requires patched llvm-static with bin/clang and bin/lld")
class MachOFatLTOTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.entry = darwin_llvm_entry()
        cls.clang = os.path.join(cls.entry, "bin", "clang")
        cls.lld = os.path.join(cls.entry, "bin", "ld64.lld")
        cls.sdk = subprocess.run(["xcrun", "--sdk", "macosx", "--show-sdk-path"], capture_output=True, text=True,
                                 check=True, timeout=TIMEOUT).stdout.strip()
        cls.sdk_ver = subprocess.run(["xcrun", "--sdk", "macosx", "--show-sdk-version"], capture_output=True, text=True,
                                     check=True, timeout=TIMEOUT).stdout.strip()

    def _compile_fat(self, src: str, obj: str) -> None:
        r = subprocess.run([
            self.clang, "-target", f"arm64-apple-macosx{targets.MACOS_MIN}",
            "-isysroot", self.sdk, "-O2", "-flto=full", "-ffat-lto-objects",
            "-c", src, "-o", obj,
        ], capture_output=True, text=True, timeout=TIMEOUT)
        self.assertEqual(r.returncode, 0, r.stderr)

    def _link(self, inputs: list[str], out: str, fat_lto: bool) -> None:
        cmd = [
            self.lld, "-arch", "arm64",
            "-platform_version", "macos", targets.MACOS_MIN, self.sdk_ver,
            "-syslibroot", self.sdk, "-adhoc_codesign",
        ]
        if fat_lto:
            cmd.append("--fat-lto-objects")
        cmd += [*inputs, "-lSystem", "-o", out]
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=TIMEOUT)
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_fat_macho_object_has_llvm_lto_section_and_links_both_modes(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            a_c, main_c = os.path.join(d, "a.c"), os.path.join(d, "main.c")
            a_o, main_o, a_a = os.path.join(d, "a.o"), os.path.join(d, "main.o"), os.path.join(d, "liba.a")
            with open(a_c, "w", encoding="utf-8") as f:
                f.write("int add_magic(int x) { return x + 37; }\n")
            with open(main_c, "w", encoding="utf-8") as f:
                f.write("int add_magic(int x);\nint main(void) { return add_magic(5) == 42 ? 0 : 1; }\n")

            self._compile_fat(a_c, a_o)
            self._compile_fat(main_c, main_o)

            # Verify __LLVM,__lto section and native __TEXT,__text both exist in the fat object.
            otool = subprocess.run(["otool", "-l", a_o], capture_output=True, text=True, check=True, timeout=TIMEOUT).stdout
            self.assertIn("sectname __lto", otool)
            self.assertIn("segname __LLVM", otool)
            self.assertIn("sectname __text", otool)

            # Archive member test + direct object test, with and without --fat-lto-objects.
            subprocess.run(["ar", "rcs", a_a, a_o], check=True, timeout=TIMEOUT)
            for label, inputs, fat_lto in (
                ("direct-lto", [a_o, main_o], True),
                ("archive-lto", [main_o, a_a], True),
                ("direct-native", [a_o, main_o], False),
                ("archive-native", [main_o, a_a], False),
            ):
                exe = os.path.join(d, label)
                self._link(inputs, exe, fat_lto=fat_lto)
                run = subprocess.run([exe], capture_output=True, text=True, timeout=TIMEOUT)
                self.assertEqual(run.returncode, 0, f"{label} exited {run.returncode}")
                exe_secs = subprocess.run(["otool", "-l", exe], capture_output=True, text=True, check=True,
                                          timeout=TIMEOUT).stdout
                self.assertNotIn("sectname __lto", exe_secs, f"{label} leaked __lto section")
                syms = subprocess.run(["nm", exe], capture_output=True, text=True, check=True, timeout=TIMEOUT).stdout
                if fat_lto:
                    self.assertNotIn("_add_magic", syms, f"{label} did not inline/LTO _add_magic")
                else:
                    self.assertIn("_add_magic", syms, f"{label} unexpectedly dropped _add_magic")


if __name__ == "__main__":
    unittest.main()
