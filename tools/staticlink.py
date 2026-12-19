"""Static executables: the LLVM-libc directory, the link command and the
undefined-symbol check (spec 8.3, 8.4).

``--static`` links the program with LLVM-libc built in full-build mode, the
only libc charmc supports on Linux.  A libc
directory ("LLVM-libc install") holds::

    lib/libc.a  lib/libm.a  lib/crt1.o  lib/crti.o  lib/crtn.o
    lib/libclang_rt.builtins-<arch>.a   include/   VERSION   COMPLETE

and is made by ``tools/llvm_libc_build.py`` into the cache entry
``<cache>/<llvm-version>-<arch>-<recipe-hash>/``.  When no directory is named,
``find_libc`` takes the entry of the pinned LLVM (third_party/deps.toml's ``[llvm]``) and the
current recipe (``pinned_libc_name``), never merely the newest one: the cache is shared by
checkouts pinning other LLVM commits.

An aws-lc entry holds ``lib/libcrypto.a`` and ``include/openssl/`` and is made by
``tools/awslc_build.py`` into ``<cache>/awslc-<version>-<arch>-<recipe-hash>/``;
``find_awslc`` takes the newest complete entry built against the recipe of the
LLVM-libc directory in use.

This module imports only the standard library, so ``tools/llvm_libc_probe.py``
(run with ``python -I``) can read archives with the same code the compiler
uses: ``ar_members`` / ``archive_symbols`` (a GNU or BSD ``ar`` of ELF64
objects) and ``elf_symbols`` (the ``.symtab`` of an ELF64 little-endian
object: defined and undefined global symbols).
"""

from __future__ import annotations

import os
import re
import itertools
import shlex
import struct
import sys
import functools
from typing import NamedTuple

# The files a libc directory must hold (relative paths).
REQUIRED_FILES = ("lib/libc.a", "lib/crt1.o", "lib/crti.o", "lib/crtn.o")
LIBC_ENV = "CHARMI_LLVM_LIBC"
CACHE_ENV = "CHARMI_LLVM_LIBC_CACHE"
# The aws-lc entry (``tools/awslc_build.py``): ``awslc-<version>-<arch>-<recipe>/`` holds
# ``lib/libcrypto.a`` and ``include/openssl/``.
AWSLC_REQUIRED = ("lib/libcrypto.a", "lib/libssl.a", "include/openssl/crypto.h")


class Vendored(NamedTuple):
    """A vendored static library and the cache-entry prefix its builder uses (charmc's
    ``staticlink.VENDORED``)."""
    lib: str
    prefix: str


VENDORED = (Vendored("crypto", "awslc-"), Vendored("sqlite3", "sqlite-"), Vendored("blake2", "blake2-"), Vendored("lz4", "lz4-"))
# AddressSanitizer's static runtime (``tools/asan_rt_build.py``), which ``--sanitize=address`` links (charmc's
# ``staticlink.ASAN_RT``).
ASAN_RT = Vendored("clang_rt.asan", "asan-rt-")

# The C functions the generated start-up calls (codegen.StartupGen maps the
# main thread's stack and starts it with POSIX calls only, the same in a
# static build as in a dynamic one and on macOS); macOS's CPU feature
# query (`sysctlbyname`) is never in a Linux object.
# tests/unit/test_static.py checks them against the ``c_fn`` / ``c_function``
# calls of codegen.py.
STARTUP_C_FUNCTIONS = (
    "getauxval", "mmap", "mprotect", "munmap", "pthread_attr_destroy", "pthread_attr_init",
    "pthread_attr_setstack", "pthread_create", "pthread_join", "signal", "write",
)
STARTUP_MACOS: tuple[str, ...] = ()
# The C library functions LLVM may emit calls to (memory, ``fmod``, the float
# intrinsics the target has no instruction for: ``driver.LIBM_INTRINSICS``).
COMPILER_EMITTED = (
    "memcpy", "memmove", "memset", "memcmp", "bcmp", "fmod", "fmodf", "floor", "floorf", "ceil", "ceilf",
    "trunc", "truncf", "round", "roundf", "roundeven", "roundevenf", "fma", "fmaf", "rint", "rintf",
    "nearbyint", "nearbyintf",
)

# `@link` libraries a static build maps to nothing (LLVM-libc has them all
# in libc.a), and the ones it refuses with F0202 and the reason.
LIBS_IN_LIBC = ("c", "m", "pthread", "rt", "util")
LIBS_REFUSED = {
    "dl": "`dlopen` needs a dynamic loader, which static executables do not have",
}


def builtins_name(arch: str) -> str:
    return "libclang_rt.builtins-" + arch + ".a"


