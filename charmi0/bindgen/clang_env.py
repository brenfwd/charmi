"""Finding and loading libclang for ``charmi0 bindgen`` (phase 6b,
decisions D-340).

The Python bindings (``clang.cindex``) come from the PyPI ``libclang``
wheel of the ``bindgen`` dependency group (pyproject.toml), which bundles
its own ``libclang.so``.  The library is chosen in this order, the first
that loads and exports ``clang_createIndex`` winning:

1. ``CHARMI_LIBCLANG`` (a path to a ``libclang*.so`` / ``.dylib``);
2. the library the wheel bundles (``clang/native/libclang.so``, macOS
   ``libclang.dylib``);
3. ``ctypes.util.find_library("clang")``;
4. ``/usr/lib/llvm-*/lib/libclang*.so*`` and ``/usr/lib/*/libclang-*.so.*``,
   newest version first; on macOS Homebrew LLVM, the command-line tools'
   and Xcode's ``libclang.dylib`` (D-516).

None of them (or no bindings at all) is driver error D006, whose message
names the four ways to fix it.  The builtin headers (``<stddef.h>``,
``<stdint.h>``, ...) are not in the wheel: ``resource_dir`` asks the host
C compiler (``clang -print-resource-dir``, else the ``/clang/`` include
directory of ``cc -E -v``), and for a host build the include search list
of ``cc -E -v`` is passed too.

Besides the bindings, the libclang functions the bindings do not wrap are
declared here through ctypes (``Extra``): ``clang_Cursor_Evaluate``
(object-like macros), ``clang_Cursor_isFunctionInlined``,
``clang_Cursor_isMacroFunctionLike``, ``clang_Type_getNullability`` and
``clang_Type_getModifiedType`` (``_Nonnull``, through attributed types).
The bindings of libclang 18 do not know every type kind (attributed types,
``_Float16``): ``Extra.kind_id`` reads a type's kind number without
``TypeKind.from_id``, and ``Extra.arg_types`` lists a function type's
parameters without the bindings' kind check.
"""

from __future__ import annotations

import ctypes
import ctypes.util
import glob
import os
import platform
import re
import subprocess

ENV_VAR = "CHARMI_LIBCLANG"

FIX_HINTS = (
    "set CHARMI_LIBCLANG=/path/to/libclang.so (macOS: libclang.dylib)",
    "install the bindings with their bundled library: `uv sync --group bindgen` (PyPI libclang==18.1.1)",
    "install a libclang that ctypes.util.find_library(\"clang\") finds (e.g. `apt install libclang-dev`)",
    "install LLVM so that /usr/lib/llvm-N/lib/libclang-N.so.1 exists (e.g. `apt install libclang1-21`; macOS: "
    "`xcode-select --install` or `brew install llvm`)",
)


class EnvError(Exception):
    """libclang cannot be used (D006): ``message`` and the libraries
    ``tried``."""

    def __init__(self, message: str, tried: list[str]):
        super().__init__(message)
        self.message = message
        self.tried = tried


def version_key(path: str) -> list[int]:
    """The numbers in ``path``'s LLVM version parts, for newest-first
    ordering (``llvm-21`` ... ``.so.21.1``)."""
    out: list[int] = []
    for m in re.finditer(r"[0-9]+", path):
        out.append(int(m.group(0)))
    return out


# macOS (decisions D-516): Homebrew LLVM (Apple Silicon, Intel; versioned
# kegs llvm@N newest first), the Xcode command-line tools, Xcode's
# toolchain, MacPorts.
MACOS_PATTERNS = (
    "/opt/homebrew/opt/llvm/lib/libclang.dylib",
    "/opt/homebrew/opt/llvm@*/lib/libclang.dylib",
    "/usr/local/opt/llvm/lib/libclang.dylib",
    "/usr/local/opt/llvm@*/lib/libclang.dylib",
    "/Library/Developer/CommandLineTools/usr/lib/libclang.dylib",
    "/Applications/Xcode*.app/Contents/Developer/Toolchains/XcodeDefault.xctoolchain/usr/lib/libclang.dylib",
    "/opt/local/libexec/llvm-*/lib/libclang.dylib",
)
LINUX_PATTERNS = ("/usr/lib/llvm-*/lib/libclang*.so*", "/usr/lib/*/libclang-*.so.*")


