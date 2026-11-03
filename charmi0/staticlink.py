"""Static executables: the LLVM-libc directory, the link command and the
undefined-symbol check (phase 7d, decisions D-447 to D-453; spec 8.3, 8.4).

``--static`` links the program with LLVM-libc built in full-build mode, the
only static libc charmi0 supports (no musl, never static glibc).  A libc
directory ("LLVM-libc install") holds::

    lib/libc.a  lib/libm.a  lib/crt1.o  lib/crti.o  lib/crtn.o
    lib/libclang_rt.builtins-<arch>.a   include/   VERSION   COMPLETE

and is made by ``tools/llvm_libc_build.py`` into the cache entry
``<cache>/<llvm-version>-<arch>-<recipe-hash>/``.  ``find_libc`` takes the
newest complete entry of the architecture when no directory is named.

This module imports only the standard library, so ``tools/llvm_libc_probe.py``
(run with ``python -I``) can read archives with the same code the compiler
uses: ``ar_members`` / ``archive_symbols`` (a GNU or BSD ``ar`` of ELF64
objects) and ``elf_symbols`` (the ``.symtab`` of an ELF64 little-endian
object: defined and undefined global symbols).
"""

from __future__ import annotations

import os
import shlex
import struct

# The files a libc directory must hold (relative paths).
REQUIRED_FILES = ("lib/libc.a", "lib/crt1.o", "lib/crti.o", "lib/crtn.o")
LIBC_ENV = "CHARMI0_LLVM_LIBC"
CACHE_ENV = "CHARMI0_LLVM_LIBC_CACHE"

# The C functions the generated start-up calls (codegen.StartupGen and the
# stack measurement of ``foreign_limit``): in a dynamic build, in a static one
# (D-449: no ``pthread_getattr_np``, the main thread's stack is mapped by the
# start-up and given to ``pthread_attr_setstack``).  tests/unit/test_static.py
# checks both against the ``c_fn`` / ``c_function`` calls of codegen.py.
STARTUP_DYNAMIC = (
    "getauxval", "pthread_attr_destroy", "pthread_attr_getstack", "pthread_attr_init",
    "pthread_attr_setstacksize", "pthread_create", "pthread_getattr_np", "pthread_get_stackaddr_np",
    "pthread_get_stacksize_np", "pthread_join", "pthread_self", "signal", "write",
)
STARTUP_STATIC = (
    "getauxval", "mmap", "mprotect", "pthread_attr_destroy", "pthread_attr_init", "pthread_attr_setstack",
    "pthread_create", "pthread_join", "pthread_self", "signal", "write",
)
STARTUP_C_FUNCTIONS = STARTUP_STATIC
# The C library functions LLVM may emit calls to (memory, ``fmod``, the float
# intrinsics the target has no instruction for: ``driver.LIBM_INTRINSICS``).
COMPILER_EMITTED = (
    "memcpy", "memmove", "memset", "memcmp", "bcmp", "fmod", "fmodf", "floor", "floorf", "ceil", "ceilf",
    "trunc", "truncf", "round", "roundf", "roundeven", "roundevenf", "fma", "fmaf", "rint", "rintf",
    "nearbyint", "nearbyintf",
)

# `@link` libraries a static build maps to nothing (LLVM-libc has them all
# in libc.a), and the ones it refuses with D012 and the reason.
LIBS_IN_LIBC = ("c", "m", "pthread", "rt", "util")
LIBS_REFUSED = {
    "dl": "`dlopen` needs a dynamic loader, which static executables do not have",
    "crypto": "OpenSSL is built for glibc and cannot be linked against LLVM-libc",
    "ssl": "OpenSSL is built for glibc and cannot be linked against LLVM-libc",
}


def builtins_name(arch: str) -> str:
    return "libclang_rt.builtins-" + arch + ".a"


