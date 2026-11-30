#!/usr/bin/env python3
"""Builds LLVM-libc (full-build mode) for `charmc build --static` (docs/checklists/phase7d-static-llvm-libc.md item 1)
.

    uv run python tools/llvm_libc_build.py [--arch x86_64|aarch64|all]
                                           [--jobs N] [--cache DIR] [--keep-build]
                                           [--source DIR]

The compiler never runs this, nor does any test without the cache: only
`./ci.sh`'s `static` stage and a developer do.  It needs the network once (git
fetches the pinned llvm-project main commit ``LLVM_COMMIT``), the system clang,
zig (its lld links the start-up objects, and its bundled Linux UAPI headers
are the kernel headers of both architectures), and cmake, ninja and PyYAML
from the PyPI wheels pinned in pyproject.toml's `libcbuild` group (so run it
with `uv run`; no apt, no sudo).  Two `runtimes` builds from the one source
tree:

    cmake -G Ninja -S llvm-project/runtimes -B BUILD/libc
        -DLLVM_ENABLE_RUNTIMES="libc;compiler-rt" -DLLVM_LIBC_FULL_BUILD=ON
        -DLLVM_LIBC_INCLUDE_SCUDO=ON -DRUNTIMES_USE_LIBC=llvm-libc ...
                                                (libc, with scudo as malloc)
    cmake -G Ninja -S llvm-project/runtimes -B BUILD/builtins
        -DLLVM_ENABLE_RUNTIMES=compiler-rt ...  (the builtins, against the libc's headers)

with no host C library header in either, from the pristine tree with the patch
series of third_party/deps.toml ``[llvm-libc]`` ``patches`` (third_party/patches/llvm-libc/*.patch) applied
(tools/dep_patches.py: ``git apply``, in name order, a copy at ``<cache>/src/x-patched-<hash>/``; the patches
are in the recipe hash), and installs the result into the cache entry ``<cache>/<llvm-label>-<arch>-<recipe-hash>/``
(the label is ``<LLVM version>-<commit prefix>``, e.g. ``24.0.0git-c42928e0fdd9``)::

    lib/libc.a  lib/libm.a  lib/crt1.o crti.o crtn.o
    lib/libclang_rt.builtins-<arch>.a   include/ (with the kernel headers)   VERSION   COMPLETE

(``tools/staticlink.py`` documents the layout and finds the newest entry).
The cache is ``$CHARMI_LLVM_LIBC_CACHE``, else ``$XDG_CACHE_HOME/charmc/
llvm-libc``, else ``~/.cache/charmc/llvm-libc``.  ``--jobs`` defaults to
``$CHARMI_CI_JOBS`` (else the CPU count); run it in CLAUDE.md's memory-capped
scope.  Build time, peak memory and the coverage of each architecture are
recorded in docs/decisions.md (about 100 s for both at -j16, 5.9 GB; with the patches: 204 s +
97 s at -j6 on a busy host, plus 150 s to extract and patch once); ``tools/llvm_libc_probe.py --archive ENTRY``
prints the coverage.  ``--source DIR`` builds a developer's patched tree incrementally into
``<cache>/<label>-<arch>-dev`` (third_party/patches/llvm-libc/README.md; ``./x deps patch llvm-libc`` opens the
patched tree).  It is the hook of the ``[llvm-libc]`` entry: ``./x deps build llvm-libc --arch A`` runs it.  ``tools/llvm_libc_bump.py``
moves the pinned commit.
"""

from __future__ import annotations

import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
sys.path.insert(0, HERE)

import cache_entry  # noqa: E402  (atomic entries: stage, lock, rename)
import dep_patches  # noqa: E402  (the entries' `patches`)
import cbuild as ob  # noqa: E402  (the archives' size flags)
import deps  # noqa: E402  (third_party/deps.toml)
import staticlink  # noqa: E402  (tools/staticlink.py, stdlib only)

