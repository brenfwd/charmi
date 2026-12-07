#!/usr/bin/env python3
"""Builds LLVM, clang and lld as static libraries against LLVM-libc and libc++: what a fully static charmc links
(decision dlopen, slice 3; CLAUDE.md "Fully static").

    uv run python tools/llvm_static_build.py [--arch x86_64|aarch64] [--jobs N] [--cache DIR] [--lto] [--keep-build]

On Linux:

It follows https://libc.llvm.org/complete_runtimes_build.html with the pieces the other vendored entries already
build, all from the pinned llvm-project main commit (third_party/deps.toml ``[llvm]``, tools/llvm_libc_build.py
``LLVM_COMMIT``; the llvm-tip-of-tree policy):

- kernel headers: the LLVM-libc entry's ``include/{linux,asm,asm-generic}`` (tools/llvm_libc_build.py installs them);
- the runtimes: the LLVM-libc entry, and libc++ / libc++abi / libunwind over it with localization on
  (tools/libcxx_build.py ``--profile llvm``, upstream's Generic-llvm-libc.cmake choices);
- stage 2: ``llvm`` with ``clang;lld`` (``OPTIONS``: no PIC, libc++, static, ``TARGETS`` only), compiled by the system
  clang against those headers only and linked ``-static -nostdlib`` against those archives (its tablegens and
  llvm-config run on the build host, so the toolchain is proven before anything is installed).

On macOS (``host_os() == "darwin"``) a program may link only libSystem, so the entry carries its own C++ runtime:

- stage 1: libc++ and libc++abi, static only (``DARWIN_RUNTIME_OPTIONS``), over libSystem and its unwinder;
- stage 2: the same ``llvm`` build with ``DARWIN_OVERRIDES`` (PIC, as Mach-O needs; no ``-static`` executables; a
  static ``libclang.a``), compiled by the system clang (Apple's, or ``$CC``) for ``targets.MACOS_MIN`` against the
  stage-1 headers (``-nostdinc++``) and linked ``-nostdlib++`` against its archives.

The cache entry (beside the LLVM-libc entries, as aws-lc's) is::

    llvm-static-<commit12>-<arch>[-macos][-lto]-<recipe hash>/
        bin/llvm-config  lib/libLLVM*.a lib/libclang*.a lib/liblld*.a  include/  LICENSE  VERSION  COMPLETE
        (macOS also: lib/libc++.a lib/libc++abi.a include/c++/v1/)

``--lto`` (or ``CHARMI_LLVM_LTO=1``) compiles every archive (and libc++) as full-LTO bitcode (``-flto=full``) for the release's LTO link of
charmc.  tools/llvm_config.py's ``--link static`` takes ``bin/llvm-config`` from the entry
(``CHARMI_LLVM_STATIC=DIR`` names one).  Run it in CLAUDE.md's memory-capped scope with modest jobs
(``CHARMI_CI_JOBS=4 ./x run -- uv run python tools/llvm_static_build.py``): a cold build is about an hour on 4 jobs.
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
import cbuild as ob  # noqa: E402  (clang, libc recipe, jobs)
import libcxx_build  # noqa: E402  (the C++ runtime entry)
import llvm_libc_build  # noqa: E402  (the pinned llvm-project commit and its sparse fetch)
import staticlink  # noqa: E402
import targets  # noqa: E402  (MACOS_MIN)

PREFIX = "llvm-static-"
ENTRY = "llvm-static"   # its third_party/deps.toml entry
LIBCXX_PROFILE = "llvm"
SRC_DIRS = ("llvm", "clang", "lld", "cmake", "third-party", "libc", "libunwind")
# libc: LLVM Support shares its utilities; libunwind: lld MachO includes <mach-o/compact_unwind_encoding.h> from it.
SRC_FILES = ("llvm/CMakeLists.txt", "clang/CMakeLists.txt", "lld/CMakeLists.txt", "LICENSE.TXT")
# The back ends charmc's std.llvm uses (tools/llvm_config.py COMPONENTS).
TARGETS = "X86;AArch64;WebAssembly"
LTO_FLAG = libcxx_build.LTO_FLAG
# The archives an entry must hold (check_entry); the rest are what the cmake installs.
REQUIRED = ("lib/libLLVMCore.a", "lib/libLLVMX86CodeGen.a", "lib/libclangDriver.a", "lib/liblldELF.a",
            "bin/llvm-config", "include/llvm-c/Core.h")
# The stage-2 cmake -D options in order (a recipe input).  Tools are off: charmc links the libraries.
OPTIONS = (
    ("CMAKE_BUILD_TYPE", "Release"),
    ("LLVM_ENABLE_PROJECTS", "clang;lld"),
    ("LLVM_TARGETS_TO_BUILD", TARGETS),
    ("LLVM_ENABLE_PIC", "OFF"),
    ("LLVM_ENABLE_LIBCXX", "ON"),
    ("LLVM_BUILD_STATIC", "ON"),
    ("LLVM_ENABLE_ASSERTIONS", "OFF"),
    ("LLVM_ENABLE_THREADS", "ON"),
    ("LLVM_ENABLE_ZLIB", "OFF"),
    ("LLVM_ENABLE_ZSTD", "OFF"),
    ("LLVM_ENABLE_LIBXML2", "OFF"),
    ("LLVM_ENABLE_LIBEDIT", "OFF"),
    ("LLVM_ENABLE_LIBPFM", "OFF"),
    ("LLVM_ENABLE_Z3_SOLVER", "OFF"),
    ("LLVM_ENABLE_BINDINGS", "OFF"),
    ("LLVM_ENABLE_OCAMLDOC", "OFF"),
    ("LLVM_BUILD_TOOLS", "OFF"),
    ("LLVM_TOOL_LLVM_EXEGESIS_BUILD", "OFF"),  # its library is built even with the tools off; needs <signal.h> SIGKILL
    ("LLVM_BUILD_UTILS", "OFF"),
    ("LLVM_INCLUDE_TESTS", "OFF"),
    ("LLVM_INCLUDE_EXAMPLES", "OFF"),
    ("LLVM_INCLUDE_BENCHMARKS", "OFF"),
    ("LLVM_INCLUDE_DOCS", "OFF"),
    ("CLANG_BUILD_TOOLS", "OFF"),
    ("CLANG_ENABLE_STATIC_ANALYZER", "OFF"),
    ("CLANG_ENABLE_CIR", "OFF"),  # on by default at main, and it would pull in MLIR
    ("CLANG_INCLUDE_TESTS", "OFF"),
    ("CLANG_INCLUDE_DOCS", "OFF"),
    ("LLD_BUILD_TOOLS", "OFF"),
    ("LLVM_PARALLEL_LINK_JOBS", "1"),
)

LINUX, DARWIN = "linux", "darwin"
# macOS: every Mach-O object is position-independent, ld64 links no `-static` executable, libclang's archive is built
# only on request once PIC is on, and the shared libraries PIC would add (libLTO, libRemarks) are not wanted.  LZMA is
# off: CMake would find Homebrew's xz and the entry would need `-llzma` (a dylib) in every charmc link.
DARWIN_OVERRIDES = {"LLVM_ENABLE_PIC": "ON", "LLVM_BUILD_STATIC": "OFF", "LIBCLANG_BUILD_STATIC": "ON",
                    "LLVM_TOOL_LTO_BUILD": "OFF", "LLVM_TOOL_REMARKS_SHLIB_BUILD": "OFF", "LLVM_ENABLE_LZMA": "OFF"}
DARWIN_SRC_DIRS = SRC_DIRS + ("libcxx", "libcxxabi", "runtimes")
DARWIN_SRC_FILES = SRC_FILES + ("libcxx/include/__config_site.in", "libcxxabi/src/cxa_exception.cpp")
# The macOS C++ runtime the entry carries (stage 1): static only, libSystem's unwinder.
DARWIN_RUNTIME_LIBS = ("libc++.a", "libc++abi.a")
DARWIN_RUNTIME_OPTIONS = (
    ("CMAKE_BUILD_TYPE", "Release"),
    ("LLVM_ENABLE_RUNTIMES", "libcxxabi;libcxx"),
    ("LIBCXX_ENABLE_SHARED", "OFF"),
    ("LIBCXX_ENABLE_STATIC", "ON"),
    ("LIBCXXABI_ENABLE_SHARED", "OFF"),
    ("LIBCXXABI_ENABLE_STATIC", "ON"),
    ("LIBCXX_CXX_ABI", "libcxxabi"),
    ("LIBCXXABI_USE_LLVM_UNWINDER", "OFF"),
    ("LIBCXX_INCLUDE_TESTS", "OFF"),
    ("LIBCXX_INCLUDE_BENCHMARKS", "OFF"),
    ("LIBCXXABI_INCLUDE_TESTS", "OFF"),
    ("LLVM_INCLUDE_TESTS", "OFF"),
)
DARWIN_REQUIRED = REQUIRED + tuple("lib/" + n for n in DARWIN_RUNTIME_LIBS) + ("lib/libclang.a",
                                                                                "include/c++/v1/__config_site",
                                                                                "bin/clang", "bin/lld")


def host_os() -> str:
    return DARWIN if sys.platform == "darwin" else LINUX


def options(os_name: str) -> list[tuple[str, str]]:
    """``OPTIONS`` with ``os_name``'s overrides (new keys last)."""
    over = DARWIN_OVERRIDES if os_name == DARWIN else {}
    out = [(k, over.get(k, v)) for k, v in OPTIONS]
    return out + [(k, v) for k, v in over.items() if k not in dict(OPTIONS)]


