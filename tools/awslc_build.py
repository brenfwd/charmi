#!/usr/bin/env python3
"""Builds aws-lc's libcrypto.a and libssl.a from source against LLVM-libc: the
only crypto library of Charmi's `std.awslc` (decision awslc-vendor).

    uv run python tools/awslc_build.py [--arch x86_64|aarch64|wasm32|all | --host] [--jobs N]
                                       [--cache DIR] [--libc DIR] [--keep-build]

The compiler never runs this.  It needs the LLVM-libc entry of the
architecture (``tools/llvm_libc_build.py``; ``--libc DIR`` names another), the
network once (the pin of third_party/deps.toml, fetched and sha256-checked by
tools/deps.py; no network and no cached archive is a stop, not a fallback),
the system clang, cmake and ninja (the PyPI wheels of pyproject.toml's
`libcbuild` group, so run it with `uv run`; a cmake / ninja on the PATH does too)
and Perl 5 when present (aws-lc then generates its assembler; without Perl the
build uses ``DISABLE_PERL=ON`` and aws-lc's pregenerated assembly; Go is never
used: ``DISABLE_GO=ON``).

The source is cached by tools/deps.py; the build cache is ``<repo>/build/awslc``
(``$CHARMI_AWSLC_CACHE``, ``--cache``), one entry per architecture and recipe::

    awslc-<version>-<arch>-<recipe hash>/
        lib/libcrypto.a  lib/libssl.a  include/openssl/  LICENSE  UNDEFINED  VERSION  COMPLETE

A program's `@link("crypto")` / `@link("ssl")` (std.awslc) links the entry of its target statically
(staticlink ``VENDORED``); aws-lc is the only crypto and TLS library (no OpenSSL).

libssl is C++ (aws-lc's ssl/*.cc), but it uses only header-only parts of the C++
standard library (<memory>, <algorithm>, <utility>, ...) and allocates through
OPENSSL_malloc, so it builds with ``-fno-exceptions -fno-rtti`` against libc++'s
HEADERS alone and links with no C++ runtime: no libc++.a, no libc++abi.a, no
operator new.  The headers come from the pinned llvm-project commit of
tools/llvm_libc_build.py (``LLVM_COMMIT``; a sparse fetch of libcxx/ into the
LLVM-libc cache's ``src/libcxx-<commit>``), configured for LLVM-libc by the
runtimes cmake (``LIBCXX_OPTIONS``) and installed into the build directory; the
audit below proves the archive needs nothing C++ at link time.  The recipe hash
includes the LLVM-libc entry's recipe hash and the libc++ commit and options.  The
undefined-symbol audit of openssl_build runs over both archives: every symbol they
need must come from libcrypto, the libc entry or the compiler-rt builtins.  Run it in CLAUDE.md's memory-capped scope
(``./x run -- uv run python tools/awslc_build.py``).

``--arch wasm32`` builds the wasm32-wasi entry (decision awslc-safe, slice M4a: charmc's wasm
seed hashes with aws-lc) against LLVM-libc for wasm32 (`tools/llvm_libc_wasm_build.py`):
``OPENSSL_NO_ASM`` and no threads (aws-lc's target.h selects
``OPENSSL_NO_THREADS_CORRUPT_MEMORY_AND_LEAK_SECRETS_IF_THREADED`` for WASI; the seed
is single-threaded).  ``all`` is still x86_64 and aarch64.
"""

from __future__ import annotations

import functools
import hashlib
import os
import platform
import shutil
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
sys.path.insert(0, HERE)

import deps  # noqa: E402  (tools/deps.py: the pin lives in third_party/deps.toml)
import llvm_libc_build  # noqa: E402  (the pinned llvm-project commit and its sparse fetch)
import llvm_libc_wasm_build  # noqa: E402  (LLVM-libc for wasm32-wasi)
import _common  # noqa: E402
import cache_entry  # noqa: E402  (atomic entries: stage, lock, rename)
import cbuild as ob  # noqa: E402  (the shared helpers: lock, audit, clang)
import staticlink  # noqa: E402

