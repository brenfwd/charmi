#!/usr/bin/env python3
"""Builds LLVM-libc (`libm.a` + headers) for `wasm32-wasi` (`wasm32-unknown-wasip1`).

    uv run --group libcbuild python tools/llvm_libc_wasm_build.py [--jobs N] [--cache DIR] [--keep-build]

Full-build mode (`LLVM_LIBC_FULL_BUILD=ON`, `-nostdlibinc`) compiles LLVM-libc's correctly-rounded math
functions directly for `wasm32-unknown-wasip1` without touching wasi-libc or host C headers.  Linking
`libm.a` ahead of wasi-libc replaces wasi-libc's libm so `wasm32-wasi` math matches Linux and macOS bit for bit
(`tests/run/ct_libm_all.charmi`).

Cache entry: `<cache>/llvm-libc-wasm-<commit12>-wasm32-<recipe>/`
containing `lib/libm.a`, `include/`, `LICENSE`, `VERSION`, `COMPLETE`.
Hook of `third_party/deps.toml` `[llvm-libc-wasm]`.
"""

from __future__ import annotations

import functools
import hashlib
import os
import shutil
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
sys.path.insert(0, HERE)

import _common  # noqa: E402
import cache_entry  # noqa: E402
import cbuild as ob  # noqa: E402
import llvm_libc_build  # noqa: E402
import staticlink  # noqa: E402

ENTRY = "llvm-libc-wasm"
PREFIX = "llvm-libc-wasm-"
ARCH = "wasm32"
TRIPLE = "wasm32-unknown-wasip1"
ARCHIVE = "libm.a"
SRC_DIRS = ("libc", "runtimes", "cmake", "third-party", "llvm/cmake", "llvm/utils", "llvm/include")
SRC_FILES = ("llvm/CMakeLists.txt", "LICENSE.TXT")

WASM_OPTIONS = (
    ("CMAKE_BUILD_TYPE", "Release"),
    ("CMAKE_SYSTEM_NAME", "Generic"),
    ("LLVM_ENABLE_RUNTIMES", "libc"),
    ("LLVM_LIBC_FULL_BUILD", "ON"),
    ("LLVM_INCLUDE_TESTS", "OFF"),
    ("LLVM_INCLUDE_BENCHMARKS", "OFF"),
    ("LIBC_INCLUDE_BENCHMARKS", "OFF"),
    ("CMAKE_CXX_SCAN_FOR_MODULES", "OFF"),
    ("CMAKE_TRY_COMPILE_TARGET_TYPE", "STATIC_LIBRARY"),
)


def log(text: str) -> None:
    sys.stderr.write("llvm_libc_wasm_build: " + text + "\n")


die = functools.partial(_common.die, "llvm_libc_wasm_build")


def cache_root(override: str = "") -> str:
    return override if override else staticlink.cache_root()


def compile_flags() -> list[str]:
    return ["-nostdlibinc"] + list(ob.SECTION_FLAGS)


def find_archiver(name: str) -> str:
    found = shutil.which(name) or shutil.which(name, path="/opt/homebrew/opt/llvm/bin:/usr/local/opt/llvm/bin")
    if found is None:
        die(f"{name} not found (building wasm32 archives needs LLVM's archiver)")
    return found


def recipe_text(clang_version: str) -> str:
    text = llvm_libc_build.LLVM_COMMIT + "\n" + TRIPLE + "\n"
    text += "\n".join(k + "=" + v for k, v in WASM_OPTIONS) + "\n"
    text += "flags " + " ".join(compile_flags()) + "\n"
    text += clang_version + "\n"
    return text + llvm_libc_build.recipe_patches(ENTRY)


def recipe_hash(clang_version: str) -> str:
    return hashlib.sha256(recipe_text(clang_version).encode("utf-8")).hexdigest()[:12]


def entry_name(rhash: str) -> str:
    return PREFIX + llvm_libc_build.LLVM_COMMIT[:12] + "-" + ARCH + "-" + rhash


def check_entry(path: str) -> str:
    lib = os.path.join(path, "lib", ARCHIVE)
    if not os.path.isfile(lib):
        return f"no lib/{ARCHIVE} in {path}"
    if not os.path.isdir(os.path.join(path, "include")):
        return f"no include/ in {path}"
    return ""


def entry_path(cache: str = "") -> str:
    clang = ob.find_clang()
    rhash = recipe_hash(ob.clang_version_line(clang))
    return os.path.join(cache_root(cache), entry_name(rhash))


def find_wasm_libc(cache: str = "") -> str:
    """Return the newest complete wasm32 LLVM-libc entry for the pinned commit in ``cache``, or ""."""
    root = cache_root(cache)
    if not os.path.isdir(root):
        return ""
    tag = PREFIX + llvm_libc_build.LLVM_COMMIT[:12] + "-" + ARCH + "-"
    candidates = []
    for name in os.listdir(root):
        if not name.startswith(tag):
            continue
        p = os.path.join(root, name)
        if cache_entry.is_complete(p) and check_entry(p) == "":
            candidates.append((os.path.getmtime(os.path.join(p, "COMPLETE")), p))
    if not candidates:
        return ""
    candidates.sort(reverse=True)
    return candidates[0][1]