# The pinned llvm-project commit: LLVM-libc is built from LLVM's main branch
# (tip of tree, pinned for reproducibility), not from a release.  The
# source is fetched with git by this commit id (a blobless, sparse, depth-1
# fetch of the directories below), and the checkout is verified against it.
# `tools/llvm_libc_bump.py` moves the pin.
# The pin is third_party/deps.toml's [llvm] table.
LLVM_PIN = deps.manifest()["llvm"]
LLVM_COMMIT = LLVM_PIN["commit"]
LLVM_COMMIT_DATE = LLVM_PIN["date"]
LLVM_VERSION = LLVM_PIN["version"]  # LLVM_VERSION_* of the commit's cmake/Modules/LLVMVersion.cmake
LLVM_LABEL = LLVM_VERSION + "-" + LLVM_COMMIT[:12]
LLVM_REPO = LLVM_PIN["repo"]
SRC_PREFIX = "llvm-project/"
# The parts of the source tree the runtimes build reads.
SRC_DIRS = ("libc", "compiler-rt", "runtimes", "cmake", "third-party", "llvm/cmake", "llvm/utils", "llvm/include",
            "llvm/lib/Testing")
SRC_FILES = ("llvm/CMakeLists.txt", "LICENSE.TXT")

# The deps.toml entry this script builds; its `patches` fill LLVM-libc's gaps (third_party/patches/llvm-libc/README.md)
# , applied in name order to the fetched tree.
ENTRY = "llvm-libc"

TRIPLE = {"x86_64": "x86_64-linux-gnu", "aarch64": "aarch64-linux-gnu"}

# The Linux kernel UAPI headers (`linux/`, `asm-generic/`, `asm/`) the libc
# build includes after its own (`LIBC_KERNEL_HEADERS`).  The host's
# linux-libc-dev only has the host architecture's `asm/`, so both
# architectures take them from zig's bundled copy (zig is already a CI tool)
# `<zig lib>/libc/include/any-linux-any` with `<arch dir>/asm` copied over it.  They
# are also copied into the entry's `include/`, because LLVM-libc's own
# headers (`sys/syscall.h`) include `<asm/unistd.h>` (measured 2026-11-03).
ZIG_ASM_DIR = {"x86_64": "x86-linux-any", "aarch64": "aarch64-linux-any"}
KERNEL_DIRS = ("linux", "asm-generic", "asm")  # then `<arch dir>/asm` over the generic `asm/`

