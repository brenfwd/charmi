#!/usr/bin/env python3
"""Builds libc++, libc++abi and libunwind as static archives against LLVM-libc: the C++ runtime of a
static charmc (LLVM, clang and lld are C++; decision dlopen, step 3) and of any C++ a static program links.

    uv run python tools/libcxx_build.py [--arch x86_64|aarch64|all] [--jobs N] [--cache DIR] [--libc DIR]
                                        [--lto] [--profile llvm] [--keep-build]

The sources are the runtimes of the pinned llvm-project commit of tools/llvm_libc_build.py (``LLVM_COMMIT``;
a sparse fetch of ``RUNTIME_SRC_DIRS`` into the LLVM-libc cache's ``src/runtimes-<commit>``), built by the
runtimes cmake (``OPTIONS``) with the system clang, cmake and ninja (pyproject.toml's `libcbuild` group, so
run it with `uv run`), clang's own headers and LLVM-libc's: no system header, no glibc, no libstdc++.  The
cache entry (in the LLVM-libc cache, as aws-lc's) is::

    libcxx-<commit12>-<arch>[-lto]-<recipe hash>/
        lib/libc++.a  lib/libc++abi.a  lib/libunwind.a  include/c++/v1/  LICENSE  VERSION  COMPLETE

``--lto`` builds the archives as full-LTO bitcode (``-flto=full``) for the release's LTO link of charmc;
the entry name carries ``-lto``.  Without it the archives are native objects, and the undefined-symbol
audit proves that everything they need comes from each other, the libc entry or the compiler-rt builtins.
Run it in CLAUDE.md's memory-capped scope (``./x run -- uv run python tools/libcxx_build.py``).
"""

from __future__ import annotations

import functools
import hashlib
import os
import shutil
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import _common  # noqa: E402
import cache_entry  # noqa: E402  (atomic entries: stage, lock, rename)
import cbuild as ob  # noqa: E402  (the shared helpers: clang, libc recipe, audit, jobs)
import llvm_libc_build  # noqa: E402  (the pinned llvm-project commit and its sparse fetch)

ENTRY = "libcxx"   # its third_party/deps.toml entry
import staticlink  # noqa: E402

PREFIX = "libcxx-"
LIBRARIES = ("libc++.a", "libc++abi.a", "libunwind.a")
# The llvm-project directories the runtimes cmake reads.
RUNTIME_SRC_DIRS = ("libcxx", "libcxxabi", "libunwind", "runtimes", "cmake", "libc", "third-party",
                    "llvm/cmake", "llvm/utils")
RUNTIME_SRC_FILES = ("libcxx/include/__config_site.in", "libcxxabi/src/cxa_exception.cpp",
                     "libunwind/src/libunwind.cpp", "LICENSE.TXT")