def cache_root() -> str:
    """Where ``tools/llvm_libc_build.py`` puts its entries:
    ``$CHARMI_LLVM_LIBC_CACHE``, else ``$XDG_CACHE_HOME/charmc/llvm-libc``,
    else ``~/.cache/charmc/llvm-libc``."""
    env = os.environ.get(CACHE_ENV, "").strip()
    if env != "":
        return env
    xdg = os.environ.get("XDG_CACHE_HOME", "").strip()
    if xdg == "":
        xdg = os.path.join(os.path.expanduser("~"), ".cache")
    return os.path.join(xdg, "charmc", "llvm-libc")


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
        if name.startswith(("openssl-", "awslc-", "sqlite-", "llvm-libc-overlay-", "llvm-libc-wasm-")):
            continue
        if ("-" + arch + "-") in name and os.path.isfile(marker) and check_dir(d, arch) == "":
            found.append((os.path.getmtime(marker), d))
    found.sort(reverse=True)
    return [d for _, d in found]


def find_libc(arch: str, explicit: str | None) -> tuple[str, str]:
    """The LLVM-libc directory for ``arch`` and "", or "" and why none:
    ``explicit`` (``--llvm-libc``, ``[build] llvm-libc``), else
    ``$CHARMI_LLVM_LIBC``, else the pinned cache entry (``pinned_libc_name``); when this host cannot
    compute the recipe (no zig), the entry ``most_vendored`` picks among those of the pinned LLVM commit."""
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
    pinned = pinned_libc_name(arch)
    if pinned != "":
        d = os.path.join(cache_root(), pinned)
        if os.path.isfile(os.path.join(d, "COMPLETE")) and check_dir(d, arch) == "":
            return d, ""
        return "", missing_libc(pinned, arch)
    label = pinned_llvm_label()
    got = [d for d in cache_entries(arch) if label == "" or os.path.basename(d).startswith(label + "-" + arch + "-")]
    if len(got) > 0:
        return most_vendored(arch, got), ""
    return "", "no complete entry of LLVM `" + (label or "?") + "` for `" + arch + "` in `" + cache_root() + "`"


# The checkout these tools belong to: its recipe (patches, options, deps.toml pins) names the entries it looks for.
CHECKOUT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def vendored_hint(targets: str = "") -> str:
    """The command that builds this checkout's missing vendored entries.  An entry's name carries the recipe hash
    of the checkout that computed it, and checkouts of different commits compute different ones: an entry another
    checkout built may not be the one this checkout looks for, so the command names this checkout."""
    make = "make -C " + shlex.quote(CHECKOUT) + " vendored" + (" TARGETS=" + targets if targets else "")
    return f"run `{make}` (this checkout's recipe: an entry another checkout built can have another hash)"


def missing_libc(name: str, arch: str) -> str:
    """Why there is no LLVM-libc: the pinned entry ``name`` is not built, and the command that builds it."""
    return (f"the LLVM-libc entry `{name}` of the pinned LLVM (third_party/deps.toml [llvm]) is not built in "
            f"`{cache_root()}`: run `cd {shlex.quote(CHECKOUT)} && ./x run -- uv run --group libcbuild python tools/deps.py build "
            f"llvm-libc --arch {arch}` (about 10 minutes; this checkout's recipe: an entry another checkout built can have another hash)")


def pinned_llvm_label() -> str:
    """``<version>-<commit[:12]>`` of third_party/deps.toml's ``[llvm]`` pin (the LLVM-libc entries' name prefix,
    tools/llvm_libc_build.py's ``LLVM_LABEL``); "" outside a checkout."""
    try:
        import tomllib
        with open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "third_party",
                               "deps.toml"), "rb") as f:
            pin = tomllib.load(f)["llvm"]
        return str(pin["version"]) + "-" + str(pin["commit"])[:12]
    except (OSError, KeyError, ImportError, ValueError):
        return ""


@functools.lru_cache(maxsize=None)
def pinned_libc_name(arch: str) -> str:
    """The name of the LLVM-libc cache entry this checkout's pin and recipe give for ``arch``
    (tools/llvm_libc_build.py's ``entry_name``), or "" when this host cannot compute the recipe: no zig (whose
    kernel headers the recipe names), or no tools/ beside this module.  Imported on demand, so this module still
    imports only the standard library."""
    tools = os.path.dirname(os.path.abspath(__file__))
    if tools not in sys.path:
        sys.path.insert(0, tools)
    try:
        import llvm_libc_build
        return str(llvm_libc_build.entry_name(arch))
    except (ImportError, OSError, SystemExit, ValueError, KeyError):
        return ""


def most_vendored(arch: str, libcs: list[str]) -> str:
    """Of the LLVM-libc entries ``libcs`` (newest first), the one the most ``VENDORED``
    dependencies were built against, the newest on a tie: a newer LLVM-libc built alone
    (another checkout's recipe) does not hide the one aws-lc and SQLite were built against.
    The same rule as charmc's ``staticlink.most_vendored``."""
    best, best_count = libcs[0], 0
    for libc in libcs:
        count = sum(1 for v in VENDORED if find_vendored(v, arch, libc) != "")
        if count > best_count:
            best, best_count = libc, count
    return best