# The configuration; changing it changes the recipe hash, so a stale entry is
# never reused.  Two `runtimes` builds from the one source tree (measured
# 2026-11-03): first libc alone, then the compiler-rt builtins compiled
# against that libc's installed headers (`-nostdlibinc`), so no host C
# library header (the host has none for AArch64) reaches either archive.
COMMON_FLAGS = (
    "-DCMAKE_BUILD_TYPE=Release",
    "-DLLVM_INCLUDE_TESTS=OFF",
    "-DLLVM_INCLUDE_BENCHMARKS=OFF",
    "-DCMAKE_TRY_COMPILE_TARGET_TYPE=STATIC_LIBRARY",
    # LLVM-libc has no C++ modules; the host clang-scan-deps (21) misreads digit separators in `#if`
    # (main's src/__support/macros/hardening.h, 2026-11-22), so CMake's module scan is off.
    "-DCMAKE_CXX_SCAN_FOR_MODULES=OFF",
)
# LLVM-libc has no allocator of its own on Linux: `malloc` and the rest come
# from compiler-rt's scudo standalone, built in the same tree against the
# libc's headers (libc/docs/full_host_build.rst's recipe; without it libc.a's
# `atexit` and stdio leave `malloc` / `free` undefined, measured 2026-11-03).
# Only scudo of the sanitizers is built.
LIBC_FLAGS = (
    "-DLLVM_ENABLE_RUNTIMES=libc;compiler-rt",
    "-DLLVM_LIBC_FULL_BUILD=ON",
    # swprintf (libc++ with wide characters, which LLVM's ConvertUTF.h needs), regex, getaddrinfo: upstream's
    # libcxx/cmake/caches/Generic-llvm-libc.cmake turns these on too.
    "-DLLVM_LIBC_ENABLE_EXPERIMENTAL_ENTRYPOINTS=ON",
    "-DLIBC_INCLUDE_BENCHMARKS=OFF",
    "-DLLVM_LIBC_INCLUDE_SCUDO=ON",
    "-DRUNTIMES_USE_LIBC=llvm-libc",  # scudo (and the runtimes) against the in-tree libc headers
    "-DCOMPILER_RT_SCUDO_STANDALONE_BUILD_SHARED=OFF",
    "-DCOMPILER_RT_BUILD_SANITIZERS=ON",
    "-DCOMPILER_RT_SANITIZERS_TO_BUILD=scudo_standalone",
    "-DCOMPILER_RT_HAS_AUXV=ON",  # the libc has <sys/auxv.h>; the check would look at the host's headers
    "-DCOMPILER_RT_BUILD_BUILTINS=OFF",
    "-DCOMPILER_RT_BUILD_CRT=OFF",
    "-DCOMPILER_RT_BUILD_XRAY=OFF",
    "-DCOMPILER_RT_BUILD_LIBFUZZER=OFF",
    "-DCOMPILER_RT_BUILD_PROFILE=OFF",
    "-DCOMPILER_RT_BUILD_MEMPROF=OFF",
    "-DCOMPILER_RT_BUILD_ORC=OFF",
    "-DCOMPILER_RT_BUILD_CTX_PROFILE=OFF",
    "-DCOMPILER_RT_BUILD_GWP_ASAN=OFF",
    "-DCOMPILER_RT_DEFAULT_TARGET_ONLY=ON",
)
BUILTINS_FLAGS = (
    "-DLLVM_ENABLE_RUNTIMES=compiler-rt",
    "-DCOMPILER_RT_BUILD_BUILTINS=ON",
    "-DCOMPILER_RT_BUILD_CRT=OFF",
    "-DCOMPILER_RT_BUILD_SANITIZERS=OFF",
    "-DCOMPILER_RT_BUILD_XRAY=OFF",
    "-DCOMPILER_RT_BUILD_LIBFUZZER=OFF",
    "-DCOMPILER_RT_BUILD_PROFILE=OFF",
    "-DCOMPILER_RT_BUILD_MEMPROF=OFF",
    "-DCOMPILER_RT_BUILD_ORC=OFF",
    "-DCOMPILER_RT_BUILD_CTX_PROFILE=OFF",
    "-DCOMPILER_RT_BUILD_GWP_ASAN=OFF",
    "-DCOMPILER_RT_DEFAULT_TARGET_ONLY=ON",
)
CMAKE_FLAGS = COMMON_FLAGS + LIBC_FLAGS + BUILTINS_FLAGS
# The C/C++ flags of the two builds (then `-isystem` of the kernel headers or
# of the libc's headers): no host C library header (scudo includes the
# libc's with -I and <linux/futex.h> from the kernel headers), and scudo
# without memory tagging: with MTE (qemu's default `max` CPU has it) scudo
# tags its pointers and LLVM-libc's `closedir` aborts with "corrupted chunk
# header" (measured 2026-11-03 with a C program; fine on a CPU without MTE).
# Both get cbuild's size flags; the builtins are not LTO objects: code generation makes their calls
# (`__udivti3`) after LTO, so their bitcode would come too late.
LIBC_CFLAGS = "-nostdlibinc -DSCUDO_DISABLE_TBI " + " ".join(ob.size_flags())
BUILTINS_CFLAGS = "-nostdlibinc " + " ".join(ob.SECTION_FLAGS)

def zig_env_field(out: str, name: str) -> str | None:
    """The string field ``name`` of `zig env` output: JSON before zig 0.15, ZON (`.name = "...",`) after."""
    if out.lstrip().startswith("{"):
        value = json.loads(out).get(name)
        return None if value is None else str(value)
    m = re.search(r'^\s*\.' + re.escape(name) + r' = ("(?:[^"\\]|\\.)*"),', out, re.M)
    return None if m is None else json.loads(m.group(1))


def zig_lib_dir() -> tuple[str, str]:
    """(zig's lib directory, zig's version) from `zig env`."""
    zig = shutil.which("zig")
    if zig is None:
        sys.exit("llvm_libc_build: zig not found; the build takes the Linux kernel headers from zig's lib directory")
    out = subprocess.run([zig, "env"], capture_output=True, text=True, check=True).stdout
    lib, version = zig_env_field(out, "lib_dir"), zig_env_field(out, "version")
    if lib is None or version is None:
        sys.exit("llvm_libc_build: cannot read lib_dir and version from `zig env`")
    return lib, version


