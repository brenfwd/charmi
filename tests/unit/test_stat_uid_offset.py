"""std's `struct stat` `st_uid` offset and `AT_FDCWD` on Linux, against LLVM-libc's own headers.

`sys.c_layout` does not give `st_uid`'s offset yet, so std/sys/linux.charmi writes it down
(`STAT_UID`, beside `AT_FDCWD`).  It is the C library's `struct stat`, not the kernel's: this test
compiles `offsetof(struct stat, st_uid)` with clang against the pinned LLVM-libc entry of each
64-bit Linux architecture (as tools/cheaders.py reads `c_layout`'s facts) and compares.  An
architecture without a built entry is skipped.  macOS's values (16, -2) are recorded in
std/sys/macos.charmi from a probe compiled on an arm64 Mac.
"""

from __future__ import annotations

import os
import re
import shutil
import sys
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(REPO, "tools"))

import cheaders  # noqa: E402  (tools/cheaders.py)
import staticlink  # noqa: E402  (tools/staticlink.py)

LINUX_FILE = os.path.join(REPO, "std", "sys", "linux.charmi")
ARCHES = ("x86_64", "aarch64")
PROBE_NAME = "charmi_uid_probe"
PROBE_FIELDS = ("uid_at", "minus_at_fdcwd")
# Both values as unsigned words: `AT_FDCWD` is negative, the array holds its negation.
PROBE = """#define _GNU_SOURCE 1
#include <stddef.h>
#include <fcntl.h>
#include <sys/stat.h>
__attribute__((used)) const unsigned long long charmi_uid_probe[] = {
    offsetof(struct stat, st_uid), -(AT_FDCWD),
};
"""


def std_constant(name: str) -> int:
    """The value of `pub(package) const NAME: T = VALUE` in std/sys/linux.charmi (`0 - N` is -N)."""
    with open(LINUX_FILE, encoding="utf-8") as f:
        text = f.read()
    m = re.search(r"^pub\(package\) const " + name + r": \w+ = (0 - )?(\d+)$", text, re.M)
    if m is None:
        raise AssertionError(f"std/sys/linux.charmi has no `{name}` constant")
    return -int(m.group(2)) if m.group(1) else int(m.group(2))


class StatUidOffsetTests(unittest.TestCase):
    def test_std_agrees_with_llvm_libc_headers(self) -> None:
        if shutil.which("clang") is None:
            self.skipTest("no clang on PATH")
        checked = 0
        for arch in ARCHES:
            with self.subTest(arch=arch):
                libc_dir, why = staticlink.find_libc(arch, None)
                if libc_dir == "":
                    print(f"test_stat_uid_offset: {arch} skipped: {why}")
                    continue
                cmd = cheaders.preprocessor_commands(arch + "-unknown-linux-gnu", ["clang"], libc_dir)[0]
                asm, why = cheaders.compiled_asm(cmd, PROBE)
                self.assertEqual("", why)
                facts, why = cheaders.layout_of_asm(asm, PROBE_NAME, PROBE_FIELDS)
                self.assertEqual("", why)
                self.assertEqual(facts["uid_at"], std_constant("STAT_UID"))
                self.assertEqual(-facts["minus_at_fdcwd"], std_constant("AT_FDCWD"))
                checked += 1
        if checked == 0:
            self.skipTest("no LLVM-libc entry built for x86_64 or aarch64")


if __name__ == "__main__":
    unittest.main()