_PIN = deps.manifest()["aws-lc"]
AWSLC_VERSION = _PIN["version"]
TARBALL_URL = _PIN["url"]
TARBALL_SHA256 = _PIN["sha256"]
TRIPLE = ob.TRIPLE
PROCESSOR = {"x86_64": "x86_64", "aarch64": "aarch64"}
# The target of an entry built with the system compiler and C library, for programs linked dynamically
# (`charmc run`, `charmc test` without `--static`): charmc links `<cache>/awslc-*-host-*/lib`.
HOST = "host"
# The wasm32-wasi entry: built against LLVM-libc for wasm32 (`tools/llvm_libc_wasm_build.py`).
WASM32 = "wasm32"
WASM32_TRIPLE = "wasm32-unknown-wasip1"
WASM32_C_FLAGS = "-mbulk-memory"
SOURCE_DATE_EPOCH = ob.SOURCE_DATE_EPOCH

# cmake -D options in order (a recipe input).
OPTIONS = (
    ("CMAKE_BUILD_TYPE", "Release"),
    ("BUILD_SHARED_LIBS", "OFF"),
    ("BUILD_TESTING", "OFF"),
    ("BUILD_TOOL", "OFF"),
    ("BUILD_LIBSSL", "ON"),
    ("DISABLE_GO", "ON"),
    ("CMAKE_POSITION_INDEPENDENT_CODE", "ON"),
    ("CMAKE_TRY_COMPILE_TARGET_TYPE", "STATIC_LIBRARY"),
    ("CMAKE_SYSTEM_NAME", "Linux"),
    ("CMAKE_C_COMPILER_WORKS", "ON"),
    ("CMAKE_CXX_COMPILER_WORKS", "ON"),
)
# libssl's C++: no exceptions, no RTTI, so it needs no C++ runtime library.
CXX_ONLY_FLAGS = "-fno-exceptions -fno-rtti"

# The llvm-project directories the runtimes cmake reads to install libc++'s headers.
LIBCXX_SRC_DIRS = ("libcxx", "runtimes", "cmake", "libc", "third-party", "llvm/cmake", "llvm/utils")
LIBCXX_SRC_FILES = ("libcxx/include/__config_site.in", "LICENSE.TXT")
# The runtimes cmake -D options of the header install (a recipe input): libc++ over LLVM-libc's
# pthreads, everything that needs a compiled libc++ or a locale off, hardening off (no
# __libcpp_verbose_abort calls).
LIBCXX_OPTIONS = (
    ("LLVM_ENABLE_RUNTIMES", "libcxx"),
    ("RUNTIMES_USE_LIBC", "llvm-libc"),
    ("LIBCXX_HAS_PTHREAD_API", "ON"),
    ("LIBCXX_ENABLE_EXCEPTIONS", "OFF"),
    ("LIBCXX_ENABLE_RTTI", "OFF"),
    ("LIBCXX_ENABLE_LOCALIZATION", "OFF"),
    ("LIBCXX_ENABLE_WIDE_CHARACTERS", "OFF"),
    ("LIBCXX_ENABLE_FILESYSTEM", "OFF"),
    ("LIBCXX_ENABLE_RANDOM_DEVICE", "OFF"),
    ("LIBCXX_ENABLE_UNICODE", "OFF"),
    ("LIBCXX_ENABLE_TIME_ZONE_DATABASE", "OFF"),
    ("LIBCXX_ENABLE_SHARED", "OFF"),
    ("LIBCXX_CXX_ABI", "none"),
    ("LIBCXX_HARDENING_MODE", "none"),
    ("LIBCXX_INCLUDE_TESTS", "OFF"),
    ("LIBCXX_INCLUDE_BENCHMARKS", "OFF"),
    ("LLVM_INCLUDE_TESTS", "OFF"),
    ("CMAKE_C_COMPILER_WORKS", "ON"),
    ("CMAKE_CXX_COMPILER_WORKS", "ON"),
    ("CMAKE_TRY_COMPILE_TARGET_TYPE", "STATIC_LIBRARY"),
)