LTO_FLAG = "-flto=full"
# The archives only ever go into executables (static, no shared libraries), so their thread-locals use the
# initial-exec model: the PIC default (general-dynamic) calls `__tls_get_addr`, which LLVM-libc does not define and
# charmc's `--static` link check refuses (libc++abi's exception globals).
TLS_MODEL_FLAG = "-ftls-model=initial-exec"
# The runtimes cmake -D options in order (a recipe input): static only, over LLVM-libc and its pthreads,
# libc++abi and libunwind from this build, compiler-rt instead of libgcc, no locale-dependent or
# OS-database parts LLVM-libc does not provide.
OPTIONS = (
    ("CMAKE_BUILD_TYPE", "Release"),
    ("LLVM_ENABLE_RUNTIMES", "libunwind;libcxxabi;libcxx"),
    ("RUNTIMES_USE_LIBC", "llvm-libc"),
    ("CMAKE_POSITION_INDEPENDENT_CODE", "ON"),
    ("CMAKE_TRY_COMPILE_TARGET_TYPE", "STATIC_LIBRARY"),
    ("CMAKE_C_COMPILER_WORKS", "ON"),
    ("CMAKE_CXX_COMPILER_WORKS", "ON"),
    ("LIBUNWIND_ENABLE_SHARED", "OFF"),
    ("LIBUNWIND_USE_COMPILER_RT", "ON"),
    ("LIBCXXABI_ENABLE_SHARED", "OFF"),
    ("LIBCXXABI_USE_LLVM_UNWINDER", "ON"),
    ("LIBCXXABI_USE_COMPILER_RT", "ON"),
    ("LIBCXXABI_ENABLE_STATIC_UNWINDER", "ON"),
    ("LIBCXX_ENABLE_SHARED", "OFF"),
    ("LIBCXX_CXX_ABI", "libcxxabi"),
    ("LIBCXX_USE_COMPILER_RT", "ON"),
    ("LIBCXX_HAS_PTHREAD_API", "ON"),
    ("LIBCXX_ENABLE_LOCALIZATION", "OFF"),
    ("LIBCXX_ENABLE_WIDE_CHARACTERS", "OFF"),
    ("LIBCXX_ENABLE_FILESYSTEM", "OFF"),
    ("LIBCXX_ENABLE_RANDOM_DEVICE", "OFF"),
    ("LIBCXX_ENABLE_UNICODE", "OFF"),
    ("LIBCXX_ENABLE_TIME_ZONE_DATABASE", "OFF"),
    ("LIBCXX_HARDENING_MODE", "none"),
    ("LIBCXX_INCLUDE_TESTS", "OFF"),
    ("LIBCXX_INCLUDE_BENCHMARKS", "OFF"),
    ("LIBCXXABI_INCLUDE_TESTS", "OFF"),
    ("LIBUNWIND_INCLUDE_TESTS", "OFF"),
    ("LLVM_INCLUDE_TESTS", "OFF"),
)
# Option overrides by profile (a recipe input): "llvm" is the C++ runtime LLVM, clang and lld are built against
# (tools/llvm_static_build.py), with upstream's libcxx/cmake/caches/Generic-llvm-libc.cmake defaults: <sstream> and
# <locale>; wide characters (llvm/Support/ConvertUTF.h uses std::wstring on every OS; swprintf is one of LLVM-libc's
# experimental entrypoints, which tools/llvm_libc_build.py enables); std::random_device (ExponentialBackoff.h);
# <filesystem>.
PROFILES: dict[str, dict[str, str]] = {
    "": {},
    "llvm": {"LIBCXX_ENABLE_LOCALIZATION": "ON", "LIBCXX_ENABLE_UNICODE": "ON", "LIBCXX_ENABLE_WIDE_CHARACTERS": "ON",
             "LIBCXX_ENABLE_RANDOM_DEVICE": "ON", "LIBCXX_ENABLE_FILESYSTEM": "ON"},
}


def options(profile: str) -> list[tuple[str, str]]:
    over = PROFILES[profile]
    return [(k, over.get(k, v)) for k, v in OPTIONS]


def log(text: str) -> None:
    sys.stderr.write("libcxx_build: " + text + "\n")


die = functools.partial(_common.die, "libcxx_build")


def cache_root(override: str = "") -> str:
    return override or staticlink.cache_root()


# LLVM-libc's entrypoints for these architectures have no `dladdr`, which libunwind's findFunctionName uses by default
# (a static program has no dynamic symbols to find anyway).
NO_DLADDR_ARCHES = ("aarch64",)


def arch_flags(arch: str) -> list[str]:
    """The compile flags ``arch`` adds to every runtime (none on x86_64: its recipe is unchanged)."""
    return ["-D_LIBUNWIND_USE_DLADDR=0"] if arch in NO_DLADDR_ARCHES else []


def recipe_text(arch: str, libc_recipe: str, clang_version: str, lto: bool, profile: str = "") -> str:
    text = llvm_libc_build.LLVM_COMMIT + "\n" + arch + " " + ob.TRIPLE[arch] + "\n"
    text += "\n".join(k + "=" + v for k, v in options(profile)) + "\n"
    text += TLS_MODEL_FLAG + "\n" + clang_version + "\nlibc " + libc_recipe + "\n" + " ".join(size_flags(lto)) + "\n"
    text += "".join(f + "\n" for f in arch_flags(arch))
    return text + llvm_libc_build.recipe_patches(ENTRY)


def recipe_hash(arch: str, libc_recipe: str, clang_version: str, lto: bool, profile: str = "") -> str:
    text = recipe_text(arch, libc_recipe, clang_version, lto, profile)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]


def entry_name(arch: str, rhash: str, lto: bool = False, profile: str = "") -> str:
    return (PREFIX + llvm_libc_build.LLVM_COMMIT[:12] + "-" + arch + ("-" + profile if profile else "")
            + ("-lto" if lto else "") + "-" + rhash)


def recipe_of(arch: str, libc_dir: str, lto: bool, profile: str = "") -> tuple[str, str, str]:
    """(the clang, the libc recipe, the recipe hash) of ``arch``'s entry."""
    clang = ob.find_clang()
    lrecipe = ob.libc_recipe(libc_dir)
    return clang, lrecipe, recipe_hash(arch, lrecipe, ob.clang_version_line(clang), lto, profile)


