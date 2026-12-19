"""tools/check_static.py: the release workflow's static-only check (no DT_NEEDED, no interpreter;
macOS: libSystem only)."""

import os
import shutil
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "tools"))
import check_static  # noqa: E402

DYNAMIC_READELF = """
  INTERP         0x000318 0x0000000000000318 0x0000000000000318 0x00001c 0x00001c R   0x1
      [Requesting program interpreter: /lib64/ld-linux-x86-64.so.2]
Dynamic section at offset 0x2df8 contains 26 entries:
  Tag        Type                         Name/Value
 0x0000000000000001 (NEEDED)             Shared library: [libstdc++.so.6]
 0x0000000000000001 (NEEDED)             Shared library: [libc.so.6]
 0x000000006ffffffb (FLAGS_1)            Flags: PIE
"""

STATIC_PIE_READELF = """
Dynamic section at offset 0x1e8 contains 12 entries:
  Tag        Type                         Name/Value
 0x000000000000001e (FLAGS)              BIND_NOW
 0x000000006ffffffb (FLAGS_1)            Flags: NOW PIE
"""


class ParseTests(unittest.TestCase):
    def test_dynamic_elf_names_interpreter_and_each_needed(self):
        self.assertEqual(check_static.elf_problems(DYNAMIC_READELF), [
            "program interpreter /lib64/ld-linux-x86-64.so.2",
            "DT_NEEDED libstdc++.so.6",
            "DT_NEEDED libc.so.6",
        ])

    def test_static_pie_passes(self):
        self.assertEqual(check_static.elf_problems(STATIC_PIE_READELF), [])

    def test_macos_allows_only_libsystem(self):
        out = ("charmi:\n\t/usr/lib/libSystem.B.dylib (compatibility version 1.0.0)\n"
               "\t/usr/lib/libc++.1.dylib (compatibility version 1.0.0)\n")
        self.assertEqual(check_static.macho_problems(out), ["links /usr/lib/libc++.1.dylib"])
        self.assertEqual(check_static.macho_problems(out.splitlines(True)[0] + out.splitlines(True)[1]), [])

    def test_macos_allows_any_libsystem_stub(self):
        out = "charmi:\n\t/usr/lib/libSystem.B.dylib (compatibility version 1.0.0)\n\t/usr/lib/libSystem.dylib (x)\n"
        self.assertEqual(check_static.macho_problems(out), [])


@unittest.skipUnless(sys.platform.startswith("linux") and shutil.which("readelf"), "needs Linux readelf")
class RealBinaryTests(unittest.TestCase):
    def test_a_dynamic_executable_fails(self):
        exe = os.path.realpath(sys.executable)
        self.assertNotEqual(check_static.problems(exe), [])
        self.assertEqual(check_static.main([exe]), 1)


if __name__ == "__main__":
    unittest.main()