# -- the aws-lc entry -------------------------------------------------------

def libc_recipe(libc_dir: str) -> str:
    """The recipe hash of an LLVM-libc directory: the ``recipe HASH`` of its
    ``VERSION`` file, else the 12 hex digits ending its name; "" for a
    directory carrying neither (a hand-made one)."""
    try:
        with open(os.path.join(libc_dir, "VERSION"), encoding="utf-8") as f:
            m = re.search(r"recipe ([0-9a-f]{12})", f.read())
        if m is not None:
            return m.group(1)
    except OSError:
        pass
    m2 = re.search(r"-([0-9a-f]{12})$", os.path.basename(os.path.normpath(libc_dir)))
    if m2 is not None:
        return m2.group(1)
    return ""


def check_awslc_dir(path: str) -> str:
    """Why ``path`` is no aws-lc entry ("" when it is): it needs ``lib/libcrypto.a`` and
    ``include/openssl/``."""
    if not os.path.isdir(path):
        return f"`{path}` is not a directory"
    for rel in AWSLC_REQUIRED:
        if not os.path.isfile(os.path.join(path, rel)):
            return f"`{path}` has no `{rel}`"
    return ""


def entry_target(name: str) -> str:
    """The target of a cache entry name ``<...>-<target>-<recipe>`` (charmc's ``entry_target``)."""
    parts = name.rsplit("-", 2)
    return parts[1] if len(parts) == 3 else ""


def check_vendored_dir(path: str, v: Vendored) -> str:
    """Why ``path`` is no usable entry of ``v`` ("" when it is): a COMPLETE file alone is not enough."""
    if v.prefix == "awslc-":
        return check_awslc_dir(path)
    rel = "lib/lib" + v.lib + ".a"
    return "" if os.path.isfile(os.path.join(path, rel)) else f"`{path}` has no `{rel}`"


def vendored_entries(arch: str, v: Vendored) -> list[str]:
    """The complete cache entries of ``v`` for ``arch``, newest first."""
    root = cache_root()
    found: list[tuple[float, str]] = []
    try:
        names = sorted(os.listdir(root))
    except OSError:
        return []
    for name in names:
        d = os.path.join(root, name)
        marker = os.path.join(d, "COMPLETE")
        if (name.startswith(v.prefix) and entry_target(name) == arch and os.path.isfile(marker)
                and check_vendored_dir(d, v) == ""):
            found.append((os.path.getmtime(marker), d))
    found.sort(reverse=True)
    return [d for _, d in found]


def awslc_entries(arch: str) -> list[str]:
    """The complete aws-lc cache entries for ``arch``, newest first."""
    return vendored_entries(arch, VENDORED[0])


def built_against(entry_dir: str) -> str:
    """The LLVM-libc recipe the entry's ``VERSION`` says it was built against: ``built against LLVM-libc HASH``
    (aws-lc), else ``libc HASH`` (SQLite and the other vendored entries); "" when it does not say.  The same
    rule as charmc's ``staticlink.built_against``."""
    try:
        with open(os.path.join(entry_dir, "VERSION"), encoding="utf-8") as f:
            text = f.read()
    except OSError:
        return ""
    m = re.search(r"built against LLVM-libc ([0-9a-f]{12})", text) or re.search(r"libc ([0-9a-f]{12})", text)
    return m.group(1) if m is not None else ""


def find_vendored(v: Vendored, arch: str, libc_dir: str) -> str:
    """The newest complete entry of ``v`` for ``arch`` built against the LLVM-libc ``libc_dir``
    (any entry when ``libc_dir`` is ""; none when it names no recipe, as charmc's ``built_for``); "" when there
    is none."""
    want = libc_recipe(libc_dir) if libc_dir != "" else ""
    inputs = recipe_inputs(v, arch)
    for d in vendored_entries(arch, v):
        if (libc_dir == "" or built_against(d) == want) and (inputs == "" or entry_inputs(d) == inputs):
            return d
    return ""


def entry_inputs(entry_dir: str) -> str:
    """The inputs digest an entry records (tools/cdep_build.py ``INPUTS_FILE``); "" when it records none."""
    try:
        with open(os.path.join(entry_dir, "INPUTS"), encoding="utf-8") as f:
            return f.read().strip()
    except OSError:
        return ""


def recipe_inputs(v: Vendored, arch: str) -> str:
    """The inputs digest of this tree's recipe of ``v`` for ``arch`` (charmc's ``recipes.inputs_for``); "" for a
    dependency with another builder, which is not keyed by deps.toml."""
    import cdep_build
    lib = next((l for l in cdep_build.c_libs() if l.name + "-" == v.prefix), None)
    return cdep_build.inputs_digest(lib, arch) if lib is not None and lib.builds_for(arch) else ""