def kernel_headers(arch: str, dest: str) -> None:
    """Copies the kernel UAPI headers for ``arch`` into ``dest``."""
    lib, _ = zig_lib_dir()
    base = os.path.join(lib, "libc", "include")
    # copyfile: not the source's mode (Homebrew's zig files are read-only, so the asm overlay could not overwrite)
    copy = dict(dirs_exist_ok=True, copy_function=shutil.copyfile)
    for d in KERNEL_DIRS:
        shutil.copytree(os.path.join(base, "any-linux-any", d), os.path.join(dest, d), **copy)
    shutil.copytree(os.path.join(base, ZIG_ASM_DIR[arch], "asm"), os.path.join(dest, "asm"), **copy)


def elf_archiver_flags() -> list[str]:
    """llvm-ar and llvm-ranlib for a cross build off Linux: macOS's ar writes no ELF symbol table and refuses an
    empty archive (LLVM-libc's libpthread.a has no members).  From the PATH, else Homebrew's llvm."""
    flags = []
    for var, name in (("CMAKE_AR", "llvm-ar"), ("CMAKE_RANLIB", "llvm-ranlib")):
        found = shutil.which(name) or shutil.which(name, path="/opt/homebrew/opt/llvm/bin:/usr/local/opt/llvm/bin")
        if found is None:
            sys.exit(f"llvm_libc_build: {name} not found (a cross build off Linux needs LLVM's archiver)")
        flags.append(f"-D{var}={found}")
    return flags


def entry_patches(entry: str) -> list[str]:
    """The ``patches`` of deps.toml entry ``entry`` (``llvm-libc``, ``libcxx``, ``llvm-static``), in order."""
    return dep_patches.files(deps.manifest()[entry])


def patch_files() -> list[str]:
    """LLVM-libc's patch series (third_party/patches/llvm-libc/NNNN-*.patch), in the order they are applied
    """
    return entry_patches(ENTRY)


def patch_dir() -> str:
    """Where ``tools/llvm_libc_bump.py`` writes the rebased series."""
    return dep_patches.dirs_of(deps.manifest()[ENTRY])[0]


def patches_hash() -> str:
    """The hash of the patch series: each file's name and contents (the same before and after the move to
    deps.toml, so the cache entries keep their names)."""
    return dep_patches.digest(patch_files())


def recipe_patches(entry: str) -> str:
    """The recipe line of ``entry``'s patches: none when it has none, so its cache key stays what it was."""
    patches = entry_patches(entry)
    return "patches: " + dep_patches.digest(patches) + "\n" if patches else ""


def patched_tree(entry: str, pristine: str) -> str:
    """``pristine`` (a ``fetch_tree`` root) with ``entry``'s patches applied, a copy beside it
    (``<dir>-patched-<hash>/``); ``pristine`` itself when the entry has none."""
    patches = entry_patches(entry)
    if not patches:
        return pristine
    out = os.path.dirname(pristine) + "-patched-" + dep_patches.digest(patches)
    return dep_patches.patched_tree(pristine, out, patches, "llvm-project " + LLVM_LABEL)


def recipe_hash(arch: str) -> str:
    text = LLVM_LABEL + "\n" + LLVM_COMMIT + "\n" + arch + "\n" + "\n".join(CMAKE_FLAGS) + "\n"
    text += "kernel headers: zig " + zig_lib_dir()[1] + "\n" + LIBC_CFLAGS + "\n" + BUILTINS_CFLAGS + "\n"
    text += "patches: " + patches_hash() + "\n"
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]


def entry_name(arch: str) -> str:
    return LLVM_LABEL + "-" + arch + "-" + recipe_hash(arch)


def tool(name: str) -> str:
    """cmake / ninja: ``ob.venv_tool`` (the `libcbuild` group's wheels)."""
    return ob.venv_tool(name)