def pristine_source() -> str:
    out = os.path.join(staticlink.cache_root(), "src", "llvm-libc-wasm-" + llvm_libc_build.LLVM_COMMIT[:12])
    return llvm_libc_build.fetch_tree(out, SRC_DIRS, SRC_FILES)


def fetch_source() -> str:
    return llvm_libc_build.patched_tree(ENTRY, pristine_source())


def cmake_args(src: str, inst: str, clang: str, ninja: str, ar: str, ranlib: str) -> list[str]:
    cxx = os.path.join(os.path.dirname(clang), "clang++")
    if not os.path.isfile(cxx):
        cxx = shutil.which("clang++") or clang + "++"
    flags = " ".join(compile_flags())
    args = [
        "-G", "Ninja",
        "-S", os.path.join(src, "runtimes"),
        "-DCMAKE_MAKE_PROGRAM=" + ninja,
        "-DCMAKE_INSTALL_PREFIX=" + inst,
        "-DCMAKE_C_COMPILER=" + clang,
        "-DCMAKE_CXX_COMPILER=" + cxx,
        "-DCMAKE_AR=" + ar,
        "-DCMAKE_RANLIB=" + ranlib,
        "-DCMAKE_C_COMPILER_TARGET=" + TRIPLE,
        "-DCMAKE_CXX_COMPILER_TARGET=" + TRIPLE,
        "-DLLVM_DEFAULT_TARGET_TRIPLE=" + TRIPLE,
        "-DLIBC_TARGET_TRIPLE=" + TRIPLE,
        "-DCMAKE_C_FLAGS=" + flags,
        "-DCMAKE_CXX_FLAGS=" + flags,
    ]
    for k, v in WASM_OPTIONS:
        args.append(f"-D{k}={v}")
    return args


def build(cache: str, jobs: int, keep: bool) -> str:
    clang = ob.find_clang()
    cver = ob.clang_version_line(clang)
    rhash = recipe_hash(cver)
    final = os.path.join(cache_root(cache), entry_name(rhash))
    os.makedirs(cache_root(cache), exist_ok=True)
    if cache_entry.is_complete(final) and check_entry(final) == "":
        return final
    with cache_entry.exclusive(final):
        if cache_entry.is_complete(final) and check_entry(final) == "":
            return final
        src = fetch_source()
        build_dir = final + ".build"
        shutil.rmtree(build_dir, ignore_errors=True)
        os.makedirs(build_dir)
        entry = cache_entry.stage_dir(final)
        cmake, ninja = ob.venv_tool("cmake"), ob.venv_tool("ninja")
        ar, ranlib = find_archiver("llvm-ar"), find_archiver("llvm-ranlib")
        env = dict(os.environ, SOURCE_DATE_EPOCH=ob.SOURCE_DATE_EPOCH, LC_ALL="C")
        env["PATH"] = os.path.dirname(ninja) + os.pathsep + env.get("PATH", "")
        inst = os.path.join(build_dir, "install")
        ob.run([cmake] + cmake_args(src, inst, clang, ninja, ar, ranlib), build_dir, env)
        ob.run([ninja, "-j", str(jobs), "install-libc"], build_dir, env)
        lib_dir = os.path.join(entry, "lib")
        os.makedirs(lib_dir)
        built = llvm_libc_build.find_one(inst, ARCHIVE)
        shutil.copy2(built, os.path.join(lib_dir, ARCHIVE))
        inc_src = os.path.join(inst, "include")
        if not os.path.isdir(inc_src):
            inc_src = os.path.join(inst, "include", TRIPLE)
        shutil.copytree(inc_src, os.path.join(entry, "include"), dirs_exist_ok=True)
        shutil.copy2(os.path.join(src, "LICENSE.TXT"), os.path.join(entry, "LICENSE"))
        with open(os.path.join(entry, "VERSION"), "w", encoding="utf-8") as f:
            f.write(f"LLVM-libc {llvm_libc_build.LLVM_LABEL} ({ARCH}-wasi, recipe {rhash})\n")
        why = check_entry(entry)
        if why:
            die("the install is incomplete: " + why)
        with open(os.path.join(entry, "COMPLETE"), "w", encoding="utf-8") as f:
            f.write("ok\n")
        cache_entry.publish(entry, final, replace=True)
        if not keep:
            shutil.rmtree(build_dir, ignore_errors=True)
        return final


def main(argv: list[str]) -> int:
    jobs = ob.parse_jobs(os.environ.get("CHARMI_CI_JOBS", "")) or (os.cpu_count() or 4)
    cache = ""
    keep = False
    i = 0
    while i < len(argv):
        a = argv[i]
        if a == "--jobs" and i + 1 < len(argv):
            jobs = ob.parse_jobs(argv[i + 1]) or jobs
            i += 2
        elif a == "--cache" and i + 1 < len(argv):
            cache = argv[i + 1]
            i += 2
        elif a == "--keep-build":
            keep = True
            i += 1
        elif a == "--arch" and i + 1 < len(argv):
            i += 2  # wasm32-only
        else:
            die("unknown argument: " + a)
    print(build(cache, jobs, keep))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