def log(text: str) -> None:
    sys.stderr.write("awslc_build: " + text + "\n")


die = functools.partial(_common.die, "awslc_build")


def cache_root(override: str = "") -> str:
    return override or staticlink.cache_root()


def tool(name: str) -> str:
    """cmake / ninja: ``ob.venv_tool`` (the `libcbuild` group's wheels)."""
    return ob.venv_tool(name)


def perl_available() -> bool:
    return shutil.which("perl") is not None


def recipe_text(arch: str, libc_recipe: str, clang_version: str) -> str:
    triple = WASM32_TRIPLE if arch == WASM32 else TRIPLE.get(arch, HOST)
    text = AWSLC_VERSION + "\n" + TARBALL_SHA256 + "\n" + arch + " " + triple + "\n"
    text += "\n".join(k + "=" + v for k, v in OPTIONS) + "\n"
    text += "SOURCE_DATE_EPOCH=" + SOURCE_DATE_EPOCH + "\n" + clang_version + "\nlibc " + libc_recipe + "\n"
    text += "size " + size_flags(arch) + "\n" + ob.PATH_MAP_RECIPE + "\n"
    text += "libc++ headers " + llvm_libc_build.LLVM_COMMIT + " " + CXX_ONLY_FLAGS + "\n"
    text += "\n".join(k + "=" + v for k, v in LIBCXX_OPTIONS) + "\n"
    return text


def recipe_hash(arch: str, libc_recipe: str, clang_version: str) -> str:
    return hashlib.sha256(recipe_text(arch, libc_recipe, clang_version).encode("utf-8")).hexdigest()[:12]


def entry_name(arch: str, rhash: str) -> str:
    return "awslc-" + AWSLC_VERSION + "-" + arch + "-" + rhash


def fetch_source() -> str:
    """The aws-lc source tree: the `aws-lc` entry of third_party/deps.toml (tools/deps.py), which
    downloads and sha256-checks it once into the deps cache."""
    return deps.fetch("aws-lc", deps.manifest())


def fetch_libcxx_source() -> str:
    """The llvm-project tree (``LLVM_COMMIT``) holding libcxx/, fetched once into the LLVM-libc cache."""
    out = os.path.join(staticlink.cache_root(), "src", "libcxx-" + llvm_libc_build.LLVM_COMMIT[:12])
    return llvm_libc_build.fetch_tree(out, LIBCXX_SRC_DIRS, LIBCXX_SRC_FILES)


def size_flags(arch: str) -> str:
    """cbuild's size flags of ``arch``'s archives (fat LTO objects only where they are ELF)."""
    elf = arch not in (HOST, WASM32) or (arch == HOST and ob.host_is_elf())
    return " ".join(ob.size_flags(elf))


def c_flags(arch: str, libc_dir: str, resource_dir: str) -> str:
    """The C flags: the target, clang's own headers, then LLVM-libc's; no system header; the size flags."""
    return ("--target=" + TRIPLE[arch] + " -nostdinc -isystem" + os.path.join(resource_dir, "include")
            + " -isystem" + os.path.join(libc_dir, "include") + " " + size_flags(arch))


def install_libcxx_headers(arch: str, build_dir: str, libc_dir: str, resource_dir: str, cmake: str, ninja: str,
                           env: dict[str, str]) -> str:
    """libc++'s headers configured for LLVM-libc (``LIBCXX_OPTIONS``), installed under ``build_dir``;
    returns their include directory (``include/c++/v1``).  Nothing is compiled."""
    obj = os.path.join(build_dir, "libcxx")
    inst = os.path.join(obj, "install")
    os.makedirs(obj)
    args = ["-S", os.path.join(fetch_libcxx_source(), "runtimes"), "-B", ".", "-G", "Ninja",
            "-DCMAKE_MAKE_PROGRAM=" + ninja, "-DCMAKE_INSTALL_PREFIX=" + inst,
            "-DCMAKE_CXX_FLAGS=" + c_flags(arch, libc_dir, resource_dir)]
    args += ["-D" + k + "=" + v for k, v in LIBCXX_OPTIONS]
    ob.run([cmake] + args, obj, env)
    ob.run([ninja, "install-cxx-headers"], obj, env)
    include = os.path.join(inst, "include", "c++", "v1")
    if not os.path.isfile(os.path.join(include, "__config_site")):
        die("the libc++ header install has no __config_site")
    return include