def find_awslc(arch: str, libc_dir: str) -> tuple[str, str]:
    """The aws-lc entry for ``arch`` and "", or "" and why none: the newest complete cache entry
    built against the recipe of the LLVM-libc directory in use (a libc directory that names no
    recipe pairs with any entry)."""
    want = libc_recipe(libc_dir) if libc_dir != "" else ""
    stale: list[str] = []
    for d in awslc_entries(arch):
        have = built_against(d)
        if want == "" or have == want:
            return d, ""
        stale.append(os.path.basename(d))
    if len(stale) > 0:
        return "", ("the aws-lc entries in `" + cache_root() + "` (" + ", ".join(stale) + ") were built against "
                    "another LLVM-libc than `" + libc_dir + "` (recipe " + want + ")")
    return "", "no complete aws-lc entry for `" + arch + "` in `" + cache_root() + "`; build it with tools/awslc_build.py"



WRAPPERS = ("env", "ccache", "sccache", "distcc", "icecc")


def compiler_index(cc: list[str]) -> int:
    """The index of the compiler word of ``cc``, after leading wrapper (``ccache``, ``env``) and
    ``NAME=value`` words; ``len(cc)`` when there is none."""
    k = 0
    while k < len(cc) and ((not cc[k].startswith("-") and "=" in cc[k]) or os.path.basename(cc[k]) in WRAPPERS):
        k += 1
    return k


def is_clang(cc: list[str]) -> bool:
    """``cc`` drives clang: ``clang``, ``clang-21``, ``zig cc``, also behind ``ccache``."""
    k = compiler_index(cc)
    return k < len(cc) and ("clang" in os.path.basename(cc[k]) or is_zig_cc(cc))


def uses_triple_flag(cc: list[str]) -> bool:
    """``--target=`` is passed to clang proper; ``zig cc`` takes its own
    ``-target`` (from ``$CC``)."""
    k = compiler_index(cc)
    return k < len(cc) and "clang" in os.path.basename(cc[k])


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


# The entry symbol of a static-PIE executable (codegen.RSTART_SYMBOL).
RSTART_SYMBOL = "__charmi_rstart"


def is_zig_cc(cc: list[str]) -> bool:
    """``zig cc`` / ``zig c++`` (also behind ``ccache``): its driver refuses ``-z pack-relative-relocs``
    so a static-PIE link goes to ``zig ld.lld`` directly."""
    k = compiler_index(cc)
    return k + 1 < len(cc) and os.path.basename(cc[k]) == "zig" and cc[k + 1] in ("cc", "c++")


DRIVER_ONLY_FLAGS = ("-pthread", "-static", "-static-pie", "-no-pie", "-rdynamic", "-nostdlib", "-nodefaultlibs",
                     "-nostartfiles")


def linker_args(args: list[str]) -> list[str]:
    """The clang-driver words ``args`` as the linker takes them, as clang does: ``-Wl,A,B`` is ``A`` ``B``
    (every comma splits, ``-Wl,--opt=a,b`` too), ``-Xlinker W`` is ``W``."""
    out: list[str] = []
    it = iter(args)
    for a in it:
        if a == "-Xlinker":
            out += list(itertools.islice(it, 1))
            continue
        if a in DRIVER_ONLY_FLAGS:
            continue
        if a.startswith("-Wl,"):
            out += [w for w in a[4:].split(",") if w]
        else:
            out.append(a)
    return out


# Every static link drops the sections nothing reaches (the vendored archives and charmc's objects have one per
# function and variable): the output's size.
GC_SECTIONS = "--gc-sections"
LLD_PIE_FLAGS = ["-static", "-pie", "--no-dynamic-linker", "-z", "text", "-z", "pack-relative-relocs", "-e", RSTART_SYMBOL,
                 GC_SECTIONS]


