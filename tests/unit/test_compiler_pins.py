"""`tests.compiler`: the compiler lookup, and `pin_tool_caches`: a test that points XDG_CACHE_HOME at a scratch
directory (a fresh worktree's `./x q test`) still finds the caller's LLVM-libc cache."""

import os
import unittest
from unittest import mock

from tests import compiler


class MissingCompilerTests(unittest.TestCase):
    def test_a_missing_charmi_names_the_fix(self) -> None:
        with mock.patch.dict(os.environ, {"CHARMI": "/nonexistent/charmi"}):
            with self.assertRaisesRegex(RuntimeError, "run ./x build"):
                compiler.command()


class PinToolCachesTests(unittest.TestCase):
    def test_the_libc_cache_stays_the_callers_after_xdg_moves(self) -> None:
        with mock.patch.dict(os.environ, {"XDG_CACHE_HOME": "/home/u/.cache"}):
            os.environ.pop("CHARMI_LLVM_LIBC_CACHE", None)
            compiler.pin_tool_caches()
            os.environ["XDG_CACHE_HOME"] = "/tmp/scratch"
            self.assertEqual(os.environ["CHARMI_LLVM_LIBC_CACHE"], "/home/u/.cache/charmc/llvm-libc")