def entry_path(arch: str, cache: str, libc_dir: str, lto: bool = False, profile: str = "") -> str:
    """The entry ``build`` makes or reuses for ``arch`` (tools/vendored.py checks it without building)."""
    return os.path.join(cache, entry_name(arch, recipe_of(arch, libc_dir, lto, profile)[2], lto, profile))


def check_entry(path: str) -> str:
    """Why ``path`` is no complete libc++ entry ("" when it is)."""
    for rel in [os.path.join("lib", n) for n in LIBRARIES] + [os.path.join("include", "c++", "v1", "__config_site")]:
        if not os.path.isfile(os.path.join(path, rel)):
            return "no " + rel + " in " + path
    return ""


def pristine_source() -> str:
    """The unpatched runtimes tree (the deps.toml hook API: `./x deps patch libcxx`)."""
    out = os.path.join(staticlink.cache_root(), "src", "runtimes-" + llvm_libc_build.LLVM_COMMIT[:12])
    return llvm_libc_build.fetch_tree(out, RUNTIME_SRC_DIRS, RUNTIME_SRC_FILES)


def fetch_source() -> str:
    """The runtimes tree with deps.toml ``[libcxx]``'s ``patches`` applied."""
    return llvm_libc_build.patched_tree(ENTRY, pristine_source())


def compile_flags(arch: str, libc_dir: str, resource_dir: str, lto: bool) -> str:
    """The target, the TLS model, clang's own headers then LLVM-libc's (no system header), and ``-flto=full`` for
    ``lto``; the size flags."""
    return ("--target=" + ob.TRIPLE[arch] + " " + TLS_MODEL_FLAG
            + " -nostdinc -isystem" + os.path.join(resource_dir, "include")
            + " -isystem" + os.path.join(libc_dir, "include") + " " + " ".join(size_flags(lto)))


def size_flags(lto: bool) -> tuple[str, ...]:
    """cbuild's size flags; the `-lto` entry is bitcode only (``LTO_FLAG``), the other fat LTO objects."""
    return ob.SECTION_FLAGS + (LTO_FLAG,) if lto else ob.size_flags()


def cmake_args(arch: str, src: str, inst: str, libc_dir: str, resource_dir: str, ninja: str, lto: bool,
               profile: str = "") -> list[str]:
    flags = " ".join([compile_flags(arch, libc_dir, resource_dir, lto)] + arch_flags(arch))
    args = ["-S", os.path.join(src, "runtimes"), "-B", ".", "-G", "Ninja", "-DCMAKE_MAKE_PROGRAM=" + ninja,
            "-DCMAKE_INSTALL_PREFIX=" + inst, "-DCMAKE_SYSTEM_NAME=Linux", "-DCMAKE_SYSTEM_PROCESSOR=" + arch,
            "-DCMAKE_C_COMPILER_TARGET=" + ob.TRIPLE[arch], "-DCMAKE_CXX_COMPILER_TARGET=" + ob.TRIPLE[arch],
            "-DCMAKE_ASM_COMPILER_TARGET=" + ob.TRIPLE[arch],
            "-DCMAKE_C_FLAGS=" + flags, "-DCMAKE_CXX_FLAGS=" + flags, "-DCMAKE_ASM_FLAGS=" + flags]
    if lto:
        tools = ob.find_tools()
        args += ["-DCMAKE_AR=" + tools.ar, "-DCMAKE_RANLIB=" + tools.ranlib]
    return args + ["-D" + k + "=" + v for k, v in options(profile)]


def build(arch: str, cache: str, jobs: int, keep: bool, libc_dir: str, lto: bool, profile: str = "") -> str:
    why = staticlink.check_dir(libc_dir, arch)
    if why != "":
        die("no usable LLVM-libc for " + arch + ": " + why)
    clang, lrecipe, rhash = recipe_of(arch, libc_dir, lto, profile)
    entry = os.path.join(cache, entry_name(arch, rhash, lto, profile))
    os.makedirs(cache, exist_ok=True)
    if cache_entry.is_complete(entry):
        return entry
    with cache_entry.exclusive(entry):
        if cache_entry.is_complete(entry):
            return entry
        return build_locked(arch, jobs, keep, libc_dir, clang, lrecipe, rhash, entry, lto, profile)