def darwin_arch(arch: str) -> str:
    return "arm64" if arch == "aarch64" else arch


def triple(arch: str, os_name: str) -> str:
    """The target triple: LLVM-libc's on Linux, ``targets.llvm_triple``'s (the deployment minimum) on macOS."""
    return targets.llvm_triple(arch + "-macos") if os_name == DARWIN else ob.TRIPLE[arch]


def lto_wanted() -> bool:
    """``CHARMI_LLVM_LTO=1``: the release's full-LTO entry (tools/vendored.py builds it, tools/llvm_config.py links
    it)."""
    return os.environ.get("CHARMI_LLVM_LTO", "") == "1"


def log(text: str) -> None:
    sys.stderr.write("llvm_static_build: " + text + "\n")


die = functools.partial(_common.die, "llvm_static_build")


def cache_root(override: str = "") -> str:
    return override or staticlink.cache_root()


def host_arch() -> str:
    return os.uname().machine.replace("arm64", "aarch64")


def fetch_source(src_dirs: tuple[str, ...] = SRC_DIRS, src_files: tuple[str, ...] = SRC_FILES) -> str:
    """The unpatched tree of ``src_dirs`` (Linux's, or ``DARWIN_SRC_DIRS``)."""
    return llvm_libc_build.fetch_tree(os.path.join(staticlink.cache_root(), "src", "llvm-" + llvm_libc_build.LLVM_COMMIT[:12]
                                                   + ("-macos" if src_dirs == DARWIN_SRC_DIRS else "")),
                                      src_dirs, src_files)