def system_candidates(system: str | None = None, globber=glob.glob) -> list[str]:
    """Step 4: the LLVM directories and the multiarch library directories
    (on macOS the ``libclang.dylib`` of Homebrew LLVM, the command-line
    tools and Xcode), newest first within a pattern; ``libclang-cpp`` is
    the C++ library, not the C API."""
    if system is None:
        system = platform.system()
    patterns = MACOS_PATTERNS if system == "Darwin" else LINUX_PATTERNS
    found: list[str] = []
    for pattern in patterns:
        names = []
        for p in globber(pattern):
            if "libclang-cpp" in os.path.basename(p):
                continue
            names.append(p)
        names.sort(key=version_key, reverse=True)
        for p in names:
            if p not in found:
                found.append(p)
    return found


def bundled_library(cindex_file: str, system: str | None = None) -> str:
    """The wheel's own library: ``libclang.dylib`` in the macOS wheels,
    ``libclang.dll`` in the Windows ones, else ``libclang.so`` (D-516)."""
    if system is None:
        system = platform.system()
    name = {"Darwin": "libclang.dylib", "Windows": "libclang.dll"}.get(system, "libclang.so")
    return os.path.join(os.path.dirname(cindex_file), "native", name)


def usable(path: str) -> bool:
    """``path`` loads and exports libclang's C API."""
    if not os.path.isfile(path):
        return False
    try:
        lib = ctypes.CDLL(path)
    except OSError:
        return False
    try:
        lib.clang_createIndex
    except AttributeError:
        return False
    return True


class Clang:
    """The loaded bindings: ``cindex`` (the ``clang.cindex`` module),
    ``library`` (the path chosen) and ``source`` (which discovery step)."""

    def __init__(self, cindex: object, library: str, source: str):
        self.cindex = cindex
        self.library = library
        self.source = source


LOADED: list[Clang] = []  # at most one: libclang is loaded once per process


def load() -> Clang:
    """The bindings with a library from the discovery order, loaded once
    per process; ``EnvError`` (D006) when nothing works."""
    if len(LOADED) > 0:
        return LOADED[0]
    tried: list[str] = []
    try:
        from clang import cindex
    except ImportError:
        raise EnvError("the libclang Python bindings (`clang.cindex`) are not installed", tried)
    if cindex.Config.loaded:
        # Another user of the bindings in this process loaded it already.
        c = Clang(cindex, str(cindex.Config.library_file or "(already loaded)"), "preloaded")
        LOADED.append(c)
        return c
    steps: list[tuple[str, str]] = []
    env = os.environ.get(ENV_VAR, "")
    if env != "":
        steps.append((ENV_VAR, env))
    steps.append(("wheel", bundled_library(cindex.__file__)))
    found = ctypes.util.find_library("clang")
    if found:
        for d in ("/usr/lib", "/usr/local/lib", "/usr/lib/x86_64-linux-gnu", "/usr/lib/aarch64-linux-gnu"):
            if os.path.isfile(os.path.join(d, found)):
                found = os.path.join(d, found)
                break
        steps.append(("find_library", found))
    for p in system_candidates():
        steps.append(("system", p))
    for source, path in steps:
        tried.append(path)
        if source == ENV_VAR and not usable(path):
            raise EnvError(f"{ENV_VAR}={path} is not a loadable libclang", tried)
        if usable(path):
            cindex.Config.set_library_file(path)
            c = Clang(cindex, path, source)
            LOADED.append(c)
            return c
    raise EnvError("no loadable libclang was found", tried)


# ---------------------------------------------------------------------------
# Include paths