def option_args(arch: str) -> list[str]:
    """``OPTIONS`` as -D arguments.  A cross build names the system (Linux; a static library needs no
    try-compile); the host and wasm32 builds leave it to cmake (wasm32: the toolchain file; the host: its
    own system, so macOS keeps its Darwin headers -- naming Linux there adds -D_XOPEN_SOURCE=700)."""
    native = arch in (HOST, WASM32)
    return ["-D" + k + "=" + v for k, v in OPTIONS if not (native and k == "CMAKE_SYSTEM_NAME")]


def path_flags(src: str, build: str) -> str:
    """The source tree as ``aws-lc-<version>`` and cmake's build directory (generated sources) as ``aws-lc-build``
    in the archives (``cbuild.path_map_flags``)."""
    return " ".join(ob.path_map_flags(src, "aws-lc-" + AWSLC_VERSION) + ob.path_map_flags(build, "aws-lc-build"))


def cmake_args(arch: str, src: str, build: str, libc_dir: str, resource_dir: str, ninja: str,
               cxx_include: str) -> list[str]:
    """cmake's arguments for ``arch``, run in ``build`` (its build directory) on the source tree ``src``."""
    args = ["-S", src, "-B", ".", "-G", "Ninja", "-DCMAKE_MAKE_PROGRAM=" + ninja]
    paths = " " + path_flags(src, build)
    if arch == WASM32:
        flags = ("--target=" + WASM32_TRIPLE + " -nostdinc -isystem" + os.path.join(resource_dir, "include")
                 + " -isystem" + os.path.join(libc_dir, "include") + " " + WASM32_C_FLAGS + " " + size_flags(arch)
                 + paths)
        ar = llvm_libc_wasm_build.find_archiver("llvm-ar")
        ranlib = llvm_libc_wasm_build.find_archiver("llvm-ranlib")
        args += option_args(arch)
        return args + ["-DCMAKE_SYSTEM_NAME=Generic", "-DCMAKE_SYSTEM_PROCESSOR=wasm32",
                       "-DCMAKE_AR=" + ar, "-DCMAKE_RANLIB=" + ranlib,
                       "-DOPENSSL_NO_ASM=1", "-DDISABLE_PERL=ON", "-DBUILD_LIBSSL=OFF",
                       "-DCMAKE_C_FLAGS=" + flags]
    args += option_args(arch)
    if not perl_available():
        args.append("-DDISABLE_PERL=ON")
    if arch == HOST:
        flags = size_flags(arch) + paths
        return args + ["-DCMAKE_SYSTEM_PROCESSOR=" + platform.machine(), "-DCMAKE_C_FLAGS=" + flags,
                       "-DCMAKE_CXX_FLAGS=" + flags]
    flags = c_flags(arch, libc_dir, resource_dir) + paths
    # libc++'s headers come before the C headers they wrap (<cstdlib> include_next's <stdlib.h>).
    cxx_flags = ("--target=" + TRIPLE[arch] + " -nostdinc -nostdinc++ -isystem" + cxx_include + " -isystem"
                 + os.path.join(resource_dir, "include") + " -isystem" + os.path.join(libc_dir, "include")
                 + " " + CXX_ONLY_FLAGS + paths)
    # the assembler gets the target too (aarch64 assembly on an x86-64 host); CMAKE_ASM_FLAGS is
    # not derived from CMAKE_C_FLAGS
    args += ["-DCMAKE_SYSTEM_PROCESSOR=" + PROCESSOR[arch], "-DCMAKE_C_FLAGS=" + flags,
             "-DCMAKE_CXX_FLAGS=" + cxx_flags, "-DCMAKE_ASM_FLAGS=" + flags]
    return args