def pristine_source() -> str:
    """The unpatched tree this host builds from (the deps.toml hook API: `./x deps patch llvm-static`): on macOS with
    the C++ runtime's sources."""
    if host_os() == DARWIN:
        return fetch_source(DARWIN_SRC_DIRS, DARWIN_SRC_FILES)
    return fetch_source()


def recipe_text(arch: str, libc_recipe: str, libcxx_entry: str, clang_version: str, lto: bool,
                os_name: str = LINUX) -> str:
    """On macOS ``libc_recipe`` and ``libcxx_entry`` are "": libSystem, and the entry's own runtime."""
    text = llvm_libc_build.LLVM_COMMIT + "\n" + arch + " " + triple(arch, os_name) + "\n"
    text += "\n".join(k + "=" + v for k, v in options(os_name)) + "\n"
    if os_name == DARWIN:
        text += clang_version + "\nlibSystem\nbins clang lld\nruntimes " + ";".join(k + "=" + v for k, v in DARWIN_RUNTIME_OPTIONS)
        return text + "\n" + (LTO_FLAG + "\n" if lto else "") + llvm_libc_build.recipe_patches(ENTRY)
    text += clang_version + "\nlibc " + libc_recipe + "\nlibcxx " + os.path.basename(libcxx_entry) + "\n"
    return text + (LTO_FLAG + "\n" if lto else "") + llvm_libc_build.recipe_patches(ENTRY)


def recipe_hash(arch: str, libc_recipe: str, libcxx_entry: str, clang_version: str, lto: bool,
                os_name: str = LINUX) -> str:
    text = recipe_text(arch, libc_recipe, libcxx_entry, clang_version, lto, os_name)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]


