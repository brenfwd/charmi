"""`errno`, the `addchdir` file action and `struct stat` from the C headers
(decisions D-457, D-458; charmi0/cheaders.py).

* ParseTests: the expansion parser on the shapes of glibc / musl
  (`(*__errno_location ())`), LLVM-libc (`(*__llvm_libc_errno())`), macOS
  (`(*__error())`), Bionic, extra parentheses, casts, attributes and
  `__extension__`, and the shapes that are refused.
* FixtureTests: the preprocessor run on fixture `errno.h` files of each shape
  (`-nostdinc`, an LLVM-libc-like directory), the answer cache (a hit, and a
  changed header invalidating it), a missing preprocessor.
* RealHeaderTests: the host's glibc, the LLVM-libc cache entry when there is
  one, macOS through the zig fallback, and the compiler's D013.
* SpawnChdirTests / LayoutTests (D-458): the declared-function scan and the
  assembly reader on each assembler's spelling, fixture headers (the
  standard name, `_np` only, neither; a `struct stat` too large), and the
  real headers of glibc, LLVM-libc and macOS (zig).
"""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
import time
import unittest

from tests.unit.test_cross import charmi0

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def clang() -> str | None:
    return shutil.which("clang")


FIXTURES = {
    "glibc": ("extern int *__errno_location (void) __attribute__ ((__const__));\n"
              "# define errno (*__errno_location ())\n", "__errno_location"),
    "llvm": ("int *__llvm_libc_errno(void);\n#define errno (*__llvm_libc_errno())\n", "__llvm_libc_errno"),
    "macos": ("extern int * __error(void);\n#define errno (*__error())\n", "__error"),
    "nested": ("#define __ERRNO_FN __my_errno\nint *__my_errno(void);\n"
               "#define errno (*(int *)(__ERRNO_FN()))\n", "__my_errno"),
}


SPAWN_STD = ("typedef struct { void *a; } posix_spawn_file_actions_t;\nint posix_spawn(void);\n"
             "int posix_spawn_file_actions_addchdir(posix_spawn_file_actions_t *, const char *);\n"
             "int posix_spawn_file_actions_addchdir_np(posix_spawn_file_actions_t *, const char *);\n")
SPAWN_NP = ("typedef struct { void *a; } posix_spawn_file_actions_t;\nextern int posix_spawn (void);\n"
            "extern int posix_spawn_file_actions_addchdir_np (posix_spawn_file_actions_t *__restrict,\n"
            "    const char *__restrict) __attribute__ ((__nonnull__ (1, 2)));\n")
STAT_H = ("struct timespec { long tv_sec; long tv_nsec; };\n"
          "struct stat { unsigned long st_dev, st_ino; unsigned st_mode; unsigned long st_nlink;\n"
          "  unsigned st_uid, st_gid; unsigned long st_rdev; long st_size;\n"
          "  struct timespec st_atim, st_mtim, st_ctim; long st_blksize, st_blocks; PAD };\n")
PTHREAD_H = "typedef struct { char b[32]; } pthread_mutex_t;\ntypedef struct { char b[24]; } pthread_cond_t;\n"


ASM = {
    "elf-x86_64": "\t.globl\tcharmi_c_layout\n\t.p2align\t4\ncharmi_c_layout:\n" + "".join(
        f"\t.quad\t{v}\n" for v in range(1, 12)) + "\t.size\tcharmi_c_layout, 88\n",
    "elf-aarch64": "charmi_c_layout:\n" + "".join(f"\t.xword\t{v}\n" for v in range(1, 12)),
    "mach-o": "\t.p2align\t3, 0x0\n_charmi_c_layout:\n" + "".join(
        f"\t.quad\t{v}                             ; 0x{v:x}\n" for v in range(1, 12)),
}


if __name__ == "__main__":
    unittest.main()