INCLUDES_CACHE: dict[str, list[str]] = {}


def run_quiet(argv: list[str]) -> str:
    try:
        p = subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                           text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    if p.returncode != 0:
        return ""
    return p.stdout


def cc_search_dirs() -> list[str]:
    """The ``#include <...>`` search list ``cc -E -v`` prints."""
    if "cc" in INCLUDES_CACHE:
        return INCLUDES_CACHE["cc"]
    out: list[str] = []
    text = run_quiet(["cc", "-E", "-v", "-x", "c", os.devnull, "-o", os.devnull])
    inside = False
    for line in text.split("\n"):
        if line.startswith("#include <...> search starts here"):
            inside = True
            continue
        if line.startswith("End of search list"):
            break
        if inside:
            d = line.strip()
            if d.endswith("(framework directory)"):
                continue
            if d != "":
                out.append(d)
    INCLUDES_CACHE["cc"] = out
    return out


def resource_dir() -> str:
    """The C compiler's resource directory (its ``include/`` holds
    ``stddef.h``), or "" when there is none."""
    if "res" in INCLUDES_CACHE:
        return INCLUDES_CACHE["res"][0]
    found = ""
    for cc in ("clang", "cc"):
        d = run_quiet([cc, "-print-resource-dir"]).strip()
        if d != "" and os.path.isfile(os.path.join(d, "include", "stddef.h")):
            found = d
            break
    if found == "":
        for d in cc_search_dirs():
            if "/clang/" in d and d.endswith("/include") and os.path.isfile(os.path.join(d, "stddef.h")):
                found = d[:-len("/include")]
                break
    INCLUDES_CACHE["res"] = [found]
    return found


def include_args(cross: bool) -> list[str]:
    """clang arguments for the builtin headers and (for a host build) the
    host's include search list."""
    args: list[str] = []
    res = resource_dir()
    if res != "":
        args += ["-resource-dir", res]
    if not cross:
        for d in cc_search_dirs():
            if res != "" and d.startswith(res):
                continue
            args += ["-isystem", d]
    return args


# ---------------------------------------------------------------------------
# libclang functions the bindings do not wrap

EVAL_INT = 1
EVAL_FLOAT = 2
EVAL_STR = 4

# libclang's CXTypeKind numbers the bindings may not know (D-340).
KIND_ATTRIBUTED = 163
# CXTypeNullabilityKind.
NULLABILITY_NONNULL = 0
NULLABILITY_NULLABLE = 1
# CXTranslationUnit_IncludeAttributedTypes: keep `_Nonnull` in types.
PARSE_INCLUDE_ATTRIBUTED_TYPES = 0x1000