def entry_name(arch: str, rhash: str, lto: bool = False, os_name: str = LINUX) -> str:
    return (PREFIX + llvm_libc_build.LLVM_COMMIT[:12] + "-" + arch + ("-macos" if os_name == DARWIN else "")
            + ("-lto" if lto else "") + "-" + rhash)


def libcxx_entry_path(arch: str, cache: str, libc_dir: str, lto: bool) -> str:
    return libcxx_build.entry_path(arch, cache, libc_dir, lto, LIBCXX_PROFILE)


def entry_path(arch: str, cache: str, libc_dir: str, lto: bool | None = None) -> str:
    """The entry ``build`` makes or reuses (tools/vendored.py and tools/llvm_config.py check it without building);
    ``lto`` defaults to ``lto_wanted()``."""
    lto = lto_wanted() if lto is None else lto
    clang = ob.find_clang()
    if host_os() == DARWIN:  # no LLVM-libc: ``libc_dir`` is ignored
        rhash = recipe_hash(arch, "", "", ob.clang_version_line(clang), lto, DARWIN)
        return os.path.join(cache, entry_name(arch, rhash, lto, DARWIN))
    libcxx = libcxx_entry_path(arch, cache, libc_dir, lto)
    rhash = recipe_hash(arch, ob.libc_recipe(libc_dir), libcxx, ob.clang_version_line(clang), lto)
    return os.path.join(cache, entry_name(arch, rhash, lto))


def check_entry(path: str, os_name: str = "") -> str:
    """Why ``path`` is no complete entry ("" when it is); ``os_name`` defaults to the host's."""
    for rel in DARWIN_REQUIRED if (os_name or host_os()) == DARWIN else REQUIRED:
        if not os.path.isfile(os.path.join(path, rel)):
            return "no " + rel + " in " + path
    return ""


def find_lld() -> str:
    """An ``ld.lld`` for the stage-2 links (beside the system clang, on PATH, or tools/llvm_config.py's LLVM)."""
    beside = os.path.join(os.path.dirname(os.path.realpath(ob.find_clang())), "ld.lld")
    if os.path.isfile(beside):
        return beside
    found = shutil.which("ld.lld")
    if found:
        return found
    import llvm_config
    for config in (llvm_config.find_config(), llvm_config.release_config()):
        cand = os.path.join(os.path.dirname(config), "ld.lld") if config else ""
        if cand and os.path.isfile(cand):
            return cand
    die("no ld.lld (install lld, or put it on the PATH)")
    return ""


def compile_flags(arch: str, libc_dir: str, libcxx: str, resource_dir: str, lto: bool) -> str:
    """libc++'s headers, clang's, then LLVM-libc's (with the kernel headers): no system header."""
    return ("--target=" + ob.TRIPLE[arch] + " -nostdinc -isystem" + os.path.join(libcxx, "include", "c++", "v1")
            + " -isystem" + os.path.join(resource_dir, "include") + " -isystem" + os.path.join(libc_dir, "include")
            + (" " + LTO_FLAG if lto else ""))


# The system libraries LLVM's cmake links by name (LLVM_SYSTEM_LIBS: -lpthread -lrt -ldl -lm).  LLVM-libc's libc.a
# holds what they would; libm.a is the entry's own.  Without a directory holding them ahead of the linker's default
# paths, lld takes the host's C library archives (a libm.a with undefined _dl_x86_cpu_features).
STUB_SYSTEM_LIBS = ("libpthread.a", "librt.a", "libdl.a")
EMPTY_ARCHIVE = b"!<arch>\n"


def write_stub_system_libs(stub_dir: str) -> None:
    """``stub_dir`` with an empty archive for each of ``STUB_SYSTEM_LIBS``."""
    os.makedirs(stub_dir, exist_ok=True)
    for name in STUB_SYSTEM_LIBS:
        with open(os.path.join(stub_dir, name), "wb") as f:
            f.write(EMPTY_ARCHIVE)


def link_flags(libc_dir: str, lld: str, stub_dir: str = "") -> str:
    """The executable link flags before the objects: a ``-static -nostdlib`` link from the LLVM-libc entry's start
    files (``runtime_libs`` ends it), so cmake's checks, the tablegens and llvm-config are fully static programs.
    ``-l`` names resolve in the entry's lib directory and ``stub_dir`` (``write_stub_system_libs``, LLVM's own
    build), never the host's."""
    lib = os.path.join(libc_dir, "lib")
    search = " -L" + lib + (" -L" + stub_dir if stub_dir else "")
    return ("-static -nostdlib --ld-path=" + lld + search + " " + os.path.join(lib, "crt1.o") + " "
            + os.path.join(lib, "crti.o"))