def cache_root() -> str:
    """Where ``tools/llvm_libc_build.py`` puts its entries:
    ``$CHARMI0_LLVM_LIBC_CACHE``, else ``$XDG_CACHE_HOME/charmi0/llvm-libc``,
    else ``~/.cache/charmi0/llvm-libc``."""
    env = os.environ.get(CACHE_ENV, "").strip()
    if env != "":
        return env
    xdg = os.environ.get("XDG_CACHE_HOME", "").strip()
    if xdg == "":
        xdg = os.path.join(os.path.expanduser("~"), ".cache")
    return os.path.join(xdg, "charmi0", "llvm-libc")


def check_dir(path: str, arch: str) -> str:
    """Why ``path`` is no LLVM-libc directory for ``arch`` ("" when it is)."""
    if not os.path.isdir(path):
        return f"`{path}` is not a directory"
    for rel in REQUIRED_FILES + ("lib/" + builtins_name(arch),):
        if not os.path.isfile(os.path.join(path, rel)):
            return f"`{path}` has no `{rel}`"
    if not os.path.isdir(os.path.join(path, "include")):
        return f"`{path}` has no `include/`"
    return ""


def cache_entries(arch: str) -> list[str]:
    """The complete cache entries for ``arch``, newest first."""
    root = cache_root()
    found: list[tuple[float, str]] = []
    try:
        names = sorted(os.listdir(root))
    except OSError:
        return []
    for name in names:
        d = os.path.join(root, name)
        marker = os.path.join(d, "COMPLETE")
        if ("-" + arch + "-") in name and os.path.isfile(marker) and check_dir(d, arch) == "":
            found.append((os.path.getmtime(marker), d))
    found.sort(reverse=True)
    return [d for _, d in found]


def find_libc(arch: str, explicit: str | None) -> tuple[str, str]:
    """The LLVM-libc directory for ``arch`` and "", or "" and why none:
    ``explicit`` (``--llvm-libc``, ``[build] llvm-libc``), else
    ``$CHARMI0_LLVM_LIBC``, else the newest cache entry."""
    if explicit is not None and explicit != "":
        why = check_dir(explicit, arch)
        if why != "":
            return "", why
        return explicit, ""
    env = os.environ.get(LIBC_ENV, "").strip()
    if env != "":
        why = check_dir(env, arch)
        if why != "":
            return "", "`$" + LIBC_ENV + "`: " + why
        return env, ""
    got = cache_entries(arch)
    if len(got) > 0:
        return got[0], ""
    return "", "no complete entry for `" + arch + "` in `" + cache_root() + "`"


def is_clang(cc: list[str]) -> bool:
    """``cc`` drives clang: ``clang``, ``clang-21``, ``zig cc``."""
    if len(cc) == 0:
        return False
    base = os.path.basename(cc[0])
    if "clang" in base:
        return True
    return base == "zig" and len(cc) > 1 and cc[1] == "cc"


def uses_triple_flag(cc: list[str]) -> bool:
    """``--target=`` is passed to clang proper; ``zig cc`` takes its own
    ``-target`` (from ``$CC``)."""
    return len(cc) > 0 and "clang" in os.path.basename(cc[0])


def link_flags(libs: list[str]) -> tuple[list[str], list[tuple[str, str]]]:
    """The ``-l`` flags of the `@link` libraries of a static build and the
    refused ones as (library, reason)."""
    flags: list[str] = []
    refused: list[tuple[str, str]] = []
    for lib in libs:
        if lib in LIBS_IN_LIBC:
            continue
        if lib in LIBS_REFUSED:
            refused.append((lib, LIBS_REFUSED[lib]))
            continue
        flag = "-l" + lib
        if flag not in flags:
            flags.append(flag)
    return flags, refused


