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

The source is cached by tools/deps.py; the entries go where the LLVM-libc entries are
(``staticlink.cache_root()``; ``--cache`` names another), one per architecture (``host``:
``--host``, the system compiler and C library) and recipe::

    awslc-<version>-<arch>-<recipe hash>/
        lib/libcrypto.a  lib/libssl.a  include/openssl/  LICENSE  UNDEFINED  VERSION  COMPLETE

An entry has exactly the layout of an OpenSSL entry (tools/openssl_build.py); charmc
links it for a program's `@link("crypto")` / `@link("ssl")` with no flag, statically
(docs/internals.md "Vendored dependencies").
libssl is NOT built: aws-lc's ssl/ is C++ and LLVM-libc has no libc++ (a follow-up slice), so
``lib/libssl.a`` is an empty placeholder.  The recipe hash includes the LLVM-libc entry's recipe hash.  The undefined-symbol
audit of openssl_build runs: every symbol the archives need must come from the libc
entry or the compiler-rt builtins.  Run it in CLAUDE.md's memory-capped scope
(``./x run -- uv run python tools/awslc_build.py``).

``--arch wasm32`` builds the wasm32-wasi entry (decision awslc-safe, slice M4a: charmc's wasm
seed hashes with aws-lc) with the pinned wasi-sdk (tools/wasi_sdk.py) instead of LLVM-libc:
its CMake toolchain file, wasi-libc, ``OPENSSL_NO_ASM`` and no threads (aws-lc's target.h
selects ``OPENSSL_NO_THREADS_CORRUPT_MEMORY_AND_LEAK_SECRETS_IF_THREADED`` for WASI; the seed
is single-threaded).  ``all`` is still x86_64 and aarch64.
"""

from __future__ import annotations

import hashlib
import os
import platform
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
sys.path.insert(0, HERE)

import deps  # noqa: E402  (tools/deps.py: the pin lives in third_party/deps.toml)
import openssl_build as ob  # noqa: E402  (the shared helpers: lock, audit, clang)
import staticlink  # noqa: E402
import wasi_sdk  # noqa: E402

_PIN = deps.manifest()["aws-lc"]
AWSLC_VERSION = _PIN["version"]
TARBALL_URL = _PIN["url"]
TARBALL_SHA256 = _PIN["sha256"]
TRIPLE = ob.TRIPLE
PROCESSOR = {"x86_64": "x86_64", "aarch64": "aarch64"}
# The target of an entry built with the system compiler and C library, for programs linked dynamically
# (`charmc run`, `charmc test` without `--static`): charmc links `<cache>/awslc-*-host-*/lib`.
HOST = "host"
# The wasm32-wasi entry: built with the wasi-sdk (no LLVM-libc), linked by charmc's wasi link.
WASM32 = "wasm32"
WASM32_TRIPLE = "wasm32-wasip1"
# wasi-libc's emulations aws-lc's portable C reaches for (signal.h, clock(), mman.h).
WASM32_C_FLAGS = "-D_WASI_EMULATED_SIGNAL -D_WASI_EMULATED_PROCESS_CLOCKS -D_WASI_EMULATED_MMAN"
SOURCE_DATE_EPOCH = ob.SOURCE_DATE_EPOCH

# cmake -D options in order (a recipe input).
OPTIONS = (
    ("CMAKE_BUILD_TYPE", "Release"),
    ("BUILD_SHARED_LIBS", "OFF"),
    ("BUILD_TESTING", "OFF"),
    ("BUILD_TOOL", "OFF"),
    ("BUILD_LIBSSL", "OFF"),
    ("DISABLE_GO", "ON"),
    ("CMAKE_POSITION_INDEPENDENT_CODE", "ON"),
    ("CMAKE_TRY_COMPILE_TARGET_TYPE", "STATIC_LIBRARY"),
    ("CMAKE_SYSTEM_NAME", "Linux"),
    ("CMAKE_C_COMPILER_WORKS", "ON"),
    ("CMAKE_CXX_COMPILER_WORKS", "ON"),
)


def log(text: str) -> None:
    sys.stderr.write("awslc_build: " + text + "\n")


def die(text: str) -> None:
    sys.exit("awslc_build: " + text)


def cache_root(override: str = "") -> str:
    return override or staticlink.cache_root()


def tool(name: str) -> str:
    """``name`` from the environment `uv run` made (the wheel), else the PATH."""
    here = os.path.join(os.path.dirname(sys.executable), name)
    if os.path.isfile(here):
        return here
    found = shutil.which(name)
    if found is None:
        die(name + " not found; run it as `uv run python tools/awslc_build.py` (cmake and ninja are "
            "wheels of the `libcbuild` dependency group)")
    assert found is not None
    return found


def perl_available() -> bool:
    return shutil.which("perl") is not None


def recipe_text(arch: str, libc_recipe: str, clang_version: str) -> str:
    triple = WASM32_TRIPLE if arch == WASM32 else TRIPLE.get(arch, HOST)
    text = AWSLC_VERSION + "\n" + TARBALL_SHA256 + "\n" + arch + " " + triple + "\n"
    text += "\n".join(k + "=" + v for k, v in OPTIONS) + "\n"
    text += "SOURCE_DATE_EPOCH=" + SOURCE_DATE_EPOCH + "\n" + clang_version + "\nlibc " + libc_recipe + "\n"
    return text


def recipe_hash(arch: str, libc_recipe: str, clang_version: str) -> str:
    return hashlib.sha256(recipe_text(arch, libc_recipe, clang_version).encode("utf-8")).hexdigest()[:12]


def entry_name(arch: str, rhash: str) -> str:
    return "awslc-" + AWSLC_VERSION + "-" + arch + "-" + rhash


def fetch_source() -> str:
    """The aws-lc source tree: the `aws-lc` entry of third_party/deps.toml (tools/deps.py), which
    downloads and sha256-checks it once into the deps cache."""
    return deps.fetch("aws-lc", deps.manifest())


def cmake_args(arch: str, src: str, libc_dir: str, resource_dir: str, ninja: str) -> list[str]:
    args = ["-S", src, "-B", ".", "-G", "Ninja", "-DCMAKE_MAKE_PROGRAM=" + ninja]
    if arch == WASM32:
        # the wasi-sdk toolchain file names the system (WASI), the compiler and the sysroot
        sdk = wasm32_sdk()
        args += ["-D" + k + "=" + v for k, v in OPTIONS if k != "CMAKE_SYSTEM_NAME"]
        return args + ["-DCMAKE_TOOLCHAIN_FILE=" + os.path.join(sdk, "share", "cmake", "wasi-sdk-p1.cmake"),
                       "-DWASI_SDK_PREFIX=" + sdk, "-DCMAKE_SYSTEM_PROCESSOR=wasm32", "-DOPENSSL_NO_ASM=1",
                       "-DDISABLE_PERL=ON", "-DCMAKE_C_FLAGS=" + WASM32_C_FLAGS]
    args += ["-D" + k + "=" + v for k, v in OPTIONS]
    if arch == HOST:
        args.append("-DCMAKE_SYSTEM_PROCESSOR=" + platform.machine())
    else:
        flags = ("--target=" + TRIPLE[arch] + " -nostdinc -isystem" + os.path.join(resource_dir, "include")
                 + " -isystem" + os.path.join(libc_dir, "include"))
        args += ["-DCMAKE_SYSTEM_PROCESSOR=" + PROCESSOR[arch], "-DCMAKE_C_FLAGS=" + flags,
                 "-DCMAKE_CXX_FLAGS=" + flags + " -nostdinc++",
                 # the assembler too: aws-lc's .S files are per-architecture (s2n-bignum on aarch64)
                 "-DCMAKE_ASM_FLAGS=--target=" + TRIPLE[arch]]
    if not perl_available():
        args.append("-DDISABLE_PERL=ON")
    return args


def wasm32_sdk() -> str:
    """The installed pinned wasi-sdk (tools/wasi_sdk.py), or a stop naming the command that installs it."""
    sdk = wasi_sdk.sdk_dir(wasi_sdk.cache_dir())
    if not wasi_sdk.installed(sdk):
        die("no wasi-sdk " + wasi_sdk.VERSION + " in " + sdk + "; install it with `uv run python tools/wasi_sdk.py`")
    return sdk


def build(arch: str, cache: str, jobs: int, keep: bool, libc_dir: str) -> str:
    why = "" if arch in (HOST, WASM32) else staticlink.check_dir(libc_dir, arch)
    if why != "":
        die("no usable LLVM-libc for " + arch + ": " + why)
    clang = os.path.join(wasm32_sdk(), "bin", "clang") if arch == WASM32 else ob.find_clang()
    lrecipe = {HOST: "system", WASM32: wasi_sdk.TAG}.get(arch) or ob.libc_recipe(libc_dir)
    rhash = recipe_hash(arch, lrecipe, ob.clang_version_line(clang))
    entry = os.path.join(cache, entry_name(arch, rhash))
    os.makedirs(cache, exist_ok=True)
    if os.path.isfile(os.path.join(entry, "COMPLETE")):
        log(entry + " is complete")
        return entry
    lock = ob.lock_entry(entry)
    try:
        if os.path.isfile(os.path.join(entry, "COMPLETE")):
            return entry
        return build_locked(arch, cache, jobs, keep, libc_dir, clang, lrecipe, rhash, entry)
    finally:
        os.close(lock)


def build_locked(arch: str, cache: str, jobs: int, keep: bool, libc_dir: str, clang: str, lrecipe: str,
                 rhash: str, entry: str) -> str:
    src = fetch_source()
    build_dir = entry + ".build"
    shutil.rmtree(build_dir, ignore_errors=True)
    shutil.rmtree(entry, ignore_errors=True)
    os.makedirs(build_dir)
    cmake, ninja = tool("cmake"), tool("ninja")
    env = dict(os.environ)
    env.update(CC=clang, CXX=shutil.which("clang++") or clang + "++", SOURCE_DATE_EPOCH=SOURCE_DATE_EPOCH, LC_ALL="C")
    env["PATH"] = os.path.dirname(ninja) + os.pathsep + env.get("PATH", "")
    resource_dir = "" if arch in (HOST, WASM32) else ob.clang_resource_dir(clang)
    ob.run([cmake] + cmake_args(arch, src, libc_dir, resource_dir, ninja), build_dir, env)
    ob.run([cmake, "--build", ".", "-j", str(jobs), "--target", "crypto"], build_dir, env)
    found = ""
    for dirpath, _, files in os.walk(build_dir):
        if "libcrypto.a" in files:
            found = os.path.join(dirpath, "libcrypto.a")
    if found == "":
        die("the build produced no libcrypto.a")
    # wasi-libc is the wasi-sdk's own, not an LLVM-libc entry: wasm-ld reports what it lacks at link time
    needed, missing = ([], []) if arch in (HOST, WASM32) else ob.archive_audit(found, libc_dir, arch)
    if missing:
        die("libcrypto.a / libssl.a need symbols the libc " + libc_dir + " does not define:\n  " + "\n  ".join(missing))
    lib = os.path.join(entry, "lib")
    os.makedirs(lib)
    shutil.copy2(found, os.path.join(lib, "libcrypto.a"))
    # libssl is C++ (BoringSSL's ssl/*.cc include <memory>) and LLVM-libc has no libc++: until a libc++
    # slice, libssl.a is an EMPTY archive (the entry layout wants one); SSL_* calls fail to link.
    subprocess.run([ob.find_tools().ar, "rcD", os.path.join(lib, "libssl.a")], check=True)
    inc = os.path.join(entry, "include")
    shutil.copytree(os.path.join(src, "include", "openssl"), os.path.join(inc, "openssl"))
    shutil.copy2(os.path.join(src, "LICENSE"), os.path.join(entry, "LICENSE"))
    with open(os.path.join(entry, "UNDEFINED"), "w", encoding="utf-8") as f:
        f.write("".join(n + "\n" for n in needed))
    with open(os.path.join(entry, "VERSION"), "w", encoding="utf-8") as f:
        f.write("aws-lc " + AWSLC_VERSION + " (" + arch + ", libcrypto only, built against LLVM-libc " + lrecipe + ", recipe " + rhash + ")\n")
    why = staticlink.check_openssl_dir(entry)
    if why != "":
        die("the install is incomplete: " + why)
    with open(os.path.join(entry, "COMPLETE"), "w", encoding="utf-8") as f:
        f.write("ok\n")
    if not keep:
        shutil.rmtree(build_dir, ignore_errors=True)
    return entry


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
        elif a == "--host":
            arches = [HOST]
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
        if libc_dir == "" and arch not in (HOST, WASM32):
            libc_dir, why = staticlink.find_libc(arch, None)
            if libc_dir == "":
                die("no LLVM-libc for " + arch + " (" + why + "); build it with "
                    "`uv run python tools/llvm_libc_build.py --arch " + arch + "`")
        sys.stdout.write(build(arch, root, jobs, keep, libc_dir) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
