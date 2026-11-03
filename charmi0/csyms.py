"""C symbols an ``@export`` must not define (phase 6a review; spec 7.2;
decisions D-339; docs/internals.md "Sema").

An ``@export("sym")`` function is a global definition of ``sym``.  The
linker resolves every reference to ``sym`` in the program to it: the
compiler's own start-up and stack measurement, the ``memcpy`` / ``memset``
calls LLVM emits for copies (std's safe ``mem.copy``), and -- through the
dynamic symbol table -- calls the C library makes to itself (``malloc``).
Defining any of them replaces it for the whole process, which safe code
must not be able to do.  ``reserved_reason(name, libs, host)`` says why a
symbol is reserved, or returns "":

* ``RUNTIME_SYMBOLS``: the C functions the generated start-up, the stack
  check and the fatal-message path declare (codegen.py ``c_fn`` /
  ``c_function``);
* ``LIBCALL_SYMBOLS``: the C library functions LLVM may call for an
  intrinsic or a recognised loop (memory, ``bcmp``, libm, ``fmod``);
* a name C reserves for the implementation (``__x``, ``_X``: compiler-rt's
  ``__udivti3`` and friends; ``__wrap_x``, which the linker's
  ``--wrap=x`` calls, is allowed);
* on a Linux host building for itself: every symbol the shared C library,
  libm, and each ``@link`` library define (read from the ELF dynamic
  symbol table of the file ``cc -print-file-name`` finds; a linker script
  such as glibc's ``libc.so`` is followed to the files it names).

The ELF reader is ``elf_defined_symbols``; library lookups are cached per
process (the language server checks many times).
"""

from __future__ import annotations

import os
import shlex
import shutil
import struct
import subprocess

from . import inputs

RUNTIME_SYMBOLS = (
    "getauxval", "pthread_attr_destroy", "pthread_attr_getstack", "pthread_attr_init",
    "pthread_attr_setstacksize", "pthread_create", "pthread_getattr_np", "pthread_get_stackaddr_np",
    "pthread_get_stacksize_np", "pthread_join", "pthread_self", "signal", "write",
)

LIBCALL_SYMBOLS = (
    "memcpy", "memmove", "memset", "memcmp", "bcmp", "fmod", "fmodf", "floor", "floorf", "ceil", "ceilf",
    "trunc", "truncf", "round", "roundf", "roundeven", "roundevenf", "fma", "fmaf", "rint", "rintf",
    "nearbyint", "nearbyintf", "sqrt", "sqrtf", "fabs", "fabsf", "pow", "powf", "exp", "expf", "exp2",
    "exp2f", "log", "logf", "log2", "log2f", "log10", "log10f", "sin", "sinf", "cos", "cosf", "fmin",
    "fminf", "fmax", "fmaxf", "copysign", "copysignf", "ldexp", "ldexpf", "frexp", "frexpf",
)

# The host libraries whose symbols are always reserved: the C library,
# libm (the driver links it for float intrinsics) and libpthread.
BASE_LIBS = ("c", "m", "pthread")

_lib_cache: dict[str, set[str]] = {}
_lib_digest: dict[str, str] = {}
_file_cache: dict[str, set[str]] = {}


def is_implementation_name(name: str) -> bool:
    """C reserves identifiers starting with `__` or `_` and a capital letter
    for the implementation (C11 7.1.3)."""
    if name.startswith("__wrap_"):
        return False  # the linker's `--wrap=sym` calls it (D-339)
    if len(name) >= 2 and name[0] == "_":
        return name[1] == "_" or ("A" <= name[1] <= "Z")
    return False


def reserved_reason(name: str, libs: list[str], host: bool) -> str:
    """Why ``name`` may not be exported ("" when it may).  ``libs``: the
    program's `@link` libraries; ``host``: the build target is the Linux
    host, so the host's libraries are the ones the program links."""
    if name in RUNTIME_SYMBOLS:
        return "the program's start-up and stack checks call it"
    if name in LIBCALL_SYMBOLS:
        return "the compiler emits calls to it for copies and float operations"
    if is_implementation_name(name):
        return "C reserves names starting with `__` or `_` and a capital letter for the implementation"
    if not host:
        return ""
    for lib in BASE_LIBS:
        if name in library_symbols(lib):
            return "the C library defines it" if lib != "m" else "the C math library defines it"
    for lib in libs:
        if name in library_symbols(lib):
            return f"the linked library `{lib}` defines it"
    return ""