def static_link_command(cc: list[str], libc_dir: str, triple: str, arch: str, obj_path: str, output: str,
                        link_args: list[str], libs: list[str]) -> list[str]:
    """The command that links ``obj_path`` into the static, non-PIE
    executable ``output`` against ``libc_dir``:

        CC [--target=T] -static -nostdlib -nostartfiles
           -o OUT crt1.o crti.o OBJ LINK_ARGS -LDIR/lib -lLIB.. DIR/lib/libc.a DIR/lib/libm.a BUILTINS crtn.o

    No ``-pthread`` (threads are in libc.a), no ``-Wl,-z,now`` (no dynamic
    loader to bind lazily), no macOS flag (D-447, D-448).  libc.a and libm.a
    are named by path, not ``-lc -lm``: ``zig cc`` reads ``-lc`` as "link
    the target's own libc" and fails for ``-target ...-none`` (D-455).
    ``-static`` alone gives a non-PIE ``ET_EXEC`` (clang ignores and warns
    about ``-no-pie`` beside it, measured with the real libc)."""
    lib = os.path.join(libc_dir, "lib")
    cmd = list(cc)
    if uses_triple_flag(cc):
        cmd.append("--target=" + triple)
    cmd += ["-static", "-nostdlib", "-nostartfiles", "-o", output]
    cmd.append(os.path.join(lib, "crt1.o"))
    cmd.append(os.path.join(lib, "crti.o"))
    cmd.append(obj_path)
    for a in link_args:
        cmd.append(a)
    cmd.append("-L" + lib)
    flags, _ = link_flags(libs)
    for f in flags:
        cmd.append(f)
    cmd.append(os.path.join(lib, "libc.a"))
    cmd.append(os.path.join(lib, "libm.a"))
    cmd.append(os.path.join(lib, builtins_name(arch)))
    cmd.append(os.path.join(lib, "crtn.o"))
    return cmd


def command_text(cmd: list[str]) -> str:
    return shlex.join(cmd)


# -- ELF and ar readers --------------------------------------------------------

SHT_SYMTAB = 2
STB_GLOBAL = 1
STB_WEAK = 2


def elf_symbols(data: bytes) -> tuple[set[str], set[str]]:
    """(defined, undefined) global symbols of an ELF64 little-endian
    object's ``.symtab``.  Weak undefined symbols need no definition and
    are left out of the second set; a ``STT_SECTION`` / file symbol has no
    name and is skipped.  Anything else (not ELF64 LE, malformed) gives two
    empty sets."""
    defined: set[str] = set()
    undefined: set[str] = set()
    if len(data) < 64 or data[:4] != b"\x7fELF" or data[4] != 2 or data[5] != 1:
        return defined, undefined
    shoff = struct.unpack_from("<Q", data, 0x28)[0]
    shentsize = struct.unpack_from("<H", data, 0x3A)[0]
    shnum = struct.unpack_from("<H", data, 0x3C)[0]
    if shentsize < 64 or shoff == 0 or shoff + shnum * shentsize > len(data):
        return defined, undefined
    for i in range(shnum):
        base = shoff + i * shentsize
        sh_type = struct.unpack_from("<I", data, base + 4)[0]
        if sh_type != SHT_SYMTAB:
            continue
        off = struct.unpack_from("<Q", data, base + 0x18)[0]
        size = struct.unpack_from("<Q", data, base + 0x20)[0]
        link = struct.unpack_from("<I", data, base + 0x28)[0]
        entsize = struct.unpack_from("<Q", data, base + 0x38)[0]
        if link >= shnum or entsize < 24 or off + size > len(data):
            return defined, undefined
        sbase = shoff + link * shentsize
        stroff = struct.unpack_from("<Q", data, sbase + 0x18)[0]
        strsize = struct.unpack_from("<Q", data, sbase + 0x20)[0]
        if stroff + strsize > len(data):
            return defined, undefined
        count = size // entsize
        for k in range(1, count):
            e = off + k * entsize
            st_name = struct.unpack_from("<I", data, e)[0]
            info = data[e + 4]
            shndx = struct.unpack_from("<H", data, e + 6)[0]
            bind = info >> 4
            if (bind != STB_GLOBAL and bind != STB_WEAK) or st_name == 0 or st_name >= strsize:
                continue
            start = stroff + st_name
            end = data.find(b"\x00", start, stroff + strsize)
            if end < 0:
                continue
            name = data[start:end].decode("utf-8", errors="replace")
            if shndx == 0:
                if bind == STB_GLOBAL:
                    undefined.add(name)
            else:
                defined.add(name)
        break
    return defined, undefined


