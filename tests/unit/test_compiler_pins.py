"""`tests.compiler.pin_tool_caches`: a test that points XDG_CACHE_HOME at a scratch directory (a fresh worktree's
`./x q test`, no ci.sh) still finds the caller's LLVM-libc cache."""

import os
import unittest
from unittest import mock

from tests import compiler


class MissingCompilerTests(unittest.TestCase):
    def test_a_missing_charmc_names_the_fix_once(self) -> None:
        with mock.patch.dict(os.environ, {"CHARMC": "/nonexistent/charmc"}):
            with self.assertRaisesRegex(RuntimeError, "set CHARMC or run ./x dev"):
                compiler.command()


class PinToolCachesTests(unittest.TestCase):
    def test_the_libc_cache_stays_the_callers_after_xdg_moves(self) -> None:
        with mock.patch.dict(os.environ, {"XDG_CACHE_HOME": "/home/u/.cache"}):
            os.environ.pop("CHARMI_LLVM_LIBC_CACHE", None)
            compiler.pin_tool_caches()
            os.environ["XDG_CACHE_HOME"] = "/tmp/scratch"
            self.assertEqual(os.environ["CHARMI_LLVM_LIBC_CACHE"], "/home/u/.cache/charmc/llvm-libc")

    def test_fmt_tests_pin_it_on_import(self) -> None:
        with mock.patch.dict(os.environ):
            os.environ.pop("CHARMI_LLVM_LIBC_CACHE", None)
            import importlib
            import sys
            sys.path.insert(0, os.path.join(os.path.dirname(compiler.__file__), "charmc"))
            import test_fmt_charmc
            importlib.reload(test_fmt_charmc)
            self.assertNotEqual(os.environ.get("CHARMI_LLVM_LIBC_CACHE", ""), "")

    def test_every_charmc_test_module_gets_the_pin_from_the_package(self) -> None:
        with mock.patch.dict(os.environ):
            os.environ.pop("CHARMI_LLVM_LIBC_CACHE", None)
            import importlib
            import tests.charmc
            importlib.reload(tests.charmc)
            self.assertNotEqual(os.environ.get("CHARMI_LLVM_LIBC_CACHE", ""), "")