def library_symbols(lib: str) -> set[str]:
    """The symbols the shared library ``lib`` (as in ``-l lib``) defines,
    or an empty set when it cannot be found or read."""
    got = _lib_cache.get(lib)
    if got is not None:
        inputs.note("csyms", lib, _lib_digest[lib])  # the build cache's input log (phase 7c)
        return got
    out: set[str] = set()
    path = find_library(lib)
    if path != "":
        out = file_symbols(path, 0)
    _lib_cache[lib] = out
    _lib_digest[lib] = inputs.symbols_digest(out)
    inputs.note("csyms", lib, _lib_digest[lib])
    return out


def find_library(lib: str) -> str:
    """The path of ``lib<lib>.so`` as the C compiler would link it, or ""."""
    cc = os.environ.get("CC", "").strip()
    cmd = shlex.split(cc) if cc else ["clang" if shutil.which("clang") is not None else "cc"]
    try:
        proc = subprocess.run(cmd + ["-print-file-name=lib" + lib + ".so"], capture_output=True, text=True,
                              timeout=10)
    except (OSError, subprocess.SubprocessError):
        return ""
    path = proc.stdout.strip()
    if proc.returncode != 0 or not os.path.isabs(path) or not os.path.isfile(path):
        return ""
    return path


def file_symbols(path: str, depth: int) -> set[str]:
    """The defined dynamic symbols of the ELF file ``path``, or of the
    shared objects a linker script there names (``depth`` bounds the
    script chain)."""
    got = _file_cache.get(path)
    if got is not None:
        return got
    _file_cache[path] = set()  # a script naming itself ends here
    out: set[str] = set()
    try:
        with open(path, "rb") as f:
            data = f.read()
    except OSError:
        return out
    if data[:4] == b"\x7fELF":
        out = elf_defined_symbols(data)
    elif depth < 4 and len(data) < 65536:
        text = data.decode("utf-8", errors="replace")
        for word in text.replace("(", " ").replace(")", " ").split():
            if os.path.isabs(word) and ".so" in os.path.basename(word) and os.path.isfile(word):
                out = out | file_symbols(word, depth + 1)
    _file_cache[path] = out
    return out


def elf_defined_symbols(data: bytes) -> set[str]:
    """The global and weak symbols an ELF64 little-endian shared object
    defines in its dynamic symbol table (version suffixes dropped)."""
    out: set[str] = set()
    if len(data) < 64 or data[4] != 2 or data[5] != 1:
        return out  # not ELF64 little-endian
    shoff = struct.unpack_from("<Q", data, 0x28)[0]
    shentsize = struct.unpack_from("<H", data, 0x3A)[0]
    shnum = struct.unpack_from("<H", data, 0x3C)[0]
    if shentsize < 64 or shoff + shnum * shentsize > len(data):
        return out
    for i in range(shnum):
        base = shoff + i * shentsize
        sh_type = struct.unpack_from("<I", data, base + 4)[0]
        if sh_type != 11:  # SHT_DYNSYM
            continue
        off = struct.unpack_from("<Q", data, base + 0x18)[0]
        size = struct.unpack_from("<Q", data, base + 0x20)[0]
        link = struct.unpack_from("<I", data, base + 0x28)[0]
        entsize = struct.unpack_from("<Q", data, base + 0x38)[0]
        if link >= shnum or entsize < 24 or off + size > len(data):
            return out
        sbase = shoff + link * shentsize
        stroff = struct.unpack_from("<Q", data, sbase + 0x18)[0]
        strsize = struct.unpack_from("<Q", data, sbase + 0x20)[0]
        if stroff + strsize > len(data):
            return out
        count = size // entsize
        for k in range(1, count):
            e = off + k * entsize
            st_name = struct.unpack_from("<I", data, e)[0]
            info = data[e + 4]
            shndx = struct.unpack_from("<H", data, e + 6)[0]
            bind = info >> 4
            if shndx == 0 or (bind != 1 and bind != 2) or st_name >= strsize:
                continue
            start = stroff + st_name
            end = data.find(b"\x00", start, stroff + strsize)
            if end < 0:
                continue
            out.add(data[start:end].decode("utf-8", errors="replace"))
        return out
    return out