def ar_members(data: bytes) -> list[tuple[str, bytes]]:
    """The members of a GNU/BSD ``ar`` archive (name, bytes), skipping the
    symbol table and the long-name table; [] for anything else.  Bounded by
    the data: a member whose size passes the end ends the walk."""
    out: list[tuple[str, bytes]] = []
    if data[:8] != b"!<arch>\n":
        return out
    pos = 8
    longnames = b""
    while pos + 60 <= len(data):
        hdr = data[pos:pos + 60]
        name = hdr[:16].decode("ascii", errors="replace").strip()
        try:
            size = int(hdr[48:58].decode("ascii").strip())
        except ValueError:
            break
        body_start = pos + 60
        if size < 0 or body_start + size > len(data):
            break
        body = data[body_start:body_start + size]
        if name == "/" or name == "/SYM64/" or name == "__.SYMDEF" or name == "__.SYMDEF SORTED":
            pass
        elif name == "//":
            longnames = body
        else:
            real = name
            if name.startswith("#1/"):  # BSD: the name is the first bytes of the body
                try:
                    n = int(name[3:])
                except ValueError:
                    n = 0
                real = body[:n].decode("utf-8", errors="replace").rstrip("\x00")
                body = body[n:]
            elif name.startswith("/") and name[1:].isdigit():
                at = int(name[1:])
                end = longnames.find(b"\n", at)
                if end < 0:
                    end = len(longnames)
                real = longnames[at:end].decode("utf-8", errors="replace").rstrip("/")
            elif name.endswith("/"):
                real = name[:-1]
            out.append((real, body))
        pos = body_start + size + (size & 1)
    return out


def archive_symbols(data: bytes) -> tuple[set[str], set[str]]:
    """(defined, undefined) symbols of all the members of an archive (the
    undefined set is what the members need, whether or not another member
    defines it)."""
    defined: set[str] = set()
    undefined: set[str] = set()
    for _, body in ar_members(data):
        d, u = elf_symbols(body)
        defined |= d
        undefined |= u
    return defined, undefined


def file_symbols(path: str) -> tuple[set[str], set[str]]:
    """(defined, undefined) of an object or archive file ((∅, ∅) when it
    cannot be read)."""
    try:
        with open(path, "rb") as f:
            data = f.read()
    except OSError:
        return set(), set()
    if data[:8] == b"!<arch>\n":
        return archive_symbols(data)
    return elf_symbols(data)


_index_cache: dict[tuple[str, float, int], set[str]] = {}


def archive_index(path: str) -> set[str]:
    """The symbols ``path`` (an archive) defines, cached per process by
    path, mtime and size."""
    try:
        st = os.stat(path)
    except OSError:
        return set()
    key = (path, st.st_mtime, st.st_size)
    got = _index_cache.get(key)
    if got is None:
        got = file_symbols(path)[0]
        _index_cache[key] = got
    return got


def check_archives(libc_dir: str, arch: str) -> str:
    """Why the archives of ``libc_dir`` cannot be read ("" when they can):
    ``libc.a`` and the compiler-rt builtins must be ``ar`` archives that
    define symbols, ``libm.a`` an ``ar`` archive (it may be empty).  A
    damaged install is reported as such, not as a missing function for
    every symbol (D-455)."""
    lib = os.path.join(libc_dir, "lib")
    for name in ("libc.a", builtins_name(arch)):
        if len(archive_index(os.path.join(lib, name))) == 0:
            return f"`{os.path.join(lib, name)}` is not an archive with symbols (damaged or truncated)"
    try:
        with open(os.path.join(lib, "libm.a"), "rb") as f:
            head = f.read(8)
    except OSError as exc:
        return f"`{os.path.join(lib, 'libm.a')}` cannot be read: {exc}"
    if head != b"!<arch>\n":
        return f"`{os.path.join(lib, 'libm.a')}` is not an archive (damaged or truncated)"
    return ""