def sha256_of(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            chunk = f.read(1 << 20)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def git_tool() -> str:
    git = shutil.which("git")
    if git is None:
        sys.exit("llvm_libc_build: git not found (it fetches the pinned llvm-project commit and applies the patches)")
    return git


def pristine_source() -> str:
    """The unpatched tree (the deps.toml hook API: `./x deps patch llvm-libc`)."""
    return fetch_source(staticlink.cache_root())


def fetch_source(cache: str) -> str:
    """The directory holding the source tree of ``LLVM_COMMIT`` (fetching it
    with git when needed: blobless, depth 1, only ``SRC_DIRS``)."""
    return fetch_tree(os.path.join(cache, "src", "x"), SRC_DIRS, SRC_FILES)


def fetch_tree(out: str, dirs: tuple[str, ...], files: tuple[str, ...]) -> str:
    """``out``/llvm-project: the directories ``dirs`` (and the files directly in their parents) of
    ``LLVM_COMMIT``, fetched once with git (blobless, sparse, depth 1) and checked to hold ``files``.
    tools/awslc_build.py fetches libc++'s headers with it."""
    root = os.path.join(out, SRC_PREFIX.rstrip("/"))
    if has_tree(out, dirs):
        return root
    with cache_entry.exclusive(out):
        if not has_tree(out, dirs):
            fetch_into_stage(out, dirs, files)
    return root


def has_tree(out: str, dirs: tuple[str, ...]) -> bool:
    """Whether ``out`` holds a finished fetch of ``LLVM_COMMIT`` with every one of ``dirs`` (a caller that adds a
    directory refetches the tree)."""
    root = os.path.join(out, SRC_PREFIX.rstrip("/"))
    return (os.path.isfile(os.path.join(out, ".fetched-" + LLVM_COMMIT[:12]))
            and all(os.path.isdir(os.path.join(root, d)) for d in dirs))


def fetch_into_stage(out: str, dirs: tuple[str, ...], files: tuple[str, ...]) -> None:
    """Fetches ``fetch_tree``'s checkout into a staging directory and renames it to ``out`` (the marker is absent,
    so whatever is at ``out`` is a leftover)."""
    git = git_tool()
    final, out = out, cache_entry.stage_dir(out)
    root = os.path.join(out, SRC_PREFIX.rstrip("/"))
    os.makedirs(root)
    sys.stderr.write("llvm_libc_build: fetching llvm-project " + LLVM_COMMIT + " from " + LLVM_REPO + "\n")

    def g(*args: str) -> str:
        return subprocess.run([git, *args], cwd=root, check=True, capture_output=True, text=True).stdout.strip()

    g("init", "-q")
    g("remote", "add", "origin", LLVM_REPO)
    # cone mode: the directories, and the files directly in their parents
    # (LICENSE.TXT, llvm/CMakeLists.txt)
    g("sparse-checkout", "set", "--cone", *dirs)
    g("fetch", "-q", "--depth", "1", "--filter=blob:none", "origin", LLVM_COMMIT)
    g("checkout", "-q", "--detach", "FETCH_HEAD")
    got = g("rev-parse", "HEAD")
    if got != LLVM_COMMIT:
        sys.exit("llvm_libc_build: fetched " + got + ", not the pinned " + LLVM_COMMIT + "; refusing to build")
    for f in files:
        if not os.path.isfile(os.path.join(root, f)):
            sys.exit("llvm_libc_build: the checkout has no " + f)
    shutil.rmtree(os.path.join(root, ".git"))
    with open(os.path.join(out, ".fetched-" + LLVM_COMMIT[:12]), "w", encoding="utf-8") as f:
        f.write(LLVM_COMMIT + "\n")
    cache_entry.publish(out, final, replace=True)


def patched_source(cache: str) -> str:
    """The pristine source tree with the patch series applied: a copy at
    ``<cache>/src/x-patched-<patches hash>/`` (the pristine tree stays as
    extracted, for other recipes)."""
    return patched_tree(ENTRY, fetch_source(cache))


def run(cmd: list[str], env: dict[str, str] | None = None) -> None:
    sys.stderr.write("+ " + " ".join(cmd) + "\n")
    subprocess.run(cmd, env=env, check=True)


def linker_env(build_dir: str, triple: str) -> dict[str, str]:
    """The environment of the build: PATH starts with a directory holding
    ``<triple>-ld``, a script that runs zig's lld, which clang picks before
    the host's ``ld`` (the host's GNU ld links x86-64 only; the libc build
    links ``crt1.o`` with ``-r``)."""
    shim = os.path.join(build_dir, "bin")
    os.makedirs(shim, exist_ok=True)
    zig = shutil.which("zig")
    if zig is None:
        sys.exit("llvm_libc_build: zig not found (its lld links the start-up objects)")
    path = os.path.join(shim, triple + "-ld")
    with open(path, "w", encoding="utf-8") as f:
        f.write("#!/bin/sh\nexec " + zig + " ld.lld \"$@\"\n")
    os.chmod(path, 0o755)
    env = dict(os.environ)
    env["PATH"] = shim + os.pathsep + env.get("PATH", "")
    return env


def find_one(base: str, name: str) -> str:
    found: list[str] = []
    for d, _, files in os.walk(base):
        if name in files:
            found.append(os.path.join(d, name))
    if len(found) == 0:
        sys.exit("llvm_libc_build: the build produced no " + name + " below " + base)
    found.sort(key=len)
    return found[0]


def find_include(base: str) -> str:
    installed = os.path.join(base, "install", "include")
    if os.path.isfile(os.path.join(installed, "stdio.h")):
        return installed
    for d, dirs, files in os.walk(base):
        if os.path.basename(d) == "include" and "stdio.h" in files:
            return d
    sys.exit("llvm_libc_build: the build produced no include directory with stdio.h below " + base)


def build(arch: str, cache: str, jobs: int, keep: bool, source: str | None = None) -> str:
    if source is not None:
        # A developer's tree (`--source`): an incremental build into the
        # entry `<version>-<arch>-dev`, its build directory kept.
        final = os.path.join(cache, LLVM_LABEL + "-" + arch + "-dev")
    else:
        final = os.path.join(cache, entry_name(arch))
        if is_complete_entry(final, arch):
            sys.stderr.write("llvm_libc_build: " + final + " is complete\n")
            return final
    with cache_entry.exclusive(final):
        if source is None and is_complete_entry(final, arch):
            return final
        return build_locked(arch, cache, jobs, keep, source, final)


def is_complete_entry(entry: str, arch: str) -> bool:
    return cache_entry.is_complete(entry) and staticlink.check_dir(entry, arch) == ""


def build_locked(arch: str, cache: str, jobs: int, keep: bool, source: str | None, final: str) -> str:
    src = source if source is not None else patched_source(cache)
    build_dir = final + ".build"
    if source is None:
        shutil.rmtree(build_dir, ignore_errors=True)
        os.makedirs(build_dir)
    else:
        os.makedirs(build_dir, exist_ok=True)  # an incremental build in a developer's tree keeps it
        keep = True
    entry = cache_entry.stage_dir(final)
    triple = TRIPLE[arch]
    kernel = os.path.join(build_dir, "kernel-headers")
    shutil.rmtree(kernel, ignore_errors=True)
    kernel_headers(arch, kernel)
    env = linker_env(build_dir, triple)
    base = [tool("cmake"), "-G", "Ninja", "-S", os.path.join(src, "runtimes"),
            "-DCMAKE_MAKE_PROGRAM=" + tool("ninja"), "-DCMAKE_C_COMPILER=clang", "-DCMAKE_CXX_COMPILER=clang++",
            "-DCMAKE_C_COMPILER_TARGET=" + triple, "-DCMAKE_CXX_COMPILER_TARGET=" + triple,
            "-DCMAKE_ASM_COMPILER_TARGET=" + triple, "-DLLVM_DEFAULT_TARGET_TRIPLE=" + triple]
    if platform.system() != "Linux":
        # A cross build from macOS names the target system: compiler-rt otherwise takes the host's (Darwin)
        # architecture lists, where scudo has no aarch64.  A Linux host leaves it to cmake, as it always has.
        base += ["-DCMAKE_SYSTEM_NAME=Linux", "-DCMAKE_SYSTEM_PROCESSOR=" + arch] + elf_archiver_flags()
    base += list(COMMON_FLAGS)
    libc_build = os.path.join(build_dir, "libc")
    libc_install = os.path.join(build_dir, "install")
    kflags = LIBC_CFLAGS + " -isystem " + kernel
    cmd = base + ["-B", libc_build, "-DLIBC_TARGET_TRIPLE=" + triple, "-DLIBC_KERNEL_HEADERS=" + kernel,
                  "-DCMAKE_C_FLAGS=" + kflags, "-DCMAKE_CXX_FLAGS=" + kflags,
                  "-DCMAKE_INSTALL_PREFIX=" + libc_install] + list(LIBC_FLAGS)
    run(cmd, env=env)
    # only the libc's own install targets: `install` would build all of
    # compiler-rt's sanitizer_common, which needs host C headers
    run([tool("ninja"), "-C", libc_build, "-j", str(jobs), "install-libc", "install-libc-headers"], env=env)
    include = find_include(build_dir)
    kernel_headers(arch, include)
    rt_build = os.path.join(build_dir, "builtins")
    cflags = BUILTINS_CFLAGS + " -isystem " + include
    cmd = base + ["-B", rt_build, "-DCMAKE_C_FLAGS=" + cflags, "-DCMAKE_CXX_FLAGS=" + cflags,
                  "-DCMAKE_ASM_FLAGS=" + cflags, "-DCMAKE_INSTALL_PREFIX=" + os.path.join(build_dir, "rt")]
    cmd += list(BUILTINS_FLAGS)
    run(cmd, env=env)
    # only the builtins: on LLVM main `install` also builds ubsan, lsan and
    # stats, which need host C headers
    run([tool("ninja"), "-C", rt_build, "-j", str(jobs), "install-builtins"], env=env)
    lib = os.path.join(entry, "lib")
    os.makedirs(lib)
    os.makedirs(os.path.join(entry, "include"))
    shutil.copy2(find_one(build_dir, "libc.a"), os.path.join(lib, "libc.a"))
    try:
        shutil.copy2(find_one(build_dir, "libm.a"), os.path.join(lib, "libm.a"))
    except SystemExit:
        with open(os.path.join(lib, "libm.a"), "wb") as f:
            f.write(b"!<arch>\n")  # an empty archive: `-lm` is satisfied, the math is in libc.a
    for crt in ("crt1.o", "crti.o", "crtn.o"):
        shutil.copy2(find_one(build_dir, crt), os.path.join(lib, crt))
    shutil.copy2(find_one(build_dir, staticlink.builtins_name(arch)), os.path.join(lib, staticlink.builtins_name(arch)))
    shutil.copytree(include, os.path.join(entry, "include"), dirs_exist_ok=True)
    with open(os.path.join(entry, "VERSION"), "w", encoding="utf-8") as f:
        recipe = "development tree " + src if source is not None else "recipe " + recipe_hash(arch)
        patches = ", ".join(os.path.basename(p) for p in patch_files()) or "none"
        f.write("LLVM-libc " + LLVM_LABEL + " (" + arch + ", full build, " + recipe + ")\npatches: " + patches + "\n")
    why = staticlink.check_dir(entry, arch)
    if why != "":
        sys.exit("llvm_libc_build: the install is incomplete: " + why)
    with open(os.path.join(entry, "COMPLETE"), "w", encoding="utf-8") as f:
        f.write("ok\n")
    cache_entry.publish(entry, final, replace=True)  # a leftover that fails check_dir is not kept
    if not keep:
        shutil.rmtree(build_dir, ignore_errors=True)
    return final


def main(argv: list[str]) -> int:
    arches = ["x86_64", "aarch64"]
    jobs = os.cpu_count() or 4
    env_jobs = os.environ.get("CHARMI_CI_JOBS", "")
    if env_jobs != "":
        if not env_jobs.isdigit() or int(env_jobs) == 0:
            sys.stderr.write("llvm_libc_build: $CHARMI_CI_JOBS needs a positive integer, not `" + env_jobs + "`\n")
            return 2
        jobs = int(env_jobs)
    keep = False
    source: str | None = None
    cache = staticlink.cache_root()
    i = 0
    while i < len(argv):
        a = argv[i]
        if a == "--arch" and i + 1 < len(argv):
            arches = arches if argv[i + 1] == "all" else [argv[i + 1]]
            i += 1
        elif a == "--jobs" and i + 1 < len(argv):
            if not argv[i + 1].isdigit() or int(argv[i + 1]) == 0:
                sys.stderr.write("llvm_libc_build: --jobs needs a positive integer, not `" + argv[i + 1] + "`\n")
                return 2
            jobs = int(argv[i + 1])
            i += 1
        elif a == "--cache" and i + 1 < len(argv):
            cache = argv[i + 1]
            i += 1
        elif a == "--keep-build":
            keep = True
        elif a == "--source" and i + 1 < len(argv):
            source = os.path.abspath(argv[i + 1])
            i += 1
        else:
            sys.stderr.write(__doc__ or "")
            return 2
        i += 1
    for arch in arches:
        if arch not in TRIPLE:
            sys.stderr.write("llvm_libc_build: unknown architecture " + arch + "\n")
            return 2
    os.makedirs(cache, exist_ok=True)
    for arch in arches:
        entry = build(arch, cache, jobs, keep, source)
        sys.stdout.write(entry + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