class Extra:
    """ctypes declarations of the libclang calls bindgen needs beyond
    ``clang.cindex``."""

    def __init__(self, clang: Clang):
        ci = clang.cindex
        lib = ci.conf.lib
        self.lib = lib
        lib.clang_Cursor_Evaluate.argtypes = [ci.Cursor]
        lib.clang_Cursor_Evaluate.restype = ctypes.c_void_p
        lib.clang_EvalResult_getKind.argtypes = [ctypes.c_void_p]
        lib.clang_EvalResult_getKind.restype = ctypes.c_int
        lib.clang_EvalResult_isUnsignedInt.argtypes = [ctypes.c_void_p]
        lib.clang_EvalResult_isUnsignedInt.restype = ctypes.c_uint
        lib.clang_EvalResult_getAsUnsigned.argtypes = [ctypes.c_void_p]
        lib.clang_EvalResult_getAsUnsigned.restype = ctypes.c_ulonglong
        lib.clang_EvalResult_getAsLongLong.argtypes = [ctypes.c_void_p]
        lib.clang_EvalResult_getAsLongLong.restype = ctypes.c_longlong
        lib.clang_EvalResult_getAsDouble.argtypes = [ctypes.c_void_p]
        lib.clang_EvalResult_getAsDouble.restype = ctypes.c_double
        lib.clang_EvalResult_getAsStr.argtypes = [ctypes.c_void_p]
        lib.clang_EvalResult_getAsStr.restype = ctypes.c_char_p
        lib.clang_EvalResult_dispose.argtypes = [ctypes.c_void_p]
        lib.clang_EvalResult_dispose.restype = None
        lib.clang_Cursor_isFunctionInlined.argtypes = [ci.Cursor]
        lib.clang_Cursor_isFunctionInlined.restype = ctypes.c_uint
        lib.clang_Cursor_isMacroFunctionLike.argtypes = [ci.Cursor]
        lib.clang_Cursor_isMacroFunctionLike.restype = ctypes.c_uint
        lib.clang_Type_getNullability.argtypes = [ci.Type]
        lib.clang_Type_getNullability.restype = ctypes.c_int
        lib.clang_Type_getModifiedType.argtypes = [ci.Type]
        lib.clang_Type_getModifiedType.restype = ci.Type
        lib.clang_Type_getModifiedType.errcheck = ci.Type.from_result  # keeps the translation unit alive
        lib.clang_getNumArgTypes.argtypes = [ci.Type]
        lib.clang_getNumArgTypes.restype = ctypes.c_int
        lib.clang_getArgType.argtypes = [ci.Type, ctypes.c_uint]
        lib.clang_getArgType.restype = ci.Type
        lib.clang_getArgType.errcheck = ci.Type.from_result
        self.ci = ci

    def evaluate(self, cursor: object) -> tuple[int, object]:
        """(kind, value) of ``cursor``'s constant initializer: (EVAL_INT,
        int), (EVAL_FLOAT, float), (EVAL_STR, bytes) or (0, None)."""
        r = self.lib.clang_Cursor_Evaluate(cursor)
        if not r:
            return 0, None
        kind = self.lib.clang_EvalResult_getKind(r)
        value: object = None
        if kind == EVAL_INT:
            if self.lib.clang_EvalResult_isUnsignedInt(r):
                value = int(self.lib.clang_EvalResult_getAsUnsigned(r))
            else:
                value = int(self.lib.clang_EvalResult_getAsLongLong(r))
        elif kind == EVAL_FLOAT:
            value = float(self.lib.clang_EvalResult_getAsDouble(r))
        elif kind == EVAL_STR:
            value = self.lib.clang_EvalResult_getAsStr(r)
        else:
            kind = 0
        self.lib.clang_EvalResult_dispose(r)
        return kind, value

    def kind_id(self, t: object) -> int:
        """``t``'s CXTypeKind number (``t.kind`` raises ValueError for a
        kind the bindings do not know)."""
        return t._kind_id

    def known_kind(self, t: object) -> bool:
        try:
            self.ci.TypeKind.from_id(t._kind_id)
        except ValueError:
            return False
        return True

    def strip_attributed(self, t: object) -> tuple[object, int]:
        """``t`` without attributed-type sugar, and the nullability the
        outermost attribute gives (-1 when none)."""
        nullability = -1
        steps = 0
        while t._kind_id == KIND_ATTRIBUTED and steps < 1000:
            steps += 1
            n = self.lib.clang_Type_getNullability(t)
            if nullability == -1 and (n == NULLABILITY_NONNULL or n == NULLABILITY_NULLABLE):
                nullability = n
            t = self.lib.clang_Type_getModifiedType(t)
        return t, nullability

    def arg_types(self, fn: object) -> list[object]:
        """The parameter types of the function type ``fn``."""
        out: list[object] = []
        n = self.lib.clang_getNumArgTypes(fn)
        for j in range(max(n, 0)):
            out.append(self.lib.clang_getArgType(fn, j))
        return out

    def is_inlined(self, cursor: object) -> bool:
        return self.lib.clang_Cursor_isFunctionInlined(cursor) != 0

    def is_function_like(self, cursor: object) -> bool:
        return self.lib.clang_Cursor_isMacroFunctionLike(cursor) != 0