def wasm32_libc(explicit: str = "") -> str:
    """The installed LLVM-libc for wasm32 (tools/llvm_libc_wasm_build.py), or a stop naming the build command."""
    d = explicit or llvm_libc_wasm_build.find_wasm_libc()
    why = llvm_libc_wasm_build.check_entry(d) if d else "not built"
    if why != "":
        die("no LLVM-libc for wasm32 (" + why + "); build it with `uv run --group libcbuild python tools/deps.py build llvm-libc-wasm`")
    return d


def recipe_of(arch: str, libc_dir: str) -> tuple[str, str, str]:
    """(the clang, the libc recipe, the recipe hash) of ``arch``'s entry."""
    clang = ob.find_clang()
    lrecipe = "system" if arch == HOST else ob.libc_recipe(libc_dir)
    return clang, lrecipe, recipe_hash(arch, lrecipe, ob.clang_version_line(clang))


def entry_path(arch: str, cache: str, libc_dir: str) -> str:
    """The entry ``build`` makes or reuses for ``arch`` (tools/vendored.py checks it without building)."""
    return os.path.join(cache, entry_name(arch, recipe_of(arch, libc_dir)[2]))


def build(arch: str, cache: str, jobs: int, keep: bool, libc_dir: str) -> str:
    if arch == WASM32:
        why = llvm_libc_wasm_build.check_entry(libc_dir)
    elif arch == HOST:
        why = ""
    else:
        why = staticlink.check_dir(libc_dir, arch)
    if why != "":
        die("no usable LLVM-libc for " + arch + ": " + why)
    clang, lrecipe, rhash = recipe_of(arch, libc_dir)
    entry = os.path.join(cache, entry_name(arch, rhash))
    os.makedirs(cache, exist_ok=True)
    if cache_entry.is_complete(entry):
        log(entry + " is complete")
        return entry
    with cache_entry.exclusive(entry):
        if cache_entry.is_complete(entry):
            return entry
        return build_locked(arch, cache, jobs, keep, libc_dir, clang, lrecipe, rhash, entry)