def build_locked(arch: str, jobs: int, keep: bool, libc_dir: str, clang: str, lrecipe: str, rhash: str,
                 entry: str, lto: bool, profile: str) -> str:
    src = fetch_source()
    build_dir = entry + ".build"
    shutil.rmtree(build_dir, ignore_errors=True)
    os.makedirs(build_dir)
    final, entry = entry, cache_entry.stage_dir(entry)
    cmake, ninja = ob.venv_tool("cmake"), ob.venv_tool("ninja")
    env = dict(os.environ, CC=clang, CXX=shutil.which("clang++") or clang + "++",
               SOURCE_DATE_EPOCH=ob.SOURCE_DATE_EPOCH, LC_ALL="C")
    env["PATH"] = os.path.dirname(ninja) + os.pathsep + env.get("PATH", "")
    inst = os.path.join(build_dir, "install")
    ob.run([cmake] + cmake_args(arch, src, inst, libc_dir, ob.clang_resource_dir(clang), ninja, lto, profile),
           build_dir, env)
    ob.run([ninja, "-j", str(jobs), "install-unwind", "install-cxxabi", "install-cxx"], build_dir, env)
    lib = os.path.join(entry, "lib")
    os.makedirs(lib)
    for name in LIBRARIES:
        built = os.path.join(inst, "lib", name)
        if not os.path.isfile(built):
            die("the build produced no " + name)
        shutil.copy2(built, os.path.join(lib, name))
    if not lto:
        missing = audit(lib, libc_dir, arch)
        if missing:
            die("the C++ runtime needs symbols the libc " + libc_dir + " does not define:\n  " + "\n  ".join(missing))
    shutil.copytree(os.path.join(inst, "include"), os.path.join(entry, "include"))
    shutil.copy2(os.path.join(src, "LICENSE.TXT"), os.path.join(entry, "LICENSE"))
    with open(os.path.join(entry, "VERSION"), "w", encoding="utf-8") as f:
        f.write("libc++/libc++abi/libunwind " + llvm_libc_build.LLVM_COMMIT[:12] + " (" + arch
                + (", profile " + profile if profile else "") + (", full LTO" if lto else "") + ", built against LLVM-libc " + lrecipe + ", recipe " + rhash + ")\n")
    why = check_entry(entry)
    if why != "":
        die("the install is incomplete: " + why)
    with open(os.path.join(entry, "COMPLETE"), "w", encoding="utf-8") as f:
        f.write("ok\n")
    cache_entry.publish(entry, final)
    if not keep:
        shutil.rmtree(build_dir, ignore_errors=True)
    return final


def audit(lib: str, libc_dir: str, arch: str) -> list[str]:
    """The symbols the three archives need that none of them, the libc entry nor the builtins define."""
    defined: set[str] = set()
    undefined: set[str] = set()
    for name in LIBRARIES:
        d, u = staticlink.file_symbols(os.path.join(lib, name))
        defined |= d
        undefined |= u
    libs = os.path.join(libc_dir, "lib")
    avail = set(staticlink.LINKER_SYMBOLS)
    for name in ("libc.a", "libm.a", staticlink.builtins_name(arch)):
        avail |= staticlink.archive_index(os.path.join(libs, name))
    return sorted(s for s in undefined - defined if s not in avail)


def main(argv: list[str]) -> int:
    arches = ["x86_64", "aarch64"]
    jobs = ob.parse_jobs(os.environ.get("CHARMI_CI_JOBS", "")) or os.cpu_count() or 4
    keep, lto, cache, libc, profile = False, False, "", "", ""
    i = 0
    while i < len(argv):
        a = argv[i]
        if a in ("--arch", "--jobs", "--cache", "--libc", "--profile") and i + 1 < len(argv):
            v = argv[i + 1]
            i += 1
            if a == "--arch":
                arches = arches if v == "all" else [v]
            elif a == "--jobs":
                jobs = ob.parse_jobs(v)
                if jobs == 0:
                    sys.stderr.write("libcxx_build: --jobs needs a positive integer\n")
                    return 2
            elif a == "--cache":
                cache = v
            elif a == "--profile":
                if v not in PROFILES:
                    sys.stderr.write("libcxx_build: unknown profile " + v + "\n")
                    return 2
                profile = v
            else:
                libc = v
        elif a == "--lto":
            lto = True
        elif a == "--keep-build":
            keep = True
        else:
            sys.stderr.write(__doc__ or "")
            return 2
        i += 1
    for arch in arches:
        if arch not in ob.TRIPLE:
            sys.stderr.write("libcxx_build: unknown architecture " + arch + "\n")
            return 2
    if libc != "" and len(arches) != 1:
        sys.stderr.write("libcxx_build: --libc names one architecture's entry; add --arch\n")
        return 2
    for arch in arches:
        libc_dir = libc
        if libc_dir == "":
            libc_dir, why = staticlink.find_libc(arch, None)
            if libc_dir == "":
                die("no LLVM-libc for " + arch + " (" + why + "); build it with "
                    "`uv run python tools/llvm_libc_build.py --arch " + arch + "`")
        sys.stdout.write(build(arch, cache_root(cache), jobs, keep, libc_dir, lto, profile) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