def runtime_libs(arch: str, libc_dir: str, libcxx: str) -> str:
    """What every link ends with: libc++, LLVM-libc and the builtins as one group, then ``crtn.o``."""
    lib = os.path.join(libc_dir, "lib")
    archives = [os.path.join(libcxx, "lib", n) for n in libcxx_build.LIBRARIES]
    archives += [os.path.join(lib, n) for n in ("libc.a", "libm.a", staticlink.builtins_name(arch), "crtn.o")]
    return "-Wl,--start-group " + " ".join(archives[:-1]) + " -Wl,--end-group " + archives[-1]


def common_args(src_dir: str, inst: str, ninja: str, c_flags: str, cxx_flags: str, lto: bool,
                std_libs: str = "") -> list[str]:
    """What every cmake configure here starts with: the source, Ninja, the prefix, the flags, the libraries every
    link ends with (cmake's checks link them too: its try_compile passes only the linker flags otherwise), and the
    archiver that reads LTO bitcode."""
    args = ["-S", src_dir, "-B", ".", "-G", "Ninja", "-DCMAKE_MAKE_PROGRAM=" + ninja, "-DCMAKE_INSTALL_PREFIX=" + inst,
            "-DCMAKE_C_FLAGS=" + c_flags, "-DCMAKE_CXX_FLAGS=" + cxx_flags, "-DCMAKE_ASM_FLAGS=" + c_flags]
    if std_libs:
        args += ["-DCMAKE_C_STANDARD_LIBRARIES=" + std_libs, "-DCMAKE_CXX_STANDARD_LIBRARIES=" + std_libs,
                 "-DCMAKE_TRY_COMPILE_PLATFORM_VARIABLES=CMAKE_C_STANDARD_LIBRARIES;CMAKE_CXX_STANDARD_LIBRARIES"]
    if lto:
        tools = ob.find_tools()
        args += ["-DCMAKE_AR=" + tools.ar, "-DCMAKE_RANLIB=" + tools.ranlib]
    return args


def define_words(opts) -> list[str]:
    return ["-D" + k + "=" + v for k, v in opts]


def cmake_args(arch: str, src: str, inst: str, libc_dir: str, libcxx: str, clang: str, ninja: str, lto: bool,
               stub_dir: str) -> list[str]:
    flags = compile_flags(arch, libc_dir, libcxx, ob.clang_resource_dir(clang), lto)
    head = link_flags(libc_dir, find_lld(), stub_dir)
    libs = runtime_libs(arch, libc_dir, libcxx)
    args = common_args(os.path.join(src, "llvm"), inst, ninja, flags, flags, lto, libs)
    args += ["-DLLVM_HOST_TRIPLE=" + ob.TRIPLE[arch], "-DLLVM_DEFAULT_TARGET_TRIPLE=" + ob.TRIPLE[arch],
             "-DCMAKE_EXE_LINKER_FLAGS=" + head]
    return args + define_words(options(LINUX))


def darwin_platform_args(arch: str) -> list[str]:
    return ["-DCMAKE_OSX_ARCHITECTURES=" + darwin_arch(arch), "-DCMAKE_OSX_DEPLOYMENT_TARGET=" + targets.MACOS_MIN]


def darwin_runtime_args(arch: str, src: str, inst: str, ninja: str, lto: bool) -> list[str]:
    """Stage 1 on macOS: libc++ and libc++abi, static only."""
    flags = LTO_FLAG if lto else ""
    return (common_args(os.path.join(src, "runtimes"), inst, ninja, flags, flags, lto) + darwin_platform_args(arch)
            + define_words(DARWIN_RUNTIME_OPTIONS))


def darwin_cmake_args(arch: str, src: str, inst: str, runtime: str, ninja: str, lto: bool) -> list[str]:
    """Stage 2 on macOS: ``llvm`` over stage 1's libc++ (``runtime``, its install prefix) instead of the SDK's
    libc++.dylib, so what links the archives needs only libSystem."""
    lto_word = " " + LTO_FLAG if lto else ""
    cxx = "-nostdinc++ -isystem" + os.path.join(runtime, "include", "c++", "v1") + lto_word
    libs = "-nostdlib++ " + " ".join(os.path.join(runtime, "lib", n) for n in DARWIN_RUNTIME_LIBS)
    args = common_args(os.path.join(src, "llvm"), inst, ninja, lto_word.strip(), cxx, lto, libs)
    return args + darwin_platform_args(arch) + define_words(options(DARWIN))