def extra_inputs(link_args: list[str], libs: list[str], libc_dir: str) -> list[str]:
    """The object and archive files a static link takes besides the
    program's object and libc: the plain file names among ``link_args`` and
    each ``-lNAME`` found as ``libNAME.a`` in the ``-L`` directories (and
    the libc directory)."""
    files: list[str] = []
    dirs: list[str] = []
    for a in link_args:
        if a.startswith("-L") and len(a) > 2:
            dirs.append(a[2:])
        elif not a.startswith("-") and os.path.isfile(a):
            files.append(a)
    dirs.append(os.path.join(libc_dir, "lib"))
    names: list[str] = []
    for a in link_args:
        if a.startswith("-l") and len(a) > 2:
            names.append(a[2:])
    flags, _ = link_flags(libs)
    for f in flags:
        names.append(f[2:])
    for n in names:
        for d in dirs:
            p = os.path.join(d, "lib" + n + ".a")
            if os.path.isfile(p):
                files.append(p)
                break
    return files


def missing_symbols(object_code: bytes, libc_dir: str, arch: str, link_args: list[str], libs: list[str]) -> list[str]:
    """The symbols the static link of ``object_code`` (and the objects and
    archives it takes besides) leaves undefined, sorted: what the object
    and the extra inputs need, minus what they, ``libc.a`` and the compiler
    runtime define.  A name the linker defines itself (``_GLOBAL_OFFSET_TABLE_``,
    ``__ehdr_start``, ..) is not reported."""
    defined, needs = elf_symbols(object_code)
    for p in extra_inputs(link_args, libs, libc_dir):
        d, u = file_symbols(p)
        defined |= d
        needs |= u
    lib = os.path.join(libc_dir, "lib")
    avail = archive_index(os.path.join(lib, "libc.a")) | archive_index(os.path.join(lib, "libm.a"))
    avail |= archive_index(os.path.join(lib, builtins_name(arch)))
    out: list[str] = []
    for n in sorted(needs):
        if n in defined or n in avail or n in LINKER_SYMBOLS:
            continue
        out.append(n)
    return out


# Symbols the linker itself defines.
LINKER_SYMBOLS = frozenset((
    "_GLOBAL_OFFSET_TABLE_", "__ehdr_start", "__bss_start", "_edata", "_end", "etext", "_etext", "edata", "end",
    "__init_array_start", "__init_array_end", "__preinit_array_start", "__preinit_array_end", "__fini_array_start",
    "__fini_array_end", "__executable_start", "__rela_iplt_start", "__rela_iplt_end", "__dso_handle",
    "_DYNAMIC", "__global_pointer$", "_TLS_MODULE_BASE_",
))

# What a missing function is replaced by, for the D012 help (decisions D-450).
REPLACEMENTS = {
    "dlopen": "static executables have no dynamic loader; link the code in, or build without `--static`",
    "dlsym": "static executables have no dynamic loader; link the code in, or build without `--static`",
    "getaddrinfo": "use `std.net` (`net.resolve`), which resolves names itself in static builds",
    "freeaddrinfo": "use `std.net` (`net.resolve`), which resolves names itself in static builds",
    "gethostbyname": "use `std.net` (`net.resolve`), which resolves names itself in static builds",
    "getpwnam": "static executables have no name service switch; read `/etc/passwd` yourself",
    "getpwuid": "static executables have no name service switch; read `/etc/passwd` yourself",
}