def static_link_command(cc: list[str], libc_dir: str, triple: str, arch: str, obj_path: str, output: str,
                        link_args: list[str], libs: list[str], entry_dir: str = "",
                        stub_path: str = "") -> list[str]:
    """The command that links ``obj_path`` into the static executable
    ``output`` against ``libc_dir``.  With ``stub_path`` (the
    self-relocation entry, codegen.self_relocation_object) it is a
    static-PIE:

        CC [--target=T] -static-pie -nostdlib -nostartfiles -Wl,-e,__charmi_rstart
           -Wl,--gc-sections -o OUT STUB.o crt1.o crti.o OBJ LINK_ARGS ...

    (``zig cc`` gets ``-static -pie``: it reads ``-static-pie`` as a static
    non-PIE link and then lacks ``_DYNAMIC``, measured); without, 7d's
    non-PIE ``ET_EXEC``:

        CC [--target=T] -static -nostdlib -nostartfiles -Wl,--gc-sections
           -o OUT crt1.o crti.o OBJ LINK_ARGS [-LENTRY/lib] -LDIR/lib -lLIB.. DIR/lib/libc.a DIR/lib/libm.a BUILTINS crtn.o

    ``-lcrypto`` (an `@link("crypto")`, which ``std.awslc`` carries) comes with ``-LENTRY/lib`` of the
    aws-lc entry and stands before libc.a, which it needs.

    No ``-pthread`` (threads are in libc.a), no ``-Wl,-z,now`` (no dynamic
    loader to bind lazily), no macOS flag.  libc.a and libm.a
    are named by path, not ``-lc -lm``: ``zig cc`` reads ``-lc`` as "link
    the target's own libc" and fails for ``-target ...-none``.
    ``-static`` alone gives a non-PIE ``ET_EXEC`` (clang ignores and warns
    about ``-no-pie`` beside it, measured with the real libc)."""
    lib = os.path.join(libc_dir, "lib")
    lld = stub_path != "" and is_zig_cc(cc)
    cmd = cc[:compiler_index(cc) + 1] + ["ld.lld"] if lld else list(cc)
    if uses_triple_flag(cc):
        cmd.append("--target=" + triple)
    if lld:
        cmd += LLD_PIE_FLAGS + ["-o", output, stub_path]
    elif stub_path == "":
        cmd += ["-static", "-nostdlib", "-nostartfiles", "-Wl," + GC_SECTIONS, "-o", output]
    else:
        pie = ["-static-pie"] if uses_triple_flag(cc) else ["-static", "-pie"]
        cmd += pie + ["-nostdlib", "-nostartfiles", "-Wl,-e," + RSTART_SYMBOL,
                      "-Wl,-z,pack-relative-relocs", "-Wl," + GC_SECTIONS, "-o", output, stub_path]
    cmd.append(os.path.join(lib, "crt1.o"))
    cmd.append(os.path.join(lib, "crti.o"))
    cmd.append(obj_path)
    for a in (linker_args(link_args) if lld else link_args):
        cmd.append(a)
    if entry_dir != "":
        cmd.append("-L" + os.path.join(entry_dir, "lib"))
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
    every symbol."""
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


# ELF ``e_machine`` of each architecture (an archive of another one is refused).
ELF_MACHINE = {"x86_64": 62, "aarch64": 183}
MACHINE_ARCH = {62: "x86_64", 183: "aarch64"}


def extra_inputs(link_args: list[str], libs: list[str], libc_dir: str, entry_dir: str = "") -> list[str]:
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
    if entry_dir != "":
        dirs.append(os.path.join(entry_dir, "lib"))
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


def is_wrapped_real(name: str, link_args: list[str]) -> bool:
    """``__real_NAME`` when the link wraps NAME (``-Wl,--wrap=NAME``):
    the linker resolves it to NAME itself."""
    real = name.removeprefix("__real_")
    return real != name and any(a.endswith("--wrap=" + real) for a in link_args)


def missing_symbols(object_code: bytes, libc_dir: str, arch: str, link_args: list[str], libs: list[str],
                    entry_dir: str = "") -> list[str]:
    """The symbols the static link of ``object_code`` (and the objects and
    archives it takes besides) leaves undefined, sorted: what the object
    and the extra inputs need, minus what they, ``libc.a`` and the compiler
    runtime define.  A name the linker defines itself (``_GLOBAL_OFFSET_TABLE_``,
    ``__ehdr_start``, ..) is not reported."""
    defined, needs = elf_symbols(object_code)
    for p in extra_inputs(link_args, libs, libc_dir, entry_dir):
        d, u = file_symbols(p)
        defined |= d
        needs |= u
    lib = os.path.join(libc_dir, "lib")
    avail = archive_index(os.path.join(lib, "libc.a")) | archive_index(os.path.join(lib, "libm.a"))
    avail |= archive_index(os.path.join(lib, builtins_name(arch)))
    out: list[str] = []
    for n in sorted(needs):
        if n in defined or n in avail or n in LINKER_SYMBOLS or is_wrapped_real(n, link_args):
            continue
        out.append(n)
    return out


# -- `--c-malloc=charmi` ---------------------

# What std.heap.cexport defines: every function of LLVM-libc's malloc family.
C_MALLOC_FAMILY = ("malloc", "free", "calloc", "realloc", "reallocarray", "aligned_alloc", "posix_memalign",
                   "memalign", "valloc", "pvalloc", "malloc_usable_size", "free_sized", "free_aligned_sized",
                   "mallopt", "mallinfo", "mallinfo2", "malloc_info", "malloc_iterate", "malloc_disable",
                   "malloc_enable", "malloc_disable_memory_tagging", "malloc_set_track_allocation_stacks",
                   "malloc_set_zero_contents", "malloc_set_pattern_fill_contents",
                   "malloc_set_add_large_allocation_slack")
# The member of LLVM-libc's libc.a that holds Scudo's malloc family (all weak).
MALLOC_MEMBER = "wrappers_c.cpp.o"

_family_cache: dict[tuple[str, float, int], set[str]] = {}


def weak_definitions(data: bytes) -> set[str]:
    """The weak symbols an ELF64 little-endian object defines (empty for
    anything else)."""
    out: set[str] = set()
    if len(data) < 64 or data[:4] != b"\x7fELF" or data[4] != 2 or data[5] != 1:
        return out
    shoff = struct.unpack_from("<Q", data, 0x28)[0]
    shentsize = struct.unpack_from("<H", data, 0x3A)[0]
    shnum = struct.unpack_from("<H", data, 0x3C)[0]
    if shentsize < 64 or shoff == 0 or shoff + shnum * shentsize > len(data):
        return out
    for i in range(shnum):
        base = shoff + i * shentsize
        if struct.unpack_from("<I", data, base + 4)[0] != SHT_SYMTAB:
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
        for k in range(1, size // entsize):
            e = off + k * entsize
            st_name = struct.unpack_from("<I", data, e)[0]
            shndx = struct.unpack_from("<H", data, e + 6)[0]
            if data[e + 4] >> 4 != STB_WEAK or shndx == 0 or st_name == 0 or st_name >= strsize:
                continue
            end = data.find(b"\x00", stroff + st_name, stroff + strsize)
            if end >= 0:
                out.add(data[stroff + st_name:end].decode("utf-8", errors="replace"))
        break
    return out


def libc_malloc_family(libc_dir: str) -> set[str]:
    """The weak C functions ``libc.a``'s ``MALLOC_MEMBER`` (Scudo's malloc
    family) defines (its C++ template instances, `_Z...`, are left out:
    nothing outside Scudo names them), cached by path, mtime and size; empty
    when the member is absent (a libc without Scudo)."""
    path = os.path.join(libc_dir, "lib", "libc.a")
    try:
        st = os.stat(path)
    except OSError:
        return set()
    key = (path, st.st_mtime, st.st_size)
    got = _family_cache.get(key)
    if got is None:
        got = set()
        try:
            with open(path, "rb") as f:
                data = f.read()
        except OSError:
            data = b""
        for name, body in ar_members(data):
            if name == MALLOC_MEMBER:
                got |= {n for n in weak_definitions(body) if not n.startswith("_Z")}
        _family_cache[key] = got
    return got


def c_malloc_missing(object_code: bytes, libc_dir: str) -> list[str]:
    """The malloc-family functions LLVM-libc's Scudo member defines that
    the program's object does not (sorted): with `--c-malloc=charmi` any of
    them would make the linker extract Scudo beside Charmi's allocator, and
    a block from one would be freed by the other."""
    defined, _ = elf_symbols(object_code)
    return sorted(n for n in libc_malloc_family(libc_dir) if n not in defined)


# Symbols the linker itself defines, and `__tls_get_addr`: an executable's link relaxes the general-dynamic TLS
# accesses of PIC objects (libc++abi's exception globals) to local-exec, so no libc needs it.
LINKER_SYMBOLS = frozenset((
    "_GLOBAL_OFFSET_TABLE_", "__ehdr_start", "__bss_start", "_edata", "_end", "etext", "_etext", "edata", "end",
    "__init_array_start", "__init_array_end", "__preinit_array_start", "__preinit_array_end", "__fini_array_start",
    "__fini_array_end", "__executable_start", "__rela_iplt_start", "__rela_iplt_end", "__dso_handle",
    "_DYNAMIC", "__global_pointer$", "_TLS_MODULE_BASE_", "__tls_get_addr",
))

# What a missing function is replaced by, for the F0202 help.
REPLACEMENTS = {
    "dlopen": "static executables have no dynamic loader; link the code in, or build without `--static`",
    "dlsym": "static executables have no dynamic loader; link the code in, or build without `--static`",
    "gethostbyname": "use `getaddrinfo` or `std.net` (`net.resolve`)",
    "getpwnam": "static executables have no name service switch; read `/etc/passwd` yourself",
    "getpwuid": "static executables have no name service switch; read `/etc/passwd` yourself",
}


# -- relocations and the static-PIE check -------------

SHT_RELA = 4
SHT_REL = 9
SHF_ALLOC = 2
# The absolute relocation types that cannot be in a position-independent
# executable (``-z text`` refuses them).
POSITION_DEPENDENT = {
    "x86_64": {10: "R_X86_64_32", 11: "R_X86_64_32S", 12: "R_X86_64_16", 14: "R_X86_64_8"},
    "aarch64": {258: "R_AARCH64_ABS32", 259: "R_AARCH64_ABS16", 263: "R_AARCH64_MOVW_UABS_G0",
                264: "R_AARCH64_MOVW_UABS_G0_NC", 265: "R_AARCH64_MOVW_UABS_G1",
                266: "R_AARCH64_MOVW_UABS_G1_NC", 267: "R_AARCH64_MOVW_UABS_G2",
                268: "R_AARCH64_MOVW_UABS_G2_NC", 269: "R_AARCH64_MOVW_UABS_G3", 270: "R_AARCH64_MOVW_SABS_G0"},
}
RELATIVE_TYPES = {"x86_64": 8, "aarch64": 1027}
RELOCATION_NAMES = {
    "x86_64": {0: "R_X86_64_NONE", 1: "R_X86_64_64", 5: "R_X86_64_COPY", 6: "R_X86_64_GLOB_DAT",
               7: "R_X86_64_JUMP_SLOT", 8: "R_X86_64_RELATIVE", 16: "R_X86_64_DTPMOD64",
               17: "R_X86_64_DTPOFF64", 18: "R_X86_64_TPOFF64", 37: "R_X86_64_IRELATIVE"},
    "aarch64": {0: "R_AARCH64_NONE", 257: "R_AARCH64_ABS64", 1024: "R_AARCH64_COPY",
                1025: "R_AARCH64_GLOB_DAT", 1026: "R_AARCH64_JUMP_SLOT", 1027: "R_AARCH64_RELATIVE",
                1028: "R_AARCH64_TLS_DTPMOD64", 1029: "R_AARCH64_TLS_DTPREL64", 1030: "R_AARCH64_TLS_TPREL64",
                1031: "R_AARCH64_TLSDESC", 1032: "R_AARCH64_IRELATIVE"},
}
# x86-64 / AArch64 TLS relocation types of an object that need the dynamic
# loader's `__tls_get_addr` or a GOT entry (general / local dynamic, initial
# exec, TLS descriptors): a static build's own code has none.
NON_LOCAL_EXEC_TLS = {
    "x86_64": {16, 17, 18, 19, 20, 21, 22, 34, 35, 36},
    "aarch64": set(range(512, 549)) | set(range(560, 570)),
}


def relocation_name(arch: str, rtype: int) -> str:
    got = RELOCATION_NAMES.get(arch, {}).get(rtype)
    if got is None:
        got = POSITION_DEPENDENT.get(arch, {}).get(rtype)
    return got if got is not None else "relocation type " + str(rtype)


def _sections(data: bytes) -> list[tuple[int, int, int, int, int, int]] | None:
    """(name offset, type, flags, offset, size, info) of each section header
    of an ELF64 LE file, or None."""
    if len(data) < 64 or data[:4] != b"\x7fELF" or data[4] != 2 or data[5] != 1:
        return None
    shoff = struct.unpack_from("<Q", data, 0x28)[0]
    shentsize = struct.unpack_from("<H", data, 0x3A)[0]
    shnum = struct.unpack_from("<H", data, 0x3C)[0]
    if shentsize < 64 or shoff == 0 or shoff + shnum * shentsize > len(data):
        return None
    out = []
    for i in range(shnum):
        b = shoff + i * shentsize
        name, typ = struct.unpack_from("<II", data, b)
        flags = struct.unpack_from("<Q", data, b + 8)[0]
        off, size = struct.unpack_from("<QQ", data, b + 0x18)
        info = struct.unpack_from("<I", data, b + 0x2C)[0]
        out.append((name, typ, flags, off, size, info))
    return out


def _section_name(data: bytes, secs: list[tuple[int, int, int, int, int, int]], k: int) -> str:
    shstrndx = struct.unpack_from("<H", data, 0x3E)[0]
    if shstrndx >= len(secs):
        return ""
    stroff = secs[shstrndx][3]
    start = stroff + secs[k][0]
    end = data.find(b"\x00", start)
    return data[start:end].decode("utf-8", errors="replace") if end >= 0 else ""


def elf_relocations(data: bytes) -> list[tuple[str, int]]:
    """(section name, type) of every relocation of an ELF64 LE object in a
    ``SHT_RELA`` / ``SHT_REL`` section whose target section is loaded
    (``SHF_ALLOC``): the ``.rela.debug_*`` of debug information never reach
    the executable and are left out.  [] for anything else."""
    secs = _sections(data)
    if secs is None:
        return []
    out: list[tuple[str, int]] = []
    for k, (_, typ, _, off, size, info) in enumerate(secs):
        if typ != SHT_RELA and typ != SHT_REL:
            continue
        if info >= len(secs) or (secs[info][2] & SHF_ALLOC) == 0:
            continue
        ent = 24 if typ == SHT_RELA else 16
        if off + size > len(data):
            continue
        name = _section_name(data, secs, k)
        for e in range(off, off + size - ent + 1, ent):
            r_info = struct.unpack_from("<Q", data, e + 8)[0]
            out.append((name, r_info & 0xFFFFFFFF))
    return out


def position_dependent_relocations(path: str, arch: str) -> list[tuple[str, str]]:
    """(member, relocation name) of each object of ``path`` (an object or an
    ``ar`` archive) that has a relocation a position-independent executable
    cannot hold (``POSITION_DEPENDENT``), once per member and type."""
    try:
        with open(path, "rb") as f:
            data = f.read()
    except OSError:
        return []
    members = ar_members(data) if data[:8] == b"!<arch>\n" else [(os.path.basename(path), data)]
    bad = POSITION_DEPENDENT.get(arch, {})
    out: list[tuple[str, str]] = []
    for name, body in members:
        seen: set[int] = set()
        for _, t in elf_relocations(body):
            if t in bad and t not in seen:
                seen.add(t)
                out.append((name, bad[t]))
    return out


PT_DYNAMIC = 2
PT_INTERP = 3
ET_DYN = 3
DT_NEEDED = 1
DT_RELA = 7
DT_RELASZ = 8
DT_TEXTREL = 22
DT_JMPREL = 23
DT_PLTRELSZ = 2
DT_FLAGS = 30
DF_TEXTREL = 4


def check_static_pie(path: str, arch: str) -> str:
    """Why the linked ``path`` is not a static-PIE the self-relocation entry
    can start ("" when it is): ``ET_DYN``, no ``PT_INTERP``, a ``PT_DYNAMIC``
    with no ``DT_NEEDED`` and no text relocation, and every ``DT_RELA`` /
    ``DT_JMPREL`` entry ``R_*_RELATIVE`` or ``R_*_NONE`` (``DT_RELR`` holds
    only relative ones).  The relocation it names is the first other one
    """
    try:
        with open(path, "rb") as f:
            data = f.read()
    except OSError as exc:
        return f"`{path}` cannot be read: {exc}"
    if len(data) < 64 or data[:4] != b"\x7fELF" or data[4] != 2 or data[5] != 1:
        return f"`{path}` is not an ELF64 little-endian file"
    e_type = struct.unpack_from("<H", data, 0x10)[0]
    if e_type != ET_DYN:
        return f"`{path}` is not position-independent (ELF type {e_type}, not ET_DYN)"
    phoff = struct.unpack_from("<Q", data, 0x20)[0]
    phentsize = struct.unpack_from("<H", data, 0x36)[0]
    phnum = struct.unpack_from("<H", data, 0x38)[0]
    loads: list[tuple[int, int, int]] = []
    dyn: tuple[int, int] | None = None
    for i in range(phnum):
        b = phoff + i * phentsize
        if b + 56 > len(data):
            return f"`{path}` has a damaged program header table"
        p_type = struct.unpack_from("<I", data, b)[0]
        p_offset, p_vaddr = struct.unpack_from("<QQ", data, b + 8)
        p_filesz = struct.unpack_from("<Q", data, b + 0x20)[0]
        if p_type == PT_INTERP:
            return f"`{path}` names a dynamic loader (PT_INTERP)"
        if p_type == 1:
            loads.append((p_vaddr, p_offset, p_filesz))
        if p_type == PT_DYNAMIC:
            dyn = (p_offset, p_filesz)
    if dyn is None:
        return f"`{path}` has no dynamic section (PT_DYNAMIC)"

    def file_offset(vaddr: int) -> int:
        for v, o, n in loads:
            if v <= vaddr < v + n:
                return o + (vaddr - v)
        return -1

    tags: dict[int, int] = {}
    for e in range(dyn[0], min(dyn[0] + dyn[1], len(data) - 15), 16):
        tag, val = struct.unpack_from("<QQ", data, e)
        if tag == 0:
            break
        if tag == DT_NEEDED:
            return f"`{path}` needs a shared library (DT_NEEDED)"
        if tag == DT_TEXTREL or (tag == DT_FLAGS and (val & DF_TEXTREL) != 0):
            return f"`{path}` has relocations in its text (DT_TEXTREL)"
        tags[tag] = val
    ok = {RELATIVE_TYPES.get(arch, -1), 0}
    for addr_tag, size_tag in ((DT_RELA, DT_RELASZ), (DT_JMPREL, DT_PLTRELSZ)):
        if addr_tag not in tags:
            continue
        start = file_offset(tags[addr_tag])
        size = tags.get(size_tag, 0)
        if start < 0 or start + size > len(data):
            return f"`{path}` has a damaged relocation table"
        for e in range(start, start + size - 23, 24):
            t = struct.unpack_from("<Q", data, e + 8)[0] & 0xFFFFFFFF
            if t not in ok:
                return "needs the relocation `" + relocation_name(arch, t) + "`"
    return ""