def build(arch: str, cache: str, jobs: int, keep: bool, lto: bool) -> str:
    if arch != host_arch():
        die("builds for the host only (its tablegens run here); this host is " + host_arch())
    if host_os() == DARWIN:
        return build_darwin(arch, cache, jobs, keep, lto)
    libc_dir, why = staticlink.find_libc(arch, None)
    if libc_dir == "":
        die("no LLVM-libc for " + arch + " (" + why + "); run `make vendored`")
    libcxx = libcxx_build.build(arch, cache, jobs, False, libc_dir, lto, LIBCXX_PROFILE)
    clang = ob.find_clang()
    lrecipe = ob.libc_recipe(libc_dir)
    rhash = recipe_hash(arch, lrecipe, libcxx, ob.clang_version_line(clang), lto)
    entry = os.path.join(cache, entry_name(arch, rhash, lto))
    if cache_entry.is_complete(entry):
        return entry
    with cache_entry.exclusive(entry):
        if cache_entry.is_complete(entry):
            return entry
        return build_locked(arch, jobs, keep, libc_dir, libcxx, clang, lrecipe, rhash, entry, lto)


class Stage:
    """One locked build of ``entry``: its sources, build directory (kept across a failed run: ninja resumes),
    staging directory, tools and environment."""

    def __init__(self, entry: str, clang: str, src_dirs: tuple[str, ...], src_files: tuple[str, ...]) -> None:
        self.src = llvm_libc_build.patched_tree(ENTRY, fetch_source(src_dirs, src_files))
        self.build_dir = entry + ".build"
        os.makedirs(self.build_dir, exist_ok=True)
        self.final, self.entry = entry, cache_entry.stage_dir(entry)
        self.cmake, self.ninja = ob.venv_tool("cmake"), ob.venv_tool("ninja")
        self.env = dict(os.environ, CC=clang, CXX=shutil.which("clang++") or clang + "++",
                        SOURCE_DATE_EPOCH=ob.SOURCE_DATE_EPOCH, LC_ALL="C")
        self.env["PATH"] = os.path.dirname(self.ninja) + os.pathsep + self.env.get("PATH", "")
        self.inst = os.path.join(self.build_dir, "install")

    def configure_and_build(self, sub: str, args: list[str], ninja_targets: list[str], jobs: int) -> None:
        where = os.path.join(self.build_dir, sub) if sub else self.build_dir
        os.makedirs(where, exist_ok=True)
        ob.run([self.cmake] + args, where, self.env)
        ob.run([self.ninja, "-j", str(jobs)] + ninja_targets, where, self.env)

    def build_llvm(self, args: list[str], jobs: int, extra_targets: list[str] | None = None) -> None:
        self.configure_and_build("", args + ["-DLLVM_PARALLEL_COMPILE_JOBS=" + str(jobs)],
                                 ["install", "llvm-config"] + (extra_targets or []), jobs)

    def publish(self, version: str, keep: bool, os_name: str, extra_bins: tuple[str, ...] = ()) -> str:
        """Copy the install into the entry, write LICENSE, VERSION and COMPLETE, and publish it."""
        entry = self.entry
        shutil.copytree(os.path.join(self.inst, "lib"), os.path.join(entry, "lib"), symlinks=True, dirs_exist_ok=True,
                        ignore=shutil.ignore_patterns("cmake", "*.dylib"))
        shutil.copytree(os.path.join(self.inst, "include"), os.path.join(entry, "include"), dirs_exist_ok=True)
        os.makedirs(os.path.join(entry, "bin"), exist_ok=True)
        shutil.copy2(os.path.join(self.build_dir, "bin", "llvm-config"), os.path.join(entry, "bin", "llvm-config"))
        for name in extra_bins:
            shutil.copy2(os.path.join(self.build_dir, "bin", name), os.path.join(entry, "bin", name))
        if "clang" in extra_bins:
            os.symlink("clang", os.path.join(entry, "bin", "clang++"))
        if "lld" in extra_bins:
            os.symlink("lld", os.path.join(entry, "bin", "ld64.lld"))
        shutil.copy2(os.path.join(self.src, "LICENSE.TXT"), os.path.join(entry, "LICENSE"))
        with open(os.path.join(entry, "VERSION"), "w", encoding="utf-8") as f:
            f.write(version + "\n")
        why = check_entry(entry, os_name)
        if why != "":
            die("the install is incomplete: " + why)
        with open(os.path.join(entry, "COMPLETE"), "w", encoding="utf-8") as f:
            f.write("ok\n")
        cache_entry.publish(entry, self.final)
        if not keep:
            shutil.rmtree(self.build_dir, ignore_errors=True)
        return self.final


