"""Helpers of `./x build | test`: the words that link LLVM statically into the compiler and its tests, and the
reading of `./x test` arguments that name tests/unit modules (run by unittest)."""

from __future__ import annotations

import fnmatch
import glob
import os
import subprocess

from xcli.common import ROOT

UNITTEST_FLAGS = ("-v", "--verbose", "-f", "--failfast", "-b", "--buffer")
MODULE_FILE_PATTERNS = ("tests.*.py", "tests/*/*.py")


class TestModuleError(Exception):
    """A bare `test_foo` that names no module or several (the message says which)."""


def test_module_packages(name: str) -> list[str]:
    """The packages (`unit`, `lsp`, ...) that have a tests/PACKAGE/NAME.py."""
    return [os.path.basename(os.path.dirname(f)) for f in sorted(glob.glob(os.path.join(ROOT, "tests", "*", name + ".py")))
            if os.path.isfile(f)]


def resolve_test_module(name: str) -> str:
    """`test_foo` -> `tests.unit.test_foo` (the one tests/*/test_foo.py)."""
    dirs = test_module_packages(name)
    if len(dirs) == 1:
        return f"tests.{dirs[0]}.{name}"
    if not dirs:
        raise TestModuleError(f"x test: no module tests/*/{name}.py")
    raise TestModuleError(f"x test: {name} is ambiguous; name one of:" + "".join(f" tests.{d}.{name}" for d in dirs))


def unittest_arguments(argv: list[str]) -> list[str] | None:
    """The `python -m unittest` arguments when every argument names a unittest module, file or flag; else None.
    A bare `test_foo` is resolved to its module (TestModuleError when it cannot be); `-k` keeps its value."""
    out: list[str] = []
    want_value = False
    for arg in argv:
        if want_value:  # the value of `-k PATTERN` (unittest's name filter) stays with its flag
            out.append(arg)
            want_value = False
        elif arg == "-k":
            out.append(arg)
            want_value = True
        elif arg in UNITTEST_FLAGS:
            out.append(arg)
        elif any(fnmatch.fnmatchcase(arg, pat) for pat in MODULE_FILE_PATTERNS):
            out.append(arg.removesuffix(".py").replace("/", "."))
        elif arg.startswith("tests."):
            out.append(arg)
        elif arg.startswith("test_"):
            name = arg.removesuffix(".py")
            if "/" in name or "." in name:
                return None
            out.append(resolve_test_module(name))
        else:
            return None
    return out


def llvm_lld_words() -> list[str]:
    """`llvm_link_words` for a compiler that hands each `--link-arg` to ld.lld itself (charmi): the archives, objects,
    search paths and groups, without the clang-driver words (`-B`, `-fuse-ld`) and the installed compiler's options."""
    words = []
    for word in llvm_link_words():
        arg = word.removeprefix("--link-arg=")
        if arg == word or arg.startswith(("-B", "-fuse-ld=")):
            continue
        words.append("--link-arg=" + arg.removeprefix("-Wl,"))
    return words


def llvm_link_words() -> list[str]:
    """The `--link-arg=` words that link LLVM statically (std.llvm): tools/llvm_static_build.py's entry over
    LLVM-libc, in the clang-driver form the bootstrap commit's old compiler takes."""
    out = subprocess.run(["uv", "run", "python", os.path.join(ROOT, "tools", "llvm_config.py"), "--link", "static"],
                         capture_output=True, text=True, check=True, cwd=ROOT)
    return out.stdout.split()