def build_locked(arch: str, cache: str, jobs: int, keep: bool, libc_dir: str, clang: str, lrecipe: str,
                 rhash: str, entry: str) -> str:
    src = fetch_source()
    build_dir = entry + ".build"
    shutil.rmtree(build_dir, ignore_errors=True)
    os.makedirs(build_dir)
    final, entry = entry, cache_entry.stage_dir(entry)
    cmake, ninja = tool("cmake"), tool("ninja")
    env = dict(os.environ)
    env.update(CC=clang, CXX=shutil.which("clang++") or clang + "++", SOURCE_DATE_EPOCH=SOURCE_DATE_EPOCH, LC_ALL="C")
    env["PATH"] = os.path.dirname(ninja) + os.pathsep + env.get("PATH", "")
    resource_dir = "" if arch == HOST else ob.clang_resource_dir(clang)
    # libssl is C++ (BoringSSL's ssl/*.cc): the wasm32 entry has no libc++ for it, so it builds libcrypto
    # only and ships an EMPTY libssl.a (the entry layout wants one); SSL_* calls do not link for WASI.
    with_ssl = arch != WASM32
    cxx_include = "" if arch in (HOST, WASM32) else install_libcxx_headers(arch, build_dir, libc_dir, resource_dir,
                                                                           cmake, ninja, env)
    awslc_dir = os.path.join(build_dir, "aws-lc")
    os.makedirs(awslc_dir)
    ob.run([cmake] + cmake_args(arch, src, awslc_dir, libc_dir, resource_dir, ninja, cxx_include), awslc_dir, env)
    ob.run([cmake, "--build", ".", "-j", str(jobs), "--target", "crypto"] + (["ssl"] if with_ssl else []),
           awslc_dir, env)
    lib = os.path.join(entry, "lib")
    os.makedirs(lib)
    for sub, name in (("crypto", "libcrypto.a"), ("ssl", "libssl.a")):
        if sub == "ssl" and not with_ssl:
            # an empty archive is its magic alone (macOS's ar will not write one with no members)
            with open(os.path.join(lib, name), "wb") as f:
                f.write(b"!<arch>\n")
            continue
        built = os.path.join(awslc_dir, sub, name)
        if not os.path.isfile(built):
            die("the build produced no " + sub + "/" + name)
        shutil.copy2(built, os.path.join(lib, name))
    # libssl's needs that libcrypto does not define must all be libc (no C++ runtime symbol); wasm32 archives are
    # wasm objects (not ELF64): wasm-ld reports any unresolved symbol at link time.
    needed, missing = ([], []) if arch in (HOST, WASM32) else ob.archives_audit(lib, libc_dir, arch)
    if missing:
        die("libcrypto.a / libssl.a need symbols the libc " + libc_dir + " does not define:\n  " + "\n  ".join(missing))
    inc = os.path.join(entry, "include")
    shutil.copytree(os.path.join(src, "include", "openssl"), os.path.join(inc, "openssl"))
    shutil.copy2(os.path.join(src, "LICENSE"), os.path.join(entry, "LICENSE"))
    with open(os.path.join(entry, "UNDEFINED"), "w", encoding="utf-8") as f:
        f.write("".join(n + "\n" for n in needed))
    with open(os.path.join(entry, "VERSION"), "w", encoding="utf-8") as f:
        f.write("aws-lc " + AWSLC_VERSION + " (" + arch + ", libcrypto and libssl, built against LLVM-libc " + lrecipe + ", recipe " + rhash + ")\n")
    why = staticlink.check_awslc_dir(entry)
    if why != "":
        die("the install is incomplete: " + why)
    with open(os.path.join(entry, "COMPLETE"), "w", encoding="utf-8") as f:
        f.write("ok\n")
    cache_entry.publish(entry, final)
    if not keep:
        shutil.rmtree(build_dir, ignore_errors=True)
    return final


def main(argv: list[str]) -> int:
    arches = ["x86_64", "aarch64"]
    jobs = ob.parse_jobs(os.environ.get("CHARMI_CI_JOBS", "")) or os.cpu_count() or 4
    keep, cache, libc = False, "", ""
    i = 0
    while i < len(argv):
        a = argv[i]
        if a == "--arch" and i + 1 < len(argv):
            arches = arches if argv[i + 1] == "all" else [argv[i + 1]]
            i += 1
        elif a == "--jobs" and i + 1 < len(argv):
            jobs = ob.parse_jobs(argv[i + 1])
            if jobs == 0:
                sys.stderr.write("awslc_build: --jobs needs a positive integer\n")
                return 2
            i += 1
        elif a == "--cache" and i + 1 < len(argv):
            cache = argv[i + 1]
            i += 1
        elif a == "--libc" and i + 1 < len(argv):
            libc = argv[i + 1]
            i += 1
        elif a == "--host":
            arches = [HOST]
        elif a == "--keep-build":
            keep = True
        else:
            sys.stderr.write(__doc__ or "")
            return 2
        i += 1
    for arch in arches:
        if arch not in (HOST, WASM32) and arch not in TRIPLE:
            sys.stderr.write("awslc_build: unknown architecture " + arch + "\n")
            return 2
    if libc != "" and len(arches) != 1:
        sys.stderr.write("awslc_build: --libc names one architecture's entry; add --arch\n")
        return 2
    root = cache_root(cache)
    for arch in arches:
        libc_dir = libc
        if libc_dir == "" and arch == WASM32:
            libc_dir = wasm32_libc()
        elif libc_dir == "" and arch != HOST:
            libc_dir, why = staticlink.find_libc(arch, None)
            if libc_dir == "":
                die("no LLVM-libc for " + arch + " (" + why + "); build it with "
                    "`uv run python tools/llvm_libc_build.py --arch " + arch + "`")
        sys.stdout.write(build(arch, root, jobs, keep, libc_dir) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