def version_line(arch: str, lto: bool, against: str, rhash: str) -> str:
    return ("llvm+clang+lld " + llvm_libc_build.LLVM_LABEL + " (" + arch + (", full LTO" if lto else "")
            + ", static against " + against + ", recipe " + rhash + ")")


def build_locked(arch: str, jobs: int, keep: bool, libc_dir: str, libcxx: str, clang: str, lrecipe: str,
                 rhash: str, entry: str, lto: bool) -> str:
    st = Stage(entry, clang, SRC_DIRS, SRC_FILES)
    stub_dir = os.path.join(st.build_dir, "system-libs")
    write_stub_system_libs(stub_dir)
    st.build_llvm(cmake_args(arch, st.src, st.inst, libc_dir, libcxx, clang, st.ninja, lto, stub_dir), jobs)
    against = "LLVM-libc " + lrecipe + " and " + os.path.basename(libcxx)
    return st.publish(version_line(arch, lto, against, rhash), keep, LINUX)


def build_darwin(arch: str, cache: str, jobs: int, keep: bool, lto: bool) -> str:
    clang = ob.find_clang()
    rhash = recipe_hash(arch, "", "", ob.clang_version_line(clang), lto, DARWIN)
    entry = os.path.join(cache, entry_name(arch, rhash, lto, DARWIN))
    os.makedirs(cache, exist_ok=True)
    if cache_entry.is_complete(entry):
        return entry
    with cache_entry.exclusive(entry):
        if cache_entry.is_complete(entry):
            return entry
        st = Stage(entry, clang, DARWIN_SRC_DIRS, DARWIN_SRC_FILES)
        runtime = os.path.join(st.build_dir, "runtime-install")
        st.configure_and_build("runtimes", darwin_runtime_args(arch, st.src, runtime, st.ninja, lto),
                               ["install-cxxabi", "install-cxx"], jobs)
        st.build_llvm(darwin_cmake_args(arch, st.src, st.inst, runtime, st.ninja, lto), jobs,
                      extra_targets=["clang", "lld"])
        os.makedirs(os.path.join(st.entry, "lib"))
        for name in DARWIN_RUNTIME_LIBS:
            shutil.copy2(os.path.join(runtime, "lib", name), os.path.join(st.entry, "lib", name))
        shutil.copytree(os.path.join(runtime, "include"), os.path.join(st.entry, "include"))
        against = "libSystem and its own libc++ (macOS " + targets.MACOS_MIN + ")"
        return st.publish(version_line(arch, lto, against, rhash), keep, DARWIN, extra_bins=("clang", "lld"))


def main(argv: list[str]) -> int:
    arch = host_arch()
    jobs = ob.parse_jobs(os.environ.get("CHARMI_CI_JOBS", "")) or 4
    keep, lto, cache = False, lto_wanted(), ""
    i = 0
    while i < len(argv):
        a = argv[i]
        if a in ("--arch", "--jobs", "--cache") and i + 1 < len(argv):
            v = argv[i + 1]
            i += 1
            if a == "--arch":
                arch = v
            elif a == "--jobs":
                jobs = ob.parse_jobs(v)
                if jobs == 0:
                    sys.stderr.write("llvm_static_build: --jobs needs a positive integer\n")
                    return 2
            else:
                cache = v
        elif a == "--lto":
            lto = True
        elif a == "--keep-build":
            keep = True
        else:
            sys.stderr.write(__doc__ or "")
            return 2
        i += 1
    if arch not in ob.TRIPLE:
        sys.stderr.write("llvm_static_build: unknown architecture " + arch + "\n")
        return 2
    sys.stdout.write(build(arch, cache_root(cache), jobs, keep, lto) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
